"""IaCGenius ships as one Hermes plugin that works by itself: tools, board tab and engine in one folder."""
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "profiles" / "iacgenius" / "plugins" / "iacgenius"


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def standalone(tmp_path, monkeypatch):
    """The plugin as the marketplace installs it: no desk service, no settings, no engine on the path."""
    for name in ("IACG_SOCKET", "IACG_SRC", "IACG_PYTHON", "IACG_WORK", "PYTHONPATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("IACG_HOME", str(tmp_path / "state"))
    monkeypatch.chdir(tmp_path)
    return load(PLUGIN / "__init__.py", "iacgenius_standalone")


def test_there_is_exactly_one_plugin():
    assert [p.parent for p in ROOT.rglob("plugin.yaml")] == [PLUGIN]
    config = (ROOT / "profiles/iacgenius/config.yaml").read_text(encoding="utf-8")
    assert re.search(r"enabled:\n((?:    - .*\n)+)", config).group(1) == "    - iacgenius\n"


def test_one_name_and_version_everywhere():
    manifest = (PLUGIN / "plugin.yaml").read_text(encoding="utf-8")
    tab = json.loads((PLUGIN / "dashboard/manifest.json").read_text(encoding="utf-8"))
    script = (PLUGIN / "dashboard/dist/index.js").read_text(encoding="utf-8")
    from iacg_desk import __version__
    assert "name: iacgenius\n" in manifest and tab["name"] == "iacgenius"
    assert 'register("iacgenius"' in script and '"/api/plugins/iacgenius"' in script
    assert f'version: "{__version__}"' in manifest and tab["version"] == __version__
    assert f"version: {__version__}\n" in (ROOT / "profiles/iacgenius/distribution.yaml").read_text(encoding="utf-8")


def test_hermes_version_pins_agree():
    image = re.search(r"hermes-agent:v([\d.]+)@sha256:[0-9a-f]{64}", (ROOT / "deploy/aws-single/main.tf").read_text(encoding="utf-8"))
    assert f'"=={image.group(1)}"' in (ROOT / "profiles/iacgenius/distribution.yaml").read_text(encoding="utf-8")
    assert f"(v{image.group(1)})" in (ROOT / "profiles/iacgenius/config.yaml").read_text(encoding="utf-8")


def test_works_without_a_desk_service(standalone, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/hermes/own/packages")
    out = standalone.handle_mission({"action": "create", "title": "private bucket"})
    mid = re.search(r'"mission_id": "(m_[0-9a-f]+)"', out).group(1)
    assert str(Path(standalone._settings()["work"]) / mid) in out
    assert mid in standalone.handle_mission({"action": "status", "mission_id": mid})
    assert standalone._child_env()["PYTHONPATH"] == str(PLUGIN)


def test_configured_service_that_is_down_is_reported(standalone, tmp_path, monkeypatch):
    monkeypatch.setenv("IACG_SOCKET", str(tmp_path / "missing.sock"))
    if not hasattr(standalone.socket, "AF_UNIX"):
        monkeypatch.setattr(standalone, "_socket_call", lambda *a: (_ for _ in ()).throw(FileNotFoundError("no socket")))
    assert "service unavailable" in standalone.handle_mission({"action": "board"})


def test_board_tab_uses_the_same_engine(standalone, tmp_path):
    pytest.importorskip("fastapi")
    api = load(PLUGIN / "dashboard/plugin_api.py", "iacgenius_board_api")
    assert api.page().status_code == 404 and api.status()["missions"] == 0
    assert api.refresh()["ok"] is True
    assert api.page().status_code == 200
    assert (tmp_path / "state" / "board.html").is_file()


def test_host_installs_one_plugin_and_drops_the_old_two(tmp_path, monkeypatch):
    host = load(ROOT / "deploy/aws-single/host.py", "iacgenius_host")
    monkeypatch.setattr(host, "SOURCE", ROOT)
    monkeypatch.setattr(host, "HERMES_HOME", tmp_path)
    monkeypatch.setattr(host.os, "lchown", lambda *a: None, raising=False)
    profile = tmp_path / "profiles/iacgenius"
    for old in (tmp_path / "plugins/iacg-board", profile / "plugins/iacg-board", profile / "plugins/iacg-desk",
                profile / "dashboard-plugins/iacg-board", profile / "plugins/the-users-own"):
        old.mkdir(parents=True)
    (profile / "config.yaml").write_text("plugins:\n  enabled:\n    - iacg-desk\n    - iacg-board\n    - google\nkanban: {}\n", encoding="utf-8")
    host.sync_profile()
    assert (profile / "config.yaml").read_text(encoding="utf-8") == "plugins:\n  enabled:\n    - google\nkanban: {}\n"
    assert sorted(p.name for p in (profile / "plugins").iterdir()) == ["iacgenius", "the-users-own"]
    assert [p.name for p in (tmp_path / "plugins").iterdir()] == ["iacgenius"]
    assert not (profile / "dashboard-plugins/iacg-board").exists()
    for copy in (profile / "plugins/iacgenius", tmp_path / "plugins/iacgenius"):
        local = json.loads((copy / "local.json").read_text(encoding="utf-8"))
        assert local == {"socket": "/run/iacg/desk.sock", "home": "/data/iacg", "work": "/data/iacg-work"}
        assert (copy / "dashboard/manifest.json").is_file() and (copy / "iacg_desk/cli.py").is_file()


def test_boot_stops_when_the_plugin_cannot_be_enabled(monkeypatch):
    host = load(ROOT / "deploy/aws-single/host.py", "iacgenius_host_enable")
    monkeypatch.setattr(host.time, "sleep", lambda s: None)
    monkeypatch.setattr(host, "in_container", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "nope"))
    with pytest.raises(RuntimeError, match="could not enable"):
        host.enable_plugin()


def test_release_archive_contains_the_engine(tmp_path):
    out = tmp_path / "ce.zip"
    subprocess.run([sys.executable, str(ROOT / "tools/package_release.py"), "--spot", str(out)], check=True, capture_output=True,
                   env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    import zipfile
    names = set(zipfile.ZipFile(out).namelist())
    assert "profiles/iacgenius/plugins/iacgenius/iacg_desk/cli.py" in names
    assert "deploy/aws-single/host.py" in names and not any("iacg-board" in n for n in names)
