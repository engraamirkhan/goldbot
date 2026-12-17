"""box-learn-v1's level-touch entry in the engine (docs/research/prereg-2026-12-15-box-learn-v1.md section A4 item 1:
"`entry_mode: level_touch`: the engine has no pending orders, so a market order is sent at the first 1m touch of L by
the ask/bid rule, within `entry_ttl_bars` 4"; section A1 E1m: "a market order at the close of the first 1m bar whose
ask/bid touches L, plus the send delay", and the fill rule "the ask (long) or bid (short) trades at least 1 tick
through L"; ADR 0125 round DR).

* `arm`: on the close of a `box_level_break` / `box_level_control` break (`arm_rules_box_level`), `exploration._signal`
  hands the candidates here instead of queueing them. Each becomes a `Watch` on the broken edge L, live for
  `entry_ttl_bars` bars of the arm's timeframe from the decision close, journalled ARMED with the rule's review
  features and the candidate's `snapshot_ref` (the indicator snapshot key, `box-learn-v1:<tf>:<decision>`, with the
  level, the target edge and D_T).
* `minute`: once a minute is GRACE_S past its close (and its broker bar fetched or given up on, `broker_bars.awaiting`,
  as the 1m arms' pass waits), the new complete 1m bars are read (bars_1m, the unbuilt ticks, the broker's bars: the
  1m pass's frame). The first bar opening at or after the decision whose ask low (long) is at most L - one tick, or
  bid high (short) at least L + one tick (`touched`; a bare touch is no fill), makes a signal `Pending` at that bar's
  close: queued for `_send` (staleness counts from it), or recorded REPLAY_ONLY at once for a replay-only twin
  (`exploration._replay`; never queued, so nothing can send it). A watch whose TTL closes untouched is recorded
  blocked NO_RETEST with mu 0 (`exploration._skipped`), so every break has its candidate row.
* `priced`: in `_send`, the target is the next box's edge as a price, so its distance is taken from the send quote; a
  quote already at or past it is refused TARGET_PASSED. `lot`: the account's lot setting (`EngineConfig.lot`, ADR 0125
  4a), the lot the RiskGate is asked for; the gate refuses what it would not send at that lot, never resized down.

Entries only: nothing here touches an open position, a stop, a target or an exit. The watches live in memory: a
restart loses the armed levels of that moment (no order, no record), the open positions keep every exit."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pandas as pd

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.config import tf_seconds
from goldbot.data.resample import ticks_to_1m
from goldbot.engine import long_bars
from goldbot.engine.exploration_signal import Pending
from goldbot.research.arm_rules_box_level import BOX_LEVEL_RULES, COLUMNS
from goldbot.research.arm_rules_redbox import FEATURES, NO_TARGET_R

if TYPE_CHECKING:
    from goldbot.engine.exploration import Arm, Exploration
    from goldbot.engine.runner import Engine

log = logging.getLogger(__name__)

ARMED = "exploration_level_armed"
TOUCHED = "exploration_level_touched"
DROPPED = "exploration_level_dropped"
NO_RETEST = "no_retest"             # card A1: "If there is no retest, the event is recorded NO_RETEST"
TARGET_PASSED = "target_passed"     # the touch's quote is at or beyond the next box's edge: nothing to target
SNAPSHOT = "box-learn-v1"           # the snapshot_ref prefix: the card's nightly indicator snapshot key
MINUTE = pd.Timedelta(minutes=1)


class Watch(FrozenRecord):
    """A broken edge armed for a level-touch entry: the break's side, close (`decision_utc`) and edge `level`, the
    next box's edge (None: hold only), the disaster stop D_T in USD/oz, the hold (bars) and the end of its TTL."""
    arm_id: str
    side: int
    decision_utc: UtcTimestamp
    expires_utc: UtcTimestamp
    level: float
    target_level: float | None
    stop_usd: float
    hold_bars: int
    box_height: float | None
    snapshot_ref: str


def is_level_rule(arm: Arm) -> bool:
    return arm.spec.rule in BOX_LEVEL_RULES


def origin(tf: str, s: Pending) -> pd.Timestamp:
    """Where a signal's candidate id and decision count from: a level-touch signal's break close, else
    `long_bars.origin` (unchanged)."""
    if s.level is not None and s.decision_utc is not None:
        return s.decision_utc
    return long_bars.origin(tf, s.bar_ts, s.decision_utc)


def replay_anchor(s: Pending) -> dict[str, Any]:
    """`record_candidate`'s replay start and target price for a level-touch signal (its touch bar's close, or the end of
    its entry window; the next box's edge): the label enters there, not at the break's close. Nothing for any other."""
    return {} if s.level is None else {"entry_ref_utc": s.bar_ts, "target_price": s.target_level}


def touched(bar: Any, side: int, level: float, tick: float) -> bool:
    """The fill rule on one closed 1m bar (a mapping or a row): long when its ask low is at most `level` - `tick`, short
    when its bid high is at least `level` + `tick` (1e-9 absorbs float noise). A bare touch of the level is no fill."""
    if side > 0:
        return float(bar["ask_low"]) <= level - tick + 1e-9
    return float(bar["bid_high"]) >= level + tick - 1e-9


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def arm(eng: Engine, ex: Exploration, arm: Arm, rows: pd.DataFrame, last: int, through: pd.Timestamp) -> pd.DataFrame:
    """Arm a Watch for each of `rows` decided on the bar `last` closing at `through` (module docstring); returns the
    frame with no row, so `_signal` queues nothing for the rule."""
    from goldbot.engine.exploration import order_id
    ttl = pd.Timedelta(seconds=int(arm.spec.params["entry_ttl_bars"]) * tf_seconds(arm.tf))
    for r in rows[rows["idx"] == last].to_dict("records"):
        level, target, d = float(r["level"]), _num(r.get("target_level")), float(r["risk_usd"])
        ref = (f"{SNAPSHOT}:{arm.tf}:{through.isoformat()}|level={level:.3f}|"
               f"target={'none' if target is None else f'{target:.3f}'}|dt={d:.3f}")
        w = Watch(arm_id=arm.arm_id, side=int(r["side"]), decision_utc=through, expires_utc=through + ttl,
                  level=level, target_level=target, stop_usd=d, hold_bars=int(r["max_bars"]) + 1,
                  box_height=_num(r.get("box_height")), snapshot_ref=ref)
        ex.level_watch.append(w)
        eng.decisions.append({"ts": through.isoformat(), "agent": arm.tag, "action": ARMED, "arm": arm.arm_id,
                              "tf": arm.tf, "candidate": order_id(eng, arm, through), "side": w.side, "level": level,
                              "target_level": target, "stop_usd": round(d, 4), "atr": _num(r.get("atr")),
                              "expires": w.expires_utc.isoformat(), "snapshot_ref": ref,
                              "features": {f: _num(r.get(f)) if f not in ("mfi_confirms", "golden_zone",
                                                                           "close_in_box") else bool(r.get(f))
                                           for f in (*FEATURES, *COLUMNS) if f in r}})
    return rows.iloc[:0]


def _frame(eng: Engine, start: pd.Timestamp, through: pd.Timestamp) -> pd.DataFrame:
    """The complete 1m bars opening at or after `start` and closed by `through`, as the 1m pass builds them
    (`exploration._minutes`): bars_1m, the engine's unbuilt ticks, and last the broker's bars (they win a minute)."""
    from goldbot.engine import broker_bars, weekend_lane
    b = eng.bars_1m
    parts = [b[b["ts_utc"] >= start]] if not b.empty else []
    ticks = [t for t in eng.ticks if t.ts_utc < through]
    if ticks:
        parts.append(ticks_to_1m(pd.DataFrame({"ts_utc": [t.ts_utc for t in ticks], "bid": [t.bid for t in ticks],
                                               "ask": [t.ask for t in ticks]}), weekend_lane.bar_table(eng)))
    parts.append(broker_bars.fetched(eng, through))
    parts = [p for p in parts if not p.empty]
    if not parts:
        return pd.DataFrame(columns=["ts_utc", "visible_at"])
    frame = pd.concat(parts, ignore_index=True) if len(parts) > 1 else parts[0]
    frame = frame.drop_duplicates("ts_utc", keep="last").sort_values("ts_utc")
    keep = (pd.DatetimeIndex(frame["ts_utc"]) >= start) & (pd.DatetimeIndex(frame["visible_at"]) <= through)
    return frame[keep].reset_index(drop=True)


def minute(eng: Engine, ex: Exploration, now: pd.Timestamp) -> None:
    """The armed levels against the minutes completed since the last read (module docstring). Never raises for one
    watch: a failure is logged and that watch kept for the next minute."""
    from goldbot.engine import broker_bars
    from goldbot.engine.exploration import GRACE_S
    if not ex.level_watch:
        return
    through = (now - pd.Timedelta(seconds=GRACE_S)).floor("min")
    if ex.level_minute is not None and through <= ex.level_minute:
        return
    if broker_bars.awaiting(eng, through - MINUTE, now):
        return                                  # the minute's broker bar is on its way: a later pass reads it
    since, ex.level_minute = ex.level_minute, through
    frame = _frame(eng, min(w.decision_utc for w in ex.level_watch), through)
    if since is not None and not frame.empty:
        frame = frame[pd.DatetimeIndex(frame["visible_at"]) > since]
    for w in list(ex.level_watch):
        try:
            _judge(eng, ex, w, frame, through)
        except Exception as exc:                # noqa: BLE001 - one watch never stops the others or the pass
            log.warning("level watch of %s at %s not judged (%s)", w.arm_id, w.decision_utc, type(exc).__name__)


def _judge(eng: Engine, ex: Exploration, w: Watch, frame: pd.DataFrame, through: pd.Timestamp) -> None:
    from goldbot.engine.exploration import _skipped, silent
    a = ex.arms.get(w.arm_id)
    if a is None or w.arm_id in ex.deregistered or silent(ex, w.arm_id):
        ex.level_watch.remove(w)
        eng.decisions.append({"ts": through.isoformat(), "agent": None, "action": DROPPED, "arm": w.arm_id,
                              "decision": w.decision_utc.isoformat()})
        return
    if not frame.empty:
        ts = pd.DatetimeIndex(frame["ts_utc"])
        mine = frame[(ts >= w.decision_utc) & (ts < w.expires_utc)]
        for bar in mine.to_dict("records"):
            if touched(bar, w.side, w.level, eng.gate.limits.point):
                ex.level_watch.remove(w)
                _fire(eng, ex, a, w, bar)
                return
    if through >= w.expires_utc:
        ex.level_watch.remove(w)
        _skipped(eng, ex, a, _signal(w, w.expires_utc, w.level), NO_RETEST)


def _signal(w: Watch, at: pd.Timestamp, ref: float) -> Pending:
    """The watch as a signal at `at`, its target distance from `ref` (NO_TARGET_R x D_T with no next box)."""
    target = NO_TARGET_R * w.stop_usd if w.target_level is None else w.side * (w.target_level - ref)
    return Pending(arm_id=w.arm_id, side=w.side, bar_ts=at, stop_usd=w.stop_usd, target_usd=target,
                   hold_bars=w.hold_bars, decision_utc=w.decision_utc, box_height=w.box_height, level=w.level,
                   target_level=w.target_level, snapshot_ref=w.snapshot_ref)


def _fire(eng: Engine, ex: Exploration, a: Arm, w: Watch, bar: dict[Any, Any]) -> None:
    """The touch: a signal at the 1m bar's close, its target from that close's ask (long) / bid (short)."""
    from goldbot.engine.exploration import _replay, _skipped
    at = pd.Timestamp(bar["visible_at"])
    ref = float(bar["ask_close"] if w.side > 0 else bar["bid_close"])
    s = _signal(w, at, ref)
    eng.decisions.append({"ts": at.isoformat(), "agent": a.tag, "action": TOUCHED, "arm": a.arm_id,
                          "decision": w.decision_utc.isoformat(), "level": w.level, "minute": str(bar["ts_utc"]),
                          "through": float(bar["ask_low"] if w.side > 0 else bar["bid_high"]), "close": ref})
    if not s.target_usd > 0:
        _skipped(eng, ex, a, _signal(w, at, w.level), TARGET_PASSED)
    elif a.spec.control_mode == "replay_only" or (a.arm_id in ex.retired and a.arm_id in ex.recording):
        _replay(eng, ex, a, s)                  # recorded now, never queued: nothing can send it
    else:
        ex.queue.append(s)


def priced(s: Pending, price: float) -> tuple[Pending, str | None]:
    """A level-touch signal's target distance from the send `price` (the next box's edge is a price), and TARGET_PASSED
    when that price is at or beyond it; any other signal unchanged."""
    if s.level is None or s.target_level is None:
        return s, None
    d = s.side * (s.target_level - price)
    return (s.model_copy(update={"target_usd": d}), None) if d > 0 else (s, TARGET_PASSED)


def lot(eng: Engine, terms: dict[str, Any]) -> float | None:
    """ADR 0125 4a: the account's lot setting for a level-touch signal (None while the terminal's terms are unknown,
    which `_send` refuses as before)."""
    return float(eng.cfg.lot) if terms.get("volume_min") else None
