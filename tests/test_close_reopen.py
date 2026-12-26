"""CLOSE-RETRY-AT-OPEN and CLOSE-RETRY-PER-BOOK (trading-safety 2026-12-24): a close refused because the market was shut
waited up to 15 minutes from its last refusal, across the reopening (870 s measured), and the engine's stop check and the
kill switch waited with it; and two books alternating reset each other's count of refusals, so the backoff never started.

Design rules (engine/close_retry.py): the wait, never the due close, ends when the session table opens or the first
quote comes after a closure, and for REOPEN_WINDOW after either a market-closed refusal waits at most
CLOSE_PROTECT_MAX_S. The counts and waits belong to the book the close is due in. "Exits are never gated."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import Engine, books, close_retry
from goldbot.engine.books import using
from goldbot.execution.broker import OrderIntent, OrderResult, Tick
from goldbot.execution.paper import PaperBroker
from goldbot.ops.services.engine import engine_pass
from goldbot.risk.gate import Stage
from tests.test_close_retry_endurance import KILL, _due, _refuse
from tests.test_kill_switch_everything import OTHER_MAGIC, OWN_MAGIC, _engine, _open, _tick
from tests.test_multi_symbol_engine import MultiPaper
from tests.test_multi_symbol_engine import _engine as _multi_engine

CUT = pd.Timestamp("2025-03-07 19:30", tz="UTC")            # Friday 21:30 server time
SHUT = pd.Timestamp("2025-03-07 21:57", tz="UTC")           # the last quote of the week
EUR_OPEN = pd.Timestamp("2025-03-09 22:01", tz="UTC")       # Monday 00:01 server time: the fx profile's open
OPEN = pd.Timestamp("2025-03-09 23:02", tz="UTC")           # Monday 01:02 server time: the session table opens
S = pd.Timedelta(seconds=1)


class Market(PaperBroker):
    """A broker that answers "market closed" to every request until `opens` (`opens_eur` for EURUSD), and says when each
    close was filled."""

    def __init__(self, opens: pd.Timestamp) -> None:
        super().__init__(equity=10_000)
        self.opens = self.opens_eur = self.quotes_eur = opens
        self.now = CUT
        self.asked: list[tuple[pd.Timestamp, int]] = []
        self.filled: dict[int, pd.Timestamp] = {}

    def _opens(self, pid: int) -> pd.Timestamp:
        return self.opens_eur if self._positions[pid].symbol == "EURUSD" else self.opens

    def modify(self, position_id: int, sl: float | None, tp: float | None) -> OrderResult:
        if self.now >= self._opens(position_id):
            return super().modify(position_id, sl, tp)
        return OrderResult(ok=False, retcode=10018, order_id=None, position_id=position_id, filled_lots=0.0, price=None,
                           message="market closed")

    def last_tick(self, symbol: str) -> Tick:
        if symbol == "EURUSD":
            return Tick(ts_utc=self.now if self.now >= self.quotes_eur else CUT, bid=1.05, ask=1.0501)
        return super().last_tick(symbol)

    def close(self, position_id: int, lots: float | None = None) -> OrderResult:
        self.asked.append((self.now, position_id))
        if self.now < self._opens(position_id):
            return OrderResult(ok=False, retcode=10018, order_id=None, position_id=position_id, filled_lots=0.0,
                               price=None, message="market closed")
        self.filled[position_id] = self.now
        return super().close(position_id, lots)


def _live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opens: pd.Timestamp, start: pd.Timestamp = CUT) -> tuple[Engine, Market]:
    pb = Market(opens)
    pb.now = start
    pb.on_tick(_tick(start))
    eng = _engine(tmp_path, pb)
    eng.cfg.live_clock, eng.clock = True, lambda: pb.now
    monkeypatch.setattr(eng, "on_bar_close", lambda *a: [])         # no bars here, and thousands of passes: no files
    monkeypatch.setattr(eng, "_save_orders", lambda: None)
    monkeypatch.setattr(eng, "_write_state", lambda *a, **k: None)
    return eng, pb


def _run(eng: Engine, pb: Market, quote: Callable[[pd.Timestamp], Tick | None], until: pd.Timestamp,
         step: Callable[[pd.Timestamp], pd.Timedelta]) -> None:
    """The engine's loop on the host clock: `quote(now)` is the terminal's latest quote, None when it cannot be read."""
    while pb.now < until:
        pb.now += step(pb.now)
        t = quote(pb.now)
        if t is None:
            eng.no_quote_pass()
        else:
            eng.on_tick(t)
        close_retry.ask_quotes(eng)
        eng.decisions.clear()


def _coarse_until(near: pd.Timestamp) -> Callable[[pd.Timestamp], pd.Timedelta]:
    """Passes 15 minutes apart through the weekend, a second apart around `near` (and EURUSD's hour)."""
    def step(now: pd.Timestamp) -> pd.Timedelta:
        for at in (near - (OPEN - EUR_OPEN), near):
            if now < at - 60 * S:
                return min(900 * S, at - 60 * S - now)
            if now < at + 120 * S:
                return S
        return S
    return step


# ------------------------------------------------------------------------------------- the Friday cut to the Sunday open
@pytest.mark.parametrize("feed", ["frozen quote", "no quote"])
@pytest.mark.parametrize(("first_quote", "opens"), [
    (OPEN, OPEN),                               # quotes, trading and the table together
    (OPEN - 50 * S, OPEN - 50 * S),             # the broker is open before the table says so
    (OPEN - 50 * S, OPEN - 27 * S),             # ... and quotes before it trades
    (OPEN + 7 * S, OPEN + 40 * S),             # the broker opens later than the table, quotes first
    (OPEN + 90 * S, OPEN + 13 * S)])           # it trades before it quotes
@pytest.mark.parametrize("kill", [False, True])
def test_from_the_friday_cut_to_the_sunday_open_every_exit_goes_out_within_five_seconds(
        tmp_path, monkeypatch, feed, first_quote, opens, kill) -> None:
    eng, pb = _live(tmp_path, monkeypatch, opens)
    held = [_open(pb, f"p{i}", OWN_MAGIC, lots=0.01) for i in range(3)]
    if kill:                                                # the whole account: another symbol and a manual trade too
        pb.set_quote("EURUSD", Tick(ts_utc=CUT, bid=1.05, ask=1.0501))
        r = pb.place_order(OrderIntent(client_order_id="m", symbol="EURUSD", side=1, lots=0.01, sl=1.0, tp=1.2,
                                       magic=OTHER_MAGIC, comment="m"))
        assert r.position_id is not None
        held += [r.position_id, _open(pb, "manual", OTHER_MAGIC, lots=0.01)]
        eng.state.stage, eng._kill_pending, eng._kill_everything = Stage.HALTED, True, True
        monkeypatch.setattr(eng, "_refresh_account", lambda t: None)        # the stage stays halted
        pb.opens_eur, pb.quotes_eur = EUR_OPEN + (opens - OPEN), EUR_OPEN + (first_quote - OPEN)
    else:
        eng._reconcile(CUT)
        eng._try_close(held[0], "time_exit", CUT)           # refused: the broker shut early
        eng.open[held[1]].sl = 2400.5                       # through the engine's stop, the broker's is looser
        # held[2] is a loser: the weekend rule closes it at the cut

    def quote(now: pd.Timestamp) -> Tick | None:
        if now >= first_quote:
            return _tick(now)
        return None if feed == "no quote" and now >= SHUT else _tick(min(now, SHUT))
    _run(eng, pb, quote, max(opens, first_quote) + 30 * S, _coarse_until(min(opens, first_quote)))
    assert set(pb.filled) == set(held) and not pb._positions
    late = {pid: (at - (pb.opens_eur if kill and pid == held[3] else opens)).total_seconds()
            for pid, at in pb.filled.items()}
    assert max(late.values()) <= 5.0, late


def test_the_refusals_over_the_closure_still_back_off_and_the_due_close_is_kept(tmp_path, monkeypatch) -> None:
    eng, pb = _live(tmp_path, monkeypatch, OPEN + 10_000 * S)
    pid = _open(pb, "p", OWN_MAGIC, lots=0.01)
    eng._reconcile(CUT)
    eng._try_close(pid, "time_exit", CUT)
    _run(eng, pb, lambda now: None, CUT + pd.Timedelta(hours=10), lambda now: 15 * S)
    assert pid in eng._close_due and 5 < len(pb.asked) < 48     # 30 s doubling to 15 min: about four an hour


@pytest.mark.parametrize("closure", ["the daily break", "a halt the table does not know"])
def test_the_wait_ends_with_any_closure_not_only_the_weekend(tmp_path, closure, monkeypatch) -> None:
    start, back = ((pd.Timestamp("2025-03-05 22:03", tz="UTC"), pd.Timestamp("2025-03-05 23:02", tz="UTC"))
                   if closure == "the daily break" else
                   (pd.Timestamp("2025-03-05 14:00", tz="UTC"), pd.Timestamp("2025-03-05 14:33:20", tz="UTC")))
    eng, pb = _live(tmp_path, monkeypatch, back, start)
    pid = _open(pb, "p", OWN_MAGIC, lots=0.01)
    eng._reconcile(start)
    eng._try_close(pid, "time_exit", start)
    last = _tick(start)
    _run(eng, pb, lambda now: _tick(now) if now >= back else None if now.second % 2 else last, back + 20 * S,
         lambda now: S)
    assert (pb.filled[pid] - back).total_seconds() <= 5.0


def test_the_kill_switch_and_the_stop_check_send_on_the_first_quote_after_a_closure(tmp_path, monkeypatch) -> None:
    """The stop check runs before the close retries, so the wait must have ended by then."""
    eng, pb = _live(tmp_path, monkeypatch, OPEN)
    pid = _open(pb, "p", OWN_MAGIC, lots=0.01)
    eng._reconcile(CUT)
    eng.open[pid].sl = 2400.5
    for at in (SHUT - 200 * S, SHUT - 160 * S, SHUT - 90 * S):
        pb.now = at
        eng._stop_check(_tick(at))
    assert [a for a, _ in pb.asked] == [SHUT - 200 * S, SHUT - 160 * S, SHUT - 90 * S] and pid in eng._close_due
    pb.now = OPEN
    eng._stop_check(_tick(OPEN))
    assert pb.filled[pid] == OPEN


def test_a_close_first_refused_just_after_the_reopening_is_retried_within_five_seconds(tmp_path, monkeypatch) -> None:
    eng, pb = _live(tmp_path, monkeypatch, OPEN + 60 * S, OPEN + 20 * S)
    pid = _open(pb, "p", OWN_MAGIC, lots=0.01)
    eng._reconcile(pb.now)
    eng._try_close(pid, "engine_stop_close", pb.now)
    _run(eng, pb, lambda now: _tick(now), OPEN + 90 * S, lambda now: S)
    assert (pb.filled[pid] - pb.opens).total_seconds() <= 5.0
    assert len(pb.asked) <= 12                              # five seconds apart, never every pass


def test_a_market_that_stays_shut_after_the_reopening_backs_off_again(tmp_path, monkeypatch) -> None:
    """A holiday the table does not know: the close is tried every 5 s for REOPEN_WINDOW, then doubles from 30 s."""
    eng, pb = _live(tmp_path, monkeypatch, OPEN + pd.Timedelta(hours=12), OPEN - 60 * S)
    pid = _open(pb, "p", OWN_MAGIC, lots=0.01)
    eng._reconcile(pb.now)
    eng._try_close(pid, "time_exit", pb.now)
    _run(eng, pb, lambda now: None, OPEN + pd.Timedelta(hours=2), lambda now: 2 * S)
    at = [a for a, _ in pb.asked]
    inside = [a for a in at if OPEN <= a <= OPEN + close_retry.REOPEN_WINDOW]
    after = [a for a in at if a > OPEN + close_retry.REOPEN_WINDOW]
    assert max((b - a).total_seconds() for a, b in zip(inside, inside[1:])) <= 6.0
    assert 3 < len(after) <= 12 and pid in eng._close_due


def test_a_reopening_never_shortens_the_wait_of_a_refusal_that_was_not_market_closed(tmp_path, monkeypatch) -> None:
    eng, pb = _live(tmp_path, monkeypatch, OPEN, OPEN - 30 * S)
    pid = _open(pb, "p", OWN_MAGIC, lots=0.01)
    eng._reconcile(pb.now)
    eng._try_close(pid, "time_exit", pb.now)                # market closed ...
    res = OrderResult(ok=False, retcode=10013, order_id=None, position_id=pid, filled_lots=0.0, price=None, message="x")
    eng._close_fails[pid] = close_retry.CLOSE_FREE_TRIES + 3
    close_retry.refused(eng, pid, pb.now, res, KILL)        # ... then another refusal, which keeps its own wait
    until = eng._close_backoff[pid][1]
    pb.now = OPEN
    close_retry.reopened(eng)
    assert eng._close_backoff[pid][1] == until


def test_a_quote_or_table_that_cannot_be_read_while_waiting_never_stops_an_exit(tmp_path, monkeypatch) -> None:
    eng, pb = _live(tmp_path, monkeypatch, OPEN, OPEN - 30 * S)
    a, b = (_open(pb, c, OWN_MAGIC, lots=0.01) for c in "ab")
    eng._reconcile(pb.now)
    eng._try_close(a, KILL, pb.now, symbol="EURUSD")
    eng._try_close(a, KILL, pb.now)
    monkeypatch.setattr(close_retry, "_market", lambda *x: 1 / 0)
    pb.opens = pb.now
    _due(eng, b)
    eng._retry_closes(pb.now + 2 * S)
    assert b in pb.filled


def _foreign(pb: PaperBroker, cid: str = "m") -> int:
    pb.set_quote("EURUSD", Tick(ts_utc=pd.Timestamp("2025-03-05 10:00", tz="UTC"), bid=1.05, ask=1.0501))
    r = pb.place_order(OrderIntent(client_order_id=cid, symbol="EURUSD", side=1, lots=0.01, sl=1.0, tp=1.2,
                                   magic=OTHER_MAGIC, comment=cid))
    assert r.position_id is not None
    return r.position_id


def test_another_symbols_quote_is_read_at_most_every_five_seconds_and_never_by_the_close_retries(
        tmp_path, monkeypatch) -> None:
    eng, pb = _live(tmp_path, monkeypatch, OPEN)
    eur = _foreign(pb)
    eng._kill_everything = True
    eng._try_close(eur, KILL, CUT, symbol="EURUSD")
    did: list[str] = []
    real, n = pb.last_tick, 0

    def last_tick(symbol: str) -> Tick:
        did.append(symbol)
        return real(symbol)
    monkeypatch.setattr(pb, "last_tick", last_tick)
    for _ in range(20):
        pb.now += S
        eng._stop_check(_tick(CUT))
        eng._retry_closes(pb.now)
        assert did.count("EURUSD") == n
        close_retry.ask_quotes(eng)
        n = did.count("EURUSD")
    assert did.count("EURUSD") == 4


@pytest.mark.parametrize("quote", ["hangs", "raises"])
def test_a_hanging_quote_read_of_another_symbol_holds_no_exit_of_any_book(tmp_path, monkeypatch, quote) -> None:
    """Trading-safety B1 (2026-12-26): the read sat inside gold's close retries, so silver's stop close and the kill
    switch waited out the bridge's 10 s timeout. It is one read an account pass, after every book's own pass."""
    eng, pb, pids = _two_books(tmp_path)
    assert eng._last_tick is not None
    eur = _foreign(pb)
    clock = [0.0]
    did: list[tuple[str, float]] = []
    real_tick, real_close = pb.last_tick, pb.close
    monkeypatch.setattr(eng, "_write_state", lambda *a, **k: None)

    def last_tick(symbol: str) -> Tick:
        if symbol != "EURUSD":
            return real_tick(symbol)
        did.append(("quote", clock[0]))
        clock[0] += 10.0
        if quote == "raises":
            raise TimeoutError("bridge timeout")
        return real_tick(symbol)

    def close(position_id: int, lots: float | None = None) -> OrderResult:
        did.append((f"close {position_id}", clock[0]))
        if position_id == eur:
            return OrderResult(ok=False, retcode=10018, order_id=None, position_id=eur, filled_lots=0.0, price=None,
                               message="market closed")
        return real_close(position_id, lots)
    monkeypatch.setattr(pb, "last_tick", last_tick)
    monkeypatch.setattr(pb, "close", close)
    eng._kill_everything = True
    eng._try_close(eur, KILL, eng._last_tick.ts_utc, symbol="EURUSD")
    with using(eng, eng.books["XAGUSD"]):
        eng.open[pids["XAGUSD"]].sl = 31.0                  # silver is through the engine's stop, the broker's is looser
        eng._kill_pending = False
    monkeypatch.setattr(eng, "_refresh_account", lambda t: None)
    eng.state.stage, eng._kill_pending = Stage.HALTED, True
    did.clear()
    books.account_pass(eng, pb, engine_pass)
    at = dict(did)
    assert at[f"close {pids['XAGUSD']}"] == at[f"close {pids['XAUUSD']}"] == 0.0, did
    assert [w for w, _ in did].count("quote") == 1 and did[-1][0] == "quote"


def test_one_quote_is_read_a_pass_and_a_failing_one_ever_less_often(tmp_path, monkeypatch) -> None:
    eng, pb = _live(tmp_path, monkeypatch, OPEN)
    eng._kill_everything = True
    for sym in ("EURUSD", "GBPUSD"):
        eng._close_due[len(eng._close_due) + 50] = (KILL, {"symbol": sym}, None)
        close_retry.market_closed(eng, len(eng._close_due) + 49, pb.now, sym, 10018)
    asked: list[pd.Timestamp] = []

    def last_tick(symbol: str) -> Tick:
        asked.append(pb.now)
        raise TimeoutError("bridge timeout")
    monkeypatch.setattr(pb, "last_tick", last_tick)
    for _ in range(3600):
        n = len(asked)
        close_retry.ask_quotes(eng)
        assert len(asked) <= n + 1
        pb.now += S
    assert len(asked) <= 2 * 7                              # after 0, 1, 3, 7, 15, 30, 45 minutes


def test_the_engine_pass_of_a_single_book_reads_the_quote_after_its_exits(tmp_path, monkeypatch) -> None:
    eng, pb = _live(tmp_path, monkeypatch, OPEN)
    eur = _foreign(pb)
    eng._kill_everything = True
    eng._try_close(eur, KILL, CUT, symbol="EURUSD")
    did: list[str] = []
    monkeypatch.setattr(close_retry, "ask_quotes", lambda e: did.append("quote"))
    monkeypatch.setattr(eng, "on_tick", lambda t: did.append("pass"))
    monkeypatch.setattr(eng, "no_quote_pass", lambda: did.append("no quote"))
    assert engine_pass(eng, pb, "XAUUSD") and did == ["pass", "quote"]
    did.clear()
    monkeypatch.setattr(pb, "last_tick", lambda s: 1 / 0)
    assert not engine_pass(eng, pb, "XAUUSD") and did == ["no quote", "quote"]


def test_quotes_a_minute_apart_while_the_broker_refuses_do_not_keep_the_close_at_five_seconds(
        tmp_path, monkeypatch) -> None:
    start = pd.Timestamp("2025-03-05 12:00", tz="UTC")
    eng, pb = _live(tmp_path, monkeypatch, start + pd.Timedelta(hours=9), start)
    pid = _open(pb, "p", OWN_MAGIC, lots=0.01)
    eng._reconcile(start)
    eng._last_tick = _tick(start)
    eng._try_close(pid, "time_exit", start)
    while pb.now < start + pd.Timedelta(hours=8):
        pb.now += S
        if (pb.now - start).total_seconds() % 61 == 0:
            eng._last_tick = _tick(pb.now)
        eng._stop_check(eng._last_tick)
        eng._retry_closes(pb.now)
        eng.decisions.clear()
    at = [a for a, _ in pb.asked]
    late = [a for a in at if a > start + pd.Timedelta(hours=2)]
    assert len(at) <= close_retry.MAX_REOPENINGS * 185 + 40 and len(late) <= 6 * 5      # then about four an hour
    assert max((b - a).total_seconds() for a, b in zip(at, at[1:])) <= eng.cfg.modify_backoff_max_s + 1
    pb.opens = pb.now                                       # the table's own opening still counts
    eng._close_due[pid] = ("time_exit", {"symbol": "XAUUSD"}, None)
    eng._shut["XAUUSD"].closed = True
    eng._stop_check(_tick(pb.now))
    eng._retry_closes(pb.now)
    assert pid in pb.filled


def test_a_position_closed_in_the_same_pass_never_keeps_the_next_ones_waiting(tmp_path, monkeypatch) -> None:
    eng, pb = _live(tmp_path, monkeypatch, OPEN)
    first, second = _foreign(pb, "a"), _foreign(pb, "b")
    eng._kill_everything = True
    for pid in (first, second):
        eng._try_close(pid, KILL, CUT, symbol="EURUSD")
    close_retry.ask_quotes(eng)                             # the frozen quote it starts from
    del eng._close_due[first]                               # filled by this pass's retry
    eng._close_backoff.pop(first)
    pb.now = CUT + 120 * S
    pb.quotes_eur = pb.now                                  # it quotes again
    close_retry.ask_quotes(eng)
    assert second not in eng._close_backoff and eng._close_due[second][2] is None


def test_an_accounts_exits_step_sees_the_first_quote_before_the_books_own_pass_keeps_it(tmp_path, monkeypatch) -> None:
    """A multi-book pass runs every book's exits first; a book deferred past the pass budget must not wait for its turn."""
    start = pd.Timestamp("2025-03-05 14:00", tz="UTC")
    eng, pb = _live(tmp_path, monkeypatch, start + 100 * S, start)
    pid = _open(pb, "p", OWN_MAGIC, lots=0.01)
    eng._reconcile(start)
    eng._last_tick = _tick(start)
    for _ in range(3):                                      # 30, 60, then 120 s
        eng._try_close(pid, "time_exit", start)
    pb.now = start + 100 * S

    class Quotes:
        def last_tick(self, symbol: str) -> Tick:
            return _tick(pb.now)
    assert books._exits_first(eng, Quotes(), eng.cfg.symbol) and pb.filled == {pid: pb.now}      # type: ignore[arg-type]


# ------------------------------------------------------------------------------------------------------ one count a book
def _two_books(tmp_path: Path) -> tuple[Engine, MultiPaper, dict[str, int]]:
    pb = MultiPaper(equity=10_000)
    at = pd.Timestamp("2025-03-05 10:00", tz="UTC")
    pids = {}
    eng = _multi_engine(tmp_path, pb)
    for sym, px in (("XAUUSD", 2000.0), ("XAGUSD", 30.0)):
        t = Tick(ts_utc=at, bid=px, ask=px + 0.02)
        pb.set_quote(sym, t)
        with using(eng, eng.books[sym]):
            r = pb.place_order(OrderIntent(client_order_id=sym, symbol=sym, side=1, lots=0.1, sl=px - 5, tp=px + 5,
                                           magic=eng.cfg.magic_base, comment=sym))
            assert r.position_id is not None
            pids[sym] = r.position_id
            eng._last_tick = t
            eng._reconcile(at)
    return eng, pb, pids


def test_with_two_books_alternating_each_books_refused_close_backs_off(tmp_path) -> None:
    eng, pb, pids = _two_books(tmp_path)
    sent = _refuse(pb, set(pids.values()))
    at = pd.Timestamp("2025-03-05 10:00", tz="UTC")
    for sym, pid in pids.items():
        with using(eng, eng.books[sym]):
            _due(eng, pid)
    for k in range(120):
        for sym in pids:
            with using(eng, eng.books[sym]):
                eng._retry_closes(at + k * S)
    for sym, pid in pids.items():
        with using(eng, eng.books[sym]):
            assert close_retry.refusals(eng, pid) == sent.count(pid) and set(eng._close_fails) == {pid}
        assert close_retry.CLOSE_FREE_TRIES < sent.count(pid) < 60, sym     # 30 a second apart, then at most 5 s apart


def test_with_two_books_alternating_each_books_looks_at_a_gone_position_back_off(tmp_path, monkeypatch) -> None:
    eng, pb, pids = _two_books(tmp_path)
    at = pd.Timestamp("2025-03-05 10:00", tz="UTC")
    looks: list[int] = []

    def no_deal(pid: int, tr: Any) -> tuple[None, None]:
        looks.append(pid)
        return None, None
    monkeypatch.setattr(eng, "_exit_deals", no_deal)
    for sym, pid in pids.items():
        del pb._positions[pid]
        with using(eng, eng.books[sym]):
            _due(eng, pid)
    for k in range(60):
        for sym in pids:
            with using(eng, eng.books[sym]):
                eng._retry_closes(at + k * S)
    for sym, pid in pids.items():
        with using(eng, eng.books[sym]):
            assert eng._gone_looks == {pid: looks.count(pid)}
        assert 5 < looks.count(pid) <= 16                   # 2, 4, then 5 s apart, never every second


def test_a_market_closed_close_of_one_book_is_judged_on_its_own_books_hours(tmp_path) -> None:
    eng, pb, pids = _two_books(tmp_path)
    _refuse(pb, set(pids.values()), 10018)
    at: Any = pd.Timestamp("2025-03-05 10:00", tz="UTC")
    for sym, pid in pids.items():
        with using(eng, eng.books[sym]):
            eng._try_close(pid, KILL, at)
    with using(eng, eng.books["XAGUSD"]):                   # silver's quotes stop and come back; gold's do not
        eng._last_tick = Tick(ts_utc=at + 90 * S, bid=30.0, ask=30.02)
        close_retry.reopened(eng)
        assert pids["XAGUSD"] not in eng._close_backoff
    close_retry.reopened(eng)
    assert pids["XAUUSD"] in eng._close_backoff
