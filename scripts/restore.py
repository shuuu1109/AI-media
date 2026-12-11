"""Restore a backup created by scripts/backup.py.

    python scripts/restore.py data/exports/backups/backup-YYYYmmdd-HHMMSS.tar.gz [--with-config]

Stop the web app and worker first. The current database is kept as
``*.before-restore`` so the restore can be undone.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import CONFIG_DIR, get_settings  # noqa: E402
from scripts.backup import db_path  # noqa: E402


def _safe_members(tar: tarfile.TarFile) -> list[tarfile.TarInfo]:
    members = []
    for m in tar.getmembers():
        p = Path(m.name)
        if p.is_absolute() or ".." in p.parts or m.issym() or m.islnk():
            raise SystemExit(f"unsafe path in archive: {m.name}")
        members.append(m)
    return members


def restore(archive: Path, with_config: bool = False) -> Path:
    """Restore the database (and encrypted tokens) from a backup archive.
    The current database is kept as *.before-restore. Stop web/worker/scheduler first."""
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(archive, "r:gz") as tar:
        tar.extractall(tmp, members=_safe_members(tar), filter="data")  # noqa: S202 - validated
        snapshot = Path(tmp) / "database" / "media_studio.db"
        if not snapshot.exists():
            raise SystemExit("archive has no database snapshot")
        conn = sqlite3.connect(snapshot)
        ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
        conn.close()
        if ok != "ok":
            raise SystemExit(f"integrity check failed: {ok}")
        target = db_path()
        if target.exists():
            shutil.copy2(target, target.with_suffix(".before-restore"))
        for suffix in ("-wal", "-shm"):
            Path(str(target) + suffix).unlink(missing_ok=True)
        shutil.copy2(snapshot, target)
        for token in (Path(tmp) / "secrets").glob("youtube_token*.enc"):
            shutil.copy2(token, get_settings().path("secrets") / token.name)
        if with_config and (Path(tmp) / "config").exists():
            shutil.copytree(Path(tmp) / "config", CONFIG_DIR, dirs_exist_ok=True)
    return target


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive")
    parser.add_argument("--with-config", action="store_true")
    args = parser.parse_args()
    target = restore(Path(args.archive), args.with_config)
    print(f"restored into {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
