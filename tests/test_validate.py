import json
from pathlib import Path

import pytest
from conftest import MAIN, digest_of

from iacg_desk import gates, ledger, toolchain, validate, versions

SELECTED = json.dumps({"provider_selections": {"registry.terraform.io/hashicorp/aws": "6.58.0"}})

CHECKOV_FAIL = {"results": {"failed_checks": [
    {"check_id": "CKV_AWS_18", "check_name": "S3 access logging", "file_path": "/main.tf", "file_line_range": [1]}]}}


def make_runner(calls, checkov_rc=0):
    def run(args, cwd=None, env=None):
        calls.append(list(args))
        if "--version" in args:
            return 0, {"terraform": "Terraform v1.15.9", "tflint": "TFLint version 0.64.0",
                       "checkov": "3.3.16"}[args[0]], ""
        if "fmt" in args:
            return 0, "", ""
        if "get" in args:
            assert env["HTTPS_PROXY"].endswith(":9") and env["GIT_ALLOW_PROTOCOL"] == "none"  # nothing remote
            return 0, "", ""
        if "version" in args:
            return 0, SELECTED, ""
        if "init" in args:
            assert "-backend=false" in args and "-get=false" in args  # no remote state, no module download
            assert "hashicorp/aws" in Path(env["TF_CLI_CONFIG_FILE"]).read_text(encoding="utf-8")
            assert env["TF_PLUGIN_CACHE_DIR"]
            return 0, "", ""
        if "validate" in args:
            return 0, json.dumps({"valid": True, "diagnostics": []}), ""
        if args[0] == "tflint":
            return 0, json.dumps({"issues": []}), ""
        if args[0] == "checkov":
            return checkov_rc, json.dumps(CHECKOV_FAIL if checkov_rc else {"results": {"failed_checks": []}}), ""
        raise AssertionError(f"unexpected args {args}")
    return run


def test_all_pass_with_versions(store, mid, tree):
    calls = []
    packets = validate.run(store, mid, runner=make_runner(calls), which=lambda n: f"/usr/bin/{n}")
    by_check = {p["check"]: p for p in packets}
    assert set(by_check) == {"fmt", "validate", "tflint", "checkov", "secret_scan"}
    assert all(p["status"] == "PASS" for p in packets)
    assert by_check["validate"]["tool"] == {"name": "terraform", "version": "1.15.9"}
    assert by_check["checkov"]["tool"]["version"] == "3.3.16"
    assert store.mission(mid)["state"] == "validated"
    assert store.latest_evidence(mid)["tflint"]["version"] == "0.64.0"


def test_missing_scanners_are_not_run(store, mid, tree):
    calls = []
    packets = validate.run(store, mid, runner=make_runner(calls),
                           which=lambda n: None if n in ("tflint", "checkov") else f"/usr/bin/{n}")
    by_check = {p["check"]: p for p in packets}
    assert by_check["tflint"]["status"] == "NOT_RUN" and by_check["tflint"]["not_run_reason"]
    assert by_check["checkov"]["status"] == "NOT_RUN"
    assert by_check["validate"]["status"] == "PASS"  # terraform present
    assert not any(a[0] in ("tflint", "checkov") and "--version" not in a for a in calls)


def test_no_terraform_hard_checks_not_run(store, mid, tree):
    packets = validate.run(store, mid, runner=make_runner([]),
                           which=lambda n: None if n == "terraform" else f"/usr/bin/{n}")
    by_check = {p["check"]: p for p in packets}
    assert by_check["fmt"]["status"] == "NOT_RUN" and by_check["validate"]["status"] == "NOT_RUN"


def test_checkov_fail_and_secret_fail(store, mid, tree):
    (tree / "secrets.tf").write_text('locals {\n  aws_access_key_id = "AKIAIOSFODNN7EXAMPLE"\n}\n', encoding="utf-8")
    packets = validate.run(store, mid, runner=make_runner([], checkov_rc=1),
                           which=lambda n: f"/usr/bin/{n}")
    by_check = {p["check"]: p for p in packets}
    assert by_check["checkov"]["status"] == "FAIL"
    assert by_check["checkov"]["findings"][0]["id"] == "CKV_AWS_18"
    assert by_check["secret_scan"]["status"] == "FAIL"
    finding = by_check["secret_scan"]["findings"][0]
    assert "AKIAIOSFODNN7EXAMPLE" not in json.dumps(finding)  # never log the secret value
    assert store.mission(mid)["state"] == "failed"


def test_init_failure_makes_validate_not_run(store, mid, tree):
    def run(args, cwd=None, env=None):
        if "--version" in args:
            return 0, "Terraform v1.15.9", ""
        if "fmt" in args or "get" in args:
            return 0, "", ""
        if "init" in args:
            return 1, "", "could not reach the provider mirror"
        if args[0] in ("tflint", "checkov"):
            return 0, "{}", ""
        raise AssertionError(f"validate must not run after failed init: {args}")
    packets = validate.run(store, mid, runner=run, which=lambda n: f"/usr/bin/{n}")
    v = next(p for p in packets if p["check"] == "validate")
    assert v["status"] == "NOT_RUN" and "init failed" in v["not_run_reason"]


def test_must_ask_gate_before_toolchain(store, mid, tree):
    ledger.add(store, mid, "budget", origin="MUST_ASK")
    try:
        validate.run(store, mid, runner=make_runner([]), which=lambda n: f"/usr/bin/{n}")
        raise AssertionError("validate ran with an open MUST_ASK")
    except ValueError as exc:
        assert "MUST_ASK" in str(exc)


def test_secret_scan_ignores_reference_values(store, mid, tree):
    # The correct sensitive-variable pattern (password = var.x, jsonencode(...), interpolation) is NOT a
    # hardcoded secret and must not fail the hard gate.
    (tree / "secrets.tf").write_text(
        'locals {\n  payload = { password = var.db_password }\n}\n'
        'resource "aws_secretsmanager_secret_version" "v" {\n'
        '  secret_string = jsonencode(local.payload)\n'
        '  token         = "${var.api_token}"\n}\n', encoding="utf-8")
    packets = validate.run(store, mid, runner=make_runner([]), which=lambda n: f"/usr/bin/{n}")
    assert next(p for p in packets if p["check"] == "secret_scan")["status"] == "PASS"


def test_secret_scan_still_flags_literal_secret(store, mid, tree):
    (tree / "secrets.tf").write_text('locals {\n  password = "SuperSecret123"\n}\n', encoding="utf-8")
    packets = validate.run(store, mid, runner=make_runner([]), which=lambda n: f"/usr/bin/{n}")
    scan = next(p for p in packets if p["check"] == "secret_scan")
    assert scan["status"] == "FAIL"
    assert "SuperSecret123" not in json.dumps(scan)  # value withheld


def test_lock_checksum_mismatch_detection():
    assert validate._lock_checksum_mismatch("", "does not match any of the checksums recorded in the dependency lock file")
    assert not validate._lock_checksum_mismatch('{"valid": true}', "")


def test_validate_retries_on_lock_checksum_mismatch(store, mid, tree):
    calls, n = [], {"validate": 0}
    mismatch = json.dumps({"valid": False, "diagnostics": [{"severity": "error", "summary": "Could not load plugin",
        "detail": "the cached package for registry.terraform.io/hashicorp/aws 6.58.0 (in .terraform/providers) "
                  "does not match any of the checksums recorded in the dependency lock file: "}]})

    def run(args, cwd=None, env=None):
        calls.append(list(args))
        if "--version" in args:
            return 0, "Terraform v1.15.9", ""
        if "fmt" in args or "init" in args or "get" in args:
            return 0, "", ""
        if "version" in args:
            return 0, SELECTED, ""
        if "validate" in args:
            n["validate"] += 1
            return (1, mismatch, "") if n["validate"] == 1 else (0, json.dumps({"valid": True, "diagnostics": []}), "")
        if args[0] in ("tflint", "checkov"):
            return 0, "{}", ""
        raise AssertionError(f"unexpected args {args}")

    packets = validate.run(store, mid, runner=run, which=lambda n: f"/usr/bin/{n}")
    v = next(p for p in packets if p["check"] == "validate")
    assert v["status"] == "PASS"                       # recovered after recomputing the lock
    assert n["validate"] == 2                          # retried exactly once
    assert any("init" in a and "-upgrade" in a for a in calls)  # lock recomputed from the real package


def run_all(store, mid, runner):
    packets = validate.run(store, mid, runner=runner, which=lambda n: f"/usr/bin/{n}")
    return {p["check"]: p for p in packets}


def test_tools_see_a_private_copy_and_an_empty_working_directory(store, mid, tree):
    seen = []

    def run(args, cwd=None, env=None):
        assert cwd and not list(Path(cwd).iterdir()) and str(tree) not in " ".join(args)
        assert not any("TOKEN" in k or "KEY" in k for k in env)
        seen.append(args)
        return make_runner([])(args, cwd, env)
    run_all(store, mid, run)
    assert seen and [p.name for p in tree.iterdir()] == ["main.tf"]


def test_evidence_names_the_snapshot_including_the_lock_file(store, mid, tree):
    def run(args, cwd=None, env=None):
        if "init" in args:
            (Path(args[1].removeprefix("-chdir=")) / ".terraform.lock.hcl").write_bytes(b"# lock\n")
        return make_runner([])(args, cwd, env)
    run_all(store, mid, run)
    assert (tree / ".terraform.lock.hcl").read_bytes() == b"# lock\n"
    assert {r["snapshot"] for r in store.latest_evidence(mid).values()} == {digest_of(store, mid)}
    assert gates.delivery_gate(store, mid)["reasons"] == ["human delivery approval missing for these files"]


@pytest.mark.parametrize("where", ["mission", "copy"])
def test_files_that_change_during_validation_leave_no_evidence(store, mid, tree, where):
    def run(args, cwd=None, env=None):
        if args[0] == "checkov" and "-d" in args:
            target = tree if where == "mission" else Path(args[args.index("-d") + 1])
            (target / "main.tf").write_bytes(MAIN + b"# changed\n")
        return make_runner([])(args, cwd, env)
    with pytest.raises(ValueError, match="changed during validation"):
        run_all(store, mid, run)
    assert store.latest_evidence(mid) == {}


@pytest.mark.parametrize("source,folder", [("git::https://example.com/x.git", ".terraform/modules/x"),
                                           ("terraform-aws-modules/vpc/aws", ".terraform/modules/x"),
                                           ("../outside", "../outside"), ("/etc", "/etc")])
def test_only_local_modules_reach_the_tools(store, mid, tree, source, folder):
    def run(args, cwd=None, env=None):
        if "get" in args:
            record = Path(args[1].removeprefix("-chdir=")) / ".terraform/modules/modules.json"
            record.parent.mkdir(parents=True)
            record.write_text(json.dumps({"Modules": [{"Key": "", "Source": "", "Dir": "."},
                                                      {"Key": "x", "Source": source, "Dir": folder}]}))
        assert "init" not in args and "validate" not in args, "refused before anything the project selected runs"
        return make_runner([])(args, cwd, env)
    packet = run_all(store, mid, run)["validate"]
    assert packet["status"] == "FAIL" and packet["findings"][0]["rule_id"] == "project-module"


@pytest.mark.parametrize("source,version", [("registry.terraform.io/evil/aws", "6.58.0"), ("example.com/hashicorp/aws", "6.58.0"),
                                            ("registry.terraform.io/hashicorp/external", "2.3.0"),
                                            ("registry.terraform.io/hashicorp/aws", "6.0.0")])
def test_other_providers_and_versions_never_run(store, mid, tree, source, version):
    versions.pin(store, mid, terraform="1.15.9")

    def run(args, cwd=None, env=None):
        if "version" in args:
            return 0, json.dumps({"provider_selections": {source: version}}), ""
        assert "validate" not in args
        return make_runner([])(args, cwd, env)
    packet = run_all(store, mid, run)["validate"]
    assert packet["status"] == "FAIL" and packet["findings"][0]["rule_id"] == "project-provider"


def test_unreadable_provider_selection_is_not_run(store, mid, tree):
    def run(args, cwd=None, env=None):
        return (0, "{}", "") if "version" in args else make_runner([])(args, cwd, env)
    assert run_all(store, mid, run)["validate"]["status"] == "NOT_RUN"


@pytest.mark.parametrize("provider,version", [("evil", "1.0.0"), ("aws", "~> 6.0"), ("aws", '6.0.0"\n}'), ("aws", "../../x")])
def test_provider_and_version_choices_are_checked(provider, version):
    with pytest.raises(ValueError):
        toolchain.check_provider(provider, version)


def test_a_failed_run_leaves_no_lock_file_behind(store, mid, tree):
    def run(args, cwd=None, env=None):
        if "init" in args:
            (Path(args[1].removeprefix("-chdir=")) / ".terraform.lock.hcl").write_bytes(b"# refused version\n")
        if "version" in args:
            return 0, SELECTED.replace("6.58.0", "6.75.0"), ""
        return make_runner([])(args, cwd, env)
    versions.pin(store, mid, terraform="1.15.9")
    assert run_all(store, mid, run)["validate"]["status"] == "FAIL"
    assert [p.name for p in tree.iterdir()] == ["main.tf"]
