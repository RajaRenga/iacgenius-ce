"""The mission directory is dedicated: missing, linked or unrelated content stops everything."""
import json
import os
import zipfile

import pytest
from conftest import MAIN, digest_of

from iacg_desk import board, build_sheet, deliver, gates, snapshot, validate, workspace
from iacg_desk.store import Store


def link(target, path, directory=False):
    try:
        os.symlink(target, path, target_is_directory=directory)
    except OSError:
        pytest.skip("this machine does not allow symbolic links")


def test_collects_exactly_the_shipped_files(tree):
    (tree / "modules/net").mkdir(parents=True)
    (tree / "modules/net/main.tf").write_bytes(MAIN)
    (tree / ".terraform").mkdir()
    (tree / ".terraform/provider.bin").write_bytes(b"\0")
    (tree / "work").mkdir()
    (tree / "work/ledger.json").write_text("{}")
    assert [f.path for f in snapshot.collect(tree).files] == ["main.tf", "modules/net/main.tf"]


def test_digest_changes_with_any_byte_or_name(tree):
    first = snapshot.collect(tree).digest
    (tree / "main.tf").write_bytes(MAIN + b"\n")
    second = snapshot.collect(tree).digest
    (tree / "main.tf").rename(tree / "other.tf")
    assert len({first, second, snapshot.collect(tree).digest}) == 3


@pytest.mark.parametrize("name", [".env", ".tflint.hcl", ".checkov.yaml", ".checkov.yml", ".terraform-version", "key.pem",
                                  "terraform.tfstate", "tool.exe", "Makefile", ".git/config", ".github/workflows/x.yml", "a b.tf"])
def test_unrelated_files_are_refused_not_skipped(tree, name):
    (tree / name).parent.mkdir(parents=True, exist_ok=True)
    (tree / name).write_text("x")
    with pytest.raises(snapshot.SnapshotError, match="does not belong"):
        snapshot.collect(tree)


@pytest.mark.parametrize("data", [b"\xff\xfe", b"a\0b", b"x" * (snapshot.MAX_FILE + 1)], ids=["binary", "nul", "too-large"])
def test_files_the_secret_scan_cannot_read_are_refused(tree, data):
    (tree / "notes.md").write_bytes(data)
    with pytest.raises(snapshot.SnapshotError):
        snapshot.collect(tree)


def test_links_are_refused(tree, tmp_path):
    outside = tmp_path / "outside.tf"
    outside.write_bytes(b"secret")
    os.link(outside, tree / "hard.tf")
    with pytest.raises(snapshot.SnapshotError, match="hard link"):
        snapshot.collect(tree)
    (tree / "hard.tf").unlink()
    link(outside, tree / "soft.tf")
    with pytest.raises(snapshot.SnapshotError, match="link"):
        snapshot.collect(tree)


def test_linked_directories_are_refused(store, mid, tree, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "main.tf").write_bytes(MAIN)
    link(outside, tree / "modules", True)
    with pytest.raises(snapshot.SnapshotError, match="link"):
        snapshot.collect(tree)
    (tree / "modules").unlink()
    link(outside, tree / "work", True)
    with pytest.raises(snapshot.SnapshotError, match="link"):
        workspace.sync(store, mid)
    assert [p.name for p in outside.iterdir()] == ["main.tf"]
    (tree / "work").unlink()
    (tree / "main.tf").unlink()
    tree.rmdir()
    link(outside, tree, True)
    with pytest.raises(snapshot.SnapshotError, match="link"):
        store.mission_dir(mid)


def test_output_replaces_a_link_and_not_its_target(store, mid, tree, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    (tree / "work").mkdir()
    link(outside, tree / "work" / f"{mid}.zip")
    workspace.package(store, mid)
    assert outside.read_text() == "keep" and not (tree / "work" / f"{mid}.zip").is_symlink()


def test_missing_directory_fails_closed_everywhere(store, mid, tree, tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "main.tf").write_bytes(MAIN)
    monkeypatch.chdir(project)
    monkeypatch.setenv("IACG_GITHUB_TOKEN", "test-token-not-a-real-secret")
    (tree / "main.tf").unlink()
    tree.rmdir()

    def never(*a, **k):
        raise AssertionError("nothing may run without the mission directory")
    sheet_hash = build_sheet.assemble(store, mid)["sheet_hash"]
    for call in (lambda: validate.run(store, mid, runner=never), lambda: workspace.package(store, mid),
                 lambda: workspace.sync(store, mid), lambda: gates.approve(store, mid, "alice", "ok", "x"),
                 lambda: build_sheet.confirm(store, mid, confirmed_by="alice", sheet_hash=sheet_hash)):
        with pytest.raises(snapshot.SnapshotError, match="not found"):
            call()
    assert deliver.deliver(store, mid, "o/r", digest="x", api=never)["status"] == "REFUSED"
    assert store.sheet_get(mid) is None and not tree.exists()
    assert board.snapshot(store)["missions"] == []
    assert [p.name for p in project.iterdir()] == ["main.tf"]


def test_a_mission_recorded_elsewhere_is_not_read(store, mid, tree, tmp_path):
    store.update_mission(mid, tree=str(tmp_path))
    with pytest.raises(snapshot.SnapshotError, match="own directory"):
        store.mission_dir(mid)


def test_store_has_no_default_folder(tmp_path):
    with pytest.raises(ValueError):
        Store("", tmp_path)
    with pytest.raises(ValueError):
        Store(tmp_path, "")


def test_package_stays_in_the_mission_and_zips_the_snapshot(store, mid, tree):
    before = digest_of(store, mid)
    result = workspace.package(store, mid)
    assert result["zip"] == str(tree / "work" / f"{mid}.zip") and result["snapshot"] == before
    with zipfile.ZipFile(result["zip"]) as zf:
        names = zf.namelist()
        manifest = json.loads(zf.read(f"{mid}/work/manifest.json"))
    assert f"{mid}/main.tf" in names and f"{mid}/work/ledger.json" in names and not any(n.endswith(".zip") for n in names)
    assert manifest["snapshot"] == before
    assert digest_of(store, mid) == before  # packaging does not change what was approved
    assert [p.name for p in store.work_dir.iterdir()] == [mid]
