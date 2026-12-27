"""Open trades age at each base close, including the closes missed while the engine was down (backlog 161; the count
moved out of `Engine._manage_open`, ADR 0023 runner split).

Design rule (`Engine.on_bar_close`): "position management stays on the base clock". A trade's label counts every bar
of the market, so a close the engine never saw (a restart, a deploy, a crash) still belongs to the hold:

* each open trade carries `bars_through`, the last base close counted in its `bars_held`, in the same orders-file
  record, so a save at any moment never splits the two. A close at or before it is never counted again (a restart
  whose first quote is stamped before a close the previous engine processed re-closes that bar);
* at the first base close this engine counts, a trade is credited the closes strictly between its `bars_through` and
  that close whose bar the market was open for: a base bar counts when any of its minutes is in
  `SessionTable.expected_open`, the engine's session table (D13: the broker's session windows when loaded, else the
  static rule on the server clock; ADR 0062 always-open tables keep their pauses) less the exchange holidays, the
  calendar the history gap guard uses. A weekend, the daily break or a holiday never counts;
* at that close its time exit fires when the credit makes it due, and an exit policy's hard flat fires there too
  (engine/below_floor.py's rule), above or below the 400-bar floor, when the policy timeframe's close at or after the
  deadline (the close its label flattens at) fell inside the downtime; one still ahead is left to that close;
* the credit is logged per trade and summed in `downtime_bars` (orders file, then the closed-trade record): such a
  trade's time exit or hard flat comes at the restart close, not at its label's deadline (quant review Q-2).

The same any-minute rule counts the time barrier's bars (`open_bars`, backlog 164; `time_barrier`), so the barrier and
the catch-up agree on a hold. The barrier runs on dead-feed passes and, with the bar-close grace, on every valid pass
(trading-safety R1, 2026-12-02: a valid quote with a frozen stamp closes no bar). The last processed base close is
saved with the orders file before its decisions run (`processed`) and restored at start (`restore`, backlog 163): a
restart never decides a close twice.

Exits only get earlier than before, never later. A trade with no `bars_through` (saved before it existed: the first
deploy; adopted at the broker) counts from its next close, as before. A session table that cannot answer credits
nothing (logged); a downtime longer than CATCH_UP_DAYS is credited its first CATCH_UP_DAYS. Closes this engine skipped
while running (a failed positions read, a bar no tick fell in) are not credited to `bars_held`; the time barrier
still counts an open bar no tick fell in (R1). Automatic, never gated."""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from goldbot.config import tf_seconds
from goldbot.data.calendar import SessionTable
from goldbot.engine import below_floor, broker_bars
from goldbot.engine.exit_guard import each

if TYPE_CHECKING:
    from goldbot.engine.runner import Engine
    from goldbot.engine.store import OpenTrade
    from goldbot.execution.broker import Tick
    from goldbot.telegram.approvals import Proposal

log = logging.getLogger(__name__)

CATCH_UP_DAYS = 92      # bounds the one-off minute scan of a stale orders file; any hold ends well inside it


def missed_closes(sessions: SessionTable, sec: int, after: pd.Timestamp, before: pd.Timestamp) -> int:
    """Base closes strictly between the closes `after` and `before` whose `sec`-second bar has a minute the market
    was open for (`SessionTable.expected_open`); 0 when the table cannot answer."""
    n = min(int((before - after).total_seconds() // sec) - 1, CATCH_UP_DAYS * 86400 // sec)
    return _open_count(sessions, sec, after, n, "the downtime catch-up (%s): credited nothing")


def open_bars(sessions: SessionTable, sec: int, base: pd.Timestamp, now: pd.Timestamp) -> int:
    """The time barrier's count (`time_barrier`; backlog 164, moved out of runner.py): whole `sec`-second
    bars from `base` to `now` that `missed_closes`' rule counts (a minute in `SessionTable.expected_open`), so the
    no-quote barrier and the downtime catch-up agree on a hold; at most 7 days of bars. 0 when the table cannot answer
    (the time exit then waits for a bar close; the broker's stop stays in place)."""
    n = min(int((now - base).total_seconds() // sec), 7 * 86400 // sec)
    return _open_count(sessions, sec, base, n, "the priceless time barrier (%s)")


class Barrier:
    """The time barrier's state on the engine (`Engine.barrier`; moved out of runner.py, ADR 0023 line cap)."""

    def __init__(self) -> None:
        self.counts: dict[int, tuple[int, int, int]] = {}   # pid -> (base, whole bars, open bars): the per-bar memo
        self.first_pass: pd.Timestamp | None = None         # this process's first valid pass, on its clock (L5)
        self.unread: dict[int, int] = {}                    # pid -> closes since bars_through with no readable book
        self.pending: dict[int, int] = {}                   # downtime credits added when recorded closed (M1)


def valid_pass(eng: Engine, t: Tick) -> None:
    """Every valid pass, after its bar close (trading-safety R1, 2026-12-02): `time_barrier` with the bar-close grace
    (broker_bars.GRACE = runner.BAR_CLOSE_GRACE_S, tested), unless a close is held for its broker bar (that close runs
    its time exits at once: broker_bars._held_exits). Its rows say `clock: host` live, `tick` in a replay. The first
    valid pass's clock (`Barrier.first_pass`) is set at the top of `Engine._on_tick`, before any step that may raise."""
    now = eng._now(t)
    if eng.broker_m1.held is None:
        time_barrier(eng, now, now - broker_bars.GRACE, counted_only=True,
                     clock="host" if eng.cfg.live_clock else "tick")


def time_barrier(eng: Engine, now: pd.Timestamp, through: pd.Timestamp, *, counted_only: bool = False,
                 **extra: object) -> None:
    """The time barrier on the clock (`open_bars`): a trade whose `bars_held` plus the open bars from the last close
    counted in it (`counted_through`, never before its entry bar) to `through` reaches `max_bars` is closed `time_exit`
    at `now`. The dead-feed path passes `through` = now once quotes have been invalid for QUOTE_DEAD_S
    (`Engine._host_clock_exits`); every valid pass passes now less BAR_CLOSE_GRACE_S (trading-safety R1, 2026-12-02):
    a decision bar closes only when a quote is stamped in the next bar, so a valid quote with a frozen stamp closed no
    bar and the exit waited for a fresh tick, while the label counts every open bar. A bar counted here is one the
    bar-close path would have counted at the same moment or one it never closed, so an exit only gets earlier;
    `bars_held` is never written (the bar closes stay its only writer) and nothing but a close is ever sent.

    `counted_only` (the valid pass): a trade with bars held > 0 but no known counted close (a cold start before its
    first close, an adopted or pre-`bars_through` trade) is left to the bar closes, since counting from its entry bar
    would count its held bars twice and close it before its label's hold; one with no bars held counts from its entry
    bar (nothing to count twice). The dead-feed path counts every such trade from its entry bar (safety review S-2:
    its exit is then never later).

    A trade restored from the orders file and closed here before this engine counted any close (a downtime made it
    overdue) is recorded like the catch-up at a first close (`age`, quant review Q-2 / R-1): the open closes between
    its `bars_through` and this engine's first valid pass (the host clock live, `Barrier.first_pass`: a frozen
    pre-downtime stamp never shortens it, safety review L5) are held in `Barrier.pending` and added to
    `downtime_bars` when the position is recorded closed (`closed_record.note_closed`), whichever path closes it (this
    close, a `_retry_closes` retry after a refusal, the broker; safety review M1), so label-vs-live reconciliation can
    exclude it. `age` drops the pending credit when it credits the same closes at the first counted close, so they
    are counted once; it lives in memory only, so a restart credits from `bars_through` again, never twice. Rows are
    tagged `source: time_barrier`.

    Called every pass: the session table is read only when the elapsed whole bars could make the trade due, and once
    per trade and bar (`Barrier.counts`), so a frozen weekend quote never rescans the window on every pass;
    bar starts are integer epoch seconds, never a Timestamp floor per trade and pass."""
    sec = tf_seconds(eng.cfg.decision_tf)
    through_s = int(through.timestamp())
    memo: dict[int, tuple[int, int, int]] = {}

    def judge(x: tuple[int, OpenTrade]) -> None:
        pid, tr = x
        opened = tr.opened_utc or tr.entry_bar_ts
        last = counted_through(eng, tr)                  # its bars_held's last close, when known
        bases = [int(x.timestamp()) // sec * sec for x in (last, opened) if x is not None]
        if pid in eng._close_due or not bases or (counted_only and last is None and tr.bars_held > 0):
            return
        base_s = max(bases)
        whole = (through_s - base_s) // sec
        if tr.bars_held + whole < tr.max_bars:           # open_bars <= whole: cannot be due, no table read
            return
        seen = eng.barrier.counts.get(pid)
        if seen is not None and seen[:2] == (base_s, whole):
            n = seen[2]
        else:
            n = open_bars(eng.sessions, sec, pd.Timestamp(base_s, unit="s", tz="UTC"), through)
        memo[pid] = (base_s, whole, n)
        if tr.bars_held + n >= tr.max_bars:
            if last is not None and eng._first_counted is None:          # restored: closes missed while down
                start = eng.barrier.first_pass if eng.barrier.first_pass is not None else through
                credit = missed_closes(eng.sessions, sec, last, start.floor(f"{sec}s") + pd.Timedelta(seconds=sec))
                if credit:
                    log.info("position %s credited %d base bar(s) closed while the engine was down (%s to %s) "
                             "at its time barrier", pid, credit, last, start)
                    eng.barrier.pending[pid] = credit    # added when it is recorded closed (note_closed)
            eng._try_close(pid, "time_exit", now, source="time_barrier", **extra)
    each(eng, "time barrier", {pid: (pid, tr) for pid, tr in eng.open.items()}, judge)
    eng.barrier.counts = memo


def _open_count(sessions: SessionTable, sec: int, start: pd.Timestamp, n: int, unusable: str) -> int:
    """Of the `n` consecutive `sec`-second bars from `start`, those with a minute in `SessionTable.expected_open`."""
    if n <= 0:
        return 0
    per = max(sec // 60, 1)
    try:
        minutes = pd.date_range(start, periods=n * per, freq="60s")
        open_ = np.asarray(sessions.expected_open(minutes), dtype=bool).reshape(n, per)
    except Exception as exc:                          # noqa: BLE001 - a broken table never closes a trade
        log.warning("session table unusable for " + unusable, type(exc).__name__)
        return 0
    return int(open_.any(axis=1).sum())


def processed(eng: Engine, close: pd.Timestamp) -> None:
    """Backlog 163: `close` is being processed. It is saved with the orders file before its decisions run, so a restart
    (`restore`) never decides it again, even after a crash inside it (its exits are then the downtime catch-up's). A
    failed save is a tick error (entries blocked until a clean close); the close still runs its exits."""
    eng._closed_through = close
    eng._guard(eng._save_orders)


def counted_through(eng: Engine, tr: OpenTrade) -> pd.Timestamp | None:
    """The last close counted in `tr.bars_held`, for the dead-feed time barrier: its `bars_through`; without one (an
    orphan adopted at start, a trade saved before the field) the last close this engine processed itself, never one
    restored from the orders file (safety review S-2: the barrier then counts from the entry bar, as before 163, so
    its exit is never later); None when neither is known."""
    if tr.bars_through is not None:
        return tr.bars_through
    return eng._closed_through if eng._first_counted is not None else None


def archived(eng: Engine, p: Proposal) -> None:
    """A proposal published before the restart, archived at start (`Engine._archive_stale_proposals`): its id joins
    `_restart_archived` (`_retired_proposal` never raises it again) and the archive is journalled `restart_archived`
    now. Before backlog 163 the journal row came only from re-deciding its bar close, which a restart no longer does
    (`restore`); the archive and the old card's expiry never depended on it."""
    eng._restart_archived.add(p.proposal_id)
    eng.decisions.append({"ts": time.time(), "agent": p.agent_id, "action": "restart_archived",
                          "proposal": p.proposal_id})


def restore(eng: Engine, closed_through: pd.Timestamp | None) -> None:
    """Backlog 163, at start (`Engine._load_orders`): the last base close the previous engine processed. A quote
    stamped before it is a late tick and its bar is never closed again (`Engine._due_close`), so a signal RiskGate
    refused at that close is never re-decided at a later price; the exploration step starts after it too. Journalled.
    None (an older orders file, or no close processed yet): as before. One later than the host clock plus a decision
    bar (a broker clock that ran ahead) is ignored and journalled (safety review S-3): it would stop every close.
    The exploration minute pass (1m/5m) starts after the last complete minute itself (`exploration.start_minute`,
    backlog 174), with or without an orders file."""
    if closed_through is None:
        return
    ahead = eng.clock() + pd.Timedelta(seconds=tf_seconds(eng.cfg.decision_tf))
    if closed_through > ahead:                        # safety review S-3: a broker clock that ran ahead
        log.warning("restart: the saved last close %s is ahead of the host clock: ignored", closed_through)
        eng.decisions.append({"ts": time.time(), "agent": None, "action": "restart_closed_through_ignored",
                              "close": closed_through.isoformat()})
        return
    eng._closed_through = closed_through
    if eng.exploration is not None and eng.exploration.last_close is None:
        eng.exploration.last_close = closed_through
    log.info("restart: bar closes up to %s were processed before; none is decided again", closed_through)
    eng.decisions.append({"ts": time.time(), "agent": None, "action": "restart_closed_through",
                          "close": closed_through.isoformat()})


def unread(eng: Engine) -> None:
    """A base close whose positions read failed counted no bar (`Engine._manage_open`): it is owed to each open trade and
    added at its next counted close (`age`), so a failed read never makes a time exit later. In memory: a restart credits
    the closes since `bars_through` itself."""
    close, seen = eng._closed_through, eng.barrier.unread
    for pid, tr in eng.open.items():
        since = tr.bars_through or tr.opened_utc or tr.entry_bar_ts
        if close is not None and since is not None and close > since:
            seen[pid] = seen.get(pid, 0) + 1


def age(eng: Engine, live: set[int]) -> None:
    """One base close for every open trade the broker still holds: `bars_held` + 1, plus at this engine's first
    counted close the closes missed while it was down (logged, and summed in `downtime_bars`); then the due time exits
    and, at that first close, the hard flats whose policy close was missed."""
    close = eng._closed_through
    if eng._first_counted is None:
        eng._first_counted = close
    first = eng._first_counted
    sec = tf_seconds(eng.cfg.decision_tf)
    before = {pid: tr.bars_through for pid, tr in eng.open.items()} if close is not None and close == first else {}
    trades = {pid: (pid, tr) for pid, tr in eng.open.items() if pid in live}   # the others wait for their exit deal

    def count(x: tuple[int, OpenTrade]) -> None:
        pid, tr = x
        if close is None or tr.bars_through is None or close > tr.bars_through:   # never a close counted already
            owed = eng.barrier.unread.pop(pid, 0)
            if close is not None and first is not None and tr.bars_through is not None and tr.bars_through < first:
                owed = 0                            # the missed closes hold them already
                n = missed_closes(eng.sessions, sec, tr.bars_through, min(first, close))
                if n:
                    log.info("position %s credited %d base bar(s) closed while the engine was down (%s to %s)",
                             pid, n, tr.bars_through, close)
                tr.bars_held += n
                tr.downtime_bars += n
                eng.barrier.pending.pop(pid, None)  # the same closes a refused barrier close held (M1): once
            tr.bars_held += 1 + owed
            tr.bars_through = close
        if tr.bars_held >= tr.max_bars and pid not in eng._close_due:
            eng._try_close(pid, "time_exit", None)    # forgotten only once the close succeeds
    each(eng, "bar count and time exit", trades, count)
    eng.barrier.unread = {k: n for k, n in eng.barrier.unread.items() if any(k in b.__dict__["open"] for b in eng.books.values())}
    if close is not None and close == first:
        missed: set[int] = set()

        def judge(x: tuple[int, OpenTrade]) -> None:
            if _flat_close_missed(x[1], before.get(x[0]), close):
                missed.add(x[0])
        each(eng, "missed hard flat check", {pid: (pid, tr) for pid, tr in eng.open.items()}, judge, due=missed)
        below_floor.hard_flats(eng, close, live & missed)


def _flat_close_missed(tr: OpenTrade, counted: pd.Timestamp | None, first: pd.Timestamp) -> bool:
    """Safety review S-b: the label flattens at the first close of the policy's own timeframe at or after `flat_at`.
    Only when that close fell between the last close counted before the restart and this engine's first close was it
    missed; otherwise (still ahead, seen before the restart, unknown: no `bars_through`, or a 1d policy, whose close is
    the feature day's) the normal path flattens it at that close."""
    if tr.policy is None or tr.flat_at is None or counted is None or tr.timeframe in (None, "1d"):
        return False
    tf = tf_seconds(tr.timeframe or "")
    due = pd.Timestamp(-(-int(pd.Timestamp(tr.flat_at).timestamp()) // tf) * tf, unit="s", tz="UTC")
    return counted < due < first
