from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from vts.services.recording_state import was_started_from_a_version


def user_hash(username: str) -> str:
    digest = hashlib.sha256(username.encode("utf-8")).hexdigest()
    return digest[:24]


def task_dir(root: Path, username: str, task_id: uuid.UUID) -> Path:
    return root / user_hash(username) / str(task_id)


def task_log_path(logs_dir: Path, task_id: uuid.UUID | str, options: dict | None) -> Path:
    """The log file of one run, inside the recording's `logs/` directory.

    Every run of a recording works in the same directory (vts-6ybt). The first
    run writes `task.log`, as every task always has; a reprocess run, marked
    by the `base_version` it was started from, writes `<task id>.log`, so each
    run in the recording's history keeps a log of its own.
    """
    if was_started_from_a_version(options):
        return logs_dir / f"{task_id}.log"
    return logs_dir / "task.log"


def ensure_task_dirs(base: Path) -> dict[str, Path]:
    paths = {
        "root": base,
        "media": base / "media",
        "segments": base / "segments",
        "outputs": base / "outputs",
        "logs": base / "logs",
    }
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    return paths


def write_json(path: Path, payload: Any) -> None:
    """Write JSON to `path`, atomically.

    Delegates to write_json_atomic rather than write_text: a crash partway
    through a direct write left truncated JSON behind, and recovery code reads
    these artifacts back later (vts-76y). Every caller gets the guarantee
    without having to know to ask for it, which is why the two names still
    exist — write_json_atomic is kept for callers that state the intent
    explicitly.
    """
    write_json_atomic(path, payload)


def write_json_atomic(path: Path, payload: Any) -> None:
    """Write JSON atomically: temp file in the same dir, then os.replace.

    A concurrent reader sees either the old file or the fully-written new one,
    never a torn half — needed because the transcript is now re-rendered from
    the resolve endpoint, which can overlap another save (vts-552).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=True, indent=2)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def write_bytes_atomic(path: Path, data: bytes, *, sync: bool = False) -> None:
    """Replace a file whole: a reader, or whoever comes after a crash, finds
    the old content or the new. With `sync` it is on the disk before it takes
    its name. Its mode is that of any new file, unlike `write_json_atomic`'s."""
    pending = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with pending.open("wb") as handle:
            handle.write(data)
            if sync:
                handle.flush()
                os.fsync(handle.fileno())
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


@contextmanager
def pending_output(final: Path) -> Iterator[Path]:
    """A name beside `final` to write a file under. It becomes `final` when
    the block ends, and is removed when the block raises: a step reads its
    output's presence as "done", so a writer that is killed must leave nothing
    there. A prefix, because ffmpeg takes the format from the extension."""
    pending = final.with_name(f"pending.{final.name}")
    try:
        yield pending
        os.replace(pending, final)
    finally:
        pending.unlink(missing_ok=True)


def cow_copy_dir(src: Path, dst: Path, *, skip: frozenset[str] = frozenset()) -> None:
    """Copy src directory to dst using CoW (reflink) when supported, falling back to regular copy.

    dst must already exist as an empty directory. `skip` names paths
    relative to src (files or directories, posix form) that are not copied.
    """
    import shutil
    import subprocess

    if skip:
        _copy_skipping(src, dst, skip, "")
        return
    result = subprocess.run(
        ["cp", "-a", "--reflink=auto", f"{src}/.", str(dst)],
        capture_output=True,
    )
    if result.returncode != 0:
        # Fallback: pure-Python copy (no reflink)
        shutil.copytree(str(src), str(dst), dirs_exist_ok=True)


def _copy_skipping(src: Path, dst: Path, skip: frozenset[str], prefix: str) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for child in sorted(src.iterdir()):
        rel = f"{prefix}{child.name}"
        if rel in skip:
            continue
        if child.is_dir() and not child.is_symlink() and any(
            path.startswith(f"{rel}/") for path in skip
        ):
            _copy_skipping(child, dst / child.name, skip, f"{rel}/")
        else:
            _copy_entry(child, dst)


def _copy_entry(src: Path, dst_dir: Path) -> None:
    """`cp -a --reflink=auto src dst_dir`, falling back to a plain copy."""
    import shutil
    import subprocess

    result = subprocess.run(
        ["cp", "-a", "--reflink=auto", str(src), str(dst_dir)],
        capture_output=True,
    )
    if result.returncode == 0:
        return
    # Fallback: pure-Python copy (no reflink)
    if src.is_dir():
        shutil.copytree(str(src), str(dst_dir / src.name), dirs_exist_ok=True, symlinks=True)
    else:
        shutil.copy2(str(src), str(dst_dir / src.name))

