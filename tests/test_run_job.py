"""`python -m goldbot.ops.run run-job <name> [--slot ISO] [--force-rerun]` (CTO red-team 2026-11-30, item 2): a failed
weekly self_retrain is re-run the same day, through the scheduler's own run record and a per-job lock the scheduler
service takes too, so the two never run one job at once and neither loses the other's record."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.ops import run_job
from goldbot.ops.scheduler import RunJobRefused, Schedule, Scheduler, job_lock_path

SUNDAY = Schedule(kind="weekly", at="15:00", weekday=6, max_late_hours=6)    # self_retrain's schedule


def ts(s: str) -> pd.Timestamp:
    return pd.Timestamp(s, tz="UTC")


class Clock:
    def __init__(self, start: str):
        self.now = ts(start)

    def __call__(self) -> pd.Timestamp:
        return self.now


def _runs_table(tmp_path: Path):
    """A stand-in for self_retrain: each call writes one row of its run record (aux.db self_retrain_runs)."""
    path = tmp_path / "runs.db"
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE IF NOT EXISTS runs (slot TEXT)")

    def job(slot: pd.Timestamp) -> dict[str, Any]:
        with sqlite3.connect(path) as c:
            c.execute("INSERT INTO runs VALUES (?)", (slot.isoformat(),))
        return {"slot": slot.isoformat()}

    def rows() -> list[str]:
        with sqlite3.connect(path) as c:
            return [r[0] for r in c.execute("SELECT slot FROM runs")]
    return job, rows


def _failed_sunday(tmp_path: Path, clock: Clock) -> Scheduler:
    """The service: self_retrain ran for Sunday 15:00 and failed (vantage 11-27, KeyError 'arm_id')."""
    svc = Scheduler(tmp_path / "scheduler.json", clock=clock)

    def boom(slot: pd.Timestamp) -> dict[str, Any]:
        raise KeyError("arm_id")
    svc.add("self_retrain", SUNDAY, boom)
    clock.now = ts("2026-11-29 15:00:30")
    assert svc.run_pending() == ["self_retrain"] and svc.state["self_retrain"].last_ok is False
    return svc


def test_a_failed_slot_is_re_run_once_and_a_second_run_of_the_succeeded_slot_is_refused(tmp_path):
    clock = Clock("2026-11-29 12:00")
    _failed_sunday(tmp_path, clock)
    clock.now = ts("2026-11-30 09:00")                        # Monday: the fix is deployed
    job, rows = _runs_table(tmp_path)
    cli = Scheduler(tmp_path / "scheduler.json", clock=clock, heartbeat=False)
    cli.add("self_retrain", SUNDAY, job)
    st = cli.run_job("self_retrain")                          # the slot defaults to the job's last slot
    assert st.last_ok is True and st.last_slot == ts("2026-11-29 15:00") and st.runs == 2 and st.failures == 1
    assert rows() == ["2026-11-29T15:00:00+00:00"]
    with pytest.raises(RunJobRefused, match="already succeeded"):
        cli.run_job("self_retrain", ts("2026-11-29 15:00"))
    assert len(rows()) == 1
    st = cli.run_job("self_retrain", ts("2026-11-29 15:00"), force_rerun=True)
    assert len(rows()) == 2 and st.runs == 3


def test_the_service_never_runs_the_slot_again_nor_overwrites_the_record_a_re_run_wrote(tmp_path):
    """The service holds every job's state in memory: its heartbeat must not save a stale copy over run-job's row."""
    clock = Clock("2026-11-29 12:00")
    svc = _failed_sunday(tmp_path, clock)
    clock.now = ts("2026-11-30 09:00")
    job, rows = _runs_table(tmp_path)
    cli = Scheduler(tmp_path / "scheduler.json", clock=clock, heartbeat=False)
    cli.add("self_retrain", SUNDAY, job)
    cli.run_job("self_retrain")
    svc._save()                                               # the service's 30 s heartbeat
    assert svc.run_pending() == []
    again = Scheduler(tmp_path / "scheduler.json", clock=clock)
    assert again.state["self_retrain"].last_ok is True and again.state["self_retrain"].runs == 2
    assert svc.status()["jobs"]["self_retrain"]["last_ok"] is True     # the heartbeat document reads it too


def test_a_job_whose_lock_is_held_is_refused_by_run_job_and_skipped_by_the_service_without_a_record(tmp_path):
    import fcntl
    clock = Clock("2026-11-29 12:00")
    svc = Scheduler(tmp_path / "scheduler.json", clock=clock)
    calls: list[pd.Timestamp] = []

    def job(slot: pd.Timestamp) -> dict[str, Any]:
        calls.append(slot)
        return {}
    svc.add("self_retrain", SUNDAY, job)
    fd = os.open(job_lock_path(tmp_path, "self_retrain"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)        # another process is running it
        clock.now = ts("2026-11-29 15:00:30")
        assert svc.run_pending() == [] and svc.state["self_retrain"].last_started is None
        with pytest.raises(RunJobRefused, match="is running"):
            svc.run_job("self_retrain")
    finally:
        os.close(fd)
    assert svc.run_pending() == ["self_retrain"] and calls == [ts("2026-11-29 15:00")]


def test_jobs_sharing_one_function_share_one_lock(tmp_path):
    sch = Scheduler(tmp_path / "scheduler.json", clock=Clock("2026-11-29 12:00"))
    sch.add("har_days", Schedule(kind="daily", at="22:05"), lambda slot: {}, lock="har_days")
    sch.add("har_days_retry", Schedule(kind="daily", at="22:35"), lambda slot: {}, lock="har_days")
    assert sch.jobs["har_days_retry"].lock == "har_days" and sch.jobs["har_days"].lock == "har_days"


@pytest.mark.parametrize(("name", "slot", "why"), [
    ("no_such_job", None, "unknown job 'no_such_job'; jobs: self_retrain"),
    ("self_retrain", "2026-12-06 15:00", "in the future"),
    ("self_retrain", "2026-11-29 14:00", "not a slot of self_retrain"),
    ("self_retrain", "2026-11-22 15:00", "older than its last recorded slot"),
])
def test_run_job_refuses_an_unknown_job_a_future_slot_a_time_off_schedule_and_an_older_slot(tmp_path, name, slot, why):
    clock = Clock("2026-11-29 12:00")
    _failed_sunday(tmp_path, clock)
    clock.now = ts("2026-11-30 09:00")
    cli = Scheduler(tmp_path / "scheduler.json", clock=clock, heartbeat=False)
    cli.add("self_retrain", SUNDAY, lambda s: pytest.fail("must not run"))
    with pytest.raises(RunJobRefused, match=why.replace("(", r"\(")):
        cli.run_job(name, ts(slot) if slot else None)


def test_a_failing_re_run_is_recorded_as_a_failure(tmp_path):
    clock = Clock("2026-11-29 12:00")
    _failed_sunday(tmp_path, clock)
    clock.now = ts("2026-11-30 09:00")
    cli = Scheduler(tmp_path / "scheduler.json", clock=clock, heartbeat=False)

    def still_broken(slot: pd.Timestamp) -> dict[str, Any]:
        raise RuntimeError("no snapshot")
    cli.add("self_retrain", SUNDAY, still_broken)
    st = cli.run_job("self_retrain")
    assert st.last_ok is False and st.failures == 2 and "no snapshot" in (st.last_error or "")


def test_the_cli_prints_the_record_and_exits_0_on_success_1_on_a_failure_and_2_on_a_refusal(tmp_path, capsys):
    clock = Clock("2026-11-29 12:00")
    _failed_sunday(tmp_path, clock)
    clock.now = ts("2026-11-30 09:00")
    job, rows = _runs_table(tmp_path)

    def factory() -> Scheduler:
        cli = Scheduler(tmp_path / "scheduler.json", clock=clock, heartbeat=False)
        cli.add("self_retrain", SUNDAY, job)
        return cli
    assert run_job.main(["self_retrain"], scheduler=factory) == 0
    assert '"last_ok": true' in capsys.readouterr().out
    assert run_job.main(["self_retrain", "--slot", "2026-11-29T15:00:00Z"], scheduler=factory) == 2
    assert "already succeeded" in capsys.readouterr().err
    assert run_job.main(["self_retrain", "--slot", "2026-11-29T15:00:00Z", "--force-rerun"], scheduler=factory) == 0
    assert len(rows()) == 2
    assert run_job.main(["nope"], scheduler=factory) == 2
