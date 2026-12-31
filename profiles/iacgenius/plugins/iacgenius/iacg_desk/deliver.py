"""GitHub delivery: one commit with exactly the approved snapshot, a PR whose body is the ledger, then read-back.

VERIFIED needs all of it: GitHub confirms an open pull request whose head is our commit on the requested base,
and every file fetched back from that commit matches the approved hash. Anything less is FAILED or UNVERIFIED.
Token: env IACG_GITHUB_TOKEN, isolated here, never logged. Absent token => NOT_RUN.
`api(method, path, payload, token) -> (http_status, json)` is injectable for tests.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, gates, ledger, snapshot
from .store import now

REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/(?!\.{1,2}$)[A-Za-z0-9._-]{1,100}")
BRANCH_RE = re.compile(r"(?!.*(?:\.\.|//|\.lock$|/$|\.$))[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect would carry the token to another address


def _github_api(method, path, payload, token):
    req = urllib.request.Request("https://api.github.com/" + path.lstrip("/"), method=method,
                                 data=json.dumps(payload).encode() if payload is not None else None,
                                 headers={"Authorization": f"Bearer {token}",
                                          "Accept": "application/vnd.github+json",
                                          "User-Agent": "iacg-desk"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {}  # never echo request headers: the token stays out of every output
    except (OSError, ValueError):
        return 0, {}


def check_target(repository, base_branch) -> None:
    if not REPO_RE.fullmatch(repository or ""):
        raise ValueError(f"{repository!r} is not a GitHub owner/name")
    if not BRANCH_RE.fullmatch(base_branch or ""):
        raise ValueError(f"{base_branch!r} is not a branch name")


class _Failed(Exception):
    pass


def _need(result, what, *codes):
    status, body = result
    if status not in codes:
        raise _Failed(f"{what} (HTTP {status or 'no answer'})")
    return body


def _publish(call, mid, title, base_branch, branch, snap, body, owner):
    """Create commit, branch and PR; returns (commit sha, PR number)."""
    base_sha = _need(call("GET", f"git/ref/heads/{base_branch}"), f"base branch {base_branch} not readable", 200)["object"]["sha"]
    base_tree = _need(call("GET", f"git/commits/{base_sha}"), "base commit not readable", 200)["tree"]["sha"]
    entries = []
    for f in snap.files:
        blob = _need(call("POST", "git/blobs", {"content": base64.b64encode(f.data).decode(), "encoding": "base64"}),
                     f"could not send {f.path}", 201)
        entries.append({"path": f.path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    tree_sha = _need(call("POST", "git/trees", {"base_tree": base_tree, "tree": entries}), "could not create the tree", 201)["sha"]
    commit = _need(call("POST", "git/commits", {"message": f"iacgenius {mid}: {title}\n\nSnapshot: {snap.digest}",
                                                "tree": tree_sha, "parents": [base_sha]}), "could not create the commit", 201)["sha"]
    status, _ = call("POST", "git/refs", {"ref": f"refs/heads/{branch}", "sha": commit})
    if status == 422:  # an earlier attempt got this far: reuse its branch only if it holds the same tree
        commit = _need(call("GET", f"git/ref/heads/{branch}"), f"branch {branch} not readable", 200)["object"]["sha"]
        if _need(call("GET", f"git/commits/{commit}"), "existing commit not readable", 200)["tree"]["sha"] != tree_sha:
            raise _Failed(f"branch {branch} already exists with other content; delete it and deliver again")
    elif status != 201:
        raise _Failed(f"could not create branch {branch} (HTTP {status or 'no answer'})")
    status, pr = call("POST", "pulls", {"title": f"iacgenius {mid}: {title}", "head": branch, "base": base_branch, "body": body})
    if status == 422:
        query = urllib.parse.urlencode({"head": f"{owner}:{branch}", "base": base_branch, "state": "open"})
        found = _need(call("GET", f"pulls?{query}"), "pull requests not readable", 200)
        if not found:
            raise _Failed("GitHub refused to create the pull request (HTTP 422)")
        pr = found[0]
    elif status != 201:
        raise _Failed(f"the pull request was not created (HTTP {status or 'no answer'})")
    return commit, pr["number"]


def _read_back(call, commit, number, base_branch, branch, snap):
    """(PR url, problem or None): what GitHub now holds, compared with what was approved."""
    pr = _need(call("GET", f"pulls/{number}"), "the pull request could not be read back", 200)
    if (pr["state"], pr["head"]["sha"], pr["head"]["ref"], pr["base"]["ref"]) != ("open", commit, branch, base_branch):
        return pr["html_url"], "the pull request does not point at the delivered commit"
    for f in snap.files:
        status, content = call("GET", f"contents/{urllib.parse.quote(f.path)}?ref={commit}")
        if status != 200 or hashlib.sha256(base64.b64decode(content.get("content", ""))).hexdigest() != f.sha256:
            return pr["html_url"], f"{f.path} does not match after read-back"
    return pr["html_url"], None


def deliver(store, mid, repository, base_branch="main", digest=None, api=None) -> dict:
    mission = store.mission(mid)
    if mission is None:
        raise KeyError(f"unknown mission {mid}")
    check_target(repository, base_branch)
    try:
        snap = snapshot.collect(store.mission_dir(mid))
    except (snapshot.SnapshotError, OSError) as exc:
        return {"status": "REFUSED", "reasons": [str(exc)]}
    if digest != snap.digest:
        return {"status": "REFUSED", "reasons": [f"snapshot {digest!r} is not the current one ({snap.digest})"]}
    gate = gates.delivery_gate(store, mid, snap)
    if not gate["allowed"]:
        return {"status": "REFUSED", "reasons": gate["reasons"]}

    def finish(status, **result):
        store.receipt_add(mid, status, result.get("receipt") or {"status": status, **result})
        return {"status": status, **result}

    token = os.environ.get("IACG_GITHUB_TOKEN")
    if not token:
        return finish("NOT_RUN", reason="IACG_GITHUB_TOKEN not set; delivery did not run")

    def call(method, path, payload=None):
        return (api or _github_api)(method, f"repos/{repository}/{path}", payload, token)

    branch = f"iacgenius/{mid}-{snap.digest[:12]}"
    shown = snap.listing()[:100]  # GitHub limits the length of a pull request body
    listing = "\n".join(f"- `{f['path']}` {f['sha256']}" for f in shown)
    if len(shown) < len(snap.files):
        listing += f"\n- and {len(snap.files) - len(shown)} more"
    body = (ledger.prompt_block(store, mid) + "\n\n```json\n" + ledger.sorted_json(store, mid) + "\n```\n\n"
            f"Approved by {gate['approved_by']}. Snapshot `{snap.digest}`:\n\n{listing}\n")
    commit = None
    try:
        commit, number = _publish(call, mid, mission["title"], base_branch, branch, snap, body, repository.partition("/")[0])
        pr_url, problem = _read_back(call, commit, number, base_branch, branch, snap)
    except _Failed as exc:
        return finish("FAILED", reasons=[str(exc)])
    except (KeyError, TypeError, ValueError) as exc:
        return finish("FAILED", reasons=[f"GitHub sent an answer the desk could not read ({type(exc).__name__})"])
    receipt = {"schema_version": "1.0.0", "packet_type": "github_delivery_receipt", "mission_id": mid,
               "created_at": now(), "provenance": {"producer": "iacg_desk.deliver", "producer_version": __version__},
               "repository": repository, "branch": branch, "written_paths": snap.listing(),
               "snapshot_sha256": snap.digest, "commit_sha": commit, "pr_url": pr_url,
               "read_back_verified": problem is None, "read_back_at": now(),
               "approval": {"approved_by": gate["approved_by"], "approved_at": gate["approved_at"]}}
    if problem:
        return finish("UNVERIFIED", receipt=receipt, reasons=[problem])
    store.set_state(mid, "delivered", None)
    return finish("VERIFIED", receipt=receipt)
