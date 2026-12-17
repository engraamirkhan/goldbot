"""`Pending`, an exploration signal waiting to be sent, moved out of `goldbot.engine.exploration` under its line cap
(`test_order_path_guard`). `exploration` re-exports it; callers keep using `exploration.Pending`."""
from __future__ import annotations

from goldbot.base import FrozenRecord, UtcTimestamp


class Pending(FrozenRecord):
    """A candidate waiting to be sent: the rule's side, stop and target (USD/oz) and hold (bars of its timeframe)."""
    arm_id: str
    side: int
    bar_ts: UtcTimestamp                    # the signal bar's close (visible_at)
    stop_usd: float
    target_usd: float
    hold_bars: int
    struct_r: float | None = None           # BXR: the STRUCT target (R) its virtual BXT twin takes
    decision_utc: UtcTimestamp | None = None    # XC15 shifted past an open KA15: the rule's own decision close
    shifted: bool = False
    # a pyramid add (`exploration_pyramid`): its group (the first unit's client order id) and its level k (1..3);
    # `bar_ts` is the pass that saw the level reached, its id is the group's (`pending_id`)
    group_id: str | None = None
    add_no: int = 0
    # a box rule's broken box height (the red-box rule's `box_height`), judged by `entry_refusals.degenerate_box`
    # (loss attribution 2026-12-01: a zero-height box sent a $0.02 target); None for a rule without boxes
    box_height: float | None = None
    # box-learn-v1 A4 (`engine/level_touch.py`): a level-touch signal. `bar_ts` is the close of the 1m bar that went
    # through `level` (its staleness counts from it), `decision_utc` the break's close (its candidate id and every
    # feature's as-of point). `target_level` is the next box's edge as a price (None: hold only), priced against the
    # send quote (`level_touch.priced`); `snapshot_ref` the candidate's indicator snapshot reference (exploration_obs)
    level: float | None = None
    target_level: float | None = None
    snapshot_ref: str | None = None
