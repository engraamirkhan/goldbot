"""TIER1-CALENDAR-WEEKEND-CLOCK (findings register, trading-safety-reviewer): after a weekend restart the engine judged
the calendar on the last tick (Friday's close), so the Saturday 06:10 fetch looked "stamped in the future" and entries
were refused as calendar_unavailable all weekend. Pass rule: "a fetch stamped after the tick clock but NOT after the
wall clock is not in the future". Still fail closed: a fetch after the wall clock, or one over CALENDAR_MAX_AGE before
it, leaves the calendar unavailable. Replays (no live clock) keep judging on tick time, so no later fetch leaks in."""
from __future__ import annotations

from typing import Any

import pandas as pd

from goldbot.config import Tier2Blackout
from goldbot.data.econ_calendar import parse_ff_week
from goldbot.execution.broker import Tick
from goldbot.risk.windows import calendar_gap
from tests.test_entry_windows import _engine as _windows_engine
from tests.test_entry_windows import _week
from tests.test_tier1_calendar_fail_closed import TIER1, _shipped

FRI_CLOSE = pd.Timestamp("2026-12-18 21:59", tz="UTC")       # the last tick before the weekend
SAT_FETCH = pd.Timestamp("2026-12-19 06:10", tz="UTC")       # the daily calendar_archive run on Saturday
SUN_WALL = pd.Timestamp("2026-12-20 10:00", tz="UTC")        # the engine restarted on Sunday morning


def _events(fetched: pd.Timestamp) -> pd.DataFrame:
    return parse_ff_week(_week("2026-12-18"), fetched, TIER1)


# ------------------------------------------------------------------------------------------------ the rule
def test_a_saturday_fetch_is_not_future_stamped_against_a_friday_close_tick_clock_and_a_weekend_wall_clock() -> None:
    ev = _events(SAT_FETCH)
    assert calendar_gap(ev, FRI_CLOSE, now_wall=SUN_WALL) is None
    assert calendar_gap(ev, FRI_CLOSE, now_wall=pd.Timestamp("2026-12-19 12:00", tz="UTC")) is None


def test_without_a_wall_clock_a_fetch_after_the_tick_still_counts_as_future_stamped() -> None:
    """Replays and backtests pass no wall clock: a fetch after tick time is data from the future there."""
    assert calendar_gap(_events(SAT_FETCH), FRI_CLOSE) is not None


def test_a_fetch_stamped_after_the_wall_clock_leaves_the_calendar_unavailable() -> None:
    ev = _events(SUN_WALL + pd.Timedelta(minutes=1))
    assert calendar_gap(ev, FRI_CLOSE, now_wall=SUN_WALL) is not None


def test_a_fetch_over_seven_days_before_the_wall_clock_is_stale_even_when_recent_to_the_tick_clock() -> None:
    fetched = pd.Timestamp("2026-12-12 09:00", tz="UTC")       # 6.5 days before the tick, 8 days before the wall
    ev = _events(fetched)
    assert calendar_gap(ev, FRI_CLOSE) is None                  # the tick clock alone would call it fresh
    assert calendar_gap(ev, FRI_CLOSE, now_wall=SUN_WALL) is not None


def test_a_wall_clock_behind_the_tick_never_loosens_the_rule() -> None:
    """A host clock that lags the broker's tick: the later of the two clocks judges, so nothing turns fresh."""
    ev = _events(FRI_CLOSE + pd.Timedelta(minutes=1))
    assert calendar_gap(ev, FRI_CLOSE, now_wall=FRI_CLOSE - pd.Timedelta(hours=1)) is not None


# ------------------------------------------------------------------------------------------------ the engine
def _restarted(tmp_path: Any, *, live_clock: bool, fetched: pd.Timestamp = SAT_FETCH, wall: pd.Timestamp = SUN_WALL
               ) -> Any:
    """An engine (news blackout on, tier 2 on) refreshed on Friday's last tick with the wall clock at `wall`."""
    lim = _shipped("icm-probe").model_copy(update={"tier2": Tier2Blackout(enabled=True)})
    eng: Any
    eng, pb = _windows_engine(tmp_path, lim, live_clock=live_clock)
    eng.cfg = eng.cfg.model_copy(update={"news_blackout": True})
    eng.clock = lambda: wall
    eng.store.append("calendar_events", _events(fetched), source="forexfactory")
    tick = Tick(ts_utc=FRI_CLOSE, bid=2400.0, ask=2400.2)
    pb.on_tick(tick)
    eng._refresh_account(tick)
    return eng


def test_an_engine_restarted_on_the_weekend_judges_the_saturday_fetch_as_known(tmp_path) -> None:
    eng = _restarted(tmp_path, live_clock=True)
    assert not eng.state.tier1_calendar_unavailable, eng._tier1_fault
    assert not eng.state.calendar_unavailable, eng._unavailable_why


def test_an_engine_on_the_live_clock_still_refuses_a_fetch_stamped_after_the_wall_clock(tmp_path) -> None:
    eng = _restarted(tmp_path, live_clock=True, fetched=SUN_WALL + pd.Timedelta(hours=1))
    assert eng.state.tier1_calendar_unavailable and eng.state.calendar_unavailable
    assert "calendar_unavailable" in eng.gate.account_reasons(eng.state)


def test_a_replay_without_the_live_clock_still_refuses_a_fetch_after_its_tick(tmp_path) -> None:
    eng = _restarted(tmp_path, live_clock=False)
    assert eng.state.tier1_calendar_unavailable and eng.state.calendar_unavailable
