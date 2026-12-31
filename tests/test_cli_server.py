import io
import json
from types import SimpleNamespace

import pytest

from iacg_desk import cli, server


@pytest.fixture
def desk(tmp_path):
    return lambda *args: cli.main(["--home", str(tmp_path / "data"), "--work", str(tmp_path / "missions"), *args])


def test_help_and_commands(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    for cmd in ("onboard", "create", "validate", "board", "approve", "deliver", "serve"):
        assert cmd in help_text


def test_create_answer_board_cli(desk, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("IACG_REPAIR_BUDGET", raising=False)
    assert desk("create", "a bucket", "--requirement", "one private bucket",
                     "--must-ask", "budget") == 0
    created = json.loads(capsys.readouterr().out)
    mid = created["mission_id"]
    assert mid.startswith("m_") and len(mid) == 14
    assert created["generation_ready"] is False and created["must_ask"] == ["budget"]
    assert desk("answer", mid, "budget", "10 USD") == 0
    assert json.loads(capsys.readouterr().out)["generation_ready"] is True
    assert desk("status", mid) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["versions"]["terraform"] and status["versions"]["providers"]["aws"] == "6.58.0"
    assert desk("board") == 0
    assert mid in capsys.readouterr().out
    assert (tmp_path / "data" / "board.json").is_file()
    assert (tmp_path / "data" / "board.html").is_file()


def test_pickup_packet_flags_missing_tree(desk, tmp_path, capsys):
    assert desk("create", "a bucket") == 0
    mid = json.loads(capsys.readouterr().out)["mission_id"]
    (tmp_path / "missions" / mid).rmdir()
    assert desk("pickup", mid) == 0
    pkt = json.loads(capsys.readouterr().out)
    assert pkt["tree_exists"] is False
    assert "NOT on disk" in pkt["next_step"] and "Regenerate" in pkt["next_step"]
    assert "ledger" in pkt and "evidence" in pkt and "gate" in pkt
    # with a real tree present, the flag flips
    (tmp_path / "missions" / mid).mkdir()
    assert desk("pickup", mid) == 0
    assert json.loads(capsys.readouterr().out)["tree_exists"] is True


def test_unknown_mission_errors(desk, capsys):
    assert desk("status", "m_000000000000") == 2
    assert "unknown mission" in capsys.readouterr().err


def test_folders_are_never_guessed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("IACG_HOME", str(tmp_path / "from-env"))
    for args in (["board"], ["--home", "x", "board"], ["--work", "x", "board"]):
        with pytest.raises(SystemExit):
            cli.main(args)
    assert list(tmp_path.iterdir()) == []


def test_socket_execute_allowlist(store):
    reply = server.execute(["board"], store)
    assert reply["rc"] == 0 and "No missions" in reply["stdout"]
    for args in (["serve", "--socket", "x"], ["apply"], "board", [], ["--home", "x", "board"]):
        assert server.execute(args, store)["rc"] == 2


@pytest.mark.parametrize("action", ["confirm", "approve", "deliver"])
def test_service_cannot_decide(store, mid, tree, action):
    reply = server.execute([action, mid, "--by", "mallory", "--snapshot", "x"], store)
    assert reply["rc"] == 2 and "not available" in reply["stderr"]
    assert not store.acceptances(mid) and not store.receipts(mid) and not store.sheet_get(mid)


def test_socket_execute_create_and_bad_args(store):
    reply = server.execute(["create", "socket mission"], store)
    assert reply["rc"] == 0
    assert json.loads(reply["stdout"])["mission_id"].startswith("m_")
    assert server.execute(["status"], store)["rc"] != 0  # argparse error surfaced, server keeps serving


@pytest.mark.parametrize("profile,rc", [("iacgenius", 0), ("other", 2), (None, 2)])
def test_service_answers_only_its_profile(store, profile, rc):
    handler = server.Handler.__new__(server.Handler)
    handler.rfile = io.BytesIO(json.dumps({"profile": profile, "args": ["board"]}).encode() + b"\n")
    handler.wfile = io.BytesIO()
    handler.server = SimpleNamespace(profile="iacgenius", store=store)
    handler.handle()
    assert json.loads(handler.wfile.getvalue())["rc"] == rc
