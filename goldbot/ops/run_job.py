"""`python -m goldbot.ops.run run-job <name> [--slot ISO] [--force-rerun] [--concurrent]`: run one scheduled job by
name now (CTO red-team 2026-11-30 item 2: "a failed weekly retrain cannot be re-run; the next chance is 7 days later").
On the brain it runs as the unit goldbot-run-job@<name>.service (RUNBOOK "Re-running a scheduled job").

The job runs as the scheduler service runs it: the same JobContext (services/scheduler.job_context), the same job
function, the same run record in aux.db scheduler_jobs (`Scheduler.run_job`, goldbot/ops/scheduler.py) and the same
per-job lock, so a job the service is running is refused at once, never waited for. Every guard inside the job
stands (RiskGate, holdout, gates, its market-quiet windows). Exit 0 when the job finished ok, 1 when it failed
(recorded, as in the service), 2 when refused. Refused (review of b7fa1c8a, PD decisions 1-5):

* a job off ALLOWED. REFUSED names why for the ones that must never run beside the service: the population jobs
  (the service loads population.json once and saves it whole, so a run-job change is silently undone or revives a
  retired agent; trading-safety H1, code MEDIUM), the calibrator refit and drift_watch (halts and size-downs the
  live book reads);
* --force-rerun of NO_FORCE (the K-counted jobs; none scheduled since the focus ruling 2026-12-15): a second look at a slot that
  succeeded is an extra trial with no K row (trading-safety M2); a failed or missed slot of theirs runs;
* root, or a user who does not own state/aux.db (the service's files must stay the service user's; SRE 1, TS M1);
* a directory that is not the service's: no state/aux.db, no scheduler heartbeat row, no scheduler_jobs row for the
  job (a wrong working directory would create an empty aux.db and run against nothing; code L2, TS M3);
* while any job's lock (state/.job-*.lock) is held: the scheduler or another run-job is running it (two heavy jobs on
  the 2-vCPU brain, SRE 3). The lock, not the run record: a scheduler that died mid-job leaves last_started after
  last_finished until the job's next slot, up to 7 days, while the kernel released its lock (SRE MEDIUM-1, round 2);
* in the discovery window 00:55-04:10 UTC, unless --concurrent (the only thing --concurrent allows).
It lowers its own priority to nice 10 (as the unit does) and never prunes the service's rows (TS L1).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

if TYPE_CHECKING:
    from goldbot.ops.scheduler import Scheduler

log = logging.getLogger("goldbot.run_job")

ALLOWED = frozenset({
    "feed_reconcile", "broker_ledger", "tick_record", "tick_record_winter", "broker_m1_copy", "limits_job",
    "arm_lifecycle", "har_days", "har_days_retry", "nightly_costs", "daily_review", "findings_check", "loop_check",
    "registry_outbox", "backup", "cost_refresh_check",
})
# focus ruling 2026-12-15 (docs/research/ruling-2026-12-15-focus.md): model_watch, self_retrain, weekly_review,
# discovery_nightly, monthly_walkforward, twin_report, tournament, research_director and recalibrate left JOBS, so
# they left these lists too (run-job refuses them as unknown)
_POPULATION = ("the scheduler service loads state/population.json once and saves it whole, so a change run-job "
               "makes is silently undone or revives a retired agent; it runs only in the service")
REFUSED: dict[str, str] = {
    "saturday_retrain": _POPULATION,
    "drift_watch": "its report drives halts and size-downs the engines read; only at its scheduled slot",
}
NO_FORCE: frozenset[str] = frozenset()       # none scheduled since 2026-12-15; box-learn-v1's refit joins with its card
QUIET_FROM, QUIET_TO = "00:55", "04:10"      # the discovery window (settings.yaml discovery_nightly) + margin
NICE = 10


def _service_scheduler() -> Scheduler:
    """The service's scheduler with its jobs, saving job rows only (never the heartbeat) and never pruning."""
    from goldbot.config import load_settings
    from goldbot.ops.jobs import build_scheduler
    from goldbot.ops.services.scheduler import job_context
    return build_scheduler(job_context(load_settings()), heartbeat=False, prune=False)


def _in_quiet(now: pd.Timestamp) -> bool:
    hm = f"{now.tz_convert('UTC'):%H:%M}"
    return QUIET_FROM <= hm < QUIET_TO


def refusal(name: str, *, force_rerun: bool, concurrent: bool, state_dir: Path, now: pd.Timestamp) -> str | None:
    """Why run-job must not run `name` here and now (module docstring), else None. Reads state/aux.db read-only."""
    from goldbot.ops.jobs import JOBS
    if name not in JOBS:
        return f"unknown job {name!r}; jobs run-job may run: {', '.join(sorted(ALLOWED))}"
    if name in REFUSED:
        return f"{name} is refused: {REFUSED[name]}"
    if name not in ALLOWED:
        return f"{name} is not on the run-job allowlist ({', '.join(sorted(ALLOWED))})"
    if force_rerun and name in NO_FORCE:
        return (f"--force-rerun is refused for {name}: a second look at a slot that succeeded is an extra trial "
                "with no K row; only a failed or missed slot may be re-run")
    euid = os.geteuid()
    if euid == 0:
        return "run-job runs never as root: as the service user (sudo systemctl start goldbot-run-job@<job>)"
    aux = state_dir / "aux.db"
    if not aux.is_file():
        return f"no aux.db in {state_dir.resolve()}: run it from the scheduler's directory (/opt/goldbot)"
    if aux.stat().st_uid != euid:
        return f"this user (uid {euid}) is not the owner of {aux}: run it as the scheduler's user"
    try:
        con = sqlite3.connect(f"file:{aux}?mode=ro", uri=True, timeout=5)
        try:
            beat = con.execute("SELECT 1 FROM scheduler_heartbeat WHERE id = 1").fetchone()
            rows = dict(con.execute("SELECT name, body FROM scheduler_jobs").fetchall())
        finally:
            con.close()
    except sqlite3.Error as exc:
        return f"{aux} unreadable ({type(exc).__name__}): not the scheduler's state"
    if beat is None:
        return f"no scheduler heartbeat in {aux}: the scheduler has never run here"
    if name not in rows:
        return f"no scheduler_jobs row for {name} in {aux}: the scheduler has not registered it here"
    held = held_job_locks(state_dir)
    if held:
        return (f"{', '.join(held)} is running (its lock is held by the scheduler or another run-job); wait for it "
                "to finish")
    if not concurrent and _in_quiet(now):
        return (f"{now:%H:%M} UTC is in the discovery window {QUIET_FROM}-{QUIET_TO} UTC; --concurrent runs "
                "beside it")
    return None


def held_job_locks(state_dir: Path) -> list[str]:
    """The lock keys of state/.job-*.lock another process holds now, probed with the lock itself (never created)."""
    from goldbot.ops.scheduler import JobBusy, job_lock
    held = []
    for path in sorted(state_dir.glob(".job-*.lock")):
        try:
            with job_lock(path):
                pass
        except JobBusy:
            held.append(path.name.removeprefix(".job-").removesuffix(".lock"))
    return held


def _lower_priority() -> None:
    nice = getattr(os, "nice", None)
    if nice is None:
        return
    cur = nice(0)
    if cur < NICE:
        nice(NICE - cur)


def main(argv: list[str] | None = None, *, scheduler: Callable[[], Scheduler] | None = None,
         state_dir: Path | None = None, clock: Callable[[], pd.Timestamp] | None = None) -> int:
    from goldbot.ops.scheduler import RunJobRefused
    ap = argparse.ArgumentParser(prog="python -m goldbot.ops.run run-job",
                                 description="Run one scheduled job by name now, through the scheduler's run record "
                                             "and lock (refused while the scheduler is running it).")
    ap.add_argument("name", help="the job, as in config/settings.yaml `scheduler`")
    ap.add_argument("--slot", help="the slot to run (ISO time, UTC; default: the job's most recent slot)")
    ap.add_argument("--force-rerun", action="store_true", help="run a slot that already succeeded again")
    ap.add_argument("--concurrent", action="store_true",
                    help="run in the 00:55-04:10 UTC discovery window (never beside a job that holds its lock)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    slot = None
    if a.slot:
        slot = pd.Timestamp(a.slot)
        slot = slot.tz_localize("UTC") if slot.tzinfo is None else slot.tz_convert("UTC")
    now = (clock or (lambda: pd.Timestamp.now("UTC")))()
    why = refusal(a.name, force_rerun=a.force_rerun, concurrent=a.concurrent, state_dir=state_dir or Path("state"),
                  now=now)
    if why is not None:
        print(f"run-job refused: {why}", file=sys.stderr)
        return 2
    _lower_priority()
    sch = (scheduler or _service_scheduler)()
    try:
        st = sch.run_job(a.name, slot, force_rerun=a.force_rerun)
    except RunJobRefused as exc:
        print(f"run-job refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"job": a.name, **st.model_dump(mode="json")}, indent=1, default=str))
    return 0 if st.last_ok else 1
