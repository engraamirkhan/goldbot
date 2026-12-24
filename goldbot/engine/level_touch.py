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
  `trend_swing` in that row is for display only: its structure state has unbounded memory and starts here at the
  window's first bar, so Stage C must compute it from resumed state (`smc_replica.replica_run`), never read it here.
* `window_refused`: before the rule runs on a close, its window must hold the bars its boxes are read from
  (`arm_rules_box_level.window_refusal`; finding BXL-LIVE-BOX-WINDOW: "a decision without a pivot confirmed in the
  window is refused and journalled") and no hole (HISTORY_GAP, BXL-WINDOW-HOLE: missing minutes leave the bar count
  whole and change the boxes; the engine's own rule, `history.judged`). If not, the close is journalled WINDOW_REFUSED
  with the reason and arms nothing, for the arm and its twin alike: whether it was a break is unknown, so there is no
  candidate row. The arm's streak of refused closes is published (`published`, health `level_window`) and read back from
  the journal after a restart (`recover`), but not for an arm that has decided a close in this process: its old streak
  is over; the close that ends it is journalled WINDOW_OK.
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

* `recover`: the watches and the queue live in memory, so a restart loses the levels armed at that moment. The first
  pass after a start reads the ARMED rows of the last RECOVER_DAYS from the decisions journal and records each one with
  no candidate row and no order as blocked LOST_ON_RESTART (mu 0), so every armed break has its one row (trading-safety
  L1). It may have touched while the engine was down, so it is never sent and its outcome is unknown: no label reads it.
  An ARMED or DROPPED row that cannot be read is skipped and counted, journalled ROWS_UNREAD, and the recovery completes
  (trading-safety L-4); no outcome is made up for it: a level that an unreadable DROPPED row may be about (its arm, or any
  arm when the row names none, armed no later than the drop) is counted there too and not recorded LOST_ON_RESTART.

Entries only: nothing here touches an open position, a stop, a target or an exit."""
from __future__ import annotations

import json
import logging
import math
from typing import TYPE_CHECKING, Any

import pandas as pd
from pydantic import Field

from goldbot.base import FrozenRecord, Record, UtcTimestamp
from goldbot.config import tf_seconds
from goldbot.data.resample import mid, ticks_to_1m
from goldbot.engine import long_bars
from goldbot.engine.exploration_signal import Pending
from goldbot.research import arm_rules_box_level as box_level
from goldbot.research.arm_rules_box_level import BOX_LEVEL_RULES, COLUMNS
from goldbot.research.arm_rules_redbox import FEATURES, NO_TARGET_R

if TYPE_CHECKING:
    from goldbot.engine.exploration import Arm, Exploration
    from goldbot.engine.history import HistoryGap
    from goldbot.engine.runner import Engine

log = logging.getLogger(__name__)

ARMED = "exploration_level_armed"
TOUCHED = "exploration_level_touched"
DROPPED = "exploration_level_dropped"
WINDOW_REFUSED = "exploration_level_window_refused"     # the window cannot give the history's boxes: nothing decided
WINDOW_OK = "exploration_level_window_ok"               # the first close decided again after refused ones
HISTORY_GAP = "history_gap"         # WINDOW_REFUSED's reason for a hole in the window's minutes
NO_RETEST = "no_retest"             # card A1: "If there is no retest, the event is recorded NO_RETEST"
TARGET_PASSED = "target_passed"     # the touch's quote is at or beyond the next box's edge: nothing to target
LEVEL_ERROR = "level_error"         # the touch was seen and could not be turned into a signal: never retried, never sent
LOST_ON_RESTART = "lost_on_restart"     # armed (or touched and queued) when the engine stopped: unknown outcome
UNRECOVERED = "exploration_level_unrecovered"       # the journal could not be read for `recover` (tried again)
ROWS_UNREAD = "exploration_level_rows_unread"       # `recover` skipped journal rows it could not read (counts)
RECOVER_DAYS = 7
JOURNAL_COLUMNS: dict[str, str | None] = {"ts_utc": None, "action": "VARCHAR", "detail": "VARCHAR"}
SNAPSHOT = "box-learn-v1"           # the snapshot_ref prefix: the card's nightly indicator snapshot key
MINUTE = pd.Timedelta(minutes=1)


class Watch(FrozenRecord):
    """A broken edge armed for a level-touch entry: the break's side, close (`decision_utc`) and edge `level`, the
    next box's edge (None: hold only), the disaster stop D_T in USD/oz, the hold (bars) and the end of its TTL.
    `read_to`: the end of the last minute judged for it (None: none yet)."""
    arm_id: str
    side: int
    decision_utc: UtcTimestamp
    expires_utc: UtcTimestamp
    level: float
    target_level: float | None
    stop_usd: float
    hold_bars: int
    snapshot_ref: str
    read_to: UtcTimestamp | None = None


class Refused(FrozenRecord):
    """An arm's unbroken run of refused closes: its first and last, how many, the timeframe and the last reason."""
    since: UtcTimestamp
    last: UtcTimestamp
    closes: int
    tf: str
    reason: str


class Reads(Record):
    """What this process has read for the level rules: the last minute judged (`minute`), and whether the levels armed
    before the start were looked up (`recover`) and the minute it was last tried; the arms whose last closes were all
    refused (`refused`), the arms that have decided a close (`decided`: a streak of an earlier process is over) and the
    holes already judged per timeframe (`holes`, `history.GapMemo`)."""
    refused: dict[str, Refused] = Field(default_factory=dict)
    decided: set[str] = Field(default_factory=set)
    holes: dict[str, Any] = Field(default_factory=dict)
    minute: UtcTimestamp | None = None
    recovered: bool = False
    tried: UtcTimestamp | None = None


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


def _hole(eng: Engine, ex: Exploration, tf: str, bars: pd.DataFrame, b1: pd.DataFrame,
          through: pd.Timestamp) -> HistoryGap | None:
    """The largest hole in the minutes `b1` of the window `bars` that refuses a decision at `through`, by the engine's one
    gap rule (`history.open_gaps`, `history.judged`: session closures, holidays, covered and stale holes are none)."""
    from goldbot.engine import history
    gaps = history.open_gaps(pd.DatetimeIndex(b1["ts_utc"]), eng.sessions, max_open_min=eng.cfg.history_gap_max_min,
                             covered=eng.history.covered, memo=ex.level_reads.holes.setdefault(tf, history.GapMemo()),
                             built_on=history.gap_bar_table(eng))
    hit, _ = history.judged(eng, gaps, pd.Timestamp(bars["ts_utc"].iloc[0]), through)
    return max(hit, key=lambda g: g.open_min, default=None)


def window_refused(eng: Engine, ex: Exploration, arm: Arm, bars: pd.DataFrame, b1: pd.DataFrame,
                   through: pd.Timestamp) -> bool:
    """Whether the close `through` is refused because the arm's live window (`bars`, built from the minutes `b1`) has a
    hole or does not hold the bars its boxes are read from (module docstring). Journalled on every such close, never
    silent, with the arm's streak of them; the close that ends a streak is journalled WINDOW_OK."""
    streaks = ex.level_reads.refused
    g = _hole(eng, ex, arm.tf, bars, b1, through)
    why = HISTORY_GAP if g is not None else box_level.window_refusal(mid(bars))
    row: dict[str, Any] = {"ts": through.isoformat(), "agent": arm.tag, "arm": arm.arm_id, "tf": arm.tf}
    was = streaks.get(arm.arm_id)
    if why is None:
        ex.level_reads.decided.add(arm.arm_id)
        if was is not None:
            del streaks[arm.arm_id]
            eng.decisions.append({**row, "action": WINDOW_OK, "since": was.since.isoformat(), "closes": was.closes})
        return False
    now = streaks[arm.arm_id] = Refused(since=was.since if was else through, last=through, tf=arm.tf, reason=why,
                                        closes=(was.closes if was else 0) + 1)
    if g is not None:
        row |= {"from": g.start.isoformat(), "to": g.end.isoformat(), "open_min": g.open_min}
    eng.decisions.append({**row, "action": WINDOW_REFUSED, "reason": why, "bars": len(bars),
                          "needs": box_level.CHANNEL_BARS + 1, "since": now.since.isoformat(), "closes": now.closes})
    return True


def published(eng: Engine) -> dict[str, Any]:
    """For the engine state file: `level_window_refused`, each running level arm whose last closes were all refused ->
    the streak (health `level_window` WARNs on 24 hours of closes). Reporting only; never raises: a failure is null."""
    try:
        from goldbot.engine.exploration import silent
        out = {a: {"since": r.since.isoformat(), "last": r.last.isoformat(), "closes": r.closes, "tf": r.tf,
                   "reason": r.reason}
               for ex in (b.__dict__.get("exploration") for b in eng.books.values()) if ex is not None
               for a, r in sorted(ex.level_reads.refused.items()) if a not in ex.deregistered and not silent(ex, a)}
        return {"level_window_refused": out}
    except Exception:       # noqa: BLE001 - reporting only: never stops the state write
        log.exception("refused level windows not published")
        return {"level_window_refused": None}


def arm(eng: Engine, ex: Exploration, arm: Arm, rows: pd.DataFrame, last: int, through: pd.Timestamp) -> pd.DataFrame:
    """Arm a Watch for each of `rows` decided on the bar `last` closing at `through` (module docstring); returns the
    frame with no row, so `_signal` queues nothing for the rule."""
    from goldbot.engine.exploration import order_id
    armed = False
    ttl = pd.Timedelta(seconds=int(arm.spec.params["entry_ttl_bars"]) * tf_seconds(arm.tf))
    for r in rows[rows["idx"] == last].to_dict("records"):
        level, target, d = float(r["level"]), _num(r.get("target_level")), float(r["risk_usd"])
        ref = (f"{SNAPSHOT}:{arm.tf}:{through.isoformat()}|level={level:.3f}|"
               f"target={'none' if target is None else f'{target:.3f}'}|dt={d:.3f}")
        w = Watch(arm_id=arm.arm_id, side=int(r["side"]), decision_utc=through, expires_utc=through + ttl,
                  level=level, target_level=target, stop_usd=d, hold_bars=int(r["max_bars"]) + 1, snapshot_ref=ref)
        ex.level_watch.append(w)
        eng.decisions.append({"ts": through.isoformat(), "agent": arm.tag, "action": ARMED, "arm": arm.arm_id,
                              "tf": arm.tf, "candidate": order_id(eng, arm, through), "side": w.side, "level": level,
                              "target_level": target, "stop_usd": round(d, 4), "atr": _num(r.get("atr")),
                              "hold_bars": w.hold_bars, "expires": w.expires_utc.isoformat(), "snapshot_ref": ref,
                              "features": {f: _num(r.get(f)) if f not in ("mfi_confirms", "golden_zone",
                                                                           "close_in_box") else bool(r.get(f))
                                           for f in (*FEATURES, *COLUMNS) if f in r}})
        armed = True
    if armed:
        try:
            eng.flush_journal()         # else written at the next bar close only: a restart before it loses the row
        except Exception as exc:        # noqa: BLE001 - the rows stay buffered; the close step writes or raises
            log.warning("level arming of %s not flushed to the journal (%s)", arm.arm_id, type(exc).__name__)
    return rows.iloc[:0]


def recover(eng: Engine, ex: Exploration, now: pd.Timestamp) -> None:
    """Once per start (module docstring): the journalled ARMED levels this engine lost are recorded blocked
    LOST_ON_RESTART, and the arms' streaks of refused closes go on (`_resume`). Not one it dropped (its arm was stopped), nor one this process armed. Never raises: an unreadable
    journal is journalled once and read again the next minute."""
    if ex.level_reads.recovered or ex.level_reads.tried == now.floor("min"):
        return
    ex.level_reads.tried = now.floor("min")
    arms = {a for a, arm_ in ex.arms.items() if is_level_rule(arm_)}
    if not arms or eng.store is None:
        ex.level_reads.recovered = True
        return
    try:
        lost, bad, held_back = _lost(eng, arms, now)
    except Exception as exc:            # noqa: BLE001 - data only: no order or exit waits on it
        log.warning("levels armed before the start not read (%s)", type(exc).__name__)
        if not any(d.get("action") == UNRECOVERED for d in eng.decisions):
            eng.decisions.append({"ts": now.isoformat(), "agent": None, "action": UNRECOVERED,
                                  "error": type(exc).__name__})
        return
    ex.level_reads.recovered = True
    if bad:
        log.warning("%d journal row(s) of armed or dropped levels could not be read: skipped; %d level(s) they may be "
                    "about not recorded", bad, held_back)
        eng.decisions.append({"ts": now.isoformat(), "agent": None, "action": ROWS_UNREAD, "rows": bad,
                              "levels_held_back": held_back})
    from goldbot.engine.exploration import _skipped
    for w in lost:
        _skipped(eng, ex, ex.arms[w.arm_id], _signal(w, min(now, w.expires_utc), w.level), LOST_ON_RESTART)


BAD_ROW = (KeyError, TypeError, ValueError, OverflowError)      # pydantic's ValidationError is a ValueError


def _lost(eng: Engine, arms: set[str], now: pd.Timestamp) -> tuple[list[Watch], int, int]:
    """The journalled ARMED levels of `arms` with no candidate row, no order and no DROPPED row, oldest first; how many
    ARMED or DROPPED rows could not be read; and how many levels an unreadable DROPPED row may be about (left out)."""
    from goldbot.engine.books import store_symbol
    assert eng.store is not None and eng.exploration is not None
    d = eng.store.read("decisions", source=eng.cfg.account_id, symbol=store_symbol(eng),
                       start=now - pd.Timedelta(days=RECOVER_DAYS), columns=JOURNAL_COLUMNS, folder_only=True)
    if d.empty:
        return [], 0, 0
    try:
        _resume(eng.exploration.level_reads, d, arms)
    except Exception as exc:            # noqa: BLE001 - reporting only: the lost levels below are recorded all the same
        log.warning("streaks of refused windows not read back (%s)", type(exc).__name__)
    rows = [(str(a), pd.Timestamp(t), raw) for t, a, raw in
            zip(d["ts_utc"], d["action"], d["detail"], strict=True) if a in (ARMED, DROPPED)]
    dropped, unclear, bad = _drops([(at, raw) for a, at, raw in rows if a == DROPPED])
    own = {x.get("candidate") for x in eng.decisions if x.get("action") == ARMED}
    out: dict[str, Watch] = {}
    held_back: set[str] = set()
    with eng.exploration.db.connection() as conn:
        for at, raw in ((at, raw) for a, at, raw in rows if a == ARMED):
            try:
                x = _detail(raw)
                arm_id = _text(x, "arm")
                if arm_id not in arms:
                    continue
                cid = _text(x, "candidate")
            except BAD_ROW:
                bad += 1
                continue
            if cid in own or cid in eng.sent_ids or (arm_id, at) in dropped or conn.execute(
                    "SELECT 1 FROM exploration_obs WHERE candidate_id = ? UNION ALL "
                    "SELECT 1 FROM exploration_trades WHERE client_order_id = ?", (cid, cid)).fetchone():
                continue
            try:
                w = _watch(arm_id, at, x)
            except BAD_ROW:
                bad += 1
                continue
            if any(name in (None, arm_id) and not at > when for name, when in unclear):
                held_back.add(cid)
            else:
                out[cid] = w
    return list(out.values()), bad, len(held_back)


def _detail(raw: Any) -> dict[str, Any]:
    x = json.loads(raw)
    if not isinstance(x, dict):
        raise TypeError(f"a journal detail is a mapping, not {type(x).__name__}")
    return x


def _text(x: dict[str, Any], key: str) -> str:
    if not isinstance(v := x[key], str) or not v:
        raise TypeError(f"{key} is no name")
    return v


def _drops(rows: list[tuple[pd.Timestamp, Any]]) -> tuple[set[tuple[str, pd.Timestamp]],
                                                          list[tuple[str | None, pd.Timestamp]], int]:
    """The dropped levels (arm, decision close); the rows that do not say which level, as (arm or None, when it was
    dropped); and how many those are."""
    dropped: set[tuple[str, pd.Timestamp]] = set()
    unclear: list[tuple[str | None, pd.Timestamp]] = []
    for at, raw in rows:
        name: str | None = None
        try:
            x = _detail(raw)
            name = _text(x, "arm")
            decision = pd.Timestamp(_text(x, "decision"))
            if pd.isna(decision) or decision.tzinfo is None:
                raise ValueError("no UTC decision close")
            dropped.add((name, decision))
        except BAD_ROW:
            unclear.append((name, at))
    return dropped, unclear, len(unclear)


def _watch(arm_id: str, at: pd.Timestamp, x: dict[str, Any]) -> Watch:
    """The level of an ARMED row as `arm` built it; raises on one that no break could have armed."""
    w = Watch(arm_id=arm_id, side=x["side"], decision_utc=at, expires_utc=pd.Timestamp(x["expires"]), level=x["level"],
              target_level=x["target_level"], stop_usd=x["stop_usd"], hold_bars=x["hold_bars"],
              snapshot_ref=x["snapshot_ref"])
    prices = [w.level, w.stop_usd, *([] if w.target_level is None else [w.target_level])]
    if w.side not in (1, -1) or pd.isna(w.expires_utc) or not all(map(math.isfinite, prices)) or not w.stop_usd > 0:
        raise ValueError("no level a break arms")
    return w


def _resume(reads: Reads, d: pd.DataFrame, arms: set[str]) -> None:
    """The streaks of refused closes the last process left: an arm whose newest window row is WINDOW_REFUSED (a WINDOW_OK
    row ended the others). One this process already refused itself goes on from it; one that decided a close in this
    process has none (`Reads.decided`). A row that cannot be read is skipped, the newest that can stands."""
    rows = d[d["action"].isin((WINDOW_REFUSED, WINDOW_OK))].sort_values("ts_utc", kind="stable")
    left: dict[str, Refused | None] = {}
    bad = 0
    for t, action, raw in zip(rows["ts_utc"], rows["action"], rows["detail"], strict=True):
        try:
            x = json.loads(raw)
            left[str(x["arm"])] = None if action == WINDOW_OK else Refused(
                since=pd.Timestamp(x["since"]), last=pd.Timestamp(t), closes=x["closes"], tf=x["tf"], reason=x["reason"])
        except (KeyError, TypeError, ValueError):       # pydantic's ValidationError is a ValueError
            bad += 1
    if bad:
        log.warning("%d journal row(s) of refused windows could not be read: skipped", bad)
    for name, was in left.items():
        if was is None or name not in arms or name in reads.decided:
            continue
        mine = reads.refused.get(name)
        if mine is None:
            reads.refused[name] = was
        elif mine.since > was.last:
            reads.refused[name] = mine.model_copy(update={"since": was.since, "tf": was.tf,
                                                          "closes": was.closes + mine.closes})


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
    """The armed levels against the minutes completed since each was last judged (module docstring; a cursor per watch,
    quant F8: a level armed after the pass had read past its decision still has its earlier minutes judged). Never
    raises for one watch: a failure is logged and that watch kept, its cursor unmoved, for the next minute."""
    from goldbot.engine import broker_bars
    from goldbot.engine.exploration import GRACE_S
    if not ex.level_watch:
        return
    through = (now - pd.Timedelta(seconds=GRACE_S)).floor("min")
    if ex.level_reads.minute is not None and through <= ex.level_reads.minute:
        return
    if broker_bars.awaiting(eng, through - MINUTE, now):
        return                                  # the minute's broker bar is on its way: a later pass reads it
    ex.level_reads.minute = through
    frame = _frame(eng, min(w.decision_utc for w in ex.level_watch), through)
    for w in list(ex.level_watch):
        new = frame if w.read_to is None or frame.empty else frame[pd.DatetimeIndex(frame["visible_at"]) > w.read_to]
        try:
            if not _judge(eng, ex, w, new, through):
                ex.level_watch[ex.level_watch.index(w)] = w.model_copy(update={"read_to": through})
        except Exception as exc:                # noqa: BLE001 - one watch never stops the others or the pass
            log.warning("level watch of %s at %s not judged (%s)", w.arm_id, w.decision_utc, type(exc).__name__)


def _judge(eng: Engine, ex: Exploration, w: Watch, frame: pd.DataFrame, through: pd.Timestamp) -> bool:
    """Whether `w` ended on the minutes of `frame`: dropped, touched or past its TTL (removed from the watches)."""
    from goldbot.engine.exploration import _skipped, silent
    a = ex.arms.get(w.arm_id)
    if a is None or w.arm_id in ex.deregistered or silent(ex, w.arm_id):
        ex.level_watch.remove(w)
        eng.decisions.append({"ts": through.isoformat(), "agent": None, "action": DROPPED, "arm": w.arm_id,
                              "decision": w.decision_utc.isoformat()})
        return True
    if not frame.empty:
        ts = pd.DatetimeIndex(frame["ts_utc"])
        mine = frame[(ts >= w.decision_utc) & (ts < w.expires_utc)]
        for bar in mine.to_dict("records"):
            if touched(bar, w.side, w.level, eng.gate.limits.point):
                try:
                    _fire(eng, ex, a, w, bar)
                except Exception as exc:        # noqa: BLE001 - trading-safety L2: a failed touch keeps its row
                    log.warning("touch of %s's level at %s failed (%s): recorded %s", w.arm_id, w.decision_utc,
                                type(exc).__name__, LEVEL_ERROR)
                    _skipped(eng, ex, a, _signal(w, pd.Timestamp(bar["visible_at"]), w.level), LEVEL_ERROR)
                ex.level_watch.remove(w)
                return True
    if through >= w.expires_utc:
        _skipped(eng, ex, a, _signal(w, w.expires_utc, w.level), NO_RETEST)
        ex.level_watch.remove(w)
        return True
    return False


def _signal(w: Watch, at: pd.Timestamp, ref: float) -> Pending:
    """The watch as a signal at `at`, its target distance from `ref` (NO_TARGET_R x D_T with no next box). Its
    `box_height` is None, so `entry_refusals.degenerate_box` does not judge it (quant F2: half of these breaks are of a
    zero-height box; its twin is never filtered, and the bracket reads no box height: the stop is D_T and the target the
    next box, which `target_below_min` still guards). The height stays in the ARMED row's features."""
    target = NO_TARGET_R * w.stop_usd if w.target_level is None else w.side * (w.target_level - ref)
    return Pending(arm_id=w.arm_id, side=w.side, bar_ts=at, stop_usd=w.stop_usd, target_usd=target,
                   hold_bars=w.hold_bars, decision_utc=w.decision_utc, level=w.level,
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
