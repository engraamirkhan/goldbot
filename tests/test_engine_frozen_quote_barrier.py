"""Trading-safety R1 (2026-12-02): a valid quote with a frozen stamp never delays a bar-count time exit.

Design rule (engine/downtime.py): "a base bar counts when any of its minutes is in `SessionTable.expected_open`", the
rule a trade's label counts its hold by. A decision bar closes only when a quote is stamped in the next bar, and
`bars_held` grows only at a processed close, so a feed that keeps serving one valid quote with a frozen stamp (a thin
Asia feed, a stuck terminal tick) closed no bar and the time exit waited for the next fresh tick; the dead-feed barrier
fires only after QUOTE_DEAD_S of invalid quotes. Every pass now also closes a trade by time once `bars_held` plus the
open bars since its last counted close (`downtime.open_bars`) reach `max_bars`, a bar counted at its close plus
BAR_CLOSE_GRACE_S, as the bar-close path counts it. It only moves an exit earlier; a normal feed exits at the same
close as before."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from goldbot.engine import Engine, EngineConfig
from goldbot.engine.runner import BAR_CLOSE_GRACE_S
from goldbot.execution.broker import Tick
from goldbot.execution.paper import PaperBroker
from goldbot.specialists import SPECIALISTS
from goldbot.telegram.approvals import ApprovalCenter, Proposal
from tests.test_engine_downtime_catch_up import _counted_trade, _engine, _feed

OWNER = 111
M15 = pd.Timedelta(minutes=15)
STEP = pd.Timedelta(seconds=1)                     # one engine pass a second on the host clock
GRACE = pd.Timedelta(seconds=BAR_CLOSE_GRACE_S)
OPEN_HOURS = pd.Timestamp("2025-03-05 11:46", tz="UTC")     # a Wednesday, inside the 11:45 bar
BEFORE_BREAK = pd.Timestamp("2025-03-05 21:16", tz="UTC")   # inside the 21:15 bar; the daily break is 21:59-23:02 UTC


def _tick(t: pd.Timestamp, bid: float = 2400.0) -> Tick:
    return Tick(ts_utc=t, bid=bid, ask=bid + 0.2)


class _Clock:
    def __init__(self, now: pd.Timestamp) -> None:
        self.now = now

    def __call__(self) -> pd.Timestamp:
        return self.now


def _live(tmp_path: Path, start: pd.Timestamp, max_bars: int) -> tuple[Engine, PaperBroker, _Clock, int]:
    """A live-clock engine holding one trade filled at `start` (inside `start`'s decision bar) with `max_bars`."""
    pb = PaperBroker(equity=10_000)
    pb.on_tick(_tick(start))
    eng = Engine(EngineConfig(account_id="icm-demo", broker_name="icm", state_dir=str(tmp_path), owner_user_id=OWNER,
                              live_clock=True), pb, [], {}, ApprovalCenter({OWNER}))
    clock = _Clock(start)
    eng.clock = clock
    prop = Proposal(proposal_id="icm-demo-r1-a", account_id="icm-demo", agent_id=SPECIALISTS["session_open"]().agent_id,
                    side=1, lots=0.1, entry=2400.2, stop=2390.0, target=2420.0, p=0.62, ev_r=0.2, spread_points=20,
                    top_features=[])
    eng._execute(prop, SPECIALISTS["session_open"](), 0.1, 2390.0, 2420.0, requested=2400.2)
    [pos] = pb.positions()
    tr = eng.open[pos.position_id]
    tr.max_bars, tr.entry_bar_ts, tr.opened_utc = max_bars, start, start
    return eng, pb, clock, pos.position_id


def _time_exit(eng: Engine, pid: int) -> bool:
    return any(d.get("action") == "time_exit" and d.get("position") == pid and d["ok"] for d in eng.decisions)


def _frozen(eng: Engine, pb: PaperBroker, clock: _Clock, pid: int, stamp: pd.Timestamp,
            until: pd.Timestamp) -> pd.Timestamp | None:
    """The same valid quote stamped `stamp`, one pass per STEP of the host clock from `stamp` to `until`; the host
    time of the pass that closed `pid` by time, or None."""
    t = _tick(stamp)
    while clock.now <= until:
        pb.on_tick(t)
        eng.on_tick(t)
        if _time_exit(eng, pid):
            return clock.now
        clock.now += STEP
    return None


def test_a_frozen_valid_quote_in_open_hours_closes_the_trade_by_time_at_its_bar_count(tmp_path):
    """75 minutes of one quote stamped 11:46: the 12:00 close is processed (the host clock passed it), then no bar
    closes. The label holds 4 bars from the 11:45 bar: the exit is due at 12:45 + grace, within one pass."""
    eng, pb, clock, pid = _live(tmp_path, OPEN_HOURS, max_bars=4)
    due = OPEN_HOURS.floor("15min") + 4 * M15 + GRACE
    at = _frozen(eng, pb, clock, pid, OPEN_HOURS, OPEN_HOURS + pd.Timedelta(minutes=75))
    assert at is not None, "the frozen quote never let the time exit fire"
    assert due <= at <= due + STEP
    assert pid not in eng.open and pid not in {p.position_id for p in pb.positions()}


def test_a_frozen_valid_quote_across_the_daily_break_never_counts_the_break_hour(tmp_path):
    """One quote stamped 21:16 until 23:30: the 21:15, 21:30 and 21:45 bars count (the 21:45 bar is open to 21:59),
    the four bars inside the break do not, the 23:00 bar does (the market reopens at 23:02): due at 23:15 + grace."""
    eng, pb, clock, pid = _live(tmp_path, BEFORE_BREAK, max_bars=4)
    due = pd.Timestamp("2025-03-05 23:15", tz="UTC") + GRACE
    at = _frozen(eng, pb, clock, pid, BEFORE_BREAK, pd.Timestamp("2025-03-05 23:30", tz="UTC"))
    assert at is not None, "the frozen quote never let the time exit fire"
    assert due <= at <= due + STEP


def test_a_frozen_valid_quote_never_closes_a_trade_before_its_bar_count(tmp_path):
    """max_bars 6 from the 11:45 bar is due at 13:15: 75 minutes of a frozen quote leave it open, and the barrier
    never writes `bars_held` (only a processed close does: the 12:00 one)."""
    eng, pb, clock, pid = _live(tmp_path, OPEN_HOURS, max_bars=6)
    assert _frozen(eng, pb, clock, pid, OPEN_HOURS, OPEN_HOURS + pd.Timedelta(minutes=75)) is None
    assert pid in eng.open and eng.open[pid].bars_held == 1


def test_a_normal_live_feed_still_exits_at_the_same_close_through_the_bar_close(tmp_path):
    """A fresh quote every minute: the trade is closed by the 12:45 close itself (`downtime.age`, no host-clock
    barrier row), on the first quote of the 12:45 bar, as before."""
    eng, pb, clock, pid = _live(tmp_path, OPEN_HOURS, max_bars=4)
    t = OPEN_HOURS
    closed_at = None
    while t <= OPEN_HOURS + pd.Timedelta(minutes=75):
        clock.now = t + pd.Timedelta(milliseconds=200)
        pb.on_tick(_tick(t))
        eng.on_tick(_tick(t))
        if _time_exit(eng, pid):
            closed_at = t
            break
        t += pd.Timedelta(minutes=1)
    assert closed_at == pd.Timestamp("2025-03-05 12:45", tz="UTC")
    [row] = [d for d in eng.decisions if d.get("action") == "time_exit" and d.get("position") == pid]
    assert "clock" not in row and eng.open == {}


def test_a_trade_the_downtime_made_overdue_closes_on_the_first_quote_after_the_restart(tmp_path):
    """3 of 9 bars counted, then 8 open closes missed while the engine was down: the hold ran out 2 bars before the
    restart. The time barrier closes it on the restart's first quote instead of waiting for its first close (backlog
    161's catch-up); earlier, never later."""
    pb, pid, last = _counted_trade(tmp_path)
    eng = _engine(tmp_path, pb)
    eng.open[pid].max_bars = 3 + 6
    _feed(eng, pb, last + 8 * M15, 1)
    assert pid not in eng.open and _time_exit(eng, pid)
    assert eng._last_tick is not None and eng._last_tick.ts_utc == last + 8 * M15


def test_a_trade_with_bars_held_but_no_counted_close_is_never_counted_twice_by_the_valid_pass_barrier(tmp_path):
    """A cold start: a trade filled at 10:00 with 1 of 4 bars held and no `bars_through` (adopted, or saved before the
    field); the engine's first quote is at 11:00. Counting from its entry bar would add the 10:00 hour's bars to the
    one already held and close it on that first quote; the valid pass leaves it to the bar closes (11:15, 11:30,
    11:45), so the time exit comes at 11:45, its count."""
    start = pd.Timestamp("2025-03-05 10:00", tz="UTC")
    eng, pb, clock, pid = _live(tmp_path, start, max_bars=4)
    eng.open[pid].bars_held = 1
    t = start + pd.Timedelta(hours=1)
    closed_at = None
    while t <= start + pd.Timedelta(hours=2):
        clock.now = t + pd.Timedelta(milliseconds=200)
        pb.on_tick(_tick(t))
        eng.on_tick(_tick(t))
        if _time_exit(eng, pid):
            closed_at = t
            break
        t += pd.Timedelta(minutes=1)
    assert closed_at == pd.Timestamp("2025-03-05 11:45", tz="UTC")
