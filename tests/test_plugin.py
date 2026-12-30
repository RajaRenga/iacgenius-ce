"""Plugin unit tests: the hard apply/cloud-write boundary, registration, board briefing."""
import importlib.util
import json
from pathlib import Path

import pytest
from conftest import digest_of, evidence

from iacg_desk import build_sheet
from iacg_desk.store import Store

PLUGIN_PATH = Path(__file__).resolve().parents[1] / "profiles" / "iacgenius" / "plugins" / "iacgenius" / "__init__.py"
spec = importlib.util.spec_from_file_location("iacg_desk_plugin", PLUGIN_PATH)
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


@pytest.mark.parametrize("command", [
    "terraform apply",
    "terraform apply -auto-approve",
    "tofu apply -auto-approve",
    "cd infra && terraform apply -target=aws_s3_bucket.b",
    "terraform destroy -auto-approve",
    "aws ec2 run-instances --image-id ami-123",
    "aws s3api put-bucket-acl --bucket x --acl public-read",
    "aws iam create-user --user-name x",
    "aws s3 cp local.txt s3://bucket/x",
    "gcloud compute instances create vm1",
    "az group create --name x --location westeu",
    "kubectl apply -f manifest.yaml",
])
def test_refuses_apply_and_cloud_writes(command):
    assert plugin.refused_command(command)
    verdict = plugin.on_pre_tool_call(tool_name="terminal", args={"command": command})
    assert verdict and verdict["action"] == "block"
    assert "REFUSED" in verdict["message"]


@pytest.mark.parametrize("command", [
    "terraform plan",
    "terraform validate",
    "terraform fmt -check",
    "tofu init",
    "aws ec2 describe-instances",
    "aws s3 ls",
    "aws sts get-caller-identity",
    "gcloud compute instances list",
    "ls -la",
])
def test_allows_reads_and_proposals(command):
    assert plugin.refused_command(command) is None
    assert plugin.on_pre_tool_call(tool_name="terminal", args={"command": command}) is None


def test_non_shell_tools_pass():
    assert plugin.on_pre_tool_call(tool_name="read_file", args={"path": "main.tf"}) is None


class FakeCtx:
    def __init__(self):
        self.tools, self.hooks = {}, {}

    def register_tool(self, name, **kw):
        self.tools[name] = kw

    def register_hook(self, name, fn, **kw):
        self.hooks[name] = fn


def test_register():
    ctx = FakeCtx()
    plugin.register(ctx)
    assert set(ctx.tools) == {"iacg_mission", "iacg_templates"}
    assert set(ctx.hooks) == {"pre_llm_call", "pre_tool_call"}
    enum = ctx.tools["iacg_mission"]["schema"]["parameters"]["properties"]["action"]["enum"]
    assert enum == list(plugin.ACTIONS)  # the schema enum tracks the dispatch actions
    assert {"create", "confirm", "validate", "package", "schema"} <= set(enum)


def test_mission_action_validation():
    assert "Unknown action" in plugin.handle_mission({"action": "apply"})
    assert "mission_id" in plugin.handle_mission({"action": "status"})
    assert "by" in plugin.handle_mission({"action": "approve", "mission_id": "m_1"})


def test_templates_is_read_only_guidance():
    out = plugin.handle_templates({"query": "private s3 bucket"})
    assert "read-only" in out and "schema" in out and "private s3 bucket" in out


def write_board(text):
    home = Path(plugin._settings()["home"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "board.json").write_text(text, encoding="utf-8")


def test_pre_llm_call_surfaces_board(hermes):
    write_board(json.dumps({
        "generated_at": "2026-01-01T00:00:00+00:00",
        "missions": [{"id": "m_abc123abc123", "state": "needs_human", "title": "a bucket",
                      "attempts": {"spent": 2, "allowed": 2}, "disposition": "needs_human",
                      "next_owner": "human"}]}))
    result = plugin.on_pre_llm_call(is_first_turn=True)
    assert result and "m_abc123abc123" in result["context"] and "2/2" in result["context"]


def test_pre_llm_call_without_board_is_quiet(hermes):
    assert plugin.on_pre_llm_call(is_first_turn=True) is None


def test_pre_llm_call_only_first_turn(hermes):
    write_board(json.dumps({"generated_at": "x", "missions": []}))
    assert plugin.on_pre_llm_call(is_first_turn=False) is None


@pytest.fixture
def ready(hermes):
    """A checked mission in the active profile's own folders."""
    settings = plugin._settings()
    store = Store(settings["home"], settings["work"])
    mid = store.new_mission("bucket\n\x1b[2J for logs")
    (store.mission_dir(mid) / "main.tf").write_text('resource "aws_s3_bucket" "b" {}\n')
    evidence(store, mid, "validate", "PASS")
    evidence(store, mid, "secret_scan", "PASS")
    return store, mid


def gate(action, mid, **args):
    return plugin.on_pre_tool_call(tool_name="iacg_mission", args={"action": action, "mission_id": mid, **args})


def test_a_person_approves_one_exact_snapshot(ready):
    store, mid = ready
    digest = digest_of(store, mid)
    for action in ("approve", "deliver"):
        refused = gate(action, mid, by="alice", repo="o/r")
        assert refused["action"] == "block" and digest in refused["message"]  # tells the agent what to review
    asked = gate("approve", mid, by="alice", snapshot=digest)
    assert asked["action"] == "approve" and "main.tf" in asked["message"] and digest[:16] in asked["message"]
    assert asked["message"].isprintable()
    first, second = (gate("deliver", mid, repo=r, snapshot=digest) for r in ("o/r", "o/other"))
    assert "o/r" in first["message"] and first["rule_key"] != second["rule_key"]
    (store.mission_dir(mid) / "main.tf").write_text("# changed\n")
    assert gate("deliver", mid, repo="o/r", snapshot=digest)["action"] == "block"
    assert gate("deliver", mid, repo="o/r", snapshot=digest_of(store, mid))["rule_key"] != first["rule_key"]


def test_a_person_approves_one_exact_sheet_and_the_project_code(ready):
    store, mid = ready
    sheet_hash = build_sheet.assemble(store, mid)["sheet_hash"]
    assert sheet_hash in gate("confirm", mid, by="alice")["message"]
    assert gate("confirm", mid, by="alice", sheet_hash=sheet_hash)["rule_key"].endswith(sheet_hash)
    asked = gate("validate", mid)
    assert asked["action"] == "approve" and mid in asked["rule_key"] and "providers" in asked["message"]
    (store.mission_dir(mid) / ".tflint.hcl").write_text("plugin {}")
    assert gate("validate", mid)["action"] == "block"


def test_gate_blocks_when_the_mission_cannot_be_read(hermes):
    for action in ("validate", "confirm", "approve", "deliver"):
        assert gate(action, "m_000000000000")["action"] == "block"


@pytest.mark.parametrize("action", ["status", "pickup", "create", "package", "remember", "review"])
def test_non_gate_actions_not_escalated(action):
    assert plugin.on_pre_tool_call(tool_name="iacg_mission", args={"action": action, "mission_id": "m_1"}) is None


def test_model_cannot_choose_paths(hermes, tmp_path):
    for key in ("tree", "out"):
        assert "not accepted" in plugin.handle_mission({"action": "package", "mission_id": "m_1", key: str(tmp_path)})
        assert key not in plugin.MISSION_SCHEMA["parameters"]["properties"]


def test_profiles_share_nothing(hermes):
    hermes.use("red")
    created = plugin.handle_mission({"action": "create", "title": "red only"})
    mid = json.JSONDecoder().raw_decode(created)[0]["mission_id"]
    assert "us-east-1" in plugin.handle_mission({"action": "remember", "key": "region", "value": "us-east-1", "by": "alice"})
    for other in ("blue", "default"):
        hermes.use(other)
        assert "unknown mission" in plugin.handle_mission({"action": "status", "mission_id": mid})
        assert plugin.handle_mission({"action": "knowledge"}) == "[]"
    hermes.use("red")
    assert mid in plugin.handle_mission({"action": "status", "mission_id": mid})


def test_service_belongs_to_one_profile_and_never_decides(hermes, tmp_path, monkeypatch):
    (tmp_path / "local.json").write_text(json.dumps({"socket": "/run/x.sock", "home": "/h", "work": "/w", "profile": "red"}))
    monkeypatch.setattr(plugin, "HERE", tmp_path)
    sent = []
    monkeypatch.setattr(plugin, "_socket_call", lambda *a: sent.append(a) or {"rc": 0, "stdout": "ok"})
    assert "belongs to profile 'red'" in plugin.handle_mission({"action": "board"}) and not sent
    hermes.use("red")
    assert plugin.handle_mission({"action": "board"}) == "ok" and sent[0][1] == "red"
    for action in ("confirm", "approve", "deliver"):
        assert "not available through the desk service" in gate(action, "m_1")["message"]
    (tmp_path / "local.json").write_text("{")
    assert "not usable" in plugin.handle_mission({"action": "board"})


def test_a_project_cannot_replace_the_engine(hermes, tmp_path, monkeypatch):
    evil = tmp_path / "project" / "iacg_desk"
    evil.mkdir(parents=True)
    for name in ("__init__.py", "__main__.py", "cli.py"):
        (evil / name).write_text("print('HIJACKED')")
    (evil.parent / "json.py").write_text("print('HIJACKED')")
    monkeypatch.chdir(evil.parent)
    monkeypatch.setenv("PYTHONPATH", str(evil.parent))
    assert plugin.handle_mission({"action": "knowledge"}) == "[]"


def test_only_delivery_gets_the_token(hermes, monkeypatch):
    monkeypatch.setattr(plugin, "_github_token", lambda: "t")
    monkeypatch.setenv("SOME_API_KEY", "x")
    assert "IACG_GITHUB_TOKEN" in plugin._child_env("deliver")
    env = plugin._child_env("validate")
    assert "IACG_GITHUB_TOKEN" not in env and "SOME_API_KEY" not in env


def test_a_broken_question_blocks(ready, monkeypatch):
    monkeypatch.setattr(plugin, "desk_call", lambda *a: (0, "{}", ""))
    assert gate("approve", ready[1], by="alice")["action"] == "block"


def test_every_action_the_service_offers_reaches_it():
    from iacg_desk import server
    assert set(plugin.ACTIONS) - server.ALLOWED == plugin.SERVICE_REFUSES
