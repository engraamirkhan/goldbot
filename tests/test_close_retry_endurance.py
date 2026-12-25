"""Trading-safety H-1 (2026-12-24): a close refused about 1,054 times in a row raised OverflowError out of the retry
wait (`2 ** fails` as a float), on every pass. The later positions' closes and, for a position gone at the broker, the
kill switch, the scale-out, the reconciliation and the bar close were skipped from then on.

Design rules: the wait never raises, whatever the count; each position's exit is tried on its own, so one that raises
never stops another's; and a stop check or a close retry that raises never keeps the kill switch or the tick's later
exits from running. "Exits are never gated."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import Engine, books, close_retry, terminal_account
from goldbot.execution.broker import OrderResult
from goldbot.execution.paper import PaperBroker
from goldbot.risk.gate import Stage
from tests.test_kill_switch_everything import OWN_MAGIC, T0, _engine, _open, _tick

PASS = pd.Timedelta(seconds=2)
KILL = "kill_switch_close"


def _held(tmp_path: Path, n: int = 2) -> tuple[Engine, PaperBroker, list[int]]:
    """An engine holding `n` of its own positions, each with its stop at the broker."""
    pb = PaperBroker(equity=10_000)
    pb.on_tick(_tick(T0))
    eng = _engine(tmp_path, pb)
    eng._last_tick = _tick(T0)
    pids = [_open(pb, f"p{i}", OWN_MAGIC, lots=0.01) for i in range(n)]
    eng._reconcile(T0)
    assert list(eng.open) == pids
    return eng, pb, pids


def _refuse(pb: PaperBroker, bad: set[int], code: int = 10013) -> list[int]:
    """The broker refuses every close of `bad`; returns the ids asked for, in order."""
    sent: list[int] = []
    real = pb.close

    def close(position_id: int, lots: float | None = None) -> OrderResult:
        pid = position_id
        sent.append(pid)
        if pid in bad:
            return OrderResult(ok=False, retcode=code, order_id=None, position_id=pid, filled_lots=0.0, price=None,
                               message="refused")
        return real(pid, lots)
    pb.close = close                                        # type: ignore[method-assign]
    return sent


def _no_disk(eng: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(eng, "_save_orders", lambda: None)      # thousands of passes: the table's file is not the subject


def _raise_for(eng: Engine, monkeypatch: pytest.MonkeyPatch, bad: int) -> list[int]:
    """`_try_close` raises for the position `bad` (a fault in the bookkeeping around the send); returns its calls."""
    real, tried = eng._try_close, []

    def close(pid: int, *a: Any, **kw: Any) -> OrderResult:
        tried.append(pid)
        if pid == bad:
            raise OverflowError("int too large to convert to float")
        return real(pid, *a, **kw)
    monkeypatch.setattr(eng, "_try_close", close)
    return tried


def _due(eng: Engine, pid: int, action: str = KILL) -> None:
    eng._close_due[pid] = (action, {"symbol": eng.cfg.symbol}, None)


# ------------------------------------------------------------------------------------------- the count has no limit
def test_after_1100_refusals_in_a_row_the_close_is_still_retried_and_a_later_positions_close_is_sent(
        tmp_path, monkeypatch) -> None:
    eng, pb, (stuck, other) = _held(tmp_path)
    _no_disk(eng, monkeypatch)
    sent = _refuse(pb, {stuck})
    _due(eng, stuck)
    now = T0
    while close_retry.refusals(eng, stuck) < 1_100:
        now += PASS
        eng._retry_closes(now)
        assert now < T0 + pd.Timedelta(hours=3), f"stopped being sent after {close_retry.refusals(eng, stuck)} refusals"
    _due(eng, other)
    eng._retry_closes(now + PASS)
    assert other in sent and other not in eng.open
    n = sent.count(stuck)
    for k in range(4):
        eng._retry_closes(now + PASS * (k + 1))
    assert sent.count(stuck) > n and eng.state.tick_error is False


@pytest.mark.parametrize("history", ["no deal", "unreadable"])
def test_after_1100_looks_at_a_gone_position_a_later_positions_close_is_still_sent(tmp_path, monkeypatch, history) -> None:
    eng, pb, (gone, other) = _held(tmp_path)
    _no_disk(eng, monkeypatch)
    del pb._positions[gone]
    if history == "unreadable":
        monkeypatch.setattr(pb, "deals_since", lambda since: (_ for _ in ()).throw(RuntimeError("history None")))
    sent = _refuse(pb, set())
    _due(eng, gone)
    now = T0
    while eng.__dict__.get("_gone_looks", {}).get(gone, 0) < 1_100:
        now += PASS
        eng._retry_closes(now)
        assert now < T0 + pd.Timedelta(hours=3)
    _due(eng, other)
    eng._retry_closes(now + PASS)
    assert sent == [other] and other not in eng.open and gone in eng._close_due


def test_the_wait_never_raises_for_any_count_and_stays_at_its_cap() -> None:
    for fails in (0, 1, 31, 1_053, 1_054, 1_100, 10**6, 10**12):
        assert 1.0 <= close_retry._wait_s(fails) <= close_retry.CLOSE_RETRY_MAX_S
        assert close_retry.backoff_s(30, fails, 900) <= 900
        assert close_retry.backoff_s(0.5, fails, 900.0) <= 900
    assert close_retry._wait_s(10**12, close_retry.CLOSE_PROTECT_MAX_S) == close_retry.CLOSE_PROTECT_MAX_S


def test_every_wait_below_the_cap_is_the_doubling_it_always_was() -> None:
    assert [close_retry.backoff_s(30, n, 900) for n in range(7)] == [30, 60, 120, 240, 480, 900, 900]
    assert [close_retry._wait_s(n) for n in (1, 30, 31, 32, 33, 34, 35, 36)] == [1, 1, 2, 4, 8, 16, 30, 30]


@pytest.mark.parametrize(("code", "action", "gaps"), [
    (10013, KILL, [1.0] * 29 + [1.0, 2.0, 4.0, 5.0, 5.0, 5.0]),
    (10013, "time_exit", [1.0] * 29 + [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0]),
    (10018, KILL, [30.0, 60.0, 120.0, 240.0, 480.0, 900.0, 900.0])])
def test_the_retry_cadence_of_a_refused_close_is_unchanged(tmp_path, monkeypatch, code, action, gaps) -> None:
    eng, pb, (pid, _) = _held(tmp_path)
    _no_disk(eng, monkeypatch)
    sent = _refuse(pb, {pid}, code)
    _due(eng, pid, action)
    at: list[pd.Timestamp] = []
    for k in range(int(sum(gaps)) * 2 + 4):
        now, n = T0 + pd.Timedelta(seconds=k * 0.5), len(sent)
        eng._retry_closes(now)
        if len(sent) > n:
            at.append(now)
    assert [(b - a).total_seconds() for a, b in zip(at, at[1:], strict=False)][:len(gaps)] == gaps


# ----------------------------------------------------------------------------------------------- each on its own
def _retry(eng: Engine) -> None:
    eng._retry_closes(T0 + PASS)


def _stop(eng: Engine) -> None:
    for tr in eng.open.values():                                # through the engine's stop, the broker's is looser
        tr.sl = 2399.0
    eng._stop_check(_tick(T0 + PASS, 2398.0))


def _kill(eng: Engine) -> None:
    eng._kill_switch(everything=True)


@pytest.mark.parametrize("on_other_account", [False, True])
@pytest.mark.parametrize("step", [_retry, _stop, _kill])
def test_a_position_whose_close_raises_never_stops_the_close_of_the_next_and_blocks_entries(
        tmp_path, monkeypatch, step: Callable[[Engine], None], on_other_account: bool) -> None:
    eng, pb, (bad, good) = _held(tmp_path)
    if step is _retry:
        _due(eng, bad)
        _due(eng, good)
    if on_other_account:                                        # the by-ticket closes of terminal_account
        eng.terminal.mismatch = "another account"
    tried = _raise_for(eng, monkeypatch, bad)
    step(eng)
    assert tried == [bad, good]
    assert {p.position_id for p in pb.positions()} == {bad} and set(eng.open) == {bad}
    assert eng.state.tick_error and eng.tick_errors_total == 1  # fail closed for entries, never for exits


def test_a_position_that_raises_on_every_pass_is_logged_with_its_id_without_flooding(tmp_path, monkeypatch,
                                                                                     caplog) -> None:
    eng, _, (bad, _) = _held(tmp_path)
    _due(eng, bad)
    _raise_for(eng, monkeypatch, bad)
    for k in range(200):
        eng._retry_closes(T0 + PASS * (k + 1))
    named = [r for r in caplog.records if f"position {bad}" in r.getMessage()]
    assert len(named) == 1 and "OverflowError" in named[0].getMessage()
    assert len([r for r in caplog.records if r.levelname == "ERROR"]) <= 2


# --------------------------------------------------------------------------------------- the rest of the tick's exits
@pytest.mark.parametrize("broken", [("_stop_check",), ("_retry_closes",), ("_stop_check", "_retry_closes")])
def test_a_stop_check_or_close_retry_that_raises_never_skips_the_kill_switch_or_the_later_exits_of_the_tick(
        tmp_path, monkeypatch, broken) -> None:
    eng, pb, _ = _held(tmp_path)
    eng.state.stage, eng._kill_pending = Stage.HALTED, True
    ran: list[str] = []
    for name in ("_stop_check", "_retry_closes", "_scale_out", "_reconcile"):
        def step(*a: Any, _name: str = name, _real: Any = getattr(eng, name)) -> Any:
            ran.append(_name)
            if _name in broken:
                raise OverflowError(_name)
            return _real(*a)
        monkeypatch.setattr(eng, name, step)
    eng._last_reconcile = None
    t = _tick(T0 + PASS)
    pb.on_tick(t)
    eng.on_tick(t)
    assert not pb.positions()                                   # the pending flatten went out on this very tick
    assert ran == ["_stop_check", "_retry_closes", "_scale_out", "_reconcile"]
    assert eng.state.tick_error


def test_one_position_that_raises_leaves_the_kill_switch_running_and_every_other_position_closed(tmp_path,
                                                                                                monkeypatch) -> None:
    eng, pb, (bad, *others) = _held(tmp_path, 4)
    _due(eng, bad)
    eng.state.stage, eng._kill_pending, eng._kill_everything = Stage.HALTED, True, True
    _raise_for(eng, monkeypatch, bad)
    t = _tick(T0 + PASS)
    pb.on_tick(t)
    eng.on_tick(t)
    assert {p.position_id for p in pb.positions()} == {bad} and not set(others) & set(eng.open)
    assert eng._kill_pending and eng._kill_everything           # not flat: the switch runs again


@pytest.mark.parametrize("per_position", [False, True])
def test_a_book_whose_stop_check_raises_still_retries_its_closes_first_and_reports_the_pass_as_failed(
        tmp_path, monkeypatch, per_position) -> None:
    eng, pb, (bad, good) = _held(tmp_path)
    _due(eng, bad)
    _due(eng, good)
    if per_position:
        _raise_for(eng, monkeypatch, bad)
    else:
        monkeypatch.setattr(eng, "_stop_check", lambda t: (_ for _ in ()).throw(OverflowError()))
    t = _tick(T0 + PASS)

    class Quotes:
        def last_tick(self, symbol: str) -> Any:
            return t
    assert books._exits_first(eng, Quotes(), eng.cfg.symbol) is False       # type: ignore[arg-type]
    assert good not in eng.open and eng.state.tick_error


# ------------------------------------------------------------------------------------------------------ a whole day
def test_over_a_day_of_refused_closes_missing_deals_and_unreadable_history_every_other_exit_is_sent(
        tmp_path, monkeypatch) -> None:
    """24 h of 2 s passes in memory: one close the broker refuses all day, one position gone with no exit deal, a deal
    history that cannot be read for half of every hour; every ten minutes another position falls due (a decided close,
    or its stop) and is sent on that same pass."""
    eng, pb, (refused, gone) = _held(tmp_path)
    _no_disk(eng, monkeypatch)
    monkeypatch.setattr(eng, "_write_state", lambda *a, **k: None)
    del pb._positions[gone]
    sent = _refuse(pb, {refused})
    real, hour_s = pb.deals_since, [0]

    def deals(since: pd.Timestamp) -> pd.DataFrame:
        if hour_s[0] >= 1_800:
            raise RuntimeError("history None")
        return real(since)
    monkeypatch.setattr(pb, "deals_since", deals)
    _due(eng, refused)
    _due(eng, gone, "time_exit")
    exits = 0
    for k in range(1, 43_201):
        now = T0 + PASS * k
        hour_s[0] = k * 2 % 3_600
        pid = None
        if k % 300 == 0:
            pid = _open(pb, f"d{k}", OWN_MAGIC, lots=0.01)
            pos = pb._positions[pid]
            tr = eng.open[pid] = eng._adopt(pos)
            if k % 600 == 0:
                tr.sl = 2400.5                                  # the bid is through the engine's stop, not the broker's
            else:
                _due(eng, pid, ("time_exit", KILL, "weekend_close")[k // 300 % 3])
        t = _tick(now)
        eng._last_tick = t
        eng._guard(lambda t=t: eng._stop_check(t))              # type: ignore[misc]
        eng._guard(lambda now=now: eng._retry_closes(now))      # type: ignore[misc]
        if pid is not None:
            assert sent[-1] == pid or pid in sent[-2:], f"exit of {pid} not sent on its pass, {k * 2} s in"
            assert pid not in eng.open and pid not in pb._positions
            exits += 1
        if len(eng.decisions) > 5_000:
            eng.decisions.clear()
    assert exits == 144 and eng.tick_errors_total == 0
    assert close_retry.refusals(eng, refused) > 10_000 and eng.__dict__["_gone_looks"][gone] > 1_100
    assert refused in eng._close_due and sent.count(gone) == 0


def test_the_by_ticket_closes_are_still_held_back_on_another_trade_server(tmp_path, monkeypatch) -> None:
    eng, _, (a, _) = _held(tmp_path)
    _due(eng, a)
    eng.terminal.mismatch, eng.terminal.other_server = "another account", True
    tried = _raise_for(eng, monkeypatch, -1)
    terminal_account.retry_closes(eng, [a], T0)
    terminal_account.stop_closes(eng, list(eng.open.items()), T0)
    terminal_account.kill_closes(eng)
    assert not tried
