"""Create demo data (Mock mode only): topics and one demo project.

    python scripts/seed_demo.py            # seed topics + queue one demo project
    python scripts/seed_demo.py --run      # also process the queue (renders a demo video)

Everything created here is flagged as mock and can never be published.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database import run_migrations, session_scope  # noqa: E402
from app.models import Topic  # noqa: E402
from app.services.bootstrap import sync_channels  # noqa: E402
from app.services.discovery import discover_topics  # noqa: E402
from app.services.pipeline import create_project, run_until_idle  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="store_true", help="process the job queue now")
    args = parser.parse_args()
    if not get_settings().mock_mode:
        print("seed_demo.py only runs with MOCK_MODE=true", file=sys.stderr)
        return 1
    run_migrations()
    with session_scope() as session:
        sync_channels(session)
        topics = discover_topics(session, "archaeology", limit=5)
        print(f"created {len(topics)} demo topics")
        first = (
            session.execute(
                select(Topic).where(Topic.status == "new").order_by(Topic.score_total.desc())
            )
            .scalars()
            .first()
        )
        if first is not None:
            project = create_project(session, first)
            print(f"demo project #{project.id}: {project.title}")
    if args.run:
        print(f"processed {run_until_idle('seed', max_jobs=50)} jobs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
