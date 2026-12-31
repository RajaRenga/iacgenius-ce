"""Delivery sends exactly the approved snapshot and is VERIFIED only with a confirmed PR and read-back."""
import base64
import hashlib
import json

import pytest
from conftest import MAIN, digest_of, evidence

from iacg_desk import deliver, gates

TOKEN = "test-token-not-a-real-secret"
BASE, COMMIT = "a" * 40, "b" * 40


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("IACG_GITHUB_TOKEN", TOKEN)


def ready(store, mid):
    evidence(store, mid, "validate", "PASS")
    evidence(store, mid, "secret_scan", "PASS")
    digest = digest_of(store, mid)
    gates.approve(store, mid, "alice", "reviewed", digest)
    return digest


class GitHub:
    """Just enough of the GitHub API, keeping what was sent. `override` maps 'METHOD path-prefix' to an answer."""

    def __init__(self, override=None):
        self.calls, self.blobs, self.tree, self.refs, self.pr, self.override = [], {}, {}, {"main": BASE}, None, override or {}

    def __call__(self, method, path, payload, token):
        assert token == TOKEN and path.startswith("repos/o/r/")
        path = path.removeprefix("repos/o/r/")
        self.calls.append((method, path, payload))
        for key, answer in self.override.items():
            if f"{method} {path}".startswith(key):
                return answer
        if method == "GET" and path.startswith("git/ref/heads/"):
            ref = path.removeprefix("git/ref/heads/")
            return (200, {"object": {"sha": self.refs[ref]}}) if ref in self.refs else (404, {})
        if method == "GET" and path.startswith("git/commits/"):
            return 200, {"tree": {"sha": "base-tree" if path.endswith(BASE) else "new-tree"}}
        if (method, path) == ("POST", "git/blobs"):
            data = base64.b64decode(payload["content"])
            sha = hashlib.sha1(data).hexdigest()
            self.blobs[sha] = data
            return 201, {"sha": sha}
        if (method, path) == ("POST", "git/trees"):
            assert payload["base_tree"] == "base-tree"
            self.tree = {e["path"]: self.blobs[e["sha"]] for e in payload["tree"]}
            return 201, {"sha": "new-tree"}
        if (method, path) == ("POST", "git/commits"):
            assert payload["parents"] == [BASE] and payload["tree"] == "new-tree"
            return 201, {"sha": COMMIT}
        if (method, path) == ("POST", "git/refs"):
            branch = payload["ref"].removeprefix("refs/heads/")
            if branch in self.refs:
                return 422, {}
            self.refs[branch] = payload["sha"]
            return 201, {}
        if (method, path) == ("POST", "pulls"):
            if self.pr:
                return 422, {}
            self.pr = {"number": 7, "state": "open", "html_url": "https://github.com/o/r/pull/7", "body": payload["body"],
                       "head": {"sha": COMMIT, "ref": payload["head"]}, "base": {"ref": payload["base"]}}
            return 201, self.pr
        if method == "GET" and path.startswith("pulls?"):
            return 200, [self.pr] if self.pr else []
        if (method, path) == ("GET", "pulls/7"):
            return 200, self.pr
        if method == "GET" and path.startswith("contents/"):
            name, _, ref = path.removeprefix("contents/").partition("?ref=")
            assert ref == COMMIT
            return 200, {"content": base64.b64encode(self.tree[name]).decode()}
        raise AssertionError(f"unexpected call {method} {path}")


def never(*args):
    raise AssertionError("no GitHub call may happen")


def test_sends_exactly_the_approved_snapshot(store, mid, tree):
    (tree / "assumptions.md").write_bytes(b"one region\n")
    digest = ready(store, mid)
    (tree / "work").mkdir()
    (tree / "work" / "notes.json").write_text("{}")  # desk records are not part of the pull request
    api = GitHub()
    result = deliver.deliver(store, mid, "o/r", digest=digest, api=api)
    assert result["status"] == "VERIFIED"
    assert api.tree == {"main.tf": MAIN, "assumptions.md": b"one region\n"}
    receipt = result["receipt"]
    assert receipt["snapshot_sha256"] == digest and receipt["commit_sha"] == COMMIT and receipt["read_back_verified"]
    assert receipt["branch"] == f"iacgenius/{mid}-{digest[:12]}" and receipt["pr_url"].endswith("/7")
    assert receipt["approval"]["approved_by"] == "alice"
    assert digest in api.pr["body"] and "Decision ledger" in api.pr["body"]
    assert store.mission(mid)["state"] == "delivered"
    assert TOKEN not in json.dumps(result) + json.dumps(store.receipts(mid))


def test_no_token_is_not_run(store, mid, tree, monkeypatch):
    monkeypatch.delenv("IACG_GITHUB_TOKEN")
    result = deliver.deliver(store, mid, "o/r", digest=ready(store, mid), api=never)
    assert result["status"] == "NOT_RUN" and store.receipts(mid)[-1]["status"] == "NOT_RUN"
    assert store.mission(mid)["state"] == "approved"


def test_nothing_is_sent_without_evidence_and_approval(store, mid, tree):
    assert deliver.deliver(store, mid, "o/r", digest=digest_of(store, mid), api=never)["status"] == "REFUSED"


@pytest.mark.parametrize("change", ["edit", "add"])
def test_a_change_after_approval_is_refused(store, mid, tree, change):
    digest = ready(store, mid)
    (tree / ("main.tf" if change == "edit" else "extra.tf")).write_bytes(MAIN + b"# later\n")
    assert deliver.deliver(store, mid, "o/r", digest=digest, api=never)["status"] == "REFUSED"
    # naming the new digest does not help: it was neither checked nor approved
    refused = deliver.deliver(store, mid, "o/r", digest=digest_of(store, mid), api=never)
    assert refused["status"] == "REFUSED" and any("validate again" in r for r in refused["reasons"])


@pytest.mark.parametrize("override", [
    {"POST pulls": (403, {})}, {"POST pulls": (0, {})}, {"POST pulls": (422, {})},
    {"GET pulls/7": (404, {})}, {"POST git/trees": (500, {})}, {"POST git/refs": (403, {})}, {"POST pulls": (201, {})},
])
def test_without_a_confirmed_pull_request_it_is_failed(store, mid, tree, override):
    result = deliver.deliver(store, mid, "o/r", digest=ready(store, mid), api=GitHub(override))
    assert result["status"] == "FAILED" and result["reasons"]
    assert store.mission(mid)["state"] == "approved" and store.receipts(mid)[-1]["status"] == "FAILED"


@pytest.mark.parametrize("field,value", [("state", "closed"), ("head", {"sha": "c" * 40, "ref": "x"}), ("base", {"ref": "other"})])
def test_a_pull_request_with_other_content_is_unverified(store, mid, tree, field, value):
    api = GitHub()
    digest = ready(store, mid)
    pr = {"number": 7, "state": "open", "html_url": "https://github.com/o/r/pull/7",
          "head": {"sha": COMMIT, "ref": f"iacgenius/{mid}-{digest[:12]}"}, "base": {"ref": "main"}, field: value}
    api.override["GET pulls/7"] = (200, pr)
    assert deliver.deliver(store, mid, "o/r", digest=digest, api=api)["status"] == "UNVERIFIED"
    assert store.mission(mid)["state"] == "approved"


def test_tampered_read_back_is_unverified(store, mid, tree):
    api = GitHub({"GET contents/": (200, {"content": base64.b64encode(b"tampered").decode()})})
    result = deliver.deliver(store, mid, "o/r", digest=ready(store, mid), api=api)
    assert result["status"] == "UNVERIFIED" and result["receipt"]["read_back_verified"] is False
    assert store.mission(mid)["state"] == "approved" and store.receipts(mid)[-1]["status"] == "UNVERIFIED"


def test_retry_reuses_only_an_identical_branch(store, mid, tree):
    digest, api = ready(store, mid), GitHub({"POST pulls": (502, {})})
    assert deliver.deliver(store, mid, "o/r", digest=digest, api=api)["status"] == "FAILED"
    api.override.clear()
    assert deliver.deliver(store, mid, "o/r", digest=digest, api=api)["status"] == "VERIFIED"
    assert deliver.deliver(store, mid, "o/r", digest=digest, api=api)["status"] == "VERIFIED"  # existing PR found
    api.override[f"GET git/commits/{COMMIT}"] = (200, {"tree": {"sha": "someone-else"}})
    assert deliver.deliver(store, mid, "o/r", digest=digest, api=api)["status"] == "FAILED"


@pytest.mark.parametrize("repo,base", [("o/r/../x", "main"), ("o", "main"), ("o/..", "main"), ("o/r?x", "main"),
                                       ("o/r", "../main"), ("o/r", "a?b"), ("o/r", "")])
def test_target_names_are_checked(store, mid, tree, repo, base):
    with pytest.raises(ValueError):
        deliver.deliver(store, mid, repo, base, digest=ready(store, mid), api=never)


def test_redirects_are_not_followed():
    assert deliver._NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.com") is None
