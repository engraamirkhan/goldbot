"""box-learn-v1's demo take-all rule (docs/research/prereg-2026-12-15-box-learn-v1.md section A4; ADR 0125 section 3,
round DR). Owner 2026-12-15: "just trade every break and close from level to enter to the next box", "you can leave
the sl and not set and then learn which sl to use", "on 15 min, 1 hour, 4hour in particular". One function per rule,
used by history and live (`arm_rules.RULE_FUNCS`); a decision on the close of bar t reads bars <= t only.

* Event: `redbox_break`'s, verbatim (card A1: "This is `redbox_break`'s event"): bar t of T has a candle BODY close
  through a live replica box edge, long when close[t-1] <= top < close[t], short mirrored; several boxes crossed, the
  farthest is broken (`arm_rules_redbox.crossing`); the boxes are the replica's own-T channels (`arm_rules_redbox._boxes`).
  No filter: money flow, trend, golden zone and depth are recorded, never read.
* Entry at the level: the broken edge L (the top for a long, the bottom for a short). The rule ARMS the level; the
  engine (`engine/level_touch.py`) sends a market order at the close of the first 1m bar within `entry_ttl_bars` of T
  whose ask (long) / bid (short) went at least one tick through L (card A1 E1m: "the servable and matching label").
* Target: "the next box edge beyond the entry in the trade direction, with the broken box excluded (the
  `redbox_break` `next_edge` rule)", so measured from L. None: the candidate is armed all the same (NO_NEXT_BOX: "only
  the hold applies"), with a far target NO_TARGET_R x D_T the hold always beats.
* Stop: the disaster stop D_T = DISASTER_ATR[T] x ATR14 of T at decision ("Its only job is account survival; it is not
  a trading stop"). R = D_T. The stop band is `min_stop_usd` only: "no max_stop band (that band would act as a filter)".
* Hold: the roster's HOLD_BARS (15m 96, 1h 48, 4h 24), the time exit.
* End: no candidate decided at or after `params.end_utc` (the row's since + 45 days).
* `box_level_control` (BXLC*): the same construction on `arm_rules_redbox.random_ladder` (seeded on its own id), armed
  and touched the same way; the engine records each touch REPLAY_ONLY and never sends it (`control_mode: replay_only`).
* Live window (finding BXL-LIVE-BOX-WINDOW, docs/research/ruling-2026-12-24-box-learn-rounds.md section 8: "widen the
  margin and refuse a decision when no pivot was confirmed since the window filled"): the channels are recomputed only
  on a bar that confirms a pivot, so a trailing window has the history's boxes from the first pivot confirmed with
  CHANNEL_BARS bars up to it, and stale boxes or none before. Live reads LOOKBACK_BARS bars, and the engine refuses and
  journals the decision when `window_refusal` gives a reason. The rules themselves are never told: history is unchanged.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from goldbot.features import smc_replica as smc
from goldbot.features.technical import atr
from goldbot.research import arm_rules_redbox as redbox
from goldbot.research.arm_rules import RuleContext
from goldbot.research.arms import Arm

BOX_LEVEL_RULES = ("box_level_break", "box_level_control")
TIMEFRAMES = ("15m", "1h", "4h")
BRACKET = "bxl"                     # params.per_trade_bracket: the arm and its twin build the bracket the same way
ENTRY_MODE = "level_touch"          # params.entry_mode: armed at the broken edge, sent on its 1m touch
TARGET = "next_box"
# card A4 "Disaster stop D_T": k x ATR14 of T at decision (15m 3.0, 1h 2.5, 4h 2.0)
DISASTER_ATR = {"15m": 3.0, "1h": 2.5, "4h": 2.0}
# whole bars up to and including the last pivot's confirming bar P that the channels in force are a function of
# (`smc_replica._channel_run`): the highs and lows of P - sr_lookback .. P, the pivots confirmed on those bars, each read
# from 2 x sr_pivot_len bars before its own, and the range of the last sr_range_window bars. 311 with the chart's settings
_P = smc.DEFAULT_PARAMS
CHANNEL_BARS = max(_P.sr_lookback + 2 * _P.sr_pivot_len + 1, _P.sr_range_window)
# decision bars live hands the rule: CHANNEL_BARS and 64 more, so the last pivot may be 63 bars old (the first bar may be
# a part bar and does not count). The longest stretch without a pivot in 2010-2017 is 46 bars on 15m, 38 on 1h and 43 on
# 4h (12-24 measurement). Not more: 375 bars of 4h are the engine's whole 1m memory (`exploration.LOOKBACK_MAX_1M`)
LOOKBACK_BARS = dict.fromkeys(BOX_LEVEL_RULES, CHANNEL_BARS + 64)
NO_PIVOT = "no_pivot_in_window"             # `window_refusal`: no pivot is confirmed in the window, so it has no boxes
PIVOT_TOO_EARLY = "last_pivot_too_early"    # the last one is, before the window holds the bars its channels read
COLUMNS = ("level", "target_level", "atr")


def check(arm: Arm) -> None:
    """Load-time refusal of a row the engine cannot run as the card registers it."""
    from goldbot.specialists.box_break_close import HOLD_BARS
    p = arm.params
    if arm.timeframe not in TIMEFRAMES:
        raise ValueError(f"{arm.rule} runs on {TIMEFRAMES}, not {arm.timeframe}")
    if p.get("per_trade_bracket") != BRACKET:
        raise ValueError(f"{arm.rule} needs params.per_trade_bracket {BRACKET!r}")
    if p.get("entry_mode") != ENTRY_MODE or p.get("target") != TARGET:
        raise ValueError(f"{arm.rule} enters by {ENTRY_MODE!r} and targets {TARGET!r} (card A4)")
    if not isinstance(p.get("entry_ttl_bars"), int) or p["entry_ttl_bars"] < 1:
        raise ValueError(f"{arm.rule} needs params.entry_ttl_bars, a whole number of bars >= 1")
    if p.get("disaster_atr") != DISASTER_ATR[arm.timeframe]:
        raise ValueError(f"{arm.rule} on {arm.timeframe} has the card's disaster stop {DISASTER_ATR[arm.timeframe]} "
                         "x ATR14")
    if p.get("hold_bars") != HOLD_BARS[arm.timeframe]:
        raise ValueError(f"{arm.rule} on {arm.timeframe} holds {HOLD_BARS[arm.timeframe]} bars (roster HOLD_BARS)")
    if "max_stop_usd" in p:
        raise ValueError(f"{arm.rule} has no max_stop_usd: a stop band cap would act as a filter (card A4)")
    try:
        end = pd.Timestamp(p["end_utc"])
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError(f"{arm.rule} needs params.end_utc, an ISO UTC instant") from exc
    if end.tzinfo is None:
        raise ValueError(f"{arm.rule} params.end_utc must carry its zone (UTC)")


def window_refusal(mid: pd.DataFrame) -> str | None:
    """Why the boxes in force on the last bar of a live window (mid open/high/low/close, a tail of the series) may not be
    the history's, or None when they are: exact when the window holds the CHANNEL_BARS whole bars up to the last
    confirmed pivot, for nothing else enters the channel state and no later bar changes it. The window's first bar is
    not counted: the engine cuts its window in minutes, so that bar may be built from part of its own."""
    ph, pl = smc.pivot_points(mid["high"].to_numpy(float), mid["low"].to_numpy(float), _P.sr_pivot_len)
    at = np.flatnonzero(np.isfinite(ph) | np.isfinite(pl))
    if not len(at):
        return NO_PIVOT
    return None if at[-1] >= CHANNEL_BARS else PIVOT_TOO_EARLY


def events(c: np.ndarray, a: np.ndarray, ladders: list[tuple[np.ndarray, np.ndarray]], hold_bars: int,
           k: float) -> pd.DataFrame:
    """Every break and close on `ladders[t]` (the boxes in force at bar t), armed at the broken edge: the candidate
    frame (idx, side, risk_usd = k x ATR, target_r from the level, max_bars), `level`, `target_level` (NaN: none),
    `atr` and the box geometry. Bars without a finite ATR give none."""
    rows: list[dict[str, Any]] = []
    for t in range(1, len(c)):
        tops, bots = (np.asarray(x, float) for x in ladders[t])
        side, kb = redbox.crossing(float(c[t - 1]), float(c[t]), tops, bots)
        if not side or not (np.isfinite(a[t]) and a[t] > 0):
            continue
        level = float(tops[kb] if side > 0 else bots[kb])
        d = k * float(a[t])
        target = redbox.next_edge(tops, bots, level, side, kb)
        height = float(tops[kb] - bots[kb])
        rows.append({"idx": t, "side": side, "risk_usd": d,
                     "target_r": side * (target - level) / d if np.isfinite(target) else redbox.NO_TARGET_R,
                     "max_bars": hold_bars - 1, "skip": None, "level": level, "target_level": target,
                     "atr": float(a[t]), "box_top": float(tops[kb]), "box_bottom": float(bots[kb]),
                     "box_height": height, "next_box": target,
                     "break_depth_pct": 100.0 * side * (c[t] - level) / height if height > 0 else float("nan"),
                     "close_in_box": bool(((bots < c[t]) & (c[t] < tops)).any()), "n_boxes": len(tops)})
    if not rows:
        return _empty()
    return pd.DataFrame(rows)


def _empty() -> pd.DataFrame:
    out = redbox._empty()
    for f in COLUMNS:
        out[f] = pd.Series(dtype=float)
    return out


def _decide(arm: Arm, ctx: RuleContext, ladder_of: Any) -> pd.DataFrame:
    bars = ctx.mid
    if len(bars) < 2:
        return _empty()
    ladders = [ladder_of(tops, bots) for tops, bots in redbox._boxes(bars)]
    p = arm.params
    out = events(bars["close"].to_numpy(float), atr(bars, 14).to_numpy(float), ladders, int(p["hold_bars"]),
                 float(p["disaster_atr"]))
    if out.empty:
        return out
    end = pd.Timestamp(p["end_utc"]).tz_convert("UTC")
    out = out[np.asarray(ctx.close_ts[out["idx"].to_numpy(int)] < end)].reset_index(drop=True)
    return redbox._features(bars, out) if len(out) else _empty()


def box_level_break(arm: Arm, ctx: RuleContext) -> pd.DataFrame:
    """BXL15/BXL1H/BXL4H (module docstring): every break and close of the arm's own-timeframe boxes, armed at the
    broken edge."""
    return _decide(arm, ctx, lambda tops, bots: (tops, bots))


def box_level_control(arm: Arm, ctx: RuleContext) -> pd.DataFrame:
    """BXLC15/BXLC1H/BXLC4H (module docstring): the arm's construction on the seeded random ladder."""
    return _decide(arm, ctx, lambda tops, bots: redbox.random_ladder(arm.id, tops, bots))
