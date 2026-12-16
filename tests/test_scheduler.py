import json

import pandas as pd
import pytest
from pydantic import ValidationError

from goldbot.ops.scheduler import Schedule, Scheduler


def ts(s: str) -> pd.Timestamp:
    return pd.Timestamp(s, tz="UTC")


class Clock:
    def __init__(self, start: str):
        self.now = ts(start)

    def __call__(self) -> pd.Timestamp:
        return self.now


# --------------------------------------------------------------------------------------- slot arithmetic
def test_daily_weekday_slots_skip_the_weekend():
    s = Schedule(kind="daily", at="23:10", weekdays=(0, 1, 2, 3, 4))
    assert s.last_slot(ts("2026-10-05 23:09")) == ts("2026-10-02 23:10")   # Monday before the slot -> Friday's
    assert s.last_slot(ts("2026-10-05 23:10")) == ts("2026-10-05 23:10")
    assert s.next_slot(ts("2026-10-02 23:10")) == ts("2026-10-05 23:10")   # Friday -> Monday


def test_weekly_and_monthly_slots():
    sat = Schedule(kind="weekly", at="06:00", weekday=5)
    assert sat.last_slot(ts("2026-10-07 12:00")) == ts("2026-10-03 06:00")
    first_sunday = Schedule(kind="monthly", at="08:00", weekday=6)
    assert first_sunday.next_slot(ts("2026-10-02 00:00")) == ts("2026-10-04 08:00")
    assert first_sunday.next_slot(ts("2026-10-04 08:00")) == ts("2026-11-01 08:00")
    fifth = Schedule(kind="monthly", at="00:30", day=5)
    assert fifth.last_slot(ts("2026-11-04 00:00")) == ts("2026-10-05 00:30")


def test_a_monthly_schedule_limited_to_quarter_months_runs_quarterly():
    quarterly = Schedule(kind="monthly", at="14:00", weekday=6, months=(1, 4, 7, 10))
    assert quarterly.next_slot(ts("2026-10-02 00:00")) == ts("2026-10-04 14:00")      # first Sunday of October
    assert quarterly.next_slot(ts("2026-10-04 14:00")) == ts("2027-01-03 14:00")      # skips November and December
    assert quarterly.last_slot(ts("2026-12-31 00:00")) == ts("2026-10-04 14:00")      # found 88 days back
    assert quarterly.last_slot(ts("2027-01-03 13:59")) == ts("2026-10-04 14:00")


@pytest.mark.parametrize("kw", [dict(kind="weekly", at="06:00"), dict(kind="monthly", at="06:00"),
                                dict(kind="monthly", at="06:00", weekday=1, day=3), dict(kind="daily", at="25:00"),
                                dict(kind="monthly", at="06:00", weekday=6, months=(0,)),
                                dict(kind="monthly", at="06:00", weekday=6, months=())])
def test_invalid_schedules_are_rejected(kw):
    with pytest.raises(ValidationError):
        Schedule(**kw)


# --------------------------------------------------------------------------------------- runner semantics
def test_new_job_waits_for_its_next_slot_then_runs_once(tmp_path):
    clock = Clock("2026-10-07 12:00")                      # Wednesday
    sch = Scheduler(tmp_path / "s.json", clock=clock)
    calls: list[pd.Timestamp] = []

    def retrain(slot: pd.Timestamp) -> dict:
        calls.append(slot)
        return {"ok": 1}
    sch.add("retrain", Schedule(kind="weekly", at="06:00", weekday=5), retrain)
    assert sch.run_pending() == []                         # last Saturday's slot is not run at first start
    clock.now = ts("2026-10-10 06:00:30")
    assert sch.run_pending() == ["retrain"] and calls == [ts("2026-10-10 06:00")]
    assert sch.run_pending() == []                         # never twice for the same slot
    assert sch.state["retrain"].last_ok and sch.state["retrain"].last_result == {"ok": 1}


def test_restart_catches_up_a_recent_slot_once_and_skips_a_stale_one(tmp_path):
    clock = Clock("2026-10-09 12:00")
    sch = Scheduler(tmp_path / "s.json", clock=clock)
    sch.add("retrain", Schedule(kind="weekly", at="06:00", weekday=5, max_late_hours=30), lambda slot: {"slot": str(slot)})
    sch.add("nightly", Schedule(kind="daily", at="23:10", max_late_hours=8), lambda slot: None)
    # the service was down over Saturday morning and comes back Saturday evening: retrain catches up once
    clock.now = ts("2026-10-10 20:00")
    restarted = Scheduler(tmp_path / "s.json", clock=clock)
    restarted.add("retrain", Schedule(kind="weekly", at="06:00", weekday=5, max_late_hours=30), lambda slot: {"slot": str(slot)})
    restarted.add("nightly", Schedule(kind="daily", at="23:10", max_late_hours=8), lambda slot: None)
    assert restarted.run_pending() == ["retrain"]
    # nightly's Friday 23:10 slot is 21 h late: recorded as skipped, not run
    st = restarted.state["nightly"]
    assert st.last_slot == ts("2026-10-09 23:10") and st.last_skipped is not None and st.runs == 0


def test_a_failing_job_is_recorded_and_does_not_stop_the_others(tmp_path):
    clock = Clock("2026-10-07 23:00")
    sch = Scheduler(tmp_path / "s.json", clock=clock)

    def boom(slot):
        raise RuntimeError("no ticks table")
    sch.add("costs", Schedule(kind="daily", at="23:10"), boom)
    sch.add("other", Schedule(kind="daily", at="23:10"), lambda slot: {"fine": True})
    clock.now = ts("2026-10-07 23:11")
    assert sorted(sch.run_pending()) == ["costs", "other"]
    assert sch.state["costs"].last_ok is False and "no ticks table" in (sch.state["costs"].last_error or "")
    assert sch.state["other"].last_ok is True
    saved = json.loads((tmp_path / "s.json").read_text())
    assert saved["jobs"]["costs"]["failures"] == 1
    status = sch.status()
    assert status["jobs"]["costs"]["next_slot"] == ts("2026-10-08 23:10").isoformat()


def test_duplicate_job_names_are_refused(tmp_path):
    sch = Scheduler(tmp_path / "s.json", clock=Clock("2026-10-07 12:00"))
    sch.add("a", Schedule(kind="daily", at="01:00"), lambda slot: None)
    with pytest.raises(ValueError):
        sch.add("a", Schedule(kind="daily", at="02:00"), lambda slot: None)


# ----------------------------------------------------------------------- a never-run quarterly job (brain 2026-10-31)
def quarterly(run_if_never_run: bool = False) -> Schedule:
    return Schedule(kind="monthly", at="14:00", weekday=6, months=(1, 4, 7, 10), max_late_hours=30,
                    run_if_never_run=run_if_never_run)


def test_a_job_that_asks_for_it_runs_once_when_first_seen_late_in_its_period(tmp_path):
    """cpcv_quarterly was first seen after its 2026-10-04 slot, anchored to that slot and so not due until 2027-01-03:
    a quarterly job never ran for a whole quarter. Its work is idempotent within the quarter, so it runs once."""
    clock = Clock("2026-10-20 12:00")
    sch = Scheduler(tmp_path / "s.json", clock=clock)
    calls: list[pd.Timestamp] = []

    def cpcv(slot: pd.Timestamp) -> dict:
        calls.append(slot)
        return {"ok": 1}
    sch.add("cpcv", quarterly(run_if_never_run=True), cpcv)
    assert sch.run_pending() == ["cpcv"] and calls == [ts("2026-10-04 14:00")]
    assert sch.run_pending() == [] and sch.state["cpcv"].runs == 1


def test_a_job_anchored_before_the_flag_existed_runs_once_too(tmp_path):
    """The brain's state: last_slot set, never started, never skipped."""
    clock = Clock("2026-10-20 12:00")
    old = Scheduler(tmp_path / "s.json", clock=clock)
    old.add("cpcv", quarterly(), lambda slot: None)               # anchored, as the deployed release did
    assert old.run_pending() == [] and old.state["cpcv"].last_started is None
    new = Scheduler(tmp_path / "s.json", clock=clock)
    new.add("cpcv", quarterly(run_if_never_run=True), lambda slot: {"ok": 1})
    assert new.run_pending() == ["cpcv"]


def test_a_failed_first_run_is_not_retried_in_a_loop(tmp_path):
    clock = Clock("2026-10-20 12:00")
    sch = Scheduler(tmp_path / "s.json", clock=clock)

    def boom(slot):
        raise RuntimeError("x")
    sch.add("cpcv", quarterly(run_if_never_run=True), boom)
    assert sch.run_pending() == ["cpcv"] and sch.run_pending() == [] and sch.state["cpcv"].failures == 1


def test_without_the_flag_a_new_job_still_waits_for_its_next_slot(tmp_path):
    sch = Scheduler(tmp_path / "s.json", clock=Clock("2026-10-20 12:00"))
    sch.add("cpcv", quarterly(), lambda slot: {"ok": 1})
    assert sch.run_pending() == []


def test_a_retired_job_is_pruned_from_the_saved_state_and_the_status_document(tmp_path):
    """Trading-safety review of the ADR 0066 release: a job removed from the code (agents_daily, tv_reconcile) left
    its aux.db row behind, so health listed `job:<name>` forever. `prune` drops every row not registered now."""
    from goldbot.db.bookkeeping import scheduler_status
    clock = Clock("2026-10-07 12:00")
    old = Scheduler(tmp_path / "scheduler.json", clock=clock)
    old.add("keep", Schedule(kind="daily", at="06:00"), lambda slot: None)
    old.add("retired", Schedule(kind="daily", at="07:00"), lambda slot: None)
    new = Scheduler(tmp_path / "scheduler.json", clock=clock)
    new.add("keep", Schedule(kind="daily", at="06:00"), lambda slot: None)
    assert new.prune() == ["retired"]
    assert set(new.state) == {"keep"}
    assert set(Scheduler(tmp_path / "scheduler.json", clock=clock).state) == {"keep"}
    doc = scheduler_status(tmp_path)
    assert doc is not None and set(doc["jobs"]) == {"keep"}
    assert new.prune() == []                                # nothing left to drop


# --------------------------------------------------------------------------------------- cleanup phase 2 (BACKLOG 142)
# ADR 0083: the scheduled research jobs with no live reader and no downstream consumer
RETIRED_PHASE2 = ("gap_watch", "monthly_research", "cpcv_quarterly", "autodisc_nightly")


def test_every_configured_job_but_the_focus_unscheduled_ones_has_a_registered_job_function_and_no_retired_one_is_registered():
    """Focus ruling 2026-12-15: its jobs left JOBS while their slots stay in settings.yaml until the bridge-set wave
    (W4); build_scheduler schedules JOBS only (tests/test_focus_1215.py)."""
    from goldbot.config import DEFAULT_SETTINGS, Settings, load_yaml
    from goldbot.ops.jobs import JOBS
    from tests.test_focus_1215 import FOCUS_W1_JOBS
    configured = set(load_yaml(DEFAULT_SETTINGS)["scheduler"])
    assert configured == set(Settings.model_fields["scheduler"].annotation.model_fields)  # type: ignore[union-attr]
    assert set(JOBS) == configured - FOCUS_W1_JOBS
    for name in RETIRED_PHASE2:
        assert name not in configured and name not in JOBS


def test_a_server_settings_file_still_naming_a_retired_job_or_the_gap_section_loads_with_a_warning(tmp_path, caplog):
    from goldbot.config import DEFAULT_SETTINGS, settings_dict
    shipped = tmp_path / "settings.yaml"
    shipped.write_text(DEFAULT_SETTINGS.read_text())
    (tmp_path / "settings.local.yaml").write_text(
        "scheduler:\n" + "".join(f"  {n}: {{ kind: daily, at: \"01:00\" }}\n" for n in RETIRED_PHASE2)
        + "gaps:\n  founders_per_month: 2\n")
    from goldbot.config import Settings
    with caplog.at_level("WARNING", logger="goldbot.config"):
        s = Settings.model_validate(settings_dict(shipped))
    assert not set(RETIRED_PHASE2) & set(type(s.scheduler).model_fields)
    assert all(n in caplog.text for n in (*RETIRED_PHASE2, "gaps"))
