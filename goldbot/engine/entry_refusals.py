"""Engine-level entry refusals of exploration signals (docs/research/prereg-amendment-2026-11-07-kill-only.md).

The amendment's rules, as built here:

* "The block is an engine-level refusal with its own journalled reason (`exploration_refused:window_0207`), applied
  after the arm's rule has produced the signal and before any room, slot or cap check. It is not an edit of any arm's
  `window_utc`/`window_local`": `arm_hash` covers `params`, so an edit would be a new arm id and a new K row, and a
  narrowed rule would produce no signal to shadow. So each refusal here reads the signal the rule already produced
  (`Pending`) and its arm, and changes nothing about the arm.
* Entry path only. `first_refusal` is called from one place, the entry branch of `exploration._send` (every signal of
  `step`/`on_pass` and every pyramid add reaches the order core through it), right after the duplicate check. Never
  from `exploration.exits`, `exploration._pyramid` (the group's stop moves), `cost_probe._place` or the Friday rule
  (`Engine._weekend_rule`): "Exits, stops, targets, holds and the RiskGate are untouched; a position opened before
  02:00 keeps every exit" (amendment 3.1). A test pins the single call site.
* Fail closed. A refusal that raises refuses the entry as `refusal_error:<name>` (ERROR_PREFIX) and the caller
  journals it with the exception's type; the other refusals are not consulted (the entry is already refused). A
  refusal can only ever stop an entry: kill-only (amendment section 0).
* The shadow log is the existing untaken-candidate path: the caller records the refused signal through
  `exploration.candidate(..., blocked=<name>)` into `exploration_obs` (`taken = 0`, `blocked_reason = <name>`, side,
  `stop_dist`, `target_dist`, `max_hold_s`, `decision_ns`, `is_control`, broker), scored later by
  `exploration_data.label_candidates` (amendment 3.2). Controls in scope are refused and shadowed by the same path.
* Decision time is the rule's own decision close (`Pending.decision_utc` of a shifted signal, else `Pending.bar_ts`),
  in UTC; every window is inclusive of its start and exclusive of its end (amendment section 2: "02:00:00 is inside,
  07:00:00 is outside").

The refusals (`REFUSALS`, in order; the first that applies names the refusal):

* `window_0207` (amendment section 3): an in-scope gold arm's signal with decision time in [02:00, 07:00) UTC. In
  scope: gold arms (instrument XAUUSD; XAU crosses are not gold here) of every role but `cost`, and not the cost arms'
  dedicated controls (F1C, G1C): "Exempt: `role: cost` arms (F1A, G1A) and their dedicated controls (F1C, G1C)".
  Scope is the amendment's three accounts; the ADR 0062 weekend lane (an engine with a `weekend_window`) is outside it.
* `f1_pit` (amendment section 8): "F1A/F1C entries are refused outside 08:00-13:30 America/New_York (13:00-18:30 UTC
  under US winter time), as an engine-level refusal with the control on the same tz-aware window".
* `asia_5m` (docs/research/prereg-amendment-2026-11-20-stop-the-bleeding.md section 3): "no gold 5m entry decided in
  Asia, [00:00, 07:00) UTC": an in-scope gold arm (window_0207's scope) of timeframe 5m whose decision time is in that
  window. After window_0207, so [02:00, 07:00) keeps its own name and asia_5m names [00:00, 02:00); 21:00-24:00 is
  not Asia here (the audit's "asia(late)", not in the evidence).
* `learning_icm_only`, `har_unavailable`, `har_low_range` (signed plan 2026-11-07 WS-6, `refusals_novel`): gold
  learning entries on ICM only (N-1a) and the N-3 HAR low-range-day abstention, fail closed once its job has run.
* `degenerate_box`, `stop_below_min`, `target_below_min` (loss attribution 2026-12-01, an engine bug, not a hypothesis):
  "refuse, before the RiskGate, a box height <= 0 and a target or stop distance below the broker's minimum stop level
  or a sane floor from the instrument terms". On 2026-11-30 10:45 UTC RBR15 built a zero-height red box (top ==
  bottom) and a $0.02 target, and the broker answered 10016 (invalid stops). A box rule's signal carries its broken
  box's height (`Pending.box_height`, the red-box rule's `box_height`; None for a rule without boxes), and a height
  that is not > 0 (zero, negative, NaN) is not a box. A stop or target distance under max(the broker's
  `stops_level_points`, MIN_BRACKET_POINTS) x the broker's `point` (one `symbol_info` read per decision cycle, the
  one `_sizing_terms` reads next) is not a bracket the broker can hold. Broker terms that cannot be read raise, so
  the entry is refused `refusal_error:stop_below_min` (fail closed). NOT a reward:risk filter: a $1.28 target against
  a $3.64 stop passes (a reward:risk floor is hypothesis H-a, a pre-registration question). The RiskGate still floors
  the stop at the stops level plus the spread and judges the trade as before; these only refuse earlier.

Adding a refusal: append an `EntryRefusal` to REFUSALS (its `name` is the journalled and recorded reason), with a
pre-registered rule that can only refuse, and a boundary test.
"""
from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import time
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.engine import refusals_novel
from goldbot.instruments import GOLD
from goldbot.research.arms import COST_CONTROLS

if TYPE_CHECKING:
    from goldbot.engine.exploration import Arm, Pending
    from goldbot.engine.runner import Engine

log = logging.getLogger(__name__)

ERROR_PREFIX = "refusal_error:"     # a refusal that raised: the entry is refused under this prefix and its name
WINDOW_0207 = "window_0207"
WINDOW_0207_UTC = (time(2, 0), time(7, 0))          # [02:00, 07:00) UTC, by decision time (amendment 3.1)
ASIA_5M = "asia_5m"
ASIA_5M_UTC = (time(0, 0), time(7, 0))              # [00:00, 07:00) UTC, by decision time (amendment 2026-11-20 s.3)
ASIA_5M_TF = "5m"
F1_PIT = "f1_pit"
F1_PIT_WINDOW = (time(8, 0), time(13, 30))          # [08:00, 13:30) in F1_PIT_TZ (amendment section 8)
F1_PIT_TZ = ZoneInfo("America/New_York")
F1_PIT_ARMS = frozenset({"F1A", "F1C"})             # the F-1 cost arm and its control share the window
COST_CONTROL_IDS = frozenset(COST_CONTROLS.values())
DEGENERATE_BOX = "degenerate_box"
STOP_BELOW_MIN = "stop_below_min"
TARGET_BELOW_MIN = "target_below_min"
GEOMETRY = frozenset({DEGENERATE_BOX, STOP_BELOW_MIN, TARGET_BELOW_MIN})   # the geometry guards (2026-12-01)
# the floor of a stop or target distance in the instrument's points, whatever the broker's stops level (IC Markets: 0):
# gold $0.10, under any spread the engine trades at, so it refuses geometry that cannot be a bracket, never a small one
MIN_BRACKET_POINTS = 10.0


class EntryRefusal(FrozenRecord):
    """One pre-registered entry refusal: `applies(eng, arm, signal)` is True when the signal may not enter; `name` is
    the reason journalled (`exploration_refused:<name>`) and recorded on the candidate (`blocked_reason`)."""
    name: str
    applies: Callable[..., bool]


def _decision_utc(s: Pending) -> pd.Timestamp:
    """The rule's own decision close: a shifted XC15 keeps it in `decision_utc` (its `bar_ts` is the later close it
    was released at), so a signal decided at 06:45 and released at 07:00 is still a 02:00-07:00 decision."""
    t = pd.Timestamp(s.decision_utc if s.decision_utc is not None else s.bar_ts)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def in_window_0207_scope(eng: Engine, arm: Arm) -> bool:
    """Amendment section 2, "Exploration arms in scope of rule 1": a gold arm (instrument XAUUSD) of role strategy,
    learning, owner_experiment or control, not a cost arm (`role: cost`) nor a cost arm's dedicated control (F1C, G1C),
    on an engine that is not the ADR 0062 weekend lane."""
    if getattr(eng.cfg, "weekend_window", None) is not None:
        return False
    return arm.instrument == GOLD and arm.spec.role != "cost" and arm.arm_id not in COST_CONTROL_IDS


def window_0207(eng: Engine, arm: Arm, s: Pending) -> bool:
    """Amendment 3.1: "every in-scope gold exploration signal ... with decision time in [02:00, 07:00) UTC is
    refused"."""
    if not in_window_0207_scope(eng, arm):
        return False
    lo, hi = WINDOW_0207_UTC
    return lo <= _decision_utc(s).time() < hi


def asia_5m(eng: Engine, arm: Arm, s: Pending) -> bool:
    """Amendment 2026-11-20 section 3: "every in-scope gold 5m exploration signal with decision time in [00:00, 07:00)
    UTC is refused" (gold 5m Asia: -0.167 R a trade, n 512, t -6.2, negative before costs; system audit 2026-11-20)."""
    if arm.tf != ASIA_5M_TF or not in_window_0207_scope(eng, arm):
        return False
    lo, hi = ASIA_5M_UTC
    return lo <= _decision_utc(s).time() < hi


def f1_pit(eng: Engine, arm: Arm, s: Pending) -> bool:
    """Amendment section 8: F1A and F1C are refused outside [08:00, 13:30) America/New_York at their decision time
    (tz-aware, so the window moves with US DST)."""
    if arm.arm_id not in F1_PIT_ARMS:
        return False
    lo, hi = F1_PIT_WINDOW
    return not lo <= _decision_utc(s).tz_convert(F1_PIT_TZ).time() < hi


def degenerate_box(eng: Engine, arm: Arm, s: Pending) -> bool:
    """Loss attribution 2026-12-01: a box rule's signal whose broken box has no height (top == bottom, or a height
    that is negative or not a number) is refused; a rule without boxes, or a level-touch
    signal, whose bracket reads no height (`level_touch._signal`), carries None and is not judged."""
    h = s.box_height
    return h is not None and not h > 0


def min_distance(eng: Engine, s: Pending) -> float:
    """The smallest stop or target distance (price units) the signal may carry: max(the broker's stops level,
    MIN_BRACKET_POINTS) in the broker's points, from the decision cycle's `symbol_info`. Raises when the terms cannot
    be read or make no sense (the hook refuses: fail closed)."""
    info = eng._symbol_info(pd.Timestamp(s.bar_ts))
    point, level = float(info.point), float(info.stops_level_points)
    if not (math.isfinite(point) and point > 0 and math.isfinite(level) and level >= 0):
        raise ValueError(f"unusable broker terms: point {point}, stops level {level}")
    return max(level, MIN_BRACKET_POINTS) * point


def stop_below_min(eng: Engine, arm: Arm, s: Pending) -> bool:
    """Loss attribution 2026-12-01: a stop distance below `min_distance` (not a number: refused too)."""
    return not s.stop_usd >= min_distance(eng, s) - 1e-9


def target_below_min(eng: Engine, arm: Arm, s: Pending) -> bool:
    """Loss attribution 2026-12-01: a target distance below `min_distance` (the 10:45 RBR15 order's $0.02 target;
    not a number: refused too)."""
    return not s.target_usd >= min_distance(eng, s) - 1e-9


REFUSALS: tuple[EntryRefusal, ...] = (
    EntryRefusal(name=WINDOW_0207, applies=window_0207),
    EntryRefusal(name=F1_PIT, applies=f1_pit),
    # amendment 2026-11-20 section 3: gold 5m signals decided in Asia (static, like window_0207)
    EntryRefusal(name=ASIA_5M, applies=asia_5m),
    # signed plan 2026-11-07 WS-6 (`refusals_novel`, prereg-2026-11-07-n3-har.md): gold learning entries on ICM only
    # (N-1a), then N-3's fail-closed availability check and its low-range day
    EntryRefusal(name=refusals_novel.LEARNING_ICM_ONLY, applies=refusals_novel.learning_icm_only),
    EntryRefusal(name=refusals_novel.HAR_UNAVAILABLE, applies=refusals_novel.har_unavailable),
    EntryRefusal(name=refusals_novel.HAR_LOW_RANGE, applies=refusals_novel.har_low_range),
    # loss attribution 2026-12-01: geometry the broker cannot hold (an engine bug guard, not a filter); after the
    # pre-registered refusals, so a signal they refuse keeps their name in the shadow log
    EntryRefusal(name=DEGENERATE_BOX, applies=degenerate_box),
    EntryRefusal(name=STOP_BELOW_MIN, applies=stop_below_min),
    EntryRefusal(name=TARGET_BELOW_MIN, applies=target_below_min),
)


# the refusals that read only the arm, the engine's configuration and the decision time (no market data, job row or
# account state), so they refuse a past candidate exactly as they would refuse it today: the daily budget's session
# shares count only the candidates these let through (`exploration_budget.session_budgets`; the HAR refusals read a
# day's job row and are not static)
STATIC = frozenset({WINDOW_0207, F1_PIT, ASIA_5M, refusals_novel.LEARNING_ICM_ONLY})


class Refused(FrozenRecord):
    """Why an entry is refused: the refusal's name, or ERROR_PREFIX + its name with the exception's type in `error`."""
    reason: str
    error: str | None = None


def _first(eng: Engine, arm: Arm, s: Pending, refusals: tuple[EntryRefusal, ...]) -> Refused | None:
    for r in refusals:
        try:
            hit: Any = r.applies(eng, arm, s)
        except Exception as exc:
            return Refused(reason=ERROR_PREFIX + r.name, error=type(exc).__name__)
        if hit:
            return Refused(reason=r.name)
    return None


def first_refusal(eng: Engine, arm: Arm, s: Pending,
                  refusals: tuple[EntryRefusal, ...] | None = None) -> Refused | None:
    """The first of `refusals` (REFUSALS by default, read at call time) that refuses the signal `s` of `arm`, or None
    when every one lets it through. Fail closed: a refusal that raises refuses the entry (`refusal_error:<name>`)."""
    got = _first(eng, arm, s, REFUSALS if refusals is None else refusals)
    if got is not None and got.error is not None:
        log.warning("entry refusal %s raised on arm %s (%s): entry refused", got.reason.removeprefix(ERROR_PREFIX),
                    arm.arm_id, got.error)
    return got


def static_refusal(eng: Engine, arm: Arm, decision_utc: pd.Timestamp) -> Refused | None:
    """The STATIC refusal (REFUSALS, read at call time) that would refuse a signal of `arm` decided at `decision_utc`,
    or None. Fail closed like `first_refusal` (a refusal that raises refuses, `refusal_error:<name>`), but silent: the
    caller logs once per read, not once per past candidate."""
    from goldbot.engine.exploration import Pending
    s = Pending.model_construct(arm_id=arm.arm_id, side=0, bar_ts=decision_utc, stop_usd=0.0, target_usd=0.0,
                                hold_bars=0, decision_utc=None)
    return _first(eng, arm, s, tuple(r for r in REFUSALS if r.name in STATIC))
