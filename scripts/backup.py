"""Consistent backup of the SQLite database (+ config and encrypted token).

    python scripts/backup.py [--keep 14]

Uses SQLite's online backup API, so it is safe while the app is running.
Rendered videos are not included (large); back up data/projects separately.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import CONFIG_DIR, get_settings  # noqa: E402


def db_path() -> Path:
    url = get_settings().database_url
    if not url.startswith("sqlite:///"):
        raise SystemExit("only SQLite databases are supported")
    return Path(url[len("sqlite:///") :])


def backup(keep: int = 14) -> Path:
    s = get_settings()
    out_dir = s.path("exports", "backups")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = out_dir / f"backup-{stamp}.tar.gz"
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "media_studio.db"
        src = sqlite3.connect(db_path())
        dst = sqlite3.connect(snapshot)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
        with tarfile.open(target, "w:gz") as tar:
            tar.add(snapshot, arcname="database/media_studio.db")
            tar.add(CONFIG_DIR, arcname="config")
            for token in sorted((s.data_dir / "secrets").glob("youtube_token*.enc")):
                tar.add(token, arcname=f"secrets/{token.name}")  # encrypted at rest
    backups = sorted(out_dir.glob("backup-*.tar.gz"))
    for old in backups[:-keep]:
        old.unlink()
    return target


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", type=int, default=14)
    args = parser.parse_args()
    print(backup(args.keep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
