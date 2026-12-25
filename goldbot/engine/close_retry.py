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
- Trading-safety H-1 (2026-12-24: the wait of the 1,054th refusal in a row raised OverflowError on every pass, and every
  later exit of the tick was skipped): every doubling wait is `backoff_s`, which never raises, and every exit loop
  (`retry_closes`, `stop_check`, the kill switch, `terminal_account`) goes through `exit_guard.each`: one position that raises
  is a tick error (entries blocked) and never stops the exit of another.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

import pandas as pd

from goldbot.engine import cost_probe, exploration, terminal_account
from goldbot.engine.exit_guard import each

if TYPE_CHECKING:
    from goldbot.engine.runner import Engine
    from goldbot.engine.store import OpenTrade
    from goldbot.execution.broker import OrderResult, Tick

log = logging.getLogger("goldbot.engine")

CLOSE_FREE_TRIES = 30         # refusals in a row retried every CLOSE_RETRY_MIN_S (a requote clears) before the backoff
CLOSE_RETRY_MAX_S = 30.0      # the longest wait between two tries of a refused scheduled exit
CLOSE_PROTECT_MAX_S = 5.0     # the longest wait between two tries of any other refused close
SCHEDULED_EXITS = frozenset({"cost_probe_hold", "exploration_hold", "time_exit"})
MAX_DOUBLINGS = 60            # past every cap; the count of refusals itself has no limit


def backoff_s(first: float, doublings: int, cap: float) -> float:
    """The wait `first` doubled `doublings` times, at most `cap` seconds. Never raises, whatever the count."""
    return float(min(first * 2 ** min(doublings, MAX_DOUBLINGS), cap))


def _wait_s(fails: int, cap: float = CLOSE_RETRY_MAX_S) -> float:
    from goldbot.engine.runner import CLOSE_RETRY_MIN_S
    return backoff_s(CLOSE_RETRY_MIN_S, max(fails - CLOSE_FREE_TRIES, 0), cap)


def _counts(eng: Engine, key: str) -> dict[int, int]:
    """A per-position count of this engine, pruned to the closes still due."""
    counts: dict[int, int] = {k: v for k, v in eng.__dict__.get(key, {}).items() if k in eng._close_due}
    eng.__dict__[key] = counts
    return counts


def refusals(eng: Engine, pid: int) -> int:
    """The close of `pid` refused this many times in a row (not market-closed)."""
    return int(eng.__dict__.get("_close_fails", {}).get(pid, 0))


def market_closed(eng: Engine, pid: int) -> None:
    """A market-closed refusal ends the refusals in a row (its own backoff counts it)."""
    eng.__dict__.get("_close_fails", {}).pop(pid, None)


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
    counts = _counts(eng, "_close_fails")
    fails = counts[pid] = counts.get(pid, 0) + 1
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
            looks = _counts(eng, "_gone_looks")
            fails = looks[pid] = looks.get(pid, 0) + 1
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
    place meanwhile). A positions() read that fails skips this tick; the next tick retries. Each trade on its own."""
    now = t.ts_utc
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
    the first state write that saw it due since its market was last closed (`open_since`; None while it is closed), on
    the engine's clock. No key while nothing is due. A session table that cannot say counts as open. Reporting only: no
    exit reads it, never raises."""
    try:
        now = eng._host_now()
        seen = eng.__dict__.get("_closes_open_since", {})
        since: dict[tuple[str, int], pd.Timestamp | None] = {}
        rows = []
        for b in eng.books.values():
            d = b.__dict__
            due = d.get("_close_due") or {}
            open_ = not due or _open(d.get("sessions"), now)
            for pid, (action, extra, _) in sorted(due.items()):
                key = (d["cfg"].symbol, pid)
                at = since[key] = (seen.get(key) or now) if open_ else None
                rows.append({"position": pid, "symbol": extra.get("symbol") or key[0], "action": action,
                             "open_since": at.isoformat() if at is not None else None})
        eng.__dict__["_closes_open_since"] = since
        return {"closes_due_since": rows} if rows else {}
    except Exception:       # noqa: BLE001 - reporting only: never stops the state write
        log.exception("due closes not published")
        return {"closes_due_since": None}


def _open(sessions: Any, now: pd.Timestamp) -> bool:
    try:
        return sessions.entry_block(now) is None
    except Exception:       # noqa: BLE001 - a table that cannot say never hides a close that is stuck
        return True
