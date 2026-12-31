"""The exact set of files a mission ships: collected once, hashed, and used everywhere.

Validation, approval, packaging and delivery all work on a Snapshot, so what a person approves is what the
tools checked and what GitHub receives. Collection fails closed: a missing directory, a link, a file type
that does not belong in a stack, or an unreadable file raises instead of being skipped.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path

RESERVED = "work"  # <mission>/work: written by the desk, never part of the stack
IGNORED_DIR = ".terraform"  # a local `terraform init` leaves this; it is never read, packaged or delivered
LOCK = ".terraform.lock.hcl"
DOTFILES = {LOCK, ".gitignore"}
SUFFIXES = (".tf", ".tf.json", ".tfvars", ".tfvars.json", ".tfvars.example", ".tftest.hcl", ".tftpl", ".tpl",
            ".md", ".txt", ".json", ".yaml", ".yml", ".sh", ".py", ".js", ".sql")
NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")
MAX_FILES, MAX_FILE, MAX_TOTAL, MAX_DEPTH = 500, 1_000_000, 10_000_000, 8


class SnapshotError(ValueError):
    """The mission directory cannot be used as it is."""


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction() if hasattr(path, "is_junction") else path.is_symlink()


def real_dir(path: Path) -> Path:
    """`path` itself must be an existing directory reached through no link."""
    if _is_link(path):
        raise SnapshotError(f"{path} is a link; a mission directory must be a real directory")
    if not path.is_dir():
        raise SnapshotError(f"mission directory not found: {path}")
    if path.resolve() != path:
        raise SnapshotError(f"{path} is reached through a link")
    return path


@dataclass(frozen=True)
class File:
    path: str
    data: bytes
    sha256: str


@dataclass(frozen=True)
class Snapshot:
    files: tuple[File, ...]
    digest: str

    def listing(self) -> list[dict]:
        return [{"path": f.path, "sha256": f.sha256, "bytes": len(f.data)} for f in self.files]

    def write_to(self, target: Path) -> None:
        for f in self.files:
            out = target / f.path
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(f.data)

    def root_hcl(self) -> str:
        return "\n".join(f.data.decode("utf-8") for f in self.files if "/" not in f.path and f.path.endswith(".tf"))


def build(files: dict[str, bytes]) -> Snapshot:
    if not files:
        raise SnapshotError("the mission directory has no files yet")
    if not any(name.endswith((".tf", ".tf.json")) for name in files):
        raise SnapshotError("the mission directory has no .tf files yet")
    if len({name.lower() for name in files}) != len(files):
        raise SnapshotError("two file names differ only in upper and lower case")
    items = tuple(File(name, files[name], hashlib.sha256(files[name]).hexdigest()) for name in sorted(files))
    raw = json.dumps([[f.path, f.sha256, len(f.data)] for f in items], separators=(",", ":"))
    return Snapshot(items, hashlib.sha256(raw.encode()).hexdigest())


def _read(path: Path, rel: str) -> bytes:
    before = os.lstat(path)
    if not stat.S_ISREG(before.st_mode):
        raise SnapshotError(f"{rel} is a link or a special file; only regular files are accepted")
    if before.st_nlink > 1:
        raise SnapshotError(f"{rel} is a hard link to another file; copy the content instead")
    if before.st_size > MAX_FILE:
        raise SnapshotError(f"{rel} is larger than {MAX_FILE} bytes")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as handle:
        opened = os.fstat(handle.fileno())
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino) or not stat.S_ISREG(opened.st_mode):
            raise SnapshotError(f"{rel} changed while it was being read")
        data = handle.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise SnapshotError(f"{rel} is larger than {MAX_FILE} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = "\0"
    if "\0" in text:  # the secret scan reads text: a file it cannot read must not ship
        raise SnapshotError(f"{rel} is not UTF-8 text")
    return data


def collect(root: Path) -> Snapshot:
    """Every shipped file under `root`, or SnapshotError. Nothing is skipped silently except work/ and .terraform/."""
    root = real_dir(root)
    files: dict[str, bytes] = {}

    def walk(folder: Path, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise SnapshotError(f"directories are nested deeper than {MAX_DEPTH}")
        for path in sorted(folder.iterdir()):
            rel = path.relative_to(root).as_posix()
            if _is_link(path):
                raise SnapshotError(f"{rel} is a link; links are not accepted in a mission directory")
            if path.is_dir():
                if path.name == IGNORED_DIR or rel == RESERVED:
                    continue
                if not NAME_RE.fullmatch(path.name):
                    raise SnapshotError(f"{rel}/ does not belong in a mission directory")
                walk(path, depth + 1)
                continue
            if path.name not in DOTFILES and not (NAME_RE.fullmatch(path.name) and path.name.endswith(SUFFIXES)):
                raise SnapshotError(f"{rel} does not belong in a mission directory; remove it")
            files[rel] = _read(path, rel)
            if len(files) > MAX_FILES or sum(map(len, files.values())) > MAX_TOTAL:
                raise SnapshotError(f"more than {MAX_FILES} files or {MAX_TOTAL} bytes")
        if folder.resolve() != folder:
            raise SnapshotError(f"{folder} changed while it was being read")

    walk(root, 0)
    return build(files)


def write_file(folder: Path, name: str, data: bytes) -> Path:
    """Create or replace <folder>/<name> without following a link at either."""
    real_dir(folder)
    target = folder / name
    if target.is_dir() and not _is_link(target):
        raise SnapshotError(f"{target} is a directory")
    temp = folder / f".{secrets.token_hex(8)}.tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o644)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp, target)  # replaces a link itself, never what it points to
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return target


def output_dir(root: Path) -> Path:
    """<mission>/work, created if absent; refused when it is a link."""
    folder = real_dir(root) / RESERVED
    if not _is_link(folder):
        folder.mkdir(exist_ok=True)
    return real_dir(folder)
