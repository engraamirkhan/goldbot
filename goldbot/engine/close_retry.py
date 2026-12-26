"""Close retries (live 2026-11-04, vantage-demo: 3,087 closes refused with retcode 10013 on five scheduled cost probes,
about 600 tries over 14.5 min each; each probe had already closed at the broker on its own stop or target).

Design rules (the runner's `_try_close` and `_retry_closes` call these):
- A due close whose position the broker no longer lists (a complete read, or the engine's own symbol) is never sent
  again (`gone`): the trade is recorded at once from the broker's exit deal (reason `broker_close`, as the bar close's
  sweep records it); with no exit deal yet, or an unreadable history, the close stays due without being sent and is
  looked at again after a backoff, and the bar close's sweep confirms it as before. The hold timers skip a due close,
  so nothing re-sends it. A position that shows up again is closed by the next retry.
- A close refused while the position is still open keeps being sent (`refused`): every CLOSE_RETRY_MIN_S for
  CLOSE_FREE_TRIES refusals in a row, then backed off, doubling, with one warning per backed-off refusal. The wait
  is at most CLOSE_RETRY_MAX_S only for a scheduled exit (SCHEDULED_EXITS: a probe's or an arm's hold, a time exit)
  whose position the last quote shows short of the engine's stop; every other close (kill switch, Friday cut, hard
  flat, engine stop, ...) and a scheduled one through the stop wait at most CLOSE_PROTECT_MAX_S (trading-safety
  review 2026-11-04: a refused protective close must not leave the position unprotected for 30 s). Exits are never
  stopped and never gated. A market-closed refusal keeps its own backoff and count and ends the refusals in a row.
- CLOSE-RETRY-AT-OPEN (trading-safety 2026-12-24: 870 s from a reopening to the next try): a market-closed wait, never the
  due close, ends with the closure (`reopened`, before the stop check and before the retries): when the session table of
  the close's own symbol opens, and on the first quote after a silence of QUOTE_SILENCE_S. For REOPEN_WINDOW from then a
  market-closed refusal waits at most CLOSE_PROTECT_MAX_S (a broker quotes before it trades, or opens later than its
  table); a market still shut after that (a holiday the table does not know) backs off again from the start.
- CLOSE-RETRY-PER-BOOK: every count and wait here belongs to the book the close is due in (`books.BOOK_ATTRS`).
- Trading-safety H-1 (2026-12-24: the wait of the 1,054th refusal in a row raised OverflowError on every pass, and every
  later exit of the tick was skipped): every doubling wait is `backoff_s`, which never raises, and every exit loop
  (`retry_closes`, `stop_check`, the kill switch, `terminal_account`) goes through `exit_guard.each`: one position that raises
  is a tick error (entries blocked) and never stops the exit of another.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, Literal

import pandas as pd

from goldbot.data.calendar import session_profile
from goldbot.engine import cost_probe, exploration, terminal_account
from goldbot.engine.exit_guard import each
from goldbot.instruments import registry

if TYPE_CHECKING:
    from goldbot.engine.runner import Engine
    from goldbot.engine.store import OpenTrade
    from goldbot.execution.broker import OrderResult, Tick

log = logging.getLogger("goldbot.engine")

CLOSE_FREE_TRIES = 30         # refusals in a row retried every CLOSE_RETRY_MIN_S (a requote clears) before the backoff
CLOSE_RETRY_MAX_S = 30.0      # the longest wait between two tries of a refused scheduled exit
CLOSE_PROTECT_MAX_S = 5.0     # the longest wait between two tries of any other refused close
QUOTE_SILENCE_S = 60.0        # a quote after a longer silence than this is the first after a closure
REOPEN_WINDOW = pd.Timedelta(minutes=15)    # a refusal this soon after a reopening waits at most CLOSE_PROTECT_MAX_S
SCHEDULED_EXITS = frozenset({"cost_probe_hold", "exploration_hold", "time_exit"})
MAX_DOUBLINGS = 60            # past every cap; the count of refusals itself has no limit


def backoff_s(first: float, doublings: int, cap: float) -> float:
    """The wait `first` doubled `doublings` times, at most `cap` seconds. Never raises, whatever the count."""
    return float(min(first * 2 ** min(doublings, MAX_DOUBLINGS), cap))


def _wait_s(fails: int, cap: float = CLOSE_RETRY_MAX_S) -> float:
    from goldbot.engine.runner import CLOSE_RETRY_MIN_S
    return backoff_s(CLOSE_RETRY_MIN_S, max(fails - CLOSE_FREE_TRIES, 0), cap)


def _prune(eng: Engine) -> None:
    """The active book's per-position counts, kept only for the closes still due in it."""
    eng._close_fails = {k: v for k, v in eng._close_fails.items() if k in eng._close_due}
    eng._gone_looks = {k: v for k, v in eng._gone_looks.items() if k in eng._close_due}


def refusals(eng: Engine, pid: int) -> int:
    """The close of `pid` refused this many times in a row (not market-closed)."""
    return eng._close_fails.get(pid, 0)


class Shut:
    """A symbol whose closes were refused as market-closed, in the book they are due in (`Engine._shut`)."""

    def __init__(self) -> None:
        self.tried: dict[int, pd.Timestamp] = {}        # position -> its last market-closed refusal, on `_host_now`
        self.closed = False                             # the session table had the symbol closed since that refusal
        # the newest quote seen; "none": the symbol cannot be quoted; None: not looked at yet
        self.quote: pd.Timestamp | Literal["none"] | None = None
        self.reopened_at: pd.Timestamp | None = None    # REOPEN_WINDOW runs from here
        self.asked_at: pd.Timestamp | None = None       # the last quote read of a symbol no book of this engine trades


def market_closed(eng: Engine, pid: int, now: pd.Timestamp, symbol: str) -> None:
    """A market-closed refusal ends the refusals in a row and is counted by its own backoff: reconcile_every_s, doubling
    up to modify_backoff_max_s; within REOPEN_WINDOW of a reopening CLOSE_PROTECT_MAX_S, not counted."""
    eng._close_fails.pop(pid, None)
    at, shut = eng._host_now(), eng._shut.get(symbol)
    if shut is None:
        shut = eng._shut[symbol] = _first_refusal(eng, symbol, at, now)
    shut.tried[pid] = at
    if _just_reopened(shut, at):
        eng._close_backoff[pid] = (0, now + pd.Timedelta(seconds=CLOSE_PROTECT_MAX_S))
        return
    fails = eng._close_backoff.get(pid, (0, now))[0]
    wait = backoff_s(eng.cfg.reconcile_every_s, fails, eng.cfg.modify_backoff_max_s)
    eng._close_backoff[pid] = (fails + 1, now + pd.Timedelta(seconds=wait))


def _just_reopened(shut: Shut, at: pd.Timestamp) -> bool:
    return shut.reopened_at is not None and at - shut.reopened_at < REOPEN_WINDOW


def _first_refusal(eng: Engine, symbol: str, at: pd.Timestamp, now: pd.Timestamp) -> Shut:
    """The record of a symbol's first market-closed refusal. One refused just after its table opened, or while it quotes
    just before that, is at a reopening already: no later edge would say so. `now`, the time of the
    try, counts as quoted: the quote it was decided on may not be the book's yet. Never raises (`Engine._try_close`)."""
    shut = Shut()
    try:
        sessions, quote = _market(eng, symbol)
        if quote is not None:           # None: no book's symbol, its quote is still to be asked for
            quote = max(quote, now) if isinstance(quote, pd.Timestamp) else now
        shut.quote, shut.closed = quote, not _open(sessions, at)
        if shut.closed:
            quoting = isinstance(quote, pd.Timestamp) and abs((at - quote).total_seconds()) < QUOTE_SILENCE_S
            at_open = quoting and _open(sessions, at + REOPEN_WINDOW)
        else:
            at_open = not _open(sessions, at - REOPEN_WINDOW)
        shut.reopened_at = at if at_open else None
    except Exception:       # noqa: BLE001 - the close itself was sent; its wait is then the plain backoff
        log.exception("hours of %s not read after a market-closed refusal", symbol)
    return shut


def _market(eng: Engine, symbol: str) -> tuple[Any, pd.Timestamp | Literal["none"] | None]:
    """The session table and the newest quote of `symbol`: its own book's, whichever book asks. A symbol no book trades
    (the kill switch closes the whole account): its registry profile (None: unknown) and no quote (`_ask_quotes`)."""
    book = eng.books.get(symbol)
    if book is not None:
        tick = book.__dict__.get("_last_tick")
        return book.__dict__.get("sessions"), tick.ts_utc if tick is not None else "none"
    cfg = next(iter(eng.books.values())).__dict__["cfg"]
    spec = registry().by_broker_symbol(cfg.broker_name, symbol)
    return (session_profile(spec.session_profile, cfg.server_tz) if spec is not None else None), None


def reopened(eng: Engine, tick: Tick | None = None) -> None:
    """End the market-closed waits of the active book whose market reopened (module docstring), before its stop check and
    before its retries; the due close, its action and its symbol are kept. Only ever sends a close earlier. `tick`: the
    book's quote of this pass (an account's exits run on it before the book's own pass keeps it). A fault is a tick error
    and leaves the waits as they are; it never stops the exits that follow."""
    if not eng._shut:
        return
    for symbol, shut in list(eng._shut.items()):
        shut.tried = {pid: t for pid, t in shut.tried.items() if pid in eng._close_due}
        if not shut.tried:
            del eng._shut[symbol]
            continue
        try:
            at = eng._host_now()
            sessions, quote = _market(eng, symbol)
            _quoted(eng, shut, tick.ts_utc if tick is not None and symbol == eng.cfg.symbol else quote, sessions, at)
            if not _open(sessions, at):
                shut.closed = True
            elif shut.closed:
                shut.closed, shut.reopened_at = False, at
                _end_waits(eng, shut)
            if _just_reopened(shut, at):
                _end_waits(eng, shut, [p for p, t in shut.tried.items()
                                       if not 0 <= (at - t).total_seconds() < CLOSE_PROTECT_MAX_S])
        except Exception as exc:        # noqa: BLE001 - exits: the wait stands, everything else goes on
            eng.note_tick_error(exc)


def _quoted(eng: Engine, shut: Shut, quote: pd.Timestamp | Literal["none"] | None, sessions: Any,
            at: pd.Timestamp) -> None:
    """A newer quote of the symbol: the first after a silence ends the waits. The window opens with it unless the table
    has the symbol closed for longer than the window yet (a stray weekend quote: one try, then the backoff)."""
    if quote is None or quote == "none":
        shut.quote = shut.quote or quote
        return
    if isinstance(shut.quote, pd.Timestamp) and quote <= shut.quote:
        return
    last, shut.quote = shut.quote, quote
    if last is None or (last != "none" and (quote - last).total_seconds() < QUOTE_SILENCE_S):
        return
    if _open(sessions, at) or _open(sessions, at + REOPEN_WINDOW):
        shut.reopened_at = at
    _end_waits(eng, shut)


def _end_waits(eng: Engine, shut: Shut, pids: list[int] | None = None) -> None:
    for pid in list(shut.tried) if pids is None else pids:
        action, extra, _ = eng._close_due[pid]
        eng._close_due[pid] = (action, extra, None)     # still due; no last try to wait CLOSE_RETRY_MIN_S from
        eng._close_backoff.pop(pid, None)


def _ask_quotes(eng: Engine) -> None:
    """The quotes of the symbols no book trades, for `reopened`: one read a symbol at most every CLOSE_PROTECT_MAX_S, and
    only after this pass's closes were sent. A symbol that cannot be quoted is asked again after QUOTE_SILENCE_S."""
    for symbol, shut in list(eng._shut.items()):
        if symbol in eng.books:
            continue
        at = eng._host_now()
        every = QUOTE_SILENCE_S if shut.quote == "none" else CLOSE_PROTECT_MAX_S
        if shut.asked_at is not None and 0 <= (at - shut.asked_at).total_seconds() < every:
            continue
        shut.asked_at = at
        try:
            _quoted(eng, shut, eng.broker.last_tick(symbol).ts_utc, _market(eng, symbol)[0], at)
        except Exception:       # noqa: BLE001 - a hidden symbol, a terminal fault: the session table and the backoff stand
            shut.quote = shut.quote or "none"


def _other_refusal(eng: Engine, pid: int) -> None:
    """The latest answer for `pid` is not market-closed: a reopening no longer ends its wait."""
    for shut in eng._shut.values():
        shut.tried.pop(pid, None)


def _cap(eng: Engine, pid: int, action: str) -> float:
    """CLOSE_RETRY_MAX_S for a scheduled exit short of the engine's stop on the last quote, else CLOSE_PROTECT_MAX_S
    (also when the stop or the quote is unknown: fail toward the faster retry)."""
    tr, q = eng.open.get(pid), eng._last_tick
    if action not in SCHEDULED_EXITS or tr is None or tr.sl is None or q is None:
        return CLOSE_PROTECT_MAX_S
    px = q.bid if tr.side > 0 else q.ask
    return CLOSE_RETRY_MAX_S if tr.side * (px - tr.sl) > 0 else CLOSE_PROTECT_MAX_S


def refused(eng: Engine, pid: int, now: pd.Timestamp, res: OrderResult, action: str) -> None:
    """A close refused (not market-closed) or raised: tried again CLOSE_RETRY_MIN_S later (`Engine._retry_wait`) for
    CLOSE_FREE_TRIES refusals in a row, then after `_wait_s` up to `_cap` (in the backoff table, whose market-closed
    count is kept)."""
    _prune(eng)
    _other_refusal(eng, pid)
    fails = eng._close_fails[pid] = eng._close_fails.get(pid, 0) + 1
    if fails <= CLOSE_FREE_TRIES:
        eng._close_backoff.pop(pid, None)
        return
    wait = _wait_s(fails, _cap(eng, pid, action))
    eng._close_backoff[pid] = (eng._close_backoff.get(pid, (0, now))[0], now + pd.Timedelta(seconds=wait))
    log.warning("close of position %s refused %d times in a row (retcode %s): next try in %.0f s",
                pid, fails, res.retcode, wait)


def gone(eng: Engine, pid: int, action: str, now: pd.Timestamp) -> None:
    """The due close of a position the broker no longer lists: recorded from its exit deal and forgotten, or (no
    deal yet) kept due, unsent, until the next look after the backoff."""
    tr = eng.open.get(pid)
    if tr is not None:
        try:
            summary, _ = eng._exit_deals(pid, tr)
        except Exception:                   # counted by _read_deals; asked again after the backoff
            summary = None
        if summary is None:
            _prune(eng)
            _other_refusal(eng, pid)
            fails = eng._gone_looks[pid] = eng._gone_looks.get(pid, 0) + 1
            eng._close_backoff[pid] = (eng._close_backoff.get(pid, (0, now))[0],
                                       now + pd.Timedelta(seconds=_wait_s(fails + CLOSE_FREE_TRIES, _cap(eng, pid, action))))
            if fails == 1:
                log.info("position %s is gone at the broker, its exit deal not seen yet: %s is not sent again",
                         pid, action)
            return
        eng._unconfirmed.pop(pid, None)
        eng._note_closed(pid, tr, "broker_close")       # queued before it is forgotten: a raise loses no record
        del eng.open[pid]
        eng.decisions.append({"ts": time.time(), "agent": tr.agent_id, "action": "close_due_gone", "position": pid,
                              "due": action})
    eng._close_due.pop(pid, None)
    eng._close_backoff.pop(pid, None)


def retry_closes(eng: Engine, now: pd.Timestamp) -> None:
    """Every tick: re-send each close the engine decided that has not succeeded (kill switch, weekend loser, time
    exit, hard flat, trail, blackout, engine stop), unless it is backing off after a market-closed refusal or was
    tried less than CLOSE_RETRY_MIN_S ago (`_retry_wait`). The book is the kill switch's (`_read_kill_book`): while
    it closes the whole account, `account_positions()`, so a due close of another symbol is re-sent too. A position
    a book that would list it no longer lists is never sent its close again (`gone`: recorded from its exit deal, else
    kept for `_sweep_closed`); a close of another symbol missing from the fallback book (the engine's symbol only)
    stays due (BACKLOG 62, trading-safety C3). An unreadable book skips this tick. Each close on its own (`each`)."""
    cost_probe.hold_exits(eng, now)       # the scheduled probes' 30 s close, every pass, never gated; never raises
    exploration.exits(eng, now)           # the 1m/5m arms' holds on the host clock, likewise
    reopened(eng)
    _retry_due(eng, now)
    _ask_quotes(eng)                      # after the closes: a slow read holds none of them back


def _retry_due(eng: Engine, now: pd.Timestamp) -> None:
    """`retry_closes`' due closes that are not waiting."""
    due = [pid for pid in eng._close_due if not eng._retry_wait(pid, now)]
    if not due:
        return
    if terminal_account.changed(eng):     # R1: by ticket, exits never gated
        return terminal_account.retry_closes(eng, due, now)
    read = eng._read_kill_book("closes are retried next tick")
    if read is None:
        return
    positions, complete = read
    live = {p.position_id for p in positions}

    def retry(pid: int) -> None:
        action, extra, _ = eng._close_due[pid]
        if pid in live:
            eng._gone_looks.pop(pid, None)
            eng._try_close(pid, action, now, **extra)
        # the fallback is complete for the engine's symbol (every due close names its symbol, `_try_close`), so
        # only another symbol's close, or one that names none, waits for an account read
        elif complete or extra.get("symbol") == eng.cfg.symbol:
            gone(eng, pid, action, now)   # recorded from its exit deal, never sent again
    each(eng, "close retry", {pid: pid for pid in due}, retry)
    eng._save_orders()


def stop_check(eng: Engine, t: Tick) -> None:
    """Every tick: a trade whose exit-side price is at or through the stop this engine set (`tr.sl`) while the
    broker's stop is looser or missing (a trail or weekend `modify` that was rejected, a stop lost at the broker)
    is closed at market, so the engine's stop and the broker's cannot diverge for the rest of a bar. Where the
    broker's stop is in place the server executes it. Automatic: never gated; a failing close is retried every
    tick (`_try_close`), backed off only when the broker says the market is closed (the broker's own stop stays in
    place meanwhile) and only until it reopens (`reopened`). A positions() read that fails skips this tick; the next tick
    retries. Each trade on its own."""
    now = t.ts_utc
    reopened(eng, t)
    through: dict[int, tuple[int, OpenTrade]] = {}

    def judge(x: tuple[int, OpenTrade]) -> None:
        pid, tr = x
        if tr.sl is not None and tr.side * ((t.bid if tr.side > 0 else t.ask) - tr.sl) <= 0 \
                and not eng._retry_wait(pid, now):
            through[pid] = x
    each(eng, "stop check", {pid: (pid, tr) for pid, tr in eng.open.items()}, judge)
    if not through:
        return
    if terminal_account.changed(eng):     # R1: by ticket, exits never gated
        return terminal_account.stop_closes(eng, list(through.values()), now)
    positions = eng._read_positions("the engine stop check is retried next tick")
    if positions is None:
        return
    live: dict[int, Any] = {p.position_id: p for p in positions}

    def close(x: tuple[int, OpenTrade]) -> None:
        pid, tr = x
        pos = live.get(pid)
        if pos is None or (pos.sl is not None and tr.sl is not None and tr.side * (tr.sl - pos.sl) <= 1e-9):
            return                                        # gone, or the broker's stop is at least as tight
        eng._try_close(pid, "engine_stop_close", now, sl=tr.sl, broker_sl=pos.sl)
    each(eng, "engine stop close", through, close)
    eng._close_backoff = {k: v for k, v in eng._close_backoff.items() if k in eng.open or k in eng._close_due}
    eng._save_orders()


def published(eng: Engine) -> dict[str, Any]:
    """`closes_due_since` of the engine's state file, for health (`check_engine`): each close still due, in every book, and
    the first state write that saw it due since its market was last closed (`open_since`; None while it is closed,
    `_trading`), on the engine's clock, and whether the broker no longer lists the position (`gone`: only its exit deal is
    awaited). No key while nothing is due, None when it could not be told. Reporting only: no exit reads it, never
    raises."""
    try:
        now = eng._host_now()
        seen = eng.__dict__.get("_closes_open_since", {})
        since: dict[tuple[str, int], pd.Timestamp | None] = {}
        rows = []
        for b in eng.books.values():
            d = b.__dict__
            open_: dict[str, bool] = {}
            for pid, (action, extra, _) in sorted((d.get("_close_due") or {}).items()):
                key = (d["cfg"].symbol, pid)
                symbol = extra.get("symbol") or key[0]
                if symbol not in open_:
                    open_[symbol] = _trading(eng, symbol, now)
                trading = open_[symbol] and not _shut_and_silent(eng, (d.get("_shut") or {}).get(symbol), symbol, pid, now)
                at = since[key] = (seen.get(key) or now) if trading else None
                rows.append({"position": pid, "symbol": symbol, "action": action,
                             "open_since": at.isoformat() if at is not None else None,
                             "gone": pid in (d.get("_gone_looks") or {})})
        eng.__dict__["_closes_open_since"] = since
        return {"closes_due_since": rows} if rows else {}
    except Exception:       # noqa: BLE001 - reporting only: never stops the state write
        log.exception("due closes not published")
        return {"closes_due_since": None}


def _trading(eng: Engine, symbol: str, now: pd.Timestamp) -> bool:
    """Whether `symbol` trades now on its own hours, whichever book its close is due in: its session table (another
    instrument's narrowed by its profile, which holds its exchange's holidays) less, for metals, the CME closures and
    early halts. A table that cannot say, or a symbol nothing here knows, counts as open."""
    book = eng.books.get(symbol)
    sessions = (book.__dict__.get("entry_sessions") if book is not None else None) or _market(eng, symbol)[0]
    if not _open(sessions, now):
        return False
    try:
        return sessions.profile != "metals" or bool(sessions.expected_open(pd.DatetimeIndex([now]))[0])
    except Exception:       # noqa: BLE001 - as `_open`: never hides a close that is stuck
        return True


def _shut_and_silent(eng: Engine, shut: Shut | None, symbol: str, pid: int, now: pd.Timestamp) -> bool:
    """The broker's last answer to this close was market-closed and it has not quoted the symbol since: closed, whatever
    the tables say (its own early close). A feed that is dead in market hours has its own FAIL."""
    if shut is None or pid not in shut.tried:
        return False
    quote = _market(eng, symbol)[1] or shut.quote
    return isinstance(quote, pd.Timestamp) and (now - quote).total_seconds() >= QUOTE_SILENCE_S


def _open(sessions: Any, now: pd.Timestamp) -> bool:
    try:
        return sessions.entry_block(now) is None
    except Exception:       # noqa: BLE001 - a table that cannot say never hides a close that is stuck
        return True
