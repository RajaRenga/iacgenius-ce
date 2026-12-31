"""Deterministic mission pickup — one complete packet so the agent never hunts for state.

Returns the mission's state, whether its tree is actually on disk, the settled ledger, the evidence
and findings, the repair budget, the gate, and the exact next step. If the tree is gone, it says so
up front and points to regeneration from the frozen ledger instead of letting the agent search.
"""
from __future__ import annotations

from . import gates
from .store import Store


def pickup(store: Store, mid: str) -> dict:
    mission = store.mission(mid)
    if mission is None:
        raise KeyError(f"unknown mission {mid}")
    tree = str(store.work_dir / mid)
    tree_exists = store.has_dir(mid)
    evidence = {c: {"status": r["status"], "tool": r["tool"], "version": r["version"],
                    "findings": r["findings"], "not_run_reason": r.get("not_run_reason")}
                for c, r in store.latest_evidence(mid).items()}
    gate = gates.delivery_gate(store, mid)
    sheet = store.sheet_get(mid) or {}
    hard_ok = not any(r.startswith("hard gate") for r in gate["reasons"])

    if not tree_exists:
        next_step = ("The generated tree is NOT on disk (lost). The frozen ledger and build sheet survive. "
                     f"Regenerate from the frozen scope into {tree} (brief -> generate -> validate); do not search for the tree.")
    elif not hard_ok:
        next_step = ("A correctness gate has not passed on the current files. Read the reasons and findings, repair the code within "
                     "the budget, then re-validate. Correctness must pass before delivery.")
    elif gate["allowed"]:
        next_step = "Approved for these exact files. Deliver a PR or package a ZIP."
    else:
        next_step = ("Code is valid; soft findings need a named human decision. Review each finding, accept by name "
                     "with a reason or fix it, then approve delivery.")

    return {
        "mission_id": mid, "title": mission["title"], "state": mission["state"],
        "target": {"provider": mission["provider"], "iac_tool": mission["iac_tool"]},
        "build_tier": mission["build_tier"],
        "tree": tree, "tree_exists": tree_exists,
        "revision_id": sheet.get("revision_id"), "confirmed_by": sheet.get("confirmed_by"),
        "repair_budget": {"spent": mission["attempts_spent"], "allowed": mission["attempts_allowed"]},
        "ledger": [{"key": r["key"], "value": r["value"], "origin": r["origin"], "source": r["source"]}
                   for r in store.ledger_rows(mid)],
        "evidence": evidence,
        "gate": {"allowed": gate["allowed"], "reasons": gate["reasons"],
                 "unaccepted_findings": gate.get("unaccepted_findings", []), "snapshot": gate.get("snapshot")},
        "next_step": next_step,
    }