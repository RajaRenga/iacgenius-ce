"""Hard gates: validate and secret_scan must PASS to deliver, on the exact files being delivered.

Soft findings (fmt/tflint/checkov) go to a human, accepted by name. Any hard FAIL or NOT_RUN refuses
delivery — missing evidence is never PASS. Evidence and acceptances name a snapshot; change one byte in the
mission and neither counts any more.
"""
from __future__ import annotations

from . import build_sheet, snapshot

HARD = ("validate", "secret_scan")
SOFT = ("fmt", "tflint", "checkov")
DELIVERY_SCOPE = "delivery"


def delivery_gate(store, mid, snap=None) -> dict:
    mission = store.mission(mid)
    if mission is None:
        return {"allowed": False, "reasons": [f"unknown mission {mid}"]}
    reasons = []
    if snap is None:
        try:
            snap = snapshot.collect(store.mission_dir(mid))
        except (snapshot.SnapshotError, OSError) as exc:
            reasons.append(str(exc))
    digest = snap.digest if snap else None
    latest = store.latest_evidence(mid)
    for check in HARD:
        row = latest.get(check)
        if row is None:
            reasons.append(f"hard gate {check}: NOT_RUN (no evidence)")
        elif row["status"] != "PASS":
            reasons.append(f"hard gate {check}: {row['status']}"
                           + (f" ({row['not_run_reason']})" if row.get("not_run_reason") else ""))
        elif digest is None or row["snapshot"] != digest:
            reasons.append(f"hard gate {check}: the files are not the ones that were checked; validate again")
    current = [a for a in store.acceptances(mid) if digest and a["snapshot"] == digest]
    accepted = {a["scope"] for a in current}
    unaccepted = {f["id"] for f in soft_findings(latest)} - accepted
    if unaccepted:
        reasons.append("soft findings need a named human acceptance: " + ", ".join(sorted(unaccepted)))
    approvals = [a for a in current if a["scope"] == DELIVERY_SCOPE]
    if not approvals:
        reasons.append("human delivery approval missing for these files")
    return {"allowed": not reasons, "reasons": reasons, "unaccepted_findings": sorted(unaccepted),
            "snapshot": digest, "approved_by": approvals[-1]["accepted_by"] if approvals else None,
            "approved_at": approvals[-1]["created_at"] if approvals else None}


def soft_findings(latest) -> list[dict]:
    return [f for check in SOFT if latest.get(check, {}).get("status") == "FAIL" for f in latest[check]["findings"]]


def approve(store, mid, by, reason, digest, finding=None) -> dict:
    """Record a named acceptance of one snapshot: the delivery, or one soft finding of it."""
    if not by.strip():
        raise ValueError("an approval needs the person's name")
    snap = snapshot.collect(store.mission_dir(mid))
    if digest != snap.digest:
        raise ValueError(f"snapshot {digest!r} is not the current one ({snap.digest}); review the files again")
    latest = store.latest_evidence(mid)
    for check in HARD:
        row = latest.get(check)
        if row is None or row["status"] != "PASS" or row["snapshot"] != digest:
            raise ValueError(f"{check} has not passed on these files; validate them before approving")
    if finding and finding not in {f["id"] for f in soft_findings(latest)}:
        raise ValueError(f"no open finding {finding!r} on these files")
    store.accept(mid, finding or DELIVERY_SCOPE, by, reason, digest)
    gate = delivery_gate(store, mid)
    if gate["allowed"]:
        store.set_state(mid, "approved", None)
    return gate


def review(store, mid) -> dict:
    """What a person is asked to decide on: shown in the approval prompt."""
    mission = store.mission(mid)
    if mission is None:
        raise KeyError(f"unknown mission {mid}")
    gate = delivery_gate(store, mid)
    files = snapshot.collect(store.mission_dir(mid)).listing() if gate["snapshot"] else []
    sheet = build_sheet.assemble(store, mid)
    return {"mission_id": mid, "title": mission["title"], "snapshot": gate["snapshot"], "files": files,
            "gate": gate, "sheet_hash": sheet["sheet_hash"], "can_confirm": sheet["can_confirm"],
            "decisions": {d["key"]: d["value"] for d in sheet["decisions"]}}
