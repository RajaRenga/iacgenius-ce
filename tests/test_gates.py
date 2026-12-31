import pytest
from conftest import MAIN, digest_of, evidence

from iacg_desk import gates

pytestmark = pytest.mark.usefixtures("tree")


def _pass_hard(store, mid):
    evidence(store, mid, "validate", "PASS", tool="terraform", version="1.15.9")
    evidence(store, mid, "secret_scan", "PASS", tool="iacg-secret-scan", version="0.1.0")


def test_no_evidence_refuses(store, mid):
    gate = gates.delivery_gate(store, mid)
    assert not gate["allowed"]
    assert any("validate" in r and "NOT_RUN" in r for r in gate["reasons"])
    assert any("secret_scan" in r for r in gate["reasons"])


def test_hard_fail_refuses_even_with_approval(store, mid):
    evidence(store, mid, "validate", "FAIL", findings=[{"id": "v:0", "severity": "high", "message": "bad"}])
    evidence(store, mid, "secret_scan", "PASS")
    store.accept(mid, "delivery", "alice", "ship it", digest_of(store, mid))
    gate = gates.delivery_gate(store, mid)
    assert not gate["allowed"]
    assert any("validate: FAIL" in r for r in gate["reasons"])


def test_hard_not_run_refuses(store, mid):
    evidence(store, mid, "validate", "PASS")
    evidence(store, mid, "secret_scan", "NOT_RUN", not_run_reason="scanner missing")
    store.accept(mid, "delivery", "alice", "ship it", digest_of(store, mid))
    gate = gates.delivery_gate(store, mid)
    assert not gate["allowed"]
    assert any("secret_scan: NOT_RUN" in r for r in gate["reasons"])


def test_missing_human_approval_refuses(store, mid):
    _pass_hard(store, mid)
    gate = gates.delivery_gate(store, mid)
    assert not gate["allowed"]
    assert any("approval" in r for r in gate["reasons"])


def test_pass_plus_approval_allows(store, mid):
    _pass_hard(store, mid)
    store.accept(mid, "delivery", "alice", "reviewed the ledger", digest_of(store, mid))
    gate = gates.delivery_gate(store, mid)
    assert gate["allowed"] and gate["approved_by"] == "alice"


def test_soft_findings_need_named_acceptance(store, mid):
    _pass_hard(store, mid)
    evidence(store, mid, "checkov", "FAIL", tool="checkov", version="3.3.16",
             findings=[{"id": "CKV_AWS_18", "severity": "medium", "message": "no access logging"}])
    store.accept(mid, "delivery", "alice", "ship it", digest_of(store, mid))
    gate = gates.delivery_gate(store, mid)
    assert not gate["allowed"] and gate["unaccepted_findings"] == ["CKV_AWS_18"]
    store.accept(mid, "CKV_AWS_18", "bob", "logging not needed for this bucket", digest_of(store, mid))
    assert gates.delivery_gate(store, mid)["allowed"]


def test_evidence_and_approval_count_only_for_the_files_they_name(store, mid, tree):
    _pass_hard(store, mid)
    gates.approve(store, mid, "alice", "ok", digest_of(store, mid))
    assert gates.delivery_gate(store, mid)["allowed"]
    (tree / "main.tf").write_bytes(MAIN + b"\n")
    gate = gates.delivery_gate(store, mid)
    assert not gate["allowed"] and gate["approved_by"] is None
    assert any("validate again" in r for r in gate["reasons"])
    _pass_hard(store, mid)  # checked again, but the approval was for the earlier files
    assert gates.delivery_gate(store, mid)["reasons"] == ["human delivery approval missing for these files"]
    (tree / "main.tf").write_bytes(MAIN)
    assert not gates.delivery_gate(store, mid)["allowed"]


def test_records_from_before_snapshots_do_not_count(store, mid):
    _pass_hard(store, mid)
    store.accept(mid, "delivery", "alice", "old", digest_of(store, mid))
    store._exec("UPDATE evidence SET snapshot=NULL")
    store._exec("UPDATE acceptances SET snapshot=NULL")
    assert not gates.delivery_gate(store, mid)["allowed"]


def test_approve_needs_the_current_checked_snapshot(store, mid):
    digest = digest_of(store, mid)
    with pytest.raises(ValueError, match="has not passed"):
        gates.approve(store, mid, "alice", "ok", digest)
    _pass_hard(store, mid)
    with pytest.raises(ValueError, match="not the current"):
        gates.approve(store, mid, "alice", "ok", "0" * 64)
    with pytest.raises(ValueError, match="no open finding"):
        gates.approve(store, mid, "alice", "ok", digest, "CKV_NOPE")
    with pytest.raises(ValueError, match="name"):
        gates.approve(store, mid, " ", "ok", digest)
    assert not store.acceptances(mid)
    assert gates.approve(store, mid, "alice", "ok", digest)["allowed"]
