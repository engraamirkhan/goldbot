"""Finding JOB-PRODUCES-NOTHING: "a job result says whether it produced anything, and health WARNs after a stated number
of days without output, with a list of jobs allowed to be idle and why" (goldbot/ops/job_output.py). BRAIN holds the
results the brain's scheduler recorded on 2026-12-31 and 2027-01-01, with every MT5 box reclaimed."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.config import ROOT, load_settings
from goldbot.data import broker_capture as BC
from goldbot.data.store import Store
from goldbot.db import Database
from goldbot.ops import job_output as JO
from goldbot.ops import reclaim
from goldbot.ops.checks.services import check_scheduler
from goldbot.ops.health import AccountRef, Check
from goldbot.ops.jobs import JOBS, RECLAIMED_SKIP, JobContext
from goldbot.ops.scheduler import JobState, Schedule, Scheduler
from goldbot.research.model_registry import ModelRegistry
from goldbot.research.population import Population
from goldbot.research.registry import TrialRegistry
from tests.test_broker_ledger import ACC
from tests.test_health import make_ctx

T = pd.Timestamp("2026-12-14 23:20", tz="UTC")           # a Monday
GONE = {"skipped": f"{RECLAIMED_SKIP} (BridgeUnavailable)"}
ACCOUNTS = ("icm-demo", "icm-probe", "vantage-demo")
NO_BOX: dict[str, Any] = dict.fromkeys(ACCOUNTS, GONE)
OFF = {"status": "off", "for_day": "2027-01-01", "written": False}
BRAIN: dict[str, tuple[dict[str, Any], str, str]] = {
    "arm_lifecycle": ({"arms": 6, "hold": 6, "retire": 0}, "produced", ""),
    "backup": ({"snapshot": "5283", "files": 9718}, "produced", ""),
    "broker_ledger": (NO_BOX, "idle", "reclaimed"),
    "broker_m1_copy": ({"rows": 19214, "months": ["2026-12"], "capture_ok": False,
                        "capture": "icm-demo 2026-12-31: 0 of 1380 broker minutes (< 60%: capture missed)"},
                       "nothing", "0 of 1380 broker minutes"),
    "calendar_archive": ({"events": 38, "events_current": 9}, "produced", ""),
    "calendar_archive_sunday": ({"events": 37, "events_current": 37}, "produced", ""),
    "cost_refresh_check": ({"window": {}, "v3": {"version": "a", "not_applicable": "not applicable, no kept consumer"},
                            "v1": {"version": "b", "skipped": "no exploration fill in the window"}, "latched": {},
                            "due": []}, "idle", "no exploration fill"),
    "daily_review": ({"day": "2026-12-31", "volume": 0}, "produced", ""),
    "drift_watch": ({"agents": 0, "self_retrain": 21, "halted": [], "errors": {}}, "produced", ""),
    "feed_reconcile": (NO_BOX, "idle", "reclaimed"),
    "findings_check": ({"findings": 190}, "produced", ""),
    "har_days": (OFF, "idle", "enabled is false"),
    "har_days_retry": (OFF, "idle", "enabled is false"),
    "journal_compact": ({"partitions": 22, "deferred": 0}, "produced", ""),
    "limits_job": ({}, "idle", "no account is adaptive"),
    "loop_check": ({"status": "ok", "reason": "feedback_loop"}, "produced", ""),
    "monthly_review": ({"month": "2026-12", "status": "flagged", "error": None}, "produced", ""),
    "news_coverage": ({"rows": 800, "rows_last_day": 6}, "produced", ""),
    "nightly_costs": ({**{a: {"ticks": 2_000_000, "ticks_last_day": 0} for a in ACCOUNTS},
                       "exploration": {"stamped": 0}}, "nothing", "ticks_last_day 0"),
    "registry_outbox": ({"outbox": "empty"}, "idle", "outbox is empty"),
    "restore_drill": ({"files": 9710, "snapshot": "s"}, "produced", ""),
    "saturday_retrain": ({"bars_synced": {"1m": 7824506}, "newest_bar_utc": "2026-12-24T18:43:00+00:00",
                           "newest_bar_before_utc": "2026-12-18T21:59:00+00:00"}, "produced", ""),
    "swap_reconcile": ({"reconciled": 0, "outside": []}, "idle", "no closed weekend crypto hold"),
    "tick_record": ({"skipped": "market open at 2026-12-31T21:10:12+00:00: runs only in the daily break or at the "
                                "weekend"}, "nothing", "market open"),
    "tick_record_winter": (NO_BOX, "idle", "reclaimed"),
}


def _out(job: str, result: dict[str, Any] | None, slot: pd.Timestamp = T) -> JO.Output:
    out = JO.read(job, result, slot)
    assert out is not None
    return out


def test_every_scheduled_job_says_what_its_output_is_and_no_rule_outlives_its_job():
    """A new job cannot be scheduled without one; a retired job's rule goes with it."""
    assert set(JO.RULES) == set(JOBS) == set(BRAIN)
    assert all(r.days >= 3 and (r.other_slot is None or JO.RULES[r.other_slot].other_slot == j)
               for j, r in JO.RULES.items())


@pytest.mark.parametrize("job", sorted(BRAIN))
def test_the_brains_results_of_2027_01_01_are_told_apart(job):
    result, state, why = BRAIN[job]
    out = _out(job, result)
    assert (out.state, why in out.why) == (state, True)


@pytest.mark.parametrize("result", [None, {}, {"no_file": True}, {"status": "stale"}, {"skipped": "no_file"},
                                    {"skipped": "a reason nobody reviewed"}, {"skipped": None}])
def test_an_unknown_answer_is_never_taken_for_output_or_for_a_reviewed_idle(result):
    for job in sorted(JO.RULES):
        if job == "limits_job" and not result or job == "loop_check" and "status" in (result or {}):
            continue                                       # {} is its "no adaptive account"; any status is its verdict
        assert _out(job, result).state == "nothing", job


@pytest.mark.parametrize("phrase", [*JO.IDLE_SKIPS, JO.WEEKEND_DECISION])
def test_every_reviewed_idle_reason_is_still_what_a_job_writes(phrase):
    """A reason reworded in the job would silently turn a legitimate idle into a warning."""
    src = [p for p in (ROOT / "goldbot" / "ops").rglob("*.py") if p.name != "job_output.py"]
    assert any(phrase in p.read_text() for p in src), phrase


def test_an_account_that_works_never_hides_one_that_does_not():
    good = {"broker_minutes": 1380}
    out = _out("feed_reconcile", {"icm-demo": good, "vantage-demo": {"skipped": "no read-only broker connection"}})
    assert out.state == "nothing" and out.accounts == ("vantage-demo",)
    assert _out("feed_reconcile", {"icm-demo": good, "vantage-demo": GONE}).state == "produced"
    assert _out("feed_reconcile", {"icm-demo": {"broker_minutes": 0}}).accounts == ("icm-demo",)


@pytest.mark.parametrize(("row", "state"), [
    ({"written": ["2026-12-11"], "behind": 0}, "produced"), ({"written": [], "behind": 0}, "idle"),
    ({"written": [], "behind": 2, "deferred": "budget"}, "nothing"),
    ({"skipped": "always open: recorded by its engine (store ticks and bars_1m_live)"}, "idle"),
    ({"skipped": "job budget of 600 s spent: pulled by a later run"}, "nothing")])
def test_a_tick_pull_with_days_left_to_write_is_not_idle(row, state):
    other = {"icm-demo:US500": {"skipped": "another instrument: pulled only at the weekend"}}
    assert _out("tick_record", {"icm-demo": row, **other}).state == state


def test_a_trading_days_job_on_a_closed_day_is_idle_but_an_open_day_without_data_is_not():
    empty = {"icm-demo": {"broker_minutes": 0}}
    assert _out("feed_reconcile", empty, pd.Timestamp("2026-12-25 23:20", tz="UTC")).state == "idle"
    assert _out("feed_reconcile", empty, T).state == "nothing"


# ------------------------------------------------------------------------------------------------ the scheduler's mark
def _sched(tmp_path: Path, results: list[Any], name: str = "registry_outbox") -> tuple[Scheduler, dict[str, pd.Timestamp]]:
    clock = {"t": pd.Timestamp("2026-12-14 10:00", tz="UTC")}
    it = iter(results)

    def fn(_slot: pd.Timestamp) -> Any:
        r = next(it)
        if isinstance(r, Exception):
            raise r
        return r
    s = Scheduler(tmp_path / "scheduler.json", clock=lambda: clock["t"])
    s.add(name, Schedule(kind="daily", at="10:20"), fn)
    return s, clock


def _run(s: Scheduler, clock: dict[str, pd.Timestamp], days: int) -> None:
    for _ in range(days):
        clock["t"] = clock["t"].normalize() + pd.Timedelta(hours=10, minutes=21)
        s.run_pending()
        clock["t"] += pd.Timedelta(days=1)


def _job_line(tmp_path: Path, now: pd.Timestamp, name: str = "registry_outbox", **kw: Any) -> Check:
    return next(c for c in check_scheduler(make_ctx(tmp_path, now=now, **kw)) if c.name == f"job:{name}")


def test_a_job_that_runs_ok_and_produces_nothing_warns_after_its_declared_days_and_recovers_on_output(tmp_path):
    nothing = {"outbox": "cant_check"}
    s, clock = _sched(tmp_path, [nothing, nothing, RuntimeError("x"), nothing, {"outbox": "cleared"}])
    _run(s, clock, 2)
    early = _job_line(tmp_path, clock["t"])
    assert early.status == "ok" and "no output since 2026-12-14 10:21 UTC" in early.reason
    _run(s, clock, 1)                                                       # a failed run does not end the stretch
    _run(s, clock, 1)
    late = _job_line(tmp_path, clock["t"])
    assert late.status == "warn" and "produced nothing since 2026-12-14 10:21 UTC (limit 3 days)" in late.reason
    assert s.state["registry_outbox"].last_ok is True                       # the run itself is never failed by its mark
    _run(s, clock, 1)
    assert _job_line(tmp_path, clock["t"]).status == "ok"


def test_the_stretch_survives_a_restart_and_a_failed_run_and_an_older_release_reads_the_row(tmp_path):
    nothing = {"outbox": "cant_check"}
    s, clock = _sched(tmp_path, [nothing, RuntimeError("x")])
    _run(s, clock, 2)
    assert _job_line(tmp_path, clock["t"]).status == "fail"
    again, _ = _sched(tmp_path, [nothing, nothing])
    again.clock = s.clock
    _run(again, clock, 2)
    mark = again.state["registry_outbox"].output
    assert mark is not None and mark.since == pd.Timestamp("2026-12-14 10:21", tz="UTC")
    assert _job_line(tmp_path, clock["t"]).status == "warn"
    assert JobState.model_validate({"last_ok": True}).output is None        # a row from before the marks: not judged


def test_a_rule_that_cannot_read_a_result_says_nothing_was_produced_and_never_stops_the_job(tmp_path, monkeypatch):
    def boom(_r: Any) -> JO.Output:
        raise KeyError("shape")
    monkeypatch.setitem(JO.RULES, "registry_outbox", JO.OutputRule(read=boom, days=3))
    s, clock = _sched(tmp_path, [{"outbox": "empty"}])
    _run(s, clock, 1)
    st = s.state["registry_outbox"]
    assert st.last_ok is True and st.output is not None and "not understood (KeyError)" in st.output.why


def test_a_verdict_that_raises_never_leaves_a_finished_run_unrecorded(tmp_path, monkeypatch):
    def boom(*_a: Any) -> None:
        raise RuntimeError("judge")
    monkeypatch.setattr(JO, "judge", boom)
    s, clock = _sched(tmp_path, [{"outbox": "cleared"}])
    _run(s, clock, 1)
    st = s.state["registry_outbox"]
    assert (st.last_ok, st.runs, st.last_result) == (True, 1, {"outbox": "cleared"}) and st.last_finished is not None


OFF_DAY = pd.Timestamp("2026-12-19 23:20", tz="UTC")     # a Saturday
NO_MINUTES = {"icm-demo": {"broker_minutes": 0}}


@pytest.mark.parametrize(("job", "nothing", "done"), [
    ("registry_outbox", {"outbox": "cant_check"}, {"outbox": "empty"}),
    ("journal_compact", {"partitions": 0, "deferred": 3}, {"partitions": 0, "deferred": 0}),
    ("tick_record", {"icm-demo": {"written": [], "behind": 2}}, {"icm-demo": {"written": [], "behind": 0}}),
    ("monthly_review", {"month": "2026-12", "error": "x"}, {"skipped": "no review due (the month is past)"}),
    ("har_days", {"status": "x"}, OFF)])
def test_an_idle_run_that_found_nothing_left_to_do_ends_the_stretch(job, nothing, done):
    """Waiting, 30 days with nothing to do, waiting again: a new stretch, never an instant warning."""
    mark = JO.judge(job, nothing, None, T, T)
    assert mark is not None and mark.since == T
    for i in range(1, 31):
        mark = JO.judge(job, done, mark, T + pd.Timedelta(days=i), T)
    assert mark is not None and (mark.state, mark.since) == ("idle", None)
    at = T + pd.Timedelta(days=31)
    mark = JO.judge(job, nothing, mark, at, T)
    assert mark is not None and mark.since == at
    line = JO.line(job, _doc(**{job: mark}), at + pd.Timedelta(hours=1))
    assert line is not None and not line[0]


@pytest.mark.parametrize(("job", "nothing", "blocked", "slot"), [
    ("feed_reconcile", NO_MINUTES, {"icm-demo": GONE}, T), ("feed_reconcile", NO_MINUTES, NO_MINUTES, OFF_DAY),
    ("tick_record", {"a": {"written": [], "behind": 2}}, {"a": {"written": [], "behind": 0}, "b": GONE}, T),
    ("limits_job", {"a": {"error": "x"}}, {"skipped": f"2026-12-19 {JO.WEEKEND_DECISION}"}, T)])
def test_an_idle_run_that_could_not_have_produced_keeps_the_stretch(job, nothing, blocked, slot):
    """A closed market or a missing box says nothing about the fault that began the stretch."""
    mark = JO.judge(job, blocked, JO.judge(job, nothing, None, T, T), T + pd.Timedelta(days=1), slot)
    assert mark is not None and (mark.state, mark.since) == ("idle", T)


# ------------------------------------------------------------------------------------------------ the jobs' own results
def _job_ctx(tmp_path: Path, **kw: Any) -> JobContext:
    with Database.open(tmp_path, "aux").write():             # what every running install has
        pass
    return JobContext(settings=load_settings(), store=Store(tmp_path / "data"), state_dir=tmp_path,
                      models=ModelRegistry(tmp_path / "models"), trials=TrialRegistry(tmp_path / "trials.jsonl"),
                      accounts=[ACC], population=Population(tmp_path / "population.json"), **kw)


def _real(job: str, ctx: JobContext, slot: pd.Timestamp = T) -> JO.Output:
    return _out(job, JOBS[job](ctx, slot), slot)


def test_the_real_broker_copy_has_output_only_when_the_session_day_was_captured(tmp_path, monkeypatch):
    monkeypatch.setattr(BC, "RAW_DIR", tmp_path / "raw")
    ctx, slot = _job_ctx(tmp_path), pd.Timestamp("2026-11-25 23:55", tz="UTC")
    lo, hi = BC.session_bounds(slot.date())
    minutes = pd.DataFrame({"ts_utc": pd.date_range(lo, hi, freq="min", inclusive="left"), "bid_close": 2000.0})
    ctx.store.append("bars_1m_broker", minutes.head(10), source=BC.REFERENCE_ACCOUNT, symbol="XAUUSD")
    missed = _real("broker_m1_copy", ctx, slot)
    assert missed.state == "nothing" and missed.accounts == (BC.REFERENCE_ACCOUNT,) and "capture missed" in missed.why
    ctx.store.append("bars_1m_broker", minutes, source=BC.REFERENCE_ACCOUNT, symbol="XAUUSD")
    assert _real("broker_m1_copy", ctx, slot).state == "produced"


def test_a_dead_news_collector_has_no_output_however_much_history_it_stored(tmp_path):
    ctx = _job_ctx(tmp_path)
    rec = pd.date_range(T - pd.Timedelta(days=9), T - pd.Timedelta(hours=2), freq="6h")
    ctx.store.append("news", pd.DataFrame({
        "item_id": [f"i{k}" for k in range(len(rec))], "ts_utc": rec - pd.Timedelta(minutes=5), "received_utc": rec,
        "written_utc": rec, "title": "gold", "summary": "", "link": "", "scored": False, "relevance": float("nan")}),
        source="rss")
    assert _real("news_coverage", ctx).state == "produced"
    later = T + pd.Timedelta(days=2)
    dead = JOBS["news_coverage"](ctx, later)
    assert dead["rows"] == len(rec) and _out("news_coverage", dead, later).state == "nothing"


def test_the_weekly_sync_of_the_same_bar_file_twice_has_output_once(tmp_path):
    from goldbot.data.release import load_into_store
    f = tmp_path / "xauusd_1m_dukascopy_2024.parquet"

    def save(days: int) -> None:
        ts = pd.date_range("2024-03-04", periods=1440 * days, freq="min", tz="UTC")
        pd.DataFrame({"ts_utc": ts, **{f"{s}_{k}": p for s, p in (("bid", 2000.0), ("ask", 2000.3))
                                       for k in ("open", "high", "low", "close")},
                      "spread_mean": 0.3, "spread_max": 0.4, "volume": 1.0, "tick_count": 10}).to_parquet(f)
    ctx = _job_ctx(tmp_path, sync_bars=lambda store: load_into_store(store, [f]))
    save(1)
    assert _real("saturday_retrain", ctx).state == "produced"
    again = JOBS["saturday_retrain"](ctx, T)
    assert again["bars_synced"]["1m"] > 0 and _out("saturday_retrain", again).state == "nothing"
    save(2)
    assert _real("saturday_retrain", ctx).state == "produced"

    def down(_s: Store) -> dict[str, int]:
        raise OSError("no network")
    assert "no network" in _real("saturday_retrain", _job_ctx(tmp_path, sync_bars=down)).why


def test_the_cost_tables_have_no_output_once_the_newest_day_has_no_tick(tmp_path):
    ctx = _job_ctx(tmp_path)
    ts = pd.date_range(T - pd.Timedelta(hours=20), T - pd.Timedelta(hours=2), freq="1min")
    ctx.store.append("ticks", pd.DataFrame({"ts_utc": ts, "bid": 2400.0, "ask": 2400.2}), source=ACC.account_id,
                     symbol=ACC.symbol)
    assert _real("nightly_costs", ctx).state == "produced"
    later = T + pd.Timedelta(days=2)
    lost = JOBS["nightly_costs"](ctx, later)
    assert lost[ACC.account_id]["ticks"] == len(ts) and _out("nightly_costs", lost, later).state == "nothing"


def test_a_calendar_feed_stuck_on_an_old_week_has_no_output(tmp_path):
    feed = json.dumps([{"title": "CPI m/m", "country": "USD", "date": "2026-12-15T08:30:00-05:00", "impact": "High",
                        "forecast": "", "previous": ""}])
    ctx = _job_ctx(tmp_path, fetch_calendar=lambda: feed)
    for job in ("calendar_archive", "calendar_archive_sunday"):
        assert _real(job, ctx).state == "produced"
        assert _real(job, ctx, T + pd.Timedelta(days=7)).state == "nothing"


def test_a_host_first_started_after_the_review_window_is_idle_not_failing(tmp_path):
    assert _real("monthly_review", _job_ctx(tmp_path), pd.Timestamp("2026-12-20 06:30", tz="UTC")).state == "idle"


@pytest.mark.parametrize(("job", "state"), [
    ("journal_compact", "idle"), ("swap_reconcile", "idle"), ("limits_job", "idle"), ("har_days", "idle"),
    ("har_days_retry", "idle"), ("arm_lifecycle", "idle"), ("daily_review", "idle"), ("registry_outbox", "nothing"),
    ("feed_reconcile", "nothing"), ("broker_ledger", "nothing"), ("cost_refresh_check", "idle"),
    ("drift_watch", "idle"), ("tick_record", "nothing"), ("tick_record_winter", "nothing")])
def test_the_real_jobs_on_an_empty_install_are_read_as_their_rule_says(tmp_path, job, state):
    """Nothing traded, no broker connection: each job's own answer, not a copied one."""
    out = _real(job, _job_ctx(tmp_path, clock=lambda: T))
    assert out.state == state and "not understood" not in out.why, out


# ------------------------------------------------------------------------------------------------ health
def _doc(**marks: JO.OutputMark | None) -> dict[str, Any]:
    return {n: {"last_ok": True, "output": m.model_dump(mode="json") if m is not None else None} for n, m in marks.items()}


def _nights(results: dict[str, dict[str, Any]], n: int = 40) -> tuple[dict[str, Any], pd.Timestamp]:
    """The scheduler status after `n` nights of the same results."""
    marks: dict[str, JO.OutputMark | None] = dict.fromkeys(results)
    for i in range(n):
        at = T + pd.Timedelta(days=i)
        marks = {j: JO.judge(j, r, marks[j], at, at) for j, r in results.items()}
    return _doc(**marks), T + pd.Timedelta(days=n)


def test_forty_nights_like_the_brains_of_2027_01_01_raise_no_warning_and_every_idle_job_says_why():
    jobs, now = _nights({j: r for j, (r, _, _) in BRAIN.items()})
    lines = {j: JO.line(j, jobs, now, reclaimed=ACCOUNTS) for j in jobs}
    assert {j for j, x in lines.items() if x is not None and x[0]} == set()
    said = {j: x[1] for j, x in lines.items() if x is not None}
    assert said["broker_m1_copy"] == "idle: no broker box for icm-demo (reclaimed)"
    assert said["nightly_costs"] == "idle: no broker box for icm-demo, icm-probe, vantage-demo (reclaimed)"
    assert said["tick_record"].startswith("idle: tick_record_winter does this work")
    assert set(said) == {j for j, (_, state, _) in BRAIN.items() if state != "produced"}


def test_once_the_cost_window_has_no_tick_left_the_reclaimed_boxes_still_excuse_the_cost_tables():
    jobs, now = _nights({"nightly_costs": {a: {"ticks": 0, "ticks_last_day": 0} for a in ACCOUNTS}})
    assert JO.line("nightly_costs", jobs, now, reclaimed=ACCOUNTS) == \
        (False, "idle: no broker box for icm-demo, icm-probe, vantage-demo (reclaimed)")
    overdue = JO.line("nightly_costs", jobs, now, reclaimed=ACCOUNTS[:2])    # one box answers: its zero is a fault
    assert overdue is not None and overdue[0]


def test_two_slots_that_both_find_the_market_open_excuse_each_other_no_longer():
    """Each slot says the other one works: when both say it for days, no tick is recorded at all."""
    result = BRAIN["tick_record"][0]
    jobs, now = _nights({"tick_record": result, "tick_record_winter": result}, n=4)
    for j in jobs:
        line = JO.line(j, jobs, now)
        assert line is not None and line[0], j


@pytest.mark.parametrize("answers", [False, True])
def test_health_reads_a_missed_capture_as_idle_only_while_the_box_is_really_gone(tmp_path, answers):
    s, clock = _sched(tmp_path, [BRAIN["broker_m1_copy"][0]] * 6, "broker_m1_copy")
    _run(s, clock, 6)
    reclaim.mark(tmp_path, "icm-demo", "provider-terminated", now=T)
    c = _job_line(tmp_path, clock["t"], "broker_m1_copy", accounts=[AccountRef(account_id="icm-demo")],
                  get_secret=lambda k: "http://127.0.0.1:1", bridge_probe=lambda url: None if answers else "down")
    assert c.status == ("warn" if answers else "ok")
    assert ("produced nothing" if answers else "no broker box for icm-demo") in c.reason
