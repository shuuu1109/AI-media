"""Command line interface.

python -m app.cli init-db
python -m app.cli hash-password
python -m app.cli generate-keys
python -m app.cli status
python -m app.cli discover archaeology
python -m app.cli create-project <topic_id>
python -m app.cli run-worker --once
python -m app.cli emergency-stop on|off
"""

from __future__ import annotations

import argparse
import getpass
import json
import secrets
import sys

from cryptography.fernet import Fernet

from app.database import run_migrations, session_scope
from app.models import Topic
from app.security import hash_password
from app.services import job_manager, runtime_flags
from app.services.bootstrap import sync_channels
from app.services.budget_manager import BudgetService
from app.services.cache import cache_stats


def cmd_init_db(_args: argparse.Namespace) -> int:
    run_migrations()
    with session_scope() as session:
        sync_channels(session)
    print("database ready")
    return 0


def cmd_hash_password(args: argparse.Namespace) -> int:
    password = args.password or getpass.getpass("New admin password (10+ chars): ")
    if not args.password:
        again = getpass.getpass("Repeat: ")
        if again != password:
            print("passwords do not match", file=sys.stderr)
            return 1
    print(hash_password(password))
    return 0


def cmd_generate_keys(_args: argparse.Namespace) -> int:
    print(f"APP_SECRET_KEY={secrets.token_urlsafe(48)}")
    print(f"YOUTUBE_TOKEN_ENCRYPTION_KEY={Fernet.generate_key().decode()}")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    with session_scope() as session:
        out = {
            "flags": runtime_flags.snapshot(session),
            "budget": {k: str(v) for k, v in BudgetService().summary(session).items()},
            "jobs": job_manager.counts(session),
            "cache": {k: str(v) for k, v in cache_stats(session).items()},
        }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_discover(args: argparse.Namespace) -> int:
    with session_scope() as session:
        job = job_manager.enqueue(
            session, "discover", channel_id=args.channel, payload={"limit": args.limit}
        )
        print(f"queued job #{job.id}")
    return 0


def cmd_create_project(args: argparse.Namespace) -> int:
    from app.services.pipeline import create_project

    with session_scope() as session:
        topic = session.get(Topic, args.topic_id)
        if topic is None:
            print("topic not found", file=sys.stderr)
            return 1
        project = create_project(session, topic, args.style)
        print(f"project #{project.id} created; research job queued")
    return 0


def cmd_run_worker(args: argparse.Namespace) -> int:
    from app import worker

    return worker.main(["--once"] if args.once else [])


def cmd_emergency_stop(args: argparse.Namespace) -> int:
    with session_scope() as session:
        runtime_flags.set_flag(session, runtime_flags.EMERGENCY_STOP, args.state == "on", "cli")
    print(f"emergency stop: {args.state}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="media-studio")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db").set_defaults(func=cmd_init_db)
    p = sub.add_parser("hash-password")
    p.add_argument("--password", help="non-interactive (avoid: ends up in shell history)")
    p.set_defaults(func=cmd_hash_password)
    sub.add_parser("generate-keys").set_defaults(func=cmd_generate_keys)
    sub.add_parser("status").set_defaults(func=cmd_status)
    p = sub.add_parser("discover")
    p.add_argument("channel")
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(func=cmd_discover)
    p = sub.add_parser("create-project")
    p.add_argument("topic_id", type=int)
    p.add_argument("--style")
    p.set_defaults(func=cmd_create_project)
    p = sub.add_parser("run-worker")
    p.add_argument("--once", action="store_true")
    p.set_defaults(func=cmd_run_worker)
    p = sub.add_parser("emergency-stop")
    p.add_argument("state", choices=["on", "off"])
    p.set_defaults(func=cmd_emergency_stop)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
