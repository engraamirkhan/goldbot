"""EXIT-SKIPPED-ON-FAILED-READ (trading-safety review 2026-12-27): "a failed account, position or frame read never delays
an exit, and a raising stop move is never a success". Exits are never gated; a pass that raised decides no entry."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.engine import bar_close, below_floor, exit_guard, exploration, policy_exits, weekend_lane
from goldbot.engine.frames import Frame
from goldbot.execution.broker import OrderResult
from goldbot.execution.paper import PaperBroker
from goldbot.labels.exit_policy import ExitPolicy
from goldbot.risk.gate import Stage
from tests.test_kill_switch_everything import OWN_MAGIC, T0, _crash, _engine, _open, _tick

HOUR = T0.floor("h") + pd.Timedelta(hours=1)
TRAIL = ExitPolicy(trail_atr=1.0, trail_after_atr=0.0)
FLAT = ExitPolicy(flat_before_min=60)


def _at(minutes: float) -> pd.Timestamp:
    return HOUR + pd.Timedelta(minutes=minutes)


def _raise(*a: Any, **k: Any) -> Any:
    raise ConnectionError("bridge")


def _note(seen: list[Any], x: Any, answer: Any) -> Any:
    seen.append(x)
    return answer


def _bars(close: pd.Timestamp, tf: str, high: float = 2404.0) -> Frame:
    """Completed bars of `tf`, the last one closing at or before `close`, each with the same high."""
    step = pd.Timedelta(tf.replace("m", "min").replace("d", "D"))
    seen = pd.DatetimeIndex([close.floor(step) - i * step for i in range(150)][::-1])
    dec = pd.DataFrame({"ts_utc": seen - step, "visible_at": seen, "bid_high": high, "ask_low": high - 20})
    return Frame(dec=dec, m=dec, atr=pd.Series(np.ones(len(dec))), features=lambda: pd.DataFrame())


class Rig:
    """An engine holding two of its own longs from 2400, whose bar closes run the engine's own code on made-up bars; `bad`
    names the reads that raise."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pb = PaperBroker(equity=10_000)
        self.pb.on_tick(_tick(T0))
        self.eng = eng = _engine(tmp_path, self.pb)
        self.a, self.b = (_open(self.pb, f"p{i}", OWN_MAGIC, lots=0.02) for i in range(2))
        eng.on_tick(_tick(T0))
        self.bad: set[str] = set()
        for tr in eng.open.values():
            tr.max_bars, tr.agent_id, tr.opened_utc, tr.entry, tr.atr_usd = 10_000, "trend_1h", T0, 2400.0, 1.0
        minutes = pd.DatetimeIndex([_at(-400 + i) for i in range(400)])
        monkeypatch.setattr(eng, "_rebuild_bars", lambda *a, **k: None)
        eng.bars_1m = pd.DataFrame({"ts_utc": minutes, "visible_at": minutes + pd.Timedelta(minutes=1)})
        monkeypatch.setattr(bar_close.history, "window_gaps", lambda *a: [])
        monkeypatch.setattr(eng, "_frame", self.frame)
        account, positions = self.pb.account, self.pb.positions
        monkeypatch.setattr(self.pb, "account", lambda: _raise() if "account" in self.bad else account())
        monkeypatch.setattr(self.pb, "positions", lambda *a, **k: _raise() if "positions" in self.bad
                            else positions(*a, **k))

    def frame(self, complete: Any, tf: str, close: pd.Timestamp) -> Frame:
        if tf in self.bad:
            raise ValueError(tf)
        return _bars(close, tf)

    def close(self, minutes: float) -> None:
        """The bar close at `minutes` after the hour, its error taken as the run loop takes it."""
        t = _tick(_at(minutes), 2405.0)
        self.pb.on_tick(t)
        self.eng._last_tick = t
        try:
            self.eng.on_bar_close(_at(minutes), t)
        except Exception as exc:        # noqa: BLE001
            self.eng.note_tick_error(exc)
            return exit_guard.pass_done(self.eng)
        exit_guard.pass_done(self.eng)
        if not self.eng._error_awaits_tick:             # a whole clean bar after the error, as the tick clock tells it
            self.eng._error_tick_ts = _at(minutes - 60)
            exit_guard.end_block(self.eng, _at(minutes))
        self.eng._error_awaits_tick = False

    def policy(self, pid: int, policy: ExitPolicy, tf: str = "1h", flat_at: pd.Timestamp | None = None) -> None:
        tr = self.eng.open[pid]
        tr.policy, tr.timeframe, tr.flat_at = policy, tf, flat_at

    @property
    def held(self) -> set[int]:
        return {p.position_id for p in self.pb.positions()}

    @property
    def blocked(self) -> bool:
        return "tick_error" in self.eng.gate.account_reasons(self.eng.state)

    def steps(self, pid: int) -> dict[str, str]:
        rows = exit_guard.published(self.eng).get("exit_faults", [])
        return next((r["steps"] for r in rows if r["position"] == pid), {})


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(tmp_path, monkeypatch)


# ------------------------------------------------------------------------------- (a) the account read raises
def test_the_time_barrier_and_the_pyramid_stops_run_on_a_pass_whose_account_read_raises(rig, monkeypatch) -> None:
    rig.bad.add("account")
    ran: list[str] = []
    monkeypatch.setattr(bar_close.exploration, "_pyramid", lambda *a: ran.append("pyramid"))
    monkeypatch.setattr("goldbot.engine.books.exploration_pass", lambda *a: ran.append("entries"))
    rig.eng.exploration = object()
    monkeypatch.setattr(exploration, "exits", lambda *a: None)
    monkeypatch.setattr(rig.eng, "_write_state", lambda *a, **k: None)
    tr = rig.eng.open[rig.a]
    tr.max_bars, tr.bars_held, tr.bars_through = 1, 0, None
    tr.opened_utc = tr.entry_bar_ts = T0.floor("h") - pd.Timedelta(minutes=30)
    rig.eng._last_state_write = None
    with pytest.raises(ConnectionError):
        rig.eng.on_tick(_tick(T0 + pd.Timedelta(minutes=1)))
    assert ran == ["pyramid"] and rig.held == {rig.b}


def test_a_bar_close_whose_account_read_raises_still_runs_the_policies_and_the_blackout_closes(rig, monkeypatch) -> None:
    rig.bad.add("account")
    rig.policy(rig.a, FLAT, flat_at=_at(0))
    rescored: list[int] = []
    rig.eng.cfg = rig.eng.cfg.model_copy(update={"news_blackout": True})
    ev = {"title": "US CPI", "kind": "tier1"}

    def in_force(*a: Any) -> dict:          # the event starts now: only this read can know it
        rig.eng._blackout_event = ev
        return ev
    monkeypatch.setattr(rig.eng, "_blackout", in_force)
    monkeypatch.setattr(bar_close.exploration, "trail", lambda *a: None)
    monkeypatch.setattr("goldbot.engine.blackout.rescore", lambda eng, pid, *a: rescored.append(pid))
    rig.close(0)
    assert rig.held == {rig.b} and rescored == [rig.b] and rig.blocked


FRIDAY = pd.Timestamp("2025-03-07 21:50", tz="UTC")


@pytest.mark.parametrize("read", ["account", "session table"])
def test_the_friday_rule_runs_when_the_refresh_raises_and_only_once(rig, monkeypatch, read) -> None:
    calls: list[Any] = []
    monkeypatch.setattr("goldbot.engine.runner.server_wall", lambda now, tz: (pd.Timestamp("2025-03-07 23:50"), 0))
    monkeypatch.setattr(rig.eng, "_weekend_rule", lambda t: _note(calls, t, True))
    if read == "account":
        rig.bad.add("account")
    else:
        monkeypatch.setattr(rig.eng, "_probe_clock", _raise)
    with pytest.raises(ConnectionError):
        rig.eng._refresh_account(_tick(FRIDAY))
    assert len(calls) == 1 and rig.eng.state.weekend
    monkeypatch.undo()


def test_an_error_after_the_account_read_never_skips_the_drawdown_trip(rig, monkeypatch) -> None:
    eng = rig.eng
    for pid in (rig.a, rig.b):
        assert rig.pb.close(pid).ok
    eng.open.clear()
    eng._refresh_account(_tick(T0))
    _open(rig.pb, "big", OWN_MAGIC, lots=1.0)
    monkeypatch.setattr(eng, "_drift", _raise)
    with pytest.raises(ConnectionError):
        eng._refresh_account(_crash(rig.pb))
    assert eng.state.stage == Stage.HALTED and not rig.held


def test_no_stage_is_judged_on_an_account_that_was_not_read(rig) -> None:
    rig.eng.state.equity = 1.0                          # a figure of an earlier read
    rig.bad.add("account")
    with pytest.raises(ConnectionError):
        rig.eng._refresh_account(_tick(T0))
    assert rig.eng.state.stage != Stage.HALTED and rig.held == {rig.a, rig.b}


def test_a_halted_book_is_closed_again_although_the_account_cannot_be_read(rig) -> None:
    rig.eng.state.stage = Stage.HALTED
    rig.bad.add("account")
    with pytest.raises(ConnectionError):
        rig.eng._refresh_account(_tick(T0))
    assert not rig.held


# ------------------------------------------------------------------------- (b) a policy round that did not run
@pytest.mark.parametrize("lost", ["positions", "1h"])
def test_a_policy_round_that_did_not_run_is_retried_at_the_next_base_close_with_entries_blocked(rig, lost) -> None:
    rig.policy(rig.a, TRAIL)
    rig.bad.add(lost)
    rig.close(0)
    assert rig.blocked and "exit policy" in rig.steps(rig.a) and rig.eng.open[rig.a].sl == 2300.0
    rig.close(15)
    assert rig.blocked and "exit policy" in rig.steps(rig.a)
    rig.bad.clear()
    rig.close(30)
    assert rig.eng.open[rig.a].sl == 2403.0 and _stops(rig)[rig.a] == 2403.0
    assert not rig.steps(rig.a)
    rig.close(45)                                   # and a whole clean bar, as after any tick error
    assert not rig.blocked


def test_a_retry_between_two_closes_runs_only_the_owed_trades_at_the_last_close(rig, monkeypatch) -> None:
    """The label flattens at the first 1h close at or after the deadline: a retry at 11:15 judges 11:00, never 11:15."""
    for pid in (rig.a, rig.b):
        rig.policy(pid, FLAT, flat_at=_at(10))
    exit_guard.failed(rig.eng, "exit policy", rig.a, ValueError())
    seen: list[Any] = []
    real = policy_exits.manage

    def spy(eng: Any, tf: str, dec: Any, close: Any, **k: Any) -> None:
        seen.append((tf, close, k.get("only")))
        real(eng, tf, dec, close, **k)
    monkeypatch.setattr(policy_exits, "manage", spy)
    rig.close(15)
    assert ("1h", _at(0), {rig.a}) in seen and rig.held == {rig.a, rig.b}
    rig.close(60)
    assert not rig.held


@pytest.mark.parametrize("lost", ["15m", "1h"])
def test_a_frame_that_raises_never_skips_a_hard_flat_or_another_timeframe(rig, lost) -> None:
    rig.policy(rig.a, FLAT, "15m", _at(0))
    rig.policy(rig.b, FLAT, "1h", _at(0))
    rig.bad.add(lost)
    rig.close(0)
    assert not rig.held and rig.blocked


def test_a_daily_policy_whose_frame_raised_is_a_fault_until_its_round_runs(rig) -> None:
    rig.policy(rig.a, FLAT, "1d", _at(-600))
    rig.bad.add("1d")
    rig.close(0)
    assert rig.a in rig.held and rig.blocked and rig.steps(rig.a) == {"exit policy": "ValueError"}
    rig.bad.clear()
    rig.close(15)                       # judged as at the last daily close, before the deadline
    assert rig.a in rig.held and not rig.steps(rig.a)


def test_a_close_with_no_frame_yet_still_runs_the_hard_flat(rig, monkeypatch) -> None:
    rig.policy(rig.a, FLAT, "1h", _at(0))
    rig.policy(rig.b, TRAIL, "1h")
    real = rig.frame
    monkeypatch.setattr(rig.eng, "_frame", lambda c, tf, at: None if tf == "1h" else real(c, tf, at))
    rig.close(0)
    assert rig.held == {rig.b} and not rig.blocked          # the trail waits for its bars, as before


def test_a_hard_flat_below_the_bar_floor_with_the_book_unreadable_is_a_fault_until_it_runs(rig) -> None:
    rig.policy(rig.a, FLAT, "1h", _at(0))
    rig.bad.add("positions")
    below_floor.manage(rig.eng, rig.eng.bars_1m, _at(0))
    assert rig.steps(rig.a) == {"hard flat": "RoundNotRun"} and rig.blocked
    rig.bad.clear()
    below_floor.manage(rig.eng, rig.eng.bars_1m, _at(15))
    assert rig.held == {rig.b}


def test_an_error_of_the_close_decides_no_entry(rig, monkeypatch) -> None:
    decided: list[str] = []
    monkeypatch.setattr(rig.eng, "_decide", lambda tf, *a: _note(decided, tf, []))
    rig.close(0)
    assert decided == ["15m"]
    for bad in ("account", "15m"):
        rig.bad = {bad}
        rig.close(15)
    assert decided == ["15m"]


# ------------------------------------------------------------------------------- (c) a stop move that raised
def _loosen(rig: Rig, monkeypatch: pytest.MonkeyPatch, bad: int, answer: Any) -> list[int]:
    """Both engine stops are tighter than the broker's; `modify` of `bad` gives `answer()`."""
    sent: list[int] = []
    real = rig.pb.modify

    def modify(pid: int, sl: Any, tp: Any) -> OrderResult:
        sent.append(pid)
        return answer() if pid == bad else real(pid, sl, tp)
    monkeypatch.setattr(rig.pb, "modify", modify)
    for tr in rig.eng.open.values():
        tr.sl = 2350.0
    return sent


def _stops(rig: Rig) -> dict[int, float | None]:
    return {p.position_id: p.sl for p in rig.pb.positions()}


def test_a_raising_reinstated_stop_is_a_fault_until_the_broker_shows_it(rig, monkeypatch) -> None:
    sent = _loosen(rig, monkeypatch, rig.a, _raise)
    rig.eng._reconcile(_at(0))
    assert sent == [rig.a, rig.b] and _stops(rig)[rig.b] == 2350.0
    assert rig.steps(rig.a) == {"stop move": "ConnectionError"} and not rig.steps(rig.b) and rig.blocked
    rig.eng._reconcile(_at(0))                                 # backing off: nothing was sent, no success
    assert rig.steps(rig.a)
    monkeypatch.undo()
    ok = OrderResult(ok=True, retcode=10009, order_id=None, position_id=rig.a, filled_lots=0.0, price=None, message="")
    with monkeypatch.context() as m:
        m.setattr(rig.pb, "modify", lambda *a: ok)             # accepted, but the broker's book does not show it
        rig.eng._reconcile(_at(30))
        assert rig.steps(rig.a)
    rig.eng._reconcile(_at(60))
    assert rig.steps(rig.a) and _stops(rig)[rig.a] == 2350.0
    rig.eng._reconcile(_at(61))
    assert not rig.steps(rig.a)


def test_a_lost_target_whose_reinstatement_raised_ends_only_when_the_target_is_back(rig, monkeypatch) -> None:
    rig.pb._positions[rig.a].tp = None
    rig.eng.open[rig.a].tp = 2500.0
    with monkeypatch.context() as m:
        m.setattr(rig.pb, "modify", _raise)
        rig.eng._reconcile(_at(0))
    assert rig.steps(rig.a)
    rig.eng._reconcile(_at(30))
    rig.eng._reconcile(_at(31))
    assert not rig.steps(rig.a)
    assert next(p.tp for p in rig.pb.positions() if p.position_id == rig.a) == 2500.0


def test_a_rejected_stop_is_no_fault_and_keeps_its_doubling_backoff(rig, monkeypatch) -> None:
    no = OrderResult(ok=False, retcode=10016, order_id=None, position_id=rig.a, filled_lots=0.0, price=None, message="x")
    _loosen(rig, monkeypatch, rig.a, lambda: no)
    rig.eng._reconcile(_at(0))
    assert not rig.steps(rig.a) and rig.eng.tick_errors_total == 0 and rig.eng._modify_backoff[rig.a][0] == 1


def test_a_weekend_tighten_that_raises_is_a_fault_until_the_reconcile_sees_the_stop(rig, monkeypatch) -> None:
    with monkeypatch.context() as m:
        real = rig.pb.modify
        m.setattr(rig.pb, "modify", lambda pid, *a: _raise() if pid == rig.a else real(pid, *a))
        assert weekend_lane.weekday_rule(rig.eng, _tick(_at(0), 2420.0)) is False
    assert rig.steps(rig.a) == {"stop move": "ConnectionError"} and not rig.steps(rig.b) and rig.blocked
    assert _stops(rig)[rig.b] == 2410.1
    assert weekend_lane.weekday_rule(rig.eng, _tick(_at(1), 2420.0)) is True
    assert rig.steps(rig.a)                                     # sent; not seen at the broker yet
    rig.eng._reconcile(_at(2))
    assert not rig.steps(rig.a) and _stops(rig)[rig.a] == 2410.1


def test_a_stop_move_fault_ends_when_the_position_is_gone(rig, monkeypatch) -> None:
    _loosen(rig, monkeypatch, rig.a, _raise)
    rig.eng._reconcile(_at(0))
    assert rig.eng._try_close(rig.a, "time_exit", None).ok
    exit_guard.pass_done(rig.eng)
    assert not exit_guard.standing(rig.eng)


def test_the_real_friday_rule_runs_with_the_account_unreadable_at_the_refreshs_own_cadence(rig, monkeypatch) -> None:
    monkeypatch.setattr("goldbot.engine.runner.server_wall", lambda now, tz: (pd.Timestamp("2025-03-07 23:50"), 0))
    no = OrderResult(ok=False, retcode=10016, order_id=None, position_id=rig.a, filled_lots=0.0, price=None, message="x")
    sent = _loosen(rig, monkeypatch, rig.a, lambda: no)
    rig.bad.add("account")
    for i in range(20):                                         # five seconds of passes
        with pytest.raises(ConnectionError):
            rig.eng._refresh_account(_tick(FRIDAY + pd.Timedelta(seconds=i / 4), 2420.0))
    assert sent == [rig.a, rig.b] and _stops(rig)[rig.b] == 2410.1
    with pytest.raises(ConnectionError):
        rig.eng._refresh_account(_tick(FRIDAY + pd.Timedelta(seconds=rig.eng.cfg.state_every_s), 2420.0))
    assert sent.count(rig.a) == 2


def test_a_bar_close_an_error_stopped_before_its_exits_stays_due(rig, monkeypatch) -> None:
    eng = rig.eng
    done: list[pd.Timestamp] = []
    monkeypatch.setattr(eng, "on_bar_close", lambda due, t: _note(done, due, []))
    with monkeypatch.context() as m:
        m.setattr(bar_close.history, "after_close", lambda *a: None)
        m.setattr("goldbot.engine.broker_bars.hold", _raise)
        with pytest.raises(ConnectionError):
            eng.on_tick(_tick(T0.floor("h") + pd.Timedelta(minutes=15, seconds=6)))
    assert not done
    eng.on_tick(_tick(T0.floor("h") + pd.Timedelta(minutes=15, seconds=7)))
    assert done == [T0.floor("h") + pd.Timedelta(minutes=15)]


def test_a_trail_judged_on_bars_that_could_not_be_rebuilt_is_owed_to_the_next_base_close(rig, monkeypatch) -> None:
    rig.policy(rig.a, TRAIL)
    rig.policy(rig.b, FLAT, flat_at=_at(0))
    with monkeypatch.context() as m:
        m.setattr(rig.eng, "_rebuild_bars", _raise)
        rig.close(0)
    assert rig.held == {rig.a} and "exit policy" in rig.steps(rig.a) and rig.blocked
    rig.close(15)
    assert rig.eng.open[rig.a].sl == 2403.0 and not rig.steps(rig.a)


def test_a_hard_flat_missed_below_the_bar_floor_is_retried_above_it(rig) -> None:
    rig.policy(rig.a, FLAT, "1h", _at(0))
    rig.bad.add("positions")
    below_floor.manage(rig.eng, rig.eng.bars_1m, _at(0))
    rig.bad.clear()
    rig.close(15)
    assert rig.held == {rig.b} and not rig.steps(rig.a)


def test_a_base_close_with_no_readable_book_never_makes_the_time_exit_later(rig) -> None:
    eng = rig.eng
    for tr in eng.open.values():
        tr.bars_held, tr.bars_through, tr.max_bars = 0, _at(-15), 4
    for m, bad in ((0, set()), (15, {"positions"}), (30, set())):
        rig.bad, eng._closed_through = bad, _at(m)
        eng._manage_open(pd.DataFrame())
    assert {tr.bars_held for tr in eng.open.values()} == {3} and rig.held
    eng._closed_through = _at(45)
    eng._manage_open(pd.DataFrame())
    assert not rig.held and not eng.barrier.unread
