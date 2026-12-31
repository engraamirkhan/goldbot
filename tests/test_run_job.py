"""`python -m goldbot.ops.run run-job <name> [--slot ISO] [--force-rerun]` (CTO red-team 2026-11-30, item 2): a failed
weekly self_retrain is re-run the same day, through the scheduler's own run record and a per-job lock the scheduler
service takes too, so the two never run one job at once and neither loses the other's record."""
from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.ops import run_job
from goldbot.ops.scheduler import RunJobRefused, Schedule, Scheduler, job_lock_path

REPO = Path(__file__).resolve().parents[1]
SUNDAY =Schedule(kind="weekly", at="15:00", weekday=6, max_late_hours=6)    # self_retrain's schedule
# the job the CLI tests run (a row-writing stand-in under its name): self_retrain left JOBS with the focus ruling
# 2026-12-15 (docs/research/ruling-2026-12-15-focus.md), so the CLI refuses it as unknown; daily_review is kept
STAND_IN = "daily_review"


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


def _failed_sunday(tmp_path: Path, clock: Clock, name: str = "self_retrain") -> Scheduler:
    """The service: self_retrain ran for Sunday 15:00 and failed (vantage 11-27, KeyError 'arm_id')."""
    svc = Scheduler(tmp_path / "scheduler.json", clock=clock)

    def boom(slot: pd.Timestamp) -> dict[str, Any]:
        raise KeyError("arm_id")
    svc.add(name, SUNDAY, boom)
    clock.now = ts("2026-11-29 15:00:30")
    assert svc.run_pending() == [name] and svc.state[name].last_ok is False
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


MONDAY = ts("2026-11-30 09:00")


def _cli(tmp_path: Path, name: str = STAND_IN) -> tuple[Clock, Callable[[], list[str]], Callable[[], Scheduler]]:
    """The service's failed Sunday run of `name`, and the CLI's scheduler factory with a row-writing stand-in."""
    clock = Clock("2026-11-29 12:00")
    _failed_sunday(tmp_path, clock, name)
    clock.now = MONDAY
    job, rows = _runs_table(tmp_path)

    def factory() -> Scheduler:
        cli = Scheduler(tmp_path / "scheduler.json", clock=clock, heartbeat=False)
        cli.add(name, SUNDAY, job)
        return cli
    return clock, rows, factory


def _main(tmp_path: Path, argv: list[str], factory: Callable[[], Scheduler], now: pd.Timestamp = MONDAY) -> int:
    return run_job.main(argv, scheduler=factory, state_dir=tmp_path, clock=lambda: now)


def test_the_cli_prints_the_record_and_exits_0_on_success_1_on_a_failure_and_2_on_a_refusal(tmp_path, capsys):
    _, rows, factory = _cli(tmp_path, "nightly_costs")
    assert _main(tmp_path, ["nightly_costs"], factory) == 0
    assert '"last_ok": true' in capsys.readouterr().out
    assert _main(tmp_path, ["nightly_costs", "--slot", "2026-11-29T15:00:00Z"], factory) == 2
    assert "already succeeded" in capsys.readouterr().err
    assert _main(tmp_path, ["nightly_costs", "--slot", "2026-11-29T15:00:00Z", "--force-rerun"], factory) == 0
    assert len(rows()) == 2
    assert _main(tmp_path, ["nope"], factory) == 2
    assert "unknown job 'nope'" in capsys.readouterr().err


# ------------------------------------------------------------------------------- review round 1 (PD decisions 1-8)
@pytest.mark.parametrize(("name", "why"), [
    ("saturday_retrain", "population.json"), ("drift_watch", "halt"),
    ("restore_drill", "not on the run-job allowlist"),
    # focus ruling 2026-12-15: no longer in JOBS, so unknown (no allowlist or refusal entry left behind)
    ("tournament", "unknown job"), ("research_director", "unknown job"), ("recalibrate", "unknown job"),
    ("self_retrain", "unknown job"),
])
def test_a_job_off_the_allowlist_exits_2_naming_the_reason(tmp_path, capsys, name, why):
    """TS H1/M2, code MEDIUM: the service loads population.json once and saves it whole, so a run-job change to it is
    silently undone (or revives a retired agent); only the allowlist runs."""
    _, rows, factory = _cli(tmp_path, name)
    assert _main(tmp_path, [name], factory) == 2
    err = capsys.readouterr().err
    assert why in err and name in err and rows() == []


def test_every_registered_job_is_either_allowed_or_refused_with_a_reason():
    from goldbot.ops.jobs import JOBS
    assert run_job.ALLOWED <= set(JOBS) and set(run_job.REFUSED) <= set(JOBS)
    assert not run_job.ALLOWED & set(run_job.REFUSED)
    assert {"saturday_retrain", "drift_watch"} <= set(run_job.REFUSED)
    assert run_job.NO_FORCE <= run_job.ALLOWED


def test_no_k_counted_job_is_scheduled_after_the_focus_ruling():
    """self_retrain, discovery_nightly and monthly_walkforward left JOBS 2026-12-15; box-learn-v1's refit joins
    NO_FORCE with its card."""
    assert run_job.NO_FORCE == frozenset()


def test_a_forced_re_run_of_a_k_counted_job_is_refused_only_a_failed_or_missed_slot_runs(tmp_path, capsys,
                                                                                         monkeypatch):
    """TS M2: a second look at a succeeded slot of these is an extra trial with no K row."""
    name = STAND_IN
    monkeypatch.setattr(run_job, "NO_FORCE", frozenset({name}))
    _, rows, factory = _cli(tmp_path, name)
    assert _main(tmp_path, [name, "--force-rerun"], factory) == 2
    assert "--force-rerun is refused" in capsys.readouterr().err and rows() == []
    assert _main(tmp_path, [name], factory) == 0 and len(rows()) == 1        # the failed slot itself runs


def test_run_job_refuses_root(tmp_path, capsys, monkeypatch):
    _, rows, factory = _cli(tmp_path)
    monkeypatch.setattr(run_job.os, "geteuid", lambda: 0)
    assert _main(tmp_path, [STAND_IN], factory) == 2
    assert "never as root" in capsys.readouterr().err and rows() == []


def test_run_job_refuses_a_user_who_does_not_own_aux_db(tmp_path, capsys, monkeypatch):
    _, rows, factory = _cli(tmp_path)
    uid = os.getuid()
    monkeypatch.setattr(run_job.os, "geteuid", lambda: uid + 1)
    assert _main(tmp_path, [STAND_IN], factory) == 2
    assert "owner of" in capsys.readouterr().err and rows() == []


def test_run_job_refuses_a_directory_that_is_not_the_service_s(tmp_path, capsys):
    """Wrong cwd (SRE 1, code L2): no aux.db, no heartbeat, or no row for the job: refused, nothing created."""
    _, rows, factory = _cli(tmp_path)
    empty = tmp_path / "elsewhere"
    empty.mkdir()
    assert run_job.main([STAND_IN], scheduler=factory, state_dir=empty, clock=lambda: MONDAY) == 2
    assert "no aux.db" in capsys.readouterr().err and not list(empty.iterdir())
    with sqlite3.connect(tmp_path / "aux.db") as c:
        c.execute("DELETE FROM scheduler_jobs WHERE name = ?", (STAND_IN,))
    assert _main(tmp_path, [STAND_IN], factory) == 2
    assert "no scheduler_jobs row" in capsys.readouterr().err
    with sqlite3.connect(tmp_path / "aux.db") as c:
        c.execute("DELETE FROM scheduler_heartbeat")
    assert _main(tmp_path, [STAND_IN], factory) == 2
    assert "no scheduler heartbeat" in capsys.readouterr().err and rows() == []


def _hold(path: Path) -> int:
    """Another process's run of the job: its flock held (released by os.close)."""
    import fcntl
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def test_run_job_refuses_while_another_job_holds_its_lock_even_with_concurrent(tmp_path, capsys):
    """SRE MEDIUM-1 (review round 2): the lock, not the record, says a job runs; --concurrent is for the discovery
    window only."""
    _, rows, factory = _cli(tmp_path)
    fd = _hold(job_lock_path(tmp_path, "backup"))
    try:
        assert _main(tmp_path, [STAND_IN], factory) == 2
        assert "backup is running" in capsys.readouterr().err
        assert _main(tmp_path, [STAND_IN, "--concurrent"], factory) == 2
        assert "backup is running" in capsys.readouterr().err and rows() == []
    finally:
        os.close(fd)
    assert _main(tmp_path, [STAND_IN], factory) == 0 and len(rows()) == 1


def test_a_stale_mid_run_record_left_by_a_crashed_scheduler_does_not_block_run_job(tmp_path, capsys):
    """SRE MEDIUM-1: after a scheduler crash mid-job its record keeps last_started > last_finished until the job's
    next slot (up to 7 days); no process holds the lock, so nothing runs and run-job may."""
    clock, rows, factory = _cli(tmp_path)
    svc = Scheduler(tmp_path / "scheduler.json", clock=clock)
    svc.add("backup", Schedule(kind="daily", at="08:00"), lambda slot: {})
    st = svc.state["backup"]
    st.last_started, st.last_finished = MONDAY - pd.Timedelta(days=3), MONDAY - pd.Timedelta(days=4)
    svc._save(["backup"])
    job_lock_path(tmp_path, "backup").touch()                  # its lock file stays; the kernel released the lock
    assert _main(tmp_path, [STAND_IN], factory) == 0 and len(rows()) == 1


def test_with_self_retrain_held_the_service_runs_limits_job_and_defers_drift_watch_without_a_record(tmp_path, caplog):
    """SRE round 2 on 8b52a5a5: only a job that reads what the held job rewrites waits (CONFLICTS); the rest run."""
    import logging
    clock = Clock("2026-11-29 12:00")
    svc = Scheduler(tmp_path / "scheduler.json", clock=clock)
    calls: list[str] = []

    def job(name: str) -> Callable[[pd.Timestamp], dict[str, Any]]:
        def run(slot: pd.Timestamp) -> dict[str, Any]:
            calls.append(name)
            return {}
        return run
    svc.add("self_retrain", SUNDAY, job("self_retrain"))
    svc.add("limits_job", Schedule(kind="daily", at="15:00"), job("limits_job"))
    svc.add("drift_watch", Schedule(kind="daily", at="15:00", max_late_hours=20), job("drift_watch"))
    clock.now = ts("2026-11-29 15:00:30")
    svc.state["self_retrain"].last_slot = ts("2026-11-29 15:00")    # the run-job has the slot
    svc._save(["self_retrain"])
    fd = _hold(job_lock_path(tmp_path, "self_retrain"))
    try:
        with caplog.at_level(logging.INFO, logger="goldbot.scheduler"):
            assert svc.run_pending() == ["limits_job"]
            for _ in range(2):
                assert svc.run_pending() == []
        msgs = [r.getMessage() for r in caplog.records if "waits for self_retrain" in r.getMessage()]
        assert len(msgs) == 1 and "drift_watch" in msgs[0], msgs
        assert svc.state["drift_watch"].last_started is None and svc.state["drift_watch"].last_skipped is None
        assert calls == ["limits_job"]
    finally:
        os.close(fd)
    assert svc.run_pending() == ["drift_watch"] and calls == ["limits_job", "drift_watch"]


def test_every_job_in_a_conflict_set_tolerates_a_12_hour_wait():
    """A deferred job must not lose its slot to max_late while a retrain runs for hours."""
    from goldbot.config import load_settings
    from goldbot.ops.scheduler import CONFLICTS
    cfg = load_settings().scheduler
    waiting = set().union(*CONFLICTS.values())
    assert waiting
    for name in waiting & set(type(cfg).model_fields):       # self_retrain and model_watch have no slot since 2026-12-31
        assert getattr(cfg, name).max_late_hours >= 12, name


def test_data_capture_limits_and_backup_jobs_never_wait_for_another_job():
    from goldbot.ops.scheduler import CONFLICTS
    never = {"tick_record", "tick_record_winter", "limits_job", "feed_reconcile", "broker_ledger", "broker_m1_copy",
             "har_days", "har_days_retry", "backup"}
    assert not never & set().union(*CONFLICTS.values())


@pytest.mark.parametrize("at", ["2026-11-30 00:55", "2026-11-30 02:30", "2026-11-30 04:09"])
def test_run_job_refuses_the_discovery_window_unless_concurrent(tmp_path, capsys, at):
    _, rows, factory = _cli(tmp_path)
    assert _main(tmp_path, [STAND_IN], factory, now=ts(at)) == 2
    assert "00:55-04:10 UTC" in capsys.readouterr().err and rows() == []
    assert _main(tmp_path, [STAND_IN, "--concurrent"], factory, now=ts(at)) == 0


def test_run_job_never_prunes_the_state_of_jobs_it_does_not_register(tmp_path, monkeypatch):
    """TS L1: an older or newer checkout's run-job must not delete the service's rows for jobs it does not know."""
    from goldbot.config import load_settings
    from goldbot.ops import jobs
    seen: list[str] = []

    def prune(self: Scheduler) -> list[str]:
        seen.append("prune")
        return []
    monkeypatch.setattr(Scheduler, "prune", prune)
    ctx: Any = type("Ctx", (), {"state_dir": tmp_path, "settings": load_settings()})()
    jobs.build_scheduler(ctx, heartbeat=False, prune=False)
    assert seen == []
    jobs.build_scheduler(ctx)
    assert seen == ["prune"]
    import inspect
    assert "prune=False" in inspect.getsource(run_job._service_scheduler)


def test_the_service_logs_a_held_lock_once_per_hold(tmp_path, caplog):
    import fcntl
    import logging
    clock = Clock("2026-11-29 12:00")
    svc = Scheduler(tmp_path / "scheduler.json", clock=clock)
    svc.add("self_retrain", SUNDAY, lambda slot: {})
    clock.now = ts("2026-11-29 15:00:30")
    fd = os.open(job_lock_path(tmp_path, "self_retrain"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with caplog.at_level(logging.INFO, logger="goldbot.scheduler"):
            for _ in range(3):
                assert svc.run_pending() == []
        assert sum("is running in another process" in r.getMessage() for r in caplog.records) == 1
    finally:
        os.close(fd)


def test_a_lock_the_service_cannot_open_warns_once_and_health_reports_scheduler_lock(tmp_path, caplog):
    import logging

    from goldbot.ops.checks.services import check_scheduler
    from tests.test_health import make_ctx
    clock = Clock("2026-11-29 12:00")
    svc = Scheduler(tmp_path / "scheduler.json", clock=clock)
    svc.add("backup", Schedule(kind="daily", at="15:00"), lambda slot: {})
    job_lock_path(tmp_path, "backup").mkdir()                 # not a file: the lock cannot be opened
    clock.now = ts("2026-11-29 15:00:30")
    with caplog.at_level(logging.WARNING, logger="goldbot.scheduler"):
        assert svc.run_pending() == ["backup"]               # still runs: a job is never lost to its lock
        clock.now = ts("2026-11-30 15:00:30")
        assert svc.run_pending() == ["backup"]
    assert sum("cannot take its lock" in r.getMessage() for r in caplog.records) == 1
    by = {c.name: c for c in check_scheduler(make_ctx(tmp_path, now=clock.now))}
    assert by["scheduler:lock"].status == "warn" and "backup" in by["scheduler:lock"].reason


def test_the_run_job_unit_runs_as_the_scheduler_does_niced_and_once():
    unit = REPO / "goldbot/ops/linux/systemd/goldbot-run-job@.service"
    sched = REPO / "goldbot/ops/linux/systemd/goldbot-scheduler.service"

    def keys(p: Path) -> dict[str, str]:
        return dict(x.split("=", 1) for x in p.read_text().splitlines() if "=" in x and not x.startswith("#"))
    u, s = keys(unit), keys(sched)
    for k in ("User", "WorkingDirectory", "Environment", "NoNewPrivileges", "ProtectSystem", "ReadWritePaths",
              "PrivateTmp"):
        assert u[k] == s[k], k
    assert u["Type"] == "oneshot" and u["Nice"] == "10" and u["StandardOutput"] == "journal"
    assert u["OOMScoreAdjust"] == "500"             # the OOM killer takes a re-run before the engines or the scheduler
    assert u["ExecStart"] == "/opt/goldbot/.venv/bin/python -m goldbot.ops.run run-job %i"
    assert "Restart" not in u and "[Install]" not in unit.read_text()
    boot = (REPO / "goldbot/ops/linux/brain_bootstrap.sh").read_text()
    assert "run-job@" in next(x for x in boot.splitlines() if "goldbot-$u.service" in x)


def test_run_job_lowers_its_own_priority_to_nice_10(tmp_path, monkeypatch):
    seen: list[int] = []

    def nice(inc: int) -> int:
        seen.append(inc)
        return 0 if inc == 0 else inc
    monkeypatch.setattr(run_job.os, "nice", nice)
    _, _, factory = _cli(tmp_path)
    assert _main(tmp_path, [STAND_IN], factory) == 0
    assert seen == [0, 10]
