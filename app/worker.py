"""Background worker: claims jobs from the SQLite queue and runs them.

Usage:
    python -m app.worker            # loop forever (docker-compose service)
    python -m app.worker --once     # process until the queue is idle, then exit (cron)
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import time

from app.database import session_scope
from app.services import job_manager, runtime_flags
from app.services.bootstrap import configure_logging, sync_channels
from app.services.pipeline import run_one, run_until_idle

log = logging.getLogger("worker")
_stop = False


def _handle_signal(signum, _frame):  # type: ignore[no-untyped-def]
    global _stop
    log.info("signal %s received; finishing current job", signum)
    _stop = True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI MEDIA STUDIO worker")
    parser.add_argument("--once", action="store_true", help="run until idle then exit")
    parser.add_argument("--poll", type=float, default=5.0, help="poll interval seconds")
    parser.add_argument("--max-jobs", type=int, default=100)
    args = parser.parse_args(argv)

    configure_logging()
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    with session_scope() as session:
        sync_channels(session)
    recovered = job_manager.recover_stale()
    if recovered:
        log.warning("recovered %d stale jobs", recovered)

    if args.once:
        done = run_until_idle(worker_id, args.max_jobs)
        log.info("processed %d jobs", done)
        return 0

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    log.info("worker %s started", worker_id)
    while not _stop:
        with session_scope() as session:
            stopped = runtime_flags.emergency_stop_active(session)
        if stopped:
            time.sleep(args.poll * 6)
            continue
        job = run_one(worker_id)
        if job is None:
            time.sleep(args.poll)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
