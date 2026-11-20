"""Backups and atomic writes. Every file the server changes is copied first."""

from __future__ import annotations

import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

BACKUP_DIRNAME = ".librarian-backups"
_session_stamp = datetime.now().strftime("%Y%m%d-%H%M%S")


def backup_dir(root: Path) -> Path:
    return Path(root) / BACKUP_DIRNAME / _session_stamp


def backup_file(path: Path, root: Path) -> Path | None:
    """Copy ``path`` into ``root/.librarian-backups/<session>/`` once per session."""
    path = Path(path)
    if not path.exists():
        return None
    try:
        rel = path.resolve().relative_to(Path(root).resolve())
    except ValueError:
        # Outside the library root (e.g. KiCad's global lib tables).
        rel = Path("_external") / path.name
    dest = backup_dir(root) / rel
    if dest.exists():
        return dest  # keep the oldest copy from this session
    dest.parent.mkdir(parents=True, exist_ok=True)
    if path.is_dir():
        shutil.copytree(path, dest)
    else:
        shutil.copy2(path, dest)
    return dest


def atomic_write(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
