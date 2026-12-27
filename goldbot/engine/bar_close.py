"""The work of a base bar close (`Engine.on_bar_close`) and the exits of an account refresh, moved out of runner.py (its
line cap, ADR 0023).

EXIT-SKIPPED-ON-FAILED-READ (trading-safety review 2026-12-27): "a failed account, position or frame read never delays an
exit". A step that raises (the account read, the bars, a feature build, a decision) stops every entry of this close, never
an exit: the time exits, the trails, the exit policies of every timeframe and the blackout closes still run, each on its
own, and the first error is raised after them (a tick error: entries blocked until a clean close). `RefreshExits` does the
same inside one account refresh: the Friday rule, the blackout read and the drawdown stage."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from goldbot.config import tf_seconds
from goldbot.data.timeutil import floor_tf
from goldbot.engine import (
    below_floor,
    books,
    cost_probe,
    exploration,
    history,
    key_zones,
    policy_exits,
    shadow_replay,
)
from goldbot.risk.gate import Stage

if TYPE_CHECKING:
    from goldbot.engine.runner import Engine
    from goldbot.execution.broker import AccountInfo, Tick

log = logging.getLogger("goldbot.engine")


class RefreshExits:
    """The exits one account refresh owes, each tried once whatever raises before it. `Engine._refresh_account` calls them
    in its own order (blackout, Friday rule, stage); when it raises, `rest` runs those it had not reached."""

    def __init__(self, eng: Engine, tick: Tick) -> None:
        self.eng, self.tick, self.now = eng, tick, eng._now(tick)
        self.account: AccountInfo | None = None     # this refresh's read, once the risk period and the HWM took it
        self.tried: set[str] = set()

    def blackout(self) -> None:
        self.tried.add("blackout")
        st = self.eng.state
        if self.eng.cfg.news_blackout:
            ev = self.eng._blackout(self.tick.ts_utc, self.now)
            st.in_blackout, st.blackout_kind = ev is not None, (ev.get("kind") or "tier1") if ev else None

    def clock(self) -> None:
        self.tried.add("clock")
        self.eng._server_clock(self.now, self.tick)

    def stage(self) -> None:
        """The drawdown stage machine and its kill switch. Never judged on an equity that was not read, or before the
        risk-period roll and the high-water mark took this read (a withdrawal would look like a loss): then only a book
        already halted is closed again, as each refresh does."""
        self.tried.add("stage")
        eng, acc, st = self.eng, self.account, self.eng.state
        if acc is None:
            if st.stage == Stage.HALTED:
                eng._kill_switch(everything=False)
            return
        st.equity_unconfirmed = eng._equity_unconfirmed(acc, self.now)
        stage = st.stage
        if eng.gate.stage_step(st, cost_probe._phase_file(eng)) != stage:     # ADR 0097: frozen when unlimited
            if st.stage == Stage.HALTED:
                eng._halted_at = self.now
                eng._kill_everything = True   # F1: decided before any I/O and saved just below, never one read's argument
            # survives a restart at once; a failed save never raises, so it cannot skip or narrow the flatten below
            eng._save_risk_state_now("the stage change")
        eng.gate.rm_read(st)               # ADR 0106: two agreeing account reads at 2 % latch the day (review M1)
        if st.rm_daily_stop != eng._rm_daily_stop_saved:
            # ADR 0106: the 2% stop survives a restart at once, whichever check latched it (a failed save retries here)
            if eng._save_risk_state_now("the real-money daily stop"):
                eng._rm_daily_stop_saved = st.rm_daily_stop
        if st.stage == Stage.HALTED:
            eng._kill_switch(everything=stage != Stage.HALTED)

    def rest(self) -> None:
        """After the refresh raised: the exits it had not reached, each guarded. A refresh that raises is tried again every
        pass; the Friday rule keeps the refresh's own cadence (state_every_s), so a stop the broker rejects is not sent
        several times a second (a refused close has its own retry, `_retry_closes`)."""
        eng, at = self.eng, self.now          # the engine's clock: a frozen quote stamp never holds the rule back
        for name, step in (("blackout", self.blackout), ("clock", self.clock), ("stage", self.stage)):
            if name in self.tried:
                continue
            if name == "clock":
                last = eng._clock_rest_at
                if last is not None and 0 <= (at - last).total_seconds() < eng.cfg.state_every_s:
                    continue
                eng._clock_rest_at = at
            eng._guard(step)


def unprocessed(eng: Engine, bar_open: pd.Timestamp) -> bool:
    """After a pass that raised: the bar the last tick fell in has closed and its close was not processed yet (the error
    came before `downtime.processed`), so it must stay due for the next pass."""
    if eng.last_bar_close is None or bar_open <= eng.last_bar_close:
        return False
    close = eng.last_bar_close + pd.Timedelta(seconds=tf_seconds(eng.cfg.decision_tf))
    return eng._closed_through is None or close > eng._closed_through


def run(eng: Engine, close_ts: pd.Timestamp, last_tick: Tick) -> list[dict]:
    """Every base (decision_tf) bar. Each agent decides on its own timeframe, so a 1h agent is evaluated only at closes
    that complete a 1h bar; position management stays on the base clock (engine/below_floor.py). After the first error
    of the close nothing decides an entry, every exit still runs, and that error is raised."""
    errs: list[Exception] = []

    def attempt(fn: Callable[..., Any], *a: Any) -> Any:
        try:
            return fn(*a)
        except Exception as exc:                 # noqa: BLE001 - raised after this close's exits
            errs.append(exc)
            return None

    attempt(eng._rebuild_bars)
    stale = errs[0] if errs else None      # the bars may miss this close's minutes: no trail counts as judged on them
    eng._dq_bar_events, eng._dq_pending = eng._dq_pending, []   # this close decides on the bars it just saw
    if eng._dq_bar_events and eng.store is not None:
        attempt(books.append_dq, eng, eng._dq_bar_events)
    complete = eng.bars_1m[eng.bars_1m["visible_at"] <= close_ts]
    before = len(errs)
    base = attempt(eng._frame, complete, eng.cfg.decision_tf, close_ts) if len(complete) >= 400 else None
    lost = errs[before] if len(errs) > before else None          # the base frame raised
    if base is None and lost is None:      # too few bars to decide: exits still run (backlog 160, R124)
        below_floor.manage(eng, complete, close_ts)
        if errs:
            raise errs[0]
        return []
    if base is not None:
        eng._last_atr = float(base.atr.iloc[-1]) if np.isfinite(base.atr.iloc[-1]) else eng._last_atr
        try:
            eng._update_ladder(complete)
        except Exception as exc:                 # noqa: BLE001 - reporting only: a bar close never fails on it
            log.warning("milestone ATR not updated: %s", type(exc).__name__)
    attempt(eng._refresh_account, last_tick)
    attempt(eng._manage_open, base.dec if base is not None else complete)
    exploration.trail(eng, close_ts)    # H-80 BXR's runner stop and its virtual twins; never gated, never raises
    attempt(eng.center.sweep_expired)
    fam_w: dict[str, float] = {}
    if not errs and base is not None and eng.agents:
        fam_w = attempt(lambda: eng.allocator.weights(eng._regime(base.X, close_ts))) or {}   # agents' only input
    decisions: list[dict] = []
    tfs = {a.timeframe for a in eng.agents.values()} | {eng.cfg.decision_tf}
    tfs |= {t.timeframe for t in eng.open.values() if t.policy is not None and t.timeframe}
    frames: dict[str, Any] = {} if base is None else {eng.cfg.decision_tf: base}
    if eng.shadow is not None:             # open shadow trades keep ageing after their agent leaves the set
        tfs |= {t.timeframe for b in eng.shadow.books.values() for t in b.open}
    gaps = attempt(history.window_gaps, eng, complete)
    attempt(shadow_replay.catch_up, eng, complete, close_ts)   # backlog 165: before the trades advance
    for tf in sorted(tfs, key=tf_seconds):
        on_close = tf == "1d" or int(close_ts.timestamp()) % tf_seconds(tf) == 0
        if not on_close and not policy_exits.owed(eng, tf):
            continue                       # cheap pre-check: this close does not complete an intraday bar of tf
        fr, failed = base, lost
        if tf != eng.cfg.decision_tf:      # one timeframe's failure never skips another's exits
            before = len(errs)
            fr = attempt(eng._frame, complete, tf, close_ts)
            failed = errs[before] if len(errs) > before else None
        at_close = fr is not None and pd.Timestamp(fr.dec["visible_at"].iloc[-1]) == close_ts
        attempt(_policy_round, eng, tf, fr, failed or stale, close_ts, at_close)
        if fr is None or not at_close:
            continue
        frames[tf] = fr
        attempt(_decide, eng, tf, fr, gaps, fam_w, close_ts, last_tick, errs, decisions)
    attempt(eng._blackout_close, complete, close_ts, frames)
    if errs:
        raise errs[0]                          # a tick error, entries blocked until a clean close
    cost_probe.step(eng, close_ts, last_tick)       # ADR 0037: at most one min-lot probe, on a flat demo account
    if eng.book is eng.primary:                    # gold's zones (the account's chart), display only
        books.timed(eng, "zones", key_zones.update, eng, complete, close_ts)   # after its decisions; never raises
    if eng.shadow is not None:
        eng.shadow.save(close_ts)
    eng._write_state()
    eng.flush_journal()
    return decisions


def _policy_round(eng: Engine, tf: str, fr: Any, failed: Exception | None, close_ts: pd.Timestamp,
                  at_close: bool) -> None:
    """The exit policies of `tf` at this base close: at tf's own close all of them; between two of them only those whose
    last round failed or did not run (`policy_exits.owed`), judged as at tf's last close. A frame that raised, or one
    not there yet, still leaves the hard flat, which needs only the deadline; an intraday close whose own bar is
    missing is judged on the bars there are."""
    dec = None if fr is None else fr.dec
    if at_close:
        eng._manage_policies(tf, dec, close_ts, lost=failed)
    elif tf == "1d":                    # its close is the feature day's: only the frame knows it
        if dec is None and failed is None:
            return                      # no daily bars yet: nothing can be judged, so a standing fault stands
        only = None if dec is None else policy_exits.owed(eng, tf)
        if only is None or only:
            at = close_ts if dec is None else pd.Timestamp(dec["visible_at"].iloc[-1])
            eng._manage_policies(tf, dec, at, only=only, lost=failed, hard_flat=dec is not None)
    else:
        last = floor_tf(pd.DatetimeIndex([close_ts]), tf_seconds(tf))[0]
        eng._manage_policies(tf, dec, last, only=None if last == close_ts else policy_exits.owed(eng, tf), lost=failed)


def _decide(eng: Engine, tf: str, fr: Any, gaps: Any, fam_w: dict[str, float], close_ts: pd.Timestamp, last_tick: Tick,
            errs: list[Exception], decisions: list[dict]) -> None:
    """The entries of `tf` at its own close, only while nothing of this close has raised."""
    if books.warming(eng):
        return                             # a non-gold book warming up from history: no decision (exits ran)
    agents = [a for a in eng.agents.values() if a.timeframe == tf]
    if gaps is None:
        return                             # the holes could not be judged (its error is kept): no decision
    if (refused := history.refuse(eng, tf, fr, gaps, agents, close_ts)) is not None:
        decisions += refused               # a hole in tf's window: no entry, live or shadow
        return
    if not errs:
        decisions += eng._decide(tf, fr, agents, fam_w, close_ts, last_tick)
