"""The gap rule counts only minutes the engine's bar table can hold (vantage-demo 2026-11-28..12-01: every 1h/4h close
refused, "old holes sum 244 > cap 240").

The engine builds its 1m bars on `weekend_lane.bar_table` (DEFAULT_SESSIONS, server clock Europe/Athens, on every
weekday account) but judged holes on its own session table (`eng.sessions`, the account's server clock: NY+7 on
vantage and IC Markets). In a US/EU DST-gap week the two disagree by an hour: the Athens table drops 22:00-23:02 UTC
(its break, 23:59-01:02 Athens) while the NY+7 table calls 22:02-23:02 open (its break is 20:59-22:02 UTC). The broker
traded that hour (state/ticks/vantage-demo/2026-10-27.parquet starts 10-26 22:00:00 UTC), but no minute in it can
ever be a bar: the live builder, the history fill and the release all drop it. So each gap-week weekday carried a
61-open-minute "hole" (20:58 plus 22:02-23:01) that no fill could fill, four of them (10-26..10-29) summed past the
old-hole cap, and every specialist close was journalled history_gap:1h/4h. A minute the bar table closes is not
missing data; a minute both tables call open still is.
"""
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd

from goldbot.data.calendar import DEFAULT_SESSIONS, SessionTable
from goldbot.engine import ConstantModel, Engine, EngineConfig, history
from goldbot.engine.history import open_gaps
from goldbot.execution.paper import PaperBroker
from goldbot.specialists import SPECIALISTS

NY7 = SessionTable(server_tz="NY+7")
LATE = pd.Timestamp("2026-11-30 16:00", tz="UTC")       # every gap-week day older than the 30-day fill floor
GAP_DAYS = ("2026-10-26", "2026-10-27", "2026-10-28", "2026-10-29")


def _engine(tmp_path: Path, **cfg: Any) -> Engine:
    spec = SPECIALISTS["session_open"](min_body_pct=0.0, asia_range_max_atr_d=99.0)
    return Engine(EngineConfig(account_id="vantage-demo", broker_name="vantage", approval_mode="auto",
                               server_tz="NY+7", state_dir=str(tmp_path), data_root=str(tmp_path / "data"), **cfg),
                  PaperBroker(equity=10_000), [spec], {"session_open": ConstantModel(p=0.65)})


def _broker_minutes(end: pd.Timestamp = LATE, *holes: tuple[pd.Timestamp, pd.Timestamp]) -> pd.DatetimeIndex:
    """The minutes the engine stored: the broker's trading minutes (its NY+7 break: no tick from 20:58 to 22:00 UTC
    in the gap week) as the bar table keeps them (DEFAULT_SESSIONS), less `holes`."""
    ts = pd.date_range(pd.Timestamp("2026-10-12", tz="UTC"), end, freq="min", inclusive="left")
    ts = ts[DEFAULT_SESSIONS.is_open(ts)]
    for d in GAP_DAYS:
        lo, hi = pd.Timestamp(f"{d} 20:58", tz="UTC"), pd.Timestamp(f"{d} 22:00", tz="UTC")
        ts = ts[(ts < lo) | (ts >= hi)]
    for lo, hi in holes:
        ts = ts[(ts < lo) | (ts >= hi)]
    return ts


def _refuse(eng: Engine, ts: pd.DatetimeIndex, close: pd.Timestamp, tf: str = "1h") -> list[dict] | None:
    gaps = history.window_gaps(eng, pd.DataFrame({"ts_utc": ts}))
    fr = SimpleNamespace(dec=pd.DataFrame({"ts_utc": [ts[0], ts[-1]]}))
    return history.refuse(eng, tf, fr, gaps, [], close)


def test_the_tables_disagree_in_the_gap_week():
    """The premise: 22:02-23:01 UTC on 10-26 is open on the NY+7 clock and closed on the Athens bar table."""
    m = pd.date_range("2026-10-26 22:02", "2026-10-26 23:02", freq="min", tz="UTC", inclusive="left")
    assert NY7.expected_open(m).all() and not DEFAULT_SESSIONS.is_open(m).any()


def test_open_gaps_without_the_bar_table_counts_the_unbuildable_hour():
    ts = _broker_minutes()
    gaps = open_gaps(ts, NY7, max_open_min=60)
    assert [(g.start.strftime("%m-%d %H:%M"), g.open_min) for g in gaps] == [
        (f"{d[5:]} 20:58", 61) for d in GAP_DAYS]


def test_open_gaps_ignores_minutes_the_bar_table_closes():
    assert open_gaps(_broker_minutes(), NY7, max_open_min=60, built_on=DEFAULT_SESSIONS) == []


def test_the_gap_week_no_longer_refuses_1h_or_4h_closes(tmp_path):
    """The incident: four 61-minute old holes (244 > cap 240) refused every 1h and 4h close from 11-28."""
    eng = _engine(tmp_path)
    ts = _broker_minutes()
    assert history.window_gaps(eng, pd.DataFrame({"ts_utc": ts})) == []
    assert _refuse(eng, ts, LATE, "1h") is None
    assert _refuse(eng, ts, LATE, "4h") is None
    assert eng.history.gaps == {}


def test_inside_the_fill_window_too_the_unbuildable_hour_is_not_a_hole(tmp_path):
    """Not an age rule: on 10-30 (the holes inside the fill window, no broker pull) the gap week is already whole."""
    end = pd.Timestamp("2026-10-30 12:00", tz="UTC")
    assert _refuse(_engine(tmp_path), _broker_minutes(end), end) is None


def test_a_real_hole_in_the_gap_week_both_tables_call_open_is_still_refused(tmp_path):
    """Fail closed: 90 minutes missing in the London session of the gap week is a hole whatever the clock."""
    eng = _engine(tmp_path)
    end = pd.Timestamp("2026-10-30 12:00", tz="UTC")
    hole = (pd.Timestamp("2026-10-28 13:00", tz="UTC"), pd.Timestamp("2026-10-28 14:30", tz="UTC"))
    assert _refuse(eng, _broker_minutes(end, hole), end) is not None
    assert eng.history.gaps["1h"]["open_min"] == 90


def test_the_hour_the_account_clock_calls_open_and_the_bar_table_closes_is_never_pulled(tmp_path):
    """The history fill asks the broker only for spans whose minutes could become bars: no span for the gap-week
    hour (the fill would drop every minute of it and pull again every REFILL_EVERY)."""
    eng = _engine(tmp_path)
    end = pd.Timestamp("2026-10-30 12:00", tz="UTC")
    eng.bars_1m = pd.DataFrame({"ts_utc": _broker_minutes(end)})
    eng.bars_1m["visible_at"] = eng.bars_1m["ts_utc"] + pd.Timedelta(minutes=1)
    eng.history.broker = SimpleNamespace()
    eng.history.cutover = pd.Timestamp("2026-10-12", tz="UTC")
    history.start_fill(eng, end - pd.Timedelta(minutes=1))
    assert eng.history.fill is None


# ------------------------------------------------------------------- non-gold books keep the old rule (review L2)
def _multi_book_engine(tmp_path: Path) -> Engine:
    from goldbot.engine.books import BookSpec
    spec = BookSpec(key="BTCUSD", symbol="BTCUSD", store_symbol="BTCUSD", magic_block=1, digits=2, point=0.01,
                    contract_size=1.0)
    return Engine(EngineConfig(account_id="vantage-demo", broker_name="vantage", mode="demo", server_tz="NY+7",
                               state_dir=str(tmp_path), data_root=str(tmp_path / "data"), instruments=(spec,)),
                  PaperBroker(equity=10_000), [], {})


def test_only_golds_book_narrows_by_the_bar_table(tmp_path):
    from goldbot.engine.books import using
    eng = _multi_book_engine(tmp_path)
    assert history.gap_bar_table(eng) is DEFAULT_SESSIONS
    with using(eng, eng.books["BTCUSD"]):
        assert history.gap_bar_table(eng) is None


def test_a_7_day_books_missing_weekend_is_still_refused(tmp_path):
    """A BTCUSD book on its broker's 24/7 hours (E3) holding only metals-hours minutes is missing its weekend: a
    hole, refused, never hidden by gold's bar table (which closes the weekend)."""
    from goldbot.engine.books import using
    eng = _multi_book_engine(tmp_path)
    end = pd.Timestamp("2026-11-09 12:00", tz="UTC")                      # Monday: a whole weekend in the window
    ts = pd.date_range(pd.Timestamp("2026-11-02", tz="UTC"), end, freq="min", inclusive="left")
    ts = ts[DEFAULT_SESSIONS.is_open(ts)]
    with using(eng, eng.books["BTCUSD"]):
        eng.sessions = SessionTable(always_open=True)
        gaps = history.window_gaps(eng, pd.DataFrame({"ts_utc": ts}))
        assert any(g.start.dayofweek >= 4 and g.open_min > 24 * 60 for g in gaps)
        assert _refuse(eng, ts, end) is not None
