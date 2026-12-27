"""The exit policies of the open trades at a bar close (`Engine._manage_policies`, moved out of runner.py under its line
cap, ADR 0023). Each trade is managed on its own (EXITS-PER-POSITION-TRY). Exits only, never gated."""
from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd

from goldbot.engine.exit_guard import each

if TYPE_CHECKING:
    from goldbot.engine.runner import Engine
    from goldbot.engine.store import OpenTrade


def manage(eng: Engine, tf: str, dec: pd.DataFrame, close_ts: pd.Timestamp) -> None:
    """At the close of a bar of `tf`, run the exit policy of each open trade on that timeframe with the mechanics
    of its labels (labels.exit_policy): hard flat at the first close at or after the deadline; the trail from the
    most favourable exit-side price of the bars closed since the fill, armed `trail_after_atr` beyond entry, sent
    with `modify` and effective from the next bar. A policy only tightens the stop (the server stop stays the
    floor and reconciliation reinstates the tighter one if it is lost) or closes; if the price is already through
    the new stop the trade is closed at market. Automatic: never waits for approval."""
    mine = {pid: (pid, tr) for pid, tr in eng.open.items() if tr.policy is not None and tr.timeframe == tf}
    if not mine:
        return
    positions = eng._read_positions("exit policies run at the next bar close; the server stops stay in place")
    if positions is None:
        return
    live = {p.position_id: p for p in positions}

    def step(x: tuple[int, OpenTrade]) -> None:
        pid, tr = x
        pos, policy = live.get(pid), tr.policy
        if pos is None or policy is None or pid in eng._close_due:
            return                                    # closed at the broker, or a close already being retried
        if tr.flat_at is not None and close_ts >= tr.flat_at:
            eng._policy_close(pid, tr, "hard_flat")
            return
        if policy.trail_atr is None or tr.entry is None or tr.atr_usd is None or tr.opened_utc is None:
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
