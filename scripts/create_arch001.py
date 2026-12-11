"""Create the first real project ARCH-001 (archaeology channel, JA + EN).

    python scripts/create_arch001.py            # create topic + project and queue research
    python scripts/create_arch001.py --no-start # create only

Requires MOCK_MODE=false (a real project must never contain demo data).
In FREE_ASSISTED mode the pipeline stops at "手動入力待ち" after the free
research step; continue from 企画詳細 > サブスクAI用プロンプト (docs/projects/ARCH-001.md).
Running this script twice does not create a duplicate project.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database import run_migrations, session_scope  # noqa: E402
from app.models import Project, Topic  # noqa: E402
from app.services.bootstrap import sync_channels  # noqa: E402
from app.services.deduplication import fingerprint  # noqa: E402
from app.services.pipeline import create_project  # noqa: E402

CODE = "ARCH-001"
TITLE = "LiDARが発見したマヤ文明の失われた都市"
TITLE_EN = "The Lost Maya City Found by LiDAR"
SUMMARY = (
    f"[{CODE}] 航空レーザー測量(LiDAR)で見つかったマヤ低地の都市遺構について、"
    "論文の実在・研究機関・研究者・発表日・実際の発見内容・LiDARの仕組み・確認された構造物・"
    "先行研究との違い・未解明点・素材ライセンスを検証したうえで紹介する。"
    "候補文献は docs/projects/ARCH-001.md（すべて要検証）。"
)
KEYWORDS = ["Maya", "LiDAR", "lost city", "Campeche", "archaeology", "マヤ文明"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-start", action="store_true")
    args = parser.parse_args()
    if get_settings().mock_mode:
        print("ARCH-001 is a real project: set MOCK_MODE=false first", file=sys.stderr)
        return 1
    run_migrations()
    with session_scope() as session:
        sync_channels(session)
        existing = session.execute(
            select(Project).where(Project.title == TITLE, Project.channel_id == "archaeology")
        ).scalar_one_or_none()
        if existing is not None:
            print(f"{CODE} already exists: project #{existing.id} ({existing.status_label})")
            return 0
        topic = Topic(
            channel_id="archaeology",
            title=TITLE,
            title_en=TITLE_EN,
            summary=SUMMARY,
            keywords=KEYWORDS,
            source_kind="manual",
            fingerprint=fingerprint(TITLE),
            contains_mock=False,
        )
        session.add(topic)
        session.flush()
        project = create_project(session, topic, style="investigation", start=not args.no_start)
        print(f"{CODE} created: project #{project.id} style={project.style}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
