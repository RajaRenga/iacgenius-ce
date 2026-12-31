import sys
import types
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "profiles" / "iacgenius" / "plugins" / "iacgenius"
sys.path.insert(0, str(PLUGIN))

from iacg_desk import snapshot
from iacg_desk.store import Store

MAIN = b'resource "aws_s3_bucket" "b" {\n  bucket = "demo"\n}\n'


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "data", tmp_path / "missions")


@pytest.fixture
def mid(store):
    return store.new_mission("test mission")


@pytest.fixture
def tree(store, mid):
    root = store.mission_dir(mid)
    (root / "main.tf").write_bytes(MAIN)
    return root


@pytest.fixture
def hermes(tmp_path, monkeypatch):
    """The two Hermes functions the plugin uses, following a profile the test can switch."""
    state = types.SimpleNamespace(home=tmp_path / "hermes")

    def plugin_data_dir(name):
        path = state.home / "plugin-data" / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    storage = types.ModuleType("plugins.plugin_storage")
    storage.plugin_data_dir = plugin_data_dir
    constants = types.ModuleType("hermes_constants")
    constants.get_hermes_home = lambda: state.home
    monkeypatch.setitem(sys.modules, "plugins", types.ModuleType("plugins"))
    monkeypatch.setitem(sys.modules, "plugins.plugin_storage", storage)
    monkeypatch.setitem(sys.modules, "hermes_constants", constants)
    state.use = lambda name: setattr(state, "home", tmp_path / "hermes" / ("profiles/" + name if name != "default" else ""))
    return state


def digest_of(store, mid):
    return snapshot.collect(store.mission_dir(mid)).digest


def evidence(store, mid, check, status, findings=None, not_run_reason=None, tool="fake", version="1.0.0", digest=None):
    packet = {"schema_version": "1.0.0", "packet_type": "validation", "mission_id": mid,
              "created_at": "2026-01-01T00:00:00+00:00",
              "provenance": {"producer": "test", "producer_version": "0"},
              "attempt_number": 1, "check": check, "status": status,
              "tool": {"name": tool, "version": version}}
    if findings:
        packet["findings"] = findings
    if not_run_reason:
        packet["not_run_reason"] = not_run_reason
    store.evidence_add(mid, packet, digest or digest_of(store, mid))
    return packet
