"""The exit policies of the open trades at a bar close (`Engine._manage_policies`, moved out of runner.py under its line
cap, ADR 0023). Each trade is managed on its own (EXITS-PER-POSITION-TRY). Exits only, never gated."""
from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd

from goldbot.engine.exit_guard import STEPS, each, failing, not_run

if TYPE_CHECKING:
    from goldbot.engine.runner import Engine
    from goldbot.engine.store import OpenTrade


def owed(eng: Engine, tf: str) -> set[int]:
    """The open trades whose exit policy on `tf`, or hard flat below the bar floor, raised or did not run at its last
    round: tried again at every base close (EXIT-SKIPPED-ON-FAILED-READ), with entries blocked until it runs."""
    return {pid for pid, tr in eng.open.items() if tr.policy is not None and tr.timeframe == tf
            and any(failing(eng, step, pid) for step in ("exit policy", *STEPS["exit policy"]))}


def manage(eng: Engine, tf: str, dec: pd.DataFrame | None, close_ts: pd.Timestamp, *, only: set[int] | None = None,
           lost: Exception | None = None, hard_flat: bool = True) -> None:
    """At the close of a bar of `tf`, run the exit policy of each open trade on that timeframe with the mechanics
    of its labels (labels.exit_policy): hard flat at the first close at or after the deadline; the trail from the
    most favourable exit-side price of the bars closed since the fill, armed `trail_after_atr` beyond entry, sent
    with `modify` and effective from the next bar. A policy only tightens the stop (the server stop stays the
    floor and reconciliation reinstates the tighter one if it is lost) or closes; if the price is already through
    the new stop the trade is closed at market. Automatic: never waits for approval.

    `only`: just these trades (`owed`, between two closes of `tf`; `close_ts` is then its last close). `dec` None: no
    bars, so the hard flat alone; the trail waits for them, or, when building them raised (`lost`), is a fault of that
    trade until it runs. `hard_flat` off: no close of `tf` is known. Positions that cannot be read: a fault of each."""
    mine = {pid: (pid, tr) for pid, tr in eng.open.items() if tr.policy is not None and tr.timeframe == tf
            and (only is None or pid in only)}
    if not mine:
        return
    positions = eng._read_positions("exit policies run at the next bar close; the server stops stay in place")
    if positions is None:
        return not_run(eng, "exit policy", {pid: x for pid, x in mine.items() if pid not in eng._close_due})
    live = {p.position_id: p for p in positions}

    def step(x: tuple[int, OpenTrade]) -> None:
        pid, tr = x
        pos, policy = live.get(pid), tr.policy
        if pos is None or policy is None or pid in eng._close_due:
            return                                    # closed at the broker, or a close already being retried
        if hard_flat and tr.flat_at is not None and close_ts >= tr.flat_at:
            eng._policy_close(pid, tr, "hard_flat")
            return
        if lost is not None and (policy.trail_atr is not None or not hard_flat):
            raise lost
        if dec is None or policy.trail_atr is None or tr.entry is None or tr.atr_usd is None or tr.opened_utc is None:
            return
        after = dec[pd.to_datetime(dec["visible_at"], utc=True) > tr.opened_utc]
        if after.empty:
            return
        fav = float(after["bid_high"].max()) if tr.side > 0 else float(after["ask_low"].min())
        best = fav if tr.side * (fav - tr.entry) > 0 else tr.entry
        trail = policy.trail_stop(tr.side, tr.entry, tr.atr_usd, best)
        sl = tr.sl
        if trail is not None and (sl is None or tr.side * (round(trail, eng.cfg.price_digits) - sl) > 1e-9):
            sl = round(trail, eng.cfg.price_digits)   # never loosens
        if sl is None or trail is None:
            return
        eng._tighten_stop(pid, tr, pos, sl)
    each(eng, "exit policy", {pid: x for pid, x in mine.items() if pid in live}, step)
    eng._save_orders()
