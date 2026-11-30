"""`python -m goldbot.ops.run run-job <name> [--slot ISO] [--force-rerun]`: run one scheduled job by name now (CTO
red-team 2026-11-30 item 2: "a failed weekly retrain cannot be re-run; the next chance is 7 days later").

The job runs as the scheduler service runs it: the same JobContext (services/scheduler.job_context), the same job
function, the same run record in aux.db scheduler_jobs (`Scheduler.run_job`, goldbot/ops/scheduler.py) and the same
per-job lock, so it is safe while the service runs: a job the service is running is refused at once, never waited
for. Refused (exit 2): an unknown job (the list is printed), a time that is not one of the job's slots, a future slot,
a slot older than the job's recorded one, a slot that already succeeded unless --force-rerun. Every guard inside the
job stands (RiskGate, holdout, gates, its market-quiet windows): a job that refuses to work says so in its result.
Exit 0 when the job finished ok, 1 when it failed (recorded, as in the service). Run it where the service runs, as its
user, from its directory (the brain: /opt/goldbot), since the state directory is the service's `state/`.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING

import pandas as pd

if TYPE_CHECKING:
    from goldbot.ops.scheduler import Scheduler

log = logging.getLogger("goldbot.run_job")


def _service_scheduler() -> Scheduler:
    """The service's scheduler with its jobs, saving job rows only (never the service's heartbeat)."""
    from goldbot.config import load_settings
    from goldbot.ops.jobs import build_scheduler
    from goldbot.ops.services.scheduler import job_context
    return build_scheduler(job_context(load_settings()), heartbeat=False)


def main(argv: list[str] | None = None, *, scheduler: Callable[[], Scheduler] | None = None) -> int:
    from goldbot.ops.scheduler import RunJobRefused
    ap = argparse.ArgumentParser(prog="python -m goldbot.ops.run run-job",
                                 description="Run one scheduled job by name now, through the scheduler's run record "
                                             "and lock (refused while the scheduler is running it).")
    ap.add_argument("name", help="the job, as in config/settings.yaml `scheduler`")
    ap.add_argument("--slot", help="the slot to run (ISO time, UTC; default: the job's most recent slot)")
    ap.add_argument("--force-rerun", action="store_true", help="run a slot that already succeeded again")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    slot = None
    if a.slot:
        slot = pd.Timestamp(a.slot)
        slot = slot.tz_localize("UTC") if slot.tzinfo is None else slot.tz_convert("UTC")
    sch = (scheduler or _service_scheduler)()
    try:
        st = sch.run_job(a.name, slot, force_rerun=a.force_rerun)
    except RunJobRefused as exc:
        print(f"run-job refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"job": a.name, **st.model_dump(mode="json")}, indent=1, default=str))
    return 0 if st.last_ok else 1
