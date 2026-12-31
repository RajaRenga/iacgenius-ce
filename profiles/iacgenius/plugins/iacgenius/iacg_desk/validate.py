"""Run the deterministic toolchain over a mission tree; every check becomes an evidence row.

The checks run on a private copy of the mission's snapshot, and every row names that snapshot, so evidence
only ever counts for the files that were checked. Wire shape: contracts/validation-packet.schema.json. A scanner that cannot run is
NOT_RUN with a reason — never PASS. `runner(args, cwd, env) -> (rc, stdout, stderr)`
and `which(name)` are injectable so tests need no real toolchain.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import __version__, ledger, snapshot, toolchain, versions
from .store import now

SECRET_PATTERNS = [
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}\b")),
    ("aws-secret-access-key", re.compile(r"(?i)aws_secret_access_key\s*[=:]\s*[A-Za-z0-9/+=]{16,}")),
    # A hardcoded secret is a literal. A reference (var./local./aws_x.), a function call (jsonencode(...))
    # or an interpolation (${...}) is NOT a secret — flagging the sensitive-variable pattern would block
    # every correctly-generated secret stack. The lookahead skips those value forms.
    ("generic-secret", re.compile(r"(?i)\b(?:password|passwd|api[_-]?key|secret|token)\s*[=:]\s*[\"']?"
                                  r"(?!(?:var|local|data|module|each|count|terraform|path|aws_[a-z0-9_]+|null|true|false|sensitive|nonsensitive)\b"
                                  r"|[a-z_][a-z0-9_]*\(|\$\{)[^\s\"',;]{8,}")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
]


def _lock_checksum_mismatch(out, err):
    text = (out or "") + (err or "")
    return "does not match any of the checksums" in text or "dependency lock file" in text


def default_runner(args, cwd=None, env=None):
    proc = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=600)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _version(runner, which, binary, cwd=None, env=None):
    if which(binary) is None:
        return None
    try:
        rc, out, err = runner([binary, "--version"], cwd, env)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    match = re.search(r"\d+\.\d+\.\d+", (out or "") + (err or ""))
    return match.group(0) if match else "unknown"


def _packet(mid, attempt, check, status, tool, version, findings=None, not_run_reason=None, exit_code=None):
    pkt = {"schema_version": "1.0.0", "packet_type": "validation", "mission_id": mid, "created_at": now(),
           "provenance": {"producer": f"iacg_desk.validate.{check}", "producer_version": __version__},
           "attempt_number": attempt, "check": check, "status": status,
           "tool": {"name": tool, "version": version or "unknown"}}
    if findings:
        pkt["findings"] = findings
    if not_run_reason:
        pkt["not_run_reason"] = not_run_reason
    if exit_code is not None:
        pkt["exit_code"] = exit_code
    return pkt


def _finding(fid, message, severity="medium", file=None, line=None, rule_id=None):
    f = {"id": fid, "severity": severity, "message": message[:500]}
    if rule_id:
        f["rule_id"] = rule_id
    if file:
        f["file"] = file
    if line:
        f["line"] = int(line)
    return f


def secret_scan(files):
    """stdlib secret scanner over every file that ships; reports file+line only, never the secret value."""
    findings = []
    for item in files:
        for n, line_text in enumerate(item.data.decode("utf-8").splitlines(), 1):
            for name, pattern in SECRET_PATTERNS:
                if pattern.search(line_text):
                    findings.append(_finding(f"secret:{name}:{item.path}:{n}",
                                             f"{name} pattern at line {n} (value withheld)", "critical",
                                             item.path, n, name))
    return findings


def _parse_findings(check, out, err):
    """Best-effort structured findings; falls back to one raw finding, never a silent pass."""
    try:
        data = json.loads(out)
    except (ValueError, TypeError):
        return [_finding(f"{check}:raw", (err or out or "tool failed without output").strip()[-500:], "high")]
    findings = []
    if check == "validate":
        for i, d in enumerate(data.get("diagnostics", [])):
            rng = (d.get("range") or {})
            findings.append(_finding(f"validate:{i}", d.get("summary", "") + ": " + d.get("detail", ""),
                                     "high" if d.get("severity") == "error" else "medium",
                                     rng.get("filename"), (rng.get("start") or {}).get("line")))
    elif check == "tflint":
        for i, issue in enumerate(data.get("issues", [])):
            rng = issue.get("range") or {}
            findings.append(_finding(f"tflint:{i}", issue.get("message", ""),
                                     {"error": "high", "warning": "medium"}.get(issue.get("rule", {}).get("severity"), "low"),
                                     rng.get("filename"), (rng.get("start") or {}).get("line"),
                                     (issue.get("rule") or {}).get("id")))
    elif check == "checkov":
        blocks = data if isinstance(data, list) else [data]
        for block in blocks:
            for i, c in enumerate((block.get("results") or {}).get("failed_checks", [])):
                findings.append(_finding(c.get("check_id", f"checkov:{i}"), c.get("check_name", ""), "medium",
                                         c.get("file_path"), (c.get("file_line_range") or [None])[0],
                                         c.get("check_id")))
    return findings or [_finding(f"{check}:raw", (err or out or "tool failed").strip()[-500:], "high")]


def _init(runner, binary, stack, cwd, env, upgrade=False):
    return runner([binary, f"-chdir={stack}", "init", "-backend=false", "-input=false", "-get=false", "-no-color"]
                  + (["-upgrade"] if upgrade else []), cwd, env)


def _message(out, err):
    return " ".join((err or out or "no output").replace("│", " ").split())[:400]


def _refused(rule, problems):
    return [_finding(f"{rule}:{i}", text, "high", rule_id=rule) for i, text in enumerate(problems)]


def _terraform_validate(runner, binary, stack, cwd, env, pinned):
    """(status, findings, not_run_reason, exit code). Nothing the project selected runs before it is checked."""
    rc, out, err = runner([binary, f"-chdir={stack}", "get", "-no-color"], cwd, toolchain.offline(env))
    if rc != 0:
        return "FAIL", _refused("project-modules", [
            f"{binary} get failed (remote modules are not downloaded, only this mission's own directories are "
            f"used): {_message(out, err)}"]), None, rc
    problems = toolchain.module_problems(stack)
    if problems:
        return "FAIL", _refused("project-module", problems), None, 1
    rc, out, err = _init(runner, binary, stack, cwd, env)
    if rc != 0 and (stack / snapshot.LOCK).is_file():  # the lock may be older than the versions now asked for
        rc, out, err = _init(runner, binary, stack, cwd, env, upgrade=True)
    if rc != 0:
        return "NOT_RUN", None, f"init failed (exit {rc}): {_message(out, err)}", None
    for attempt in range(2):
        got, listing, err = runner([binary, f"-chdir={stack}", "version", "-json"], cwd, env)
        try:
            selections = json.loads(listing)["provider_selections"] or {}
            if got != 0:
                raise ValueError(err)
        except (ValueError, KeyError, TypeError):
            return "NOT_RUN", None, "the selected provider versions could not be read", None
        problems = toolchain.provider_problems(selections, pinned)
        if problems:
            return "FAIL", _refused("project-provider", problems), None, 1
        rc, out, err = runner([binary, f"-chdir={stack}", "validate", "-json"], cwd, env)
        # A shared provider cache can race a concurrent init, leaving a lock file whose checksums do not match
        # the cached package. Recompute the lock from the real package and retry once; then report honestly.
        if rc == 0 or attempt or not _lock_checksum_mismatch(out, err):
            break
        _init(runner, binary, stack, cwd, env, upgrade=True)
    return "PASS" if rc == 0 else "FAIL", _parse_findings("validate", out, err) if rc else None, None, rc


def run(store, mid, runner=None, which=shutil.which):
    mission = store.mission(mid)
    if mission is None:
        raise KeyError(f"unknown mission {mid}")
    ready, keys = ledger.generation_ready(store, mid)
    if not ready:
        raise ValueError(f"MUST_ASK unanswered: {', '.join(keys)} — ask before generating or validating")
    tree = store.mission_dir(mid)
    snap = snapshot.collect(tree)
    runner = runner or default_runner
    binary = toolchain.binary(mission["iac_tool"])
    attempt = mission["attempts_spent"] + 1
    packets = []

    def record(check, status, tool, version, **more):
        packets.append(_packet(mid, attempt, check, status, tool, version, **more))

    with tempfile.TemporaryDirectory(prefix="iacg-validate-", ignore_cleanup_errors=True) as tmp:
        # Tools start in an empty directory and see only the copy: a config file next to the project, or the
        # project itself, cannot change how they load.
        scratch = Path(tmp).resolve()
        stack, cwd = scratch / "stack", scratch / "cwd"
        stack.mkdir()
        cwd.mkdir()
        snap.write_to(stack)
        env = toolchain.environment(store.data_dir / "plugins", scratch)
        cwd = str(cwd)

        status = "NOT_RUN"
        tf_version = _version(runner, which, binary, cwd, env)
        if tf_version is None:
            for check in ("fmt", "validate"):
                record(check, "NOT_RUN", binary, None, not_run_reason=f"{binary} binary not found")
        else:
            rc, out, err = runner([binary, "fmt", "-check", "-recursive", "-no-color", str(stack)], cwd, env)
            names = [n.strip().replace("\\", "/").removeprefix(stack.as_posix() + "/") for n in out.splitlines() if n.strip()]
            record("fmt", "PASS" if rc == 0 else "FAIL", binary, tf_version, exit_code=rc,
                   findings=([_finding(f"fmt:{name}", f"not formatted: {name}", "low", name) for name in names]
                             or _parse_findings("fmt", None, err)) if rc else None)
            status, findings, reason, rc = _terraform_validate(runner, binary, stack, cwd, env,
                                                               versions.read(store, mid)["providers"])
            record("validate", status, binary, tf_version, findings=findings, not_run_reason=reason, exit_code=rc)
            # init pins the provider checksums; that file ships, so it belongs to the snapshot. After a failure
            # it is dropped with the copy: a lock on a refused version would block the repair.
            lock = stack / snapshot.LOCK
            if status == "PASS" and lock.is_file():
                files = {f.path: f.data for f in snap.files}
                files[snapshot.LOCK] = lock.read_bytes()
                shipped = snapshot.build(files)
                if shipped != snap:
                    if snapshot.collect(tree) != snap:
                        raise ValueError("the mission's files changed during validation; validate again")
                    snapshot.write_file(tree, snapshot.LOCK, files[snapshot.LOCK])
                    snap = shipped

        for check, args in (("tflint", ["tflint", "--format", "json", "--chdir", str(stack)]),
                            ("checkov", ["checkov", "-d", str(stack), "-o", "json", "--quiet"])):
            version = _version(runner, which, check, cwd, env)
            if version is None:
                record(check, "NOT_RUN", check, None, not_run_reason=f"{check} binary not found")
                continue
            try:
                rc, out, err = runner(args, cwd, env)
            except (OSError, subprocess.SubprocessError) as exc:
                record(check, "NOT_RUN", check, version, not_run_reason=str(exc)[:300])
                continue
            record(check, "PASS" if rc == 0 else "FAIL", check, version, exit_code=rc,
                   findings=_parse_findings(check, out.replace("../stack/", ""), err) if rc else None)

        findings = secret_scan(snap.files)
        record("secret_scan", "FAIL" if findings else "PASS", "iacg-secret-scan", __version__, findings=findings or None)
        copied = {f.path: f.data for f in snapshot.collect(stack).files}
        if snapshot.LOCK not in {f.path for f in snap.files}:
            copied.pop(snapshot.LOCK, None)
        elif status != "PASS":
            copied[snapshot.LOCK] = next(f.data for f in snap.files if f.path == snapshot.LOCK)
        if snapshot.build(copied) != snap or snapshot.collect(tree) != snap:
            raise ValueError("the mission's files changed during validation; validate again")

    for packet in packets:
        store.evidence_add(mid, packet, snap.digest)
    if "FAIL" in {p["status"] for p in packets}:
        store.set_state(mid, "failed", "one or more checks failed; repair is bounded")
    else:
        store.set_state(mid, "validated", None)
    return packets
