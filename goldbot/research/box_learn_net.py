"""box-learn-v1's binding net R of a replay row (docs/research/prereg-2026-12-15-box-learn-v1.md erratum 5d item 31):
"Binding net R = mid_r - [0.575 bp x P x (f_entry + f_exit)/2 + 1.75 bp x P if the barrier is stop + paid swap per
rollover] / stop_dist. P is the r2 entry price, f the session factor of the entry and exit minute, and 0 for a
no-entry row. Constants are label hash cc164fad3cbfa8d3569233c361f6b091a0fc46cd1866712a3a694eec4745e39c. r2's own
cost, cor-2026-12-02.1 and 1.5x stress are sensitivities."

The one function every reader of the card's Execution and Edge contrasts calls (`binding_net_r`): the engine's
fill-minus-replay kill (`engine.data_arm_kills`, quant review of 6d74b1b0 item 1) and the Stage B read. The two bp
constants are the history replay's (`history_replay.RT_BP`, `OVERSHOOT_BP`), imported, never copied; the session
factors are the card's section A2 values ("New York 2.5, London 1.65 (all-session), Asia 1.25"), frozen in that
hash, on the engine's session labels (`data.calendar.DEFAULT_SESSIONS`: the thin hours around the daily break read
as Asia). Swap: the paid side of the given spec per rollover crossed (`labels.triple_barrier.rollover_nights`, the
triple day included); None charges none. The result is clipped at +-CLIP_R (card A2, erratum 15: "Labels are clipped
at +-10 R"; quant re-review of 490f0721). Reads nothing, writes nothing."""
from __future__ import annotations

import numpy as np
import pandas as pd
from pydantic import Field

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.data.calendar import DEFAULT_SESSIONS
from goldbot.labels.triple_barrier import SwapSpec, rollover_nights
from goldbot.research.history_replay import OVERSHOOT_BP, RT_BP

__all__ = ["CLIP_R", "LABEL_HASH", "OVERSHOOT_BP", "RT_BP", "SESSION_FACTOR", "ReplayLeg", "binding_net_r", "clip_r"]

LABEL_HASH = "cc164fad3cbfa8d3569233c361f6b091a0fc46cd1866712a3a694eec4745e39c"
# card A2, frozen in LABEL_HASH and never revised: a change is a new label hash, signed by quant
SESSION_FACTOR: dict[str, float] = {"asia": 1.25, "london": 1.65, "newyork": 2.5}
BP = 1e-4
CLIP_R = 10.0           # card A2: every label leg is clipped at +-10 R


def clip_r(r: float) -> float:
    """`r` clipped at +-CLIP_R (card A2)."""
    return max(-CLIP_R, min(CLIP_R, r))


class ReplayLeg(FrozenRecord):
    """One r2 replay row as the binding net R reads it: the candidate's side and stop distance ($/oz), the r2 row's
    mid_r, entry price P, barrier and no-entry reason, and the entry and exit minutes (a level-touch row enters at
    its touch, `entry_ref_ns`; any other at its decision)."""
    side: int = Field(ge=-1, le=1)
    stop_dist: float = Field(gt=0)
    mid_r: float
    entry_price: float
    barrier: str
    entry_utc: UtcTimestamp
    exit_utc: UtcTimestamp
    no_entry: str | None = None


def _factor(ts: pd.Timestamp) -> float:
    return SESSION_FACTOR[str(DEFAULT_SESSIONS.session_label(pd.DatetimeIndex([ts]))[0])]


def binding_net_r(row: ReplayLeg, swap: SwapSpec | None) -> float:
    """The binding net R of `row` (module docstring), clipped at +-CLIP_R: 0 for a no-entry row."""
    if row.no_entry is not None:
        return 0.0
    p = row.entry_price
    cost = RT_BP * BP * p * (_factor(row.entry_utc) + _factor(row.exit_utc)) / 2.0
    if row.barrier == "stop":
        cost += OVERSHOOT_BP * BP * p
    if swap is not None:
        nights = int(rollover_nights(pd.DatetimeIndex([row.entry_utc]), pd.DatetimeIndex([row.exit_utc]),
                                     swap.server_tz, swap.triple_weekday, swap.seven_night)[0])
        cost += max(0.0, -float(swap.usd_per_oz(np.array([row.side]))[0])) * nights
    return clip_r(row.mid_r - cost / row.stop_dist)
