"""rl-v1 serving on the engine (H-112, docs/research/prereg-2026-11-30-rl-v1.md sections 3, 4, 7, 7a, 7c, 9;
TRACEABILITY R201 slice A): an `<ARM>RL` row's pre-gate decision in `exploration._send`, where the deep policy's
ladder stands for a DP row.

`decide(eng, ex, arm, s, pid, now=...) -> (RlRung | None, refusal | None)` never raises. In order:

1. **Demo now** (7a R1: "rl-v1 acts only when, at each decision, `cfg.mode == "demo"`, `is_demo(...)` holds and
   `real_money()` is false"): the account's served variant (`EngineConfig.rl_variant`, set only on a demo account
   whose accounts.yaml names `rl_policy`, `services.engine.engine_rl_variant`), then the demo facts read now.
2. **Learning, not cohort** (7a R7: "`<ARM>RL` is `role: learning`, not cohort"), again here after the load refusals.
3. **The kill latch** (section 9: "A restart reads the latch before any RL send, and a missing or unreadable latch
   counts as a kill"): a latch row is `rl_gate:killed`; an unreadable store `rl_gate:kill_unread`.
4. **KR1 / KR2 from the fill ledger** (section 9: "KR1 and KR2 are evaluated from the fill ledger before every
   `<ARM>RL` send. Until the first successful read since the engine started, and after any failed read, no `<ARM>RL`
   order is sent (`rl_gate:kill_unread`)"): `label_fill_r_v2` net R per closed `<ARM>RL` trade of this account (an
   unreadable or NULL row at -(1 + round trip), section 2), KR1 an anytime-valid empirical-Bernstein upper bound
   (alpha 0.05, rows clipped at +-10 R) on the mean < 0, KR2 the sum <= -40 R. A trip is latched (`rl_kill_latch`)
   before this decision returns.
5. **The breaker** (section 7: "More than 60 non-explore takes in the trailing 200 candidates of that variant on that
   account ..., or more than max(3, 0.30 x that UTC day's candidates) in one UTC day -> fail closed, explore included,
   until the next posterior passes the pre-serve check. No floor"): counted on this engine's own `rl_decisions` rows
   before this candidate; a trip is written to `rl_breaker_trips` and holds until a posterior published after it
   passed the pre-serve check is served (`rl_gate:breaker`).
6. **The posterior** (7a R1: "Each posterior carries the account id and its sha, and the engine refuses one that is
   not its own (`rl_gate:stale`)"): `rl_posterior.read_served`, account and variant bound, sha recomputed, 49 h stale.
7. **The inputs** (section 3): dp-v1's served PCs (`DpServe.pcs`, PC1-PC4; None is `rl_gate:stale`: section 7 "a
   missing vector ... means `<ARM>RL` sends nothing"), side, the arm's intercept, the decision-time cost(x) in R at
   f 1 (the engine's cost in ATR units of the rule's stop, which is 1 R) and the broker's fill gap (0 until RL fills
   exist: R201 slice B, `RlInputs.gap`). Then `rl_posterior.thompson`; a non-finite input or score is
   `rl_gate:nonfinite` (R9).
8. **vantage section 7c** (on the `vantage` broker only): "frozen spec caps ... not account config, so ADR 0097 `free`
   never lifts them": 0.01 lot, one open per arm, 20 fills a UTC day across the RL arms, 3 a clock hour, 4 per arm a
   day (here); GBP 15 per arm since activation and GBP 35 per ISO week to Monday (rooms `_send` judges on the trade's
   loss at its stop + round trip + open risk); "No vantage `<ARM>RL` order is sent until the rl-v1 ledger read of that
   account has succeeded ... (`rl_ledger_unread`)".
9. **The decision log** (7a R6: "propensity and explore draw persisted before the send"): `rl_log.record_decision`
   writes the (candidate, variant) row before this function returns, so before any claim, RiskGate check or send. A
   row that cannot be written refuses (`rl_gate:log_unwritable`); a candidate already decided once (a restart) is
   never decided again (`rl_gate:decided`).

What comes back: a skip is refused `rl_skip:<variant>` (the policy's own "not this one", logged with its propensity);
a take is an `RlRung` the caller turns into a `deep_policy` Intent with `size_scale` = f (7a R1/R3: the RiskGate
refuses it off demo and applies the stop cap), template 0 only, no trail and no stop mover (section 7: "`<ARM>RL`
tickets have no mover"). The family claim (`exit_policy.claim`), the family room and `before_send` stay the caller's,
unchanged; every order goes through `cost_probe._place` and `RiskGate.check` (R2). Nothing here touches an exit
(R12), and an error here is a refusal of this entry only (R8: "the engine never blocks on an rl-v1 error").

Isolation: never imports `goldbot.research.rl_reward` (tests/test_entry_refusals.py pins it).
"""
from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import pandas as pd
from pydantic import Field

from goldbot.base import FrozenRecord
from goldbot.data.timeutil import epoch_ns
from goldbot.research import rl_posterior as P
from goldbot.research.rl_log import RlDecision, record_decision

if TYPE_CHECKING:
    from goldbot.db import Database
    from goldbot.engine.exploration import Arm, Exploration, ExplorationRecord, Pending
    from goldbot.engine.runner import Engine

log = logging.getLogger("goldbot.rl_serve")

SPEC_VERSION = P.SPEC_VERSION
# refusals (each has owner text: goldbot/api/entry_status.py `rl_gate` and goldbot/telegram/labs.py REFUSAL_WORDS)
GATE = "rl_gate:"                              # operational fail-closed: logged on the decision row, mu 1 for skip
OFF = "rl_gate:off"                            # the account serves no rl-v1 variant
NOT_DEMO = "rl_gate:not_demo"
NOT_LEARNING = "rl_gate:not_learning"
COHORT = "rl_gate:cohort"
KILLED = "rl_gate:killed"
KILL_UNREAD = "rl_gate:kill_unread"
BREAKER = "rl_gate:breaker"
STALE = "rl_gate:stale"
NONFINITE = P.NONFINITE
DECIDED = "rl_gate:decided"
LOG_UNWRITABLE = "rl_gate:log_unwritable"
LEDGER_GATE = "rl_gate:ledger_unread"          # the decision row's gate for LEDGER_UNREAD (rl_decisions needs rl_gate:)
LEDGER_UNREAD = "rl_ledger_unread"             # section 7c, its refusal code as the card names it
SKIP = "rl_skip:"                              # + the variant: the policy's own skip (rl_reward SKIP_PREFIXES)
STOP_CAP = "rl_stop_above_cap"                 # 7a R4: above d_cap, no send (rl_reward MASK_REASONS)
LOT_CAP = "lot_cap_7c"                         # section 7c: the minimum lot is above 0.01 (rl_reward MASK_REASONS)
V_DAY, V_HOUR, V_ARM_DAY, V_OPEN = "rl_vantage_day", "rl_vantage_hour", "rl_vantage_arm_day", "rl_vantage_open"
V_ARM_LOSS, V_WEEK_LOSS = "rl_vantage_arm_loss", "rl_vantage_week_loss"     # `_send` rooms (rl_reward REFUSED)
GATES: tuple[str, ...] = (OFF, NOT_DEMO, NOT_LEARNING, COHORT, KILLED, KILL_UNREAD, BREAKER, STALE, NONFINITE,
                          DECIDED, LOG_UNWRITABLE)
RL_REFUSALS: tuple[str, ...] = (*GATES, LEDGER_UNREAD, STOP_CAP, LOT_CAP, V_DAY, V_HOUR, V_ARM_DAY, V_OPEN, V_ARM_LOSS,
                             V_WEEK_LOSS)

# card section 11 (frozen; a change is a new SPEC_VERSION and K +1)
CLIP_R = 10.0                                  # CLIP_R
ALPHA = 0.05                                   # KR1: one-sided, anytime valid
LAMBDA_CAP = 0.5                               # the plug-in bet's cap (sr_v4_harm's), so M stays a supermartingale
KR2_FLOOR_R = -40.0                            # KR2_FLOOR_R per account
UNKNOWN_ROUND_TRIP_R = 1.0                     # an unreadable row with no round trip on record: -(1 + 1) R, never 0
BREAKER_WINDOW = 200                           # BREAKER_TAKE_MAX: 60 of the trailing 200 candidates
BREAKER_TAKE_MAX = 60
BREAKER_DAY_MIN = 3                            # ... daily max(3, 0.30 x day candidates)
BREAKER_DAY_SHARE = 0.30
FILL_GAP_R = 0.0                               # GAP: RL fills only; none yet, so 0 (R201 slice B)
VANTAGE = "vantage"                            # the broker key section 7c binds on
BASE_SR_V4_MAX = 8                             # section 3: the base row's sr-v4 columns, at most 8


class VantageCaps(FrozenRecord):
    """Section 7c VANTAGE_CAPS: frozen spec caps, never account config (ADR 0097 `free` never lifts them)."""
    lot: float = 0.01
    open_per_arm: int = 1
    fills_day: int = 20
    fills_hour: int = 3
    fills_arm_day: int = 4
    arm_loss_gbp: float = 15.0
    week_loss_gbp: float = 35.0


VANTAGE_CAPS = VantageCaps()


class RlRung(FrozenRecord):
    """A served take: the action f (= the Intent's `size_scale`), whether it was an explore draw, the logged
    propensity of sending (`propensity`, 1 - mu(skip): the candidate row's mu, as a DP rung's), the action's own mu
    (`mu`, on the decision row) and the posterior; on vantage the section 7c losses so far (`_send` turns them into
    rooms on the trade's loss at its stop)."""
    variant: str
    f: float
    explore: bool
    propensity: float = Field(ge=0, le=1)
    mu: float = Field(ge=0, le=1)
    posterior_sha: str
    template: int = 0
    vantage_arm_lost: float | None = None
    vantage_week_lost: float | None = None

    @property
    def size_scale(self) -> float:
        return self.f


# ------------------------------------------------------------------------------------------------ helpers
def _ns(ts: pd.Timestamp) -> int:
    return int(epoch_ns(pd.DatetimeIndex([pd.Timestamp(ts)]))[0])


def rl_arms(ex: Exploration) -> list[Arm]:
    """The account's configured `<ARM>RL` rows."""
    return [a for a in ex.arms.values() if a.spec.rl_policy]


def permitted(eng: Engine) -> str | None:
    """7a R1 at the decision: None when rl-v1 may act now, else the refusal (WARN when the demo facts fail)."""
    if getattr(eng.cfg, "rl_variant", None) is None:
        return OFF
    from goldbot.engine import arm_registry
    if eng.cfg.mode != "demo" or not arm_registry.demo_now(eng) or eng.gate.real_money(st=eng.state):
        log.warning("rl-v1 refused on %s: the account is not demo now (7a R1); RL sends nothing", eng.cfg.account_id)
        return NOT_DEMO
    return None


def kr1_trips(net_r: Sequence[float]) -> bool:
    """KR1: the anytime-valid one-sided empirical-Bernstein test (Waudby-Smith & Ramdas 2024, predictable plug-in, as
    goldbot/research/sr_v4_harm.py) of H0 "mean net R per trade >= 0", on rows clipped at +-CLIP_R and scaled to
    [-1, 1], betting on a negative mean: True once the wealth M reaches 1 / ALPHA, i.e. the alpha upper confidence
    bound on the mean is below 0 at some row (Ville's inequality over the trade sequence)."""
    log_m, s_xi, s_sq, mu, sigma2 = 0.0, 0.0, 0.0, 0.0, 1.0
    for s, v in enumerate(net_r, start=1):
        xi = -max(-1.0, min(1.0, float(v) / CLIP_R))
        lam = min(math.sqrt(2.0 * math.log(1.0 / ALPHA) / (sigma2 * s * math.log(1.0 + s))), LAMBDA_CAP)
        psi = -math.log(1.0 - lam) - lam
        log_m += lam * xi - psi * (xi - mu) ** 2
        if log_m >= math.log(1.0 / ALPHA):
            return True
        s_xi += xi
        mu = min(0.0, s_xi / (s + 1))
        s_sq += (xi - mu) ** 2
        sigma2 = (1.0 + s_sq) / (s + 1)
    return False


def fill_net_r(rec: ExplorationRecord, server_tz: str | None) -> float:
    """A closed `<ARM>RL` row's net R for KR1/KR2: `label_fill_r_v2` (quant M2), an unreadable or NULL row at
    -(1 + round trip) (card section 2 `UNREADABLE_FILL`; an unknown round trip at UNKNOWN_ROUND_TRIP_R)."""
    from goldbot.research.fill_label import label_fill_r_v2
    fn = label_fill_r_v2(rec, side=int(rec.side), stop_dist=float(rec.atr_usd), swap_spec=None, server_tz=server_tz)
    if fn.net_r is not None and math.isfinite(fn.net_r):
        return float(fn.net_r)
    rt = float(rec.cost) / float(rec.stop_loss) if rec.cost is not None and rec.stop_loss else UNKNOWN_ROUND_TRIP_R
    return -1.0 - rt


def kill_rule(nets: Sequence[float]) -> tuple[Literal["KR1", "KR2"], str] | None:
    """Section 9: KR2 (cumulative <= -40 R) first, then KR1; None when neither trips."""
    total = float(sum(nets))
    if total <= KR2_FLOOR_R + 1e-12:
        return "KR2", f"cumulative {total:.3f} R over {len(nets)} RL trades <= {KR2_FLOOR_R}"
    if kr1_trips(nets):
        return "KR1", f"anytime-valid upper bound on the mean of {len(nets)} RL trades < 0"
    return None


def _ledger_rows(eng: Engine, ex: Exploration) -> list[ExplorationRecord]:
    """This account's `<ARM>RL` ledger rows in send order. Raises when the ledger cannot be read."""
    from goldbot.engine.exploration import LEDGER
    ids = sorted(a.arm_id for a in rl_arms(ex))
    if not ids:
        return []
    with ex.db.connection() as conn:
        rows = LEDGER.select(conn, f"account_id = ? AND arm_id IN ({', '.join('?' * len(ids))})",
                             (eng.cfg.account_id, *ids))
    return sorted(rows, key=lambda r: (pd.Timestamp(r.sent_utc), r.client_order_id))


def _closed_nets(eng: Engine, rows: Sequence[ExplorationRecord]) -> list[float]:
    filled = [r for r in rows if r.exit_utc is not None and (r.position_id is not None or r.fill_price is not None)]
    filled.sort(key=lambda r: (r.exit_utc or pd.Timestamp(0, tz="UTC"), r.client_order_id))
    return [fill_net_r(r, getattr(eng.cfg, "server_tz", None)) for r in filled]


def breaker_counts(db: Database, account_id: str, variant: str, day_start_ns: int) -> tuple[int, int, int]:
    """(non-explore takes in the trailing BREAKER_WINDOW candidates, today's candidates, today's non-explore takes)
    of this engine's own decisions (`served` rows of the account and variant)."""
    take = "action = 'take' AND explore = 0 AND gate IS NULL"
    with db.connection() as conn:
        window = conn.execute(f"SELECT COALESCE(SUM({take}), 0) FROM (SELECT action, explore, gate FROM rl_decisions "
                              "WHERE account_id = ? AND variant_id = ? AND served = 1 ORDER BY decided_ns DESC, "
                              "candidate_id DESC LIMIT ?)", (account_id, variant, BREAKER_WINDOW)).fetchone()[0]
        day, day_takes = conn.execute(f"SELECT COUNT(*), COALESCE(SUM({take}), 0) FROM rl_decisions WHERE "
                                      "account_id = ? AND variant_id = ? AND served = 1 AND decided_ns >= ?",
                                      (account_id, variant, day_start_ns)).fetchone()
    return int(window), int(day), int(day_takes)


def breaker_trips(window_takes: int, day_candidates: int, day_takes: int) -> bool:
    """Section 7: more than 60 non-explore takes in the trailing 200, or more than max(3, 0.30 x the day's
    candidates) in one UTC day."""
    return window_takes > BREAKER_TAKE_MAX or day_takes > max(BREAKER_DAY_MIN, BREAKER_DAY_SHARE * day_candidates)


def _breaker(db: Database, account_id: str, variant: str, now: pd.Timestamp) -> bool:
    """Whether the breaker holds this decision: a trip after the served posterior was published, or a new one now
    (written before returning). Raises when the store cannot be read or written (the caller fails closed)."""
    row = P.served_row(db, account_id, variant)
    published = -1 if row is None else row[2]
    with db.connection() as conn:
        held = conn.execute("SELECT 1 FROM rl_breaker_trips WHERE account_id = ? AND variant_id = ? AND "
                            "tripped_ns >= ? LIMIT 1", (account_id, variant, published)).fetchone()
    if held is not None:
        return True
    day0 = pd.Timestamp(now).tz_convert("UTC").normalize()
    if not breaker_trips(*breaker_counts(db, account_id, variant, _ns(day0))):
        return False
    with db.write() as conn:
        conn.execute("INSERT OR IGNORE INTO rl_breaker_trips (account_id, variant_id, tripped_ns, posterior_sha) "
                     "VALUES (?, ?, ?, ?)", (account_id, variant, max(_ns(now), published), row[0] if row else "none"))
    log.warning("rl-v1 breaker tripped on %s/%s: no RL entry until the next posterior passes the pre-serve check",
                account_id, variant)
    return True


def _pcs(ex: Exploration, arm: Arm, s: Pending) -> dict[str, float] | None:
    serve = getattr(ex, "dp_serve", None)
    if serve is None:
        return None
    got = serve.pcs(arm.arm_id, s)
    if got is None:
        return None
    v = np.asarray(got, dtype=float).ravel()
    if v.size < 4:
        return None
    return {f"pc{i + 1}": float(v[i]) for i in range(4)}


def _score(eng: Engine, ex: Exploration, arm: Arm, s: Pending, pid: str, variant: str, now: pd.Timestamp
           ) -> tuple[P.Posterior | None, P.TsOut | None]:
    """The posterior served now and the Thompson decision on this candidate (None: stale, no vector, no intercept)."""
    post = P.read_served(ex.db, str(eng.cfg.account_id), variant, now=now)
    if post is None:
        return None, None
    pcs = _pcs(ex, arm, s)
    if pcs is None:
        return post, None
    try:
        x = P.design(post.columns, arm=str(arm.spec.base_arm), side=int(s.side), pcs=pcs)
    except KeyError:
        return post, None
    from goldbot.research.model import check_feature_cap
    # card section 3: "the composite distinct inputs are rl-v1's 7 (the arm's intercept + 6 slopes) + the base row's
    # sr-v4 columns (<= 8), within 40; `check_feature_cap` asserts it at serve time" (the base's at their most)
    mine = [c for c in post.columns if not c.startswith("arm:") or c == f"arm:{arm.spec.base_arm}"]
    check_feature_cap([*mine, *(f"base_sr_v4_{k}" for k in range(BASE_SR_V4_MAX))])
    cost = float(eng._cost_atr(s.stop_usd, now, tf=arm.tf))
    return post, P.thompson(post, x, cost, FILL_GAP_R, variant, pid)


def _vantage(eng: Engine, ex: Exploration, arm: Arm, now: pd.Timestamp
             ) -> tuple[str | None, float | None, float | None]:
    """Section 7c counts on vantage: (refusal or None, the arm's net loss since activation, the RL arms' net loss this
    ISO week). Raises when the ledger cannot be read (the caller refuses `rl_ledger_unread`)."""
    from goldbot.engine import exploration_cohort, exploration_learning
    from goldbot.engine.exploration import PREFIX, realised
    caps = VANTAGE_CAPS
    tags = {PREFIX + a.arm_id for a in rl_arms(ex)}
    if sum(1 for t in eng.open.values() if t.agent_id == PREFIX + arm.arm_id) + sum(
            1 for o in eng._orders.values() if o.agent_id == PREFIX + arm.arm_id and o.status == "sending") \
            >= caps.open_per_arm:
        return V_OPEN, None, None
    rows = _ledger_rows(eng, ex)
    day0 = pd.Timestamp(now).tz_convert("UTC").normalize()
    hour0 = pd.Timestamp(now).tz_convert("UTC").floor("h")
    sent = [r for r in rows if r.position_id is not None or r.fill_price is not None]
    flying = [o for o in eng._orders.values() if o.agent_id in tags and o.status == "sending"]
    today = [r for r in sent if pd.Timestamp(r.sent_utc) >= day0]
    if len(today) + len(flying) >= caps.fills_day:
        return V_DAY, None, None
    if sum(1 for r in today if pd.Timestamp(r.sent_utc) >= hour0) + len(flying) >= caps.fills_hour:
        return V_HOUR, None, None
    if sum(1 for r in today if r.arm_id == arm.arm_id) + sum(1 for o in flying if o.agent_id == PREFIX + arm.arm_id) \
            >= caps.fills_arm_day:
        return V_ARM_DAY, None, None
    since = exploration_learning.since_of(arm) or pd.Timestamp(0, tz="UTC")
    arm_lost = realised(eng, ex, since).get(arm.arm_id, 0.0)
    week = realised(eng, ex, exploration_cohort.week_start(now))
    week_lost = sum(week.get(a.arm_id, 0.0) for a in rl_arms(ex))
    return None, float(arm_lost), float(week_lost)


def _record(ex: Exploration, eng: Engine, arm: Arm, s: Pending, pid: str, variant: str, now: pd.Timestamp, *,
            post: P.Posterior | None, ts: P.TsOut | None, gate: str | None) -> bool:
    """Write the decision row (raises on a store that cannot be written). A gated decision is a skip at mu 1 that
    keeps the variant's p_TS when it exists (quant G1); without one (stale, non-finite) p_TS(skip) is 1."""
    from goldbot.engine import long_bars
    eps = P.EPSILON[variant]
    u = ts.explore_u if ts is not None else P.explore_u(pid, variant)
    p = ts.p_ts if ts is not None and (gate is None or gate not in (STALE, NONFINITE)) else (1.0, 0.0, 0.0, 0.0)
    base: dict[str, Any] = dict(
        candidate_id=pid, variant_id=variant, account_id=str(eng.cfg.account_id), broker=ex.broker, arm_id=arm.arm_id,
        base_arm_id=str(arm.spec.base_arm), side=int(s.side),
        decision_close_utc=long_bars.origin(arm.tf, s.bar_ts, s.decision_utc), served=True, decided_utc=now,
        epsilon=eps, explore_u=u, p_ts_skip=p[0], p_ts_f025=p[1], p_ts_f050=p[2], p_ts_f100=p[3],
        posterior_sha=ts.posterior_sha if ts is not None else post.sha if post is not None else "none",
        lot_cap=VANTAGE_CAPS.lot if ex.broker == VANTAGE else None)
    if gate is not None or ts is None:
        d = RlDecision(**base, action="skip", f_a=0.0, explore=False, mu=1.0, gate=gate or STALE)
    else:
        d = RlDecision(**base, action=ts.action, f_a=ts.f_a, explore=ts.explore, mu=ts.mu, gate=ts.gate)
    return record_decision(ex.db, d)


# ------------------------------------------------------------------------------------------------ the decision
def decide(eng: Engine, ex: Exploration, arm: Arm, s: Pending, pid: str, *, now: pd.Timestamp | None = None
           ) -> tuple[RlRung | None, str | None]:
    """An `<ARM>RL` row's pre-gate decision (module docstring): (rung, None) to go on to the family claim, the rooms
    and the RiskGate, or (None, refusal). Never raises: any error is this entry refused, the engine goes on."""
    at = pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz="UTC")
    try:
        return _decide(eng, ex, arm, s, pid, at)
    except Exception as exc:                 # noqa: BLE001 - R8: an rl-v1 error refuses this entry only
        log.warning("rl-v1 decision of %s failed (%s): not sent", pid, type(exc).__name__)
        return None, STALE


def _decide(eng: Engine, ex: Exploration, arm: Arm, s: Pending, pid: str, now: pd.Timestamp
            ) -> tuple[RlRung | None, str | None]:
    if (why := permitted(eng)) is not None:
        return None, why
    from goldbot.engine import exploration_cohort
    if arm.spec.role != "learning" or not arm.spec.rl_policy:     # refused at load; again here
        return None, NOT_LEARNING
    if arm.arm_id in exploration_cohort.members(ex):
        return None, COHORT
    variant = str(eng.cfg.rl_variant)
    account = str(eng.cfg.account_id)
    try:
        post, ts = _score(eng, ex, arm, s, pid, variant, now)
    except Exception as exc:                 # noqa: BLE001 - an input fault is a stale artifact (section 7)
        log.warning("rl-v1 inputs of %s unusable (%s): rl_gate:stale", pid, type(exc).__name__)
        post, ts = None, None

    def gated(gate: str, refusal: str | None = None) -> tuple[None, str]:
        try:
            _record(ex, eng, arm, s, pid, variant, now, post=post, ts=ts, gate=gate)
        except Exception as exc:             # noqa: BLE001 - refused either way; the row is best effort here
            log.warning("rl-v1 decision row of %s not written (%s)", pid, type(exc).__name__)
        return None, refusal or gate

    state = P.kill_state(ex.db, account, variant)
    if state != "clear":
        return gated(KILLED if state == "killed" else KILL_UNREAD)
    try:
        trip = kill_rule(_closed_nets(eng, _ledger_rows(eng, ex)))
    except Exception as exc:                 # noqa: BLE001 - section 9: an unread ledger sends nothing
        log.warning("rl-v1 fill ledger unread on %s (%s): rl_gate:kill_unread", account, type(exc).__name__)
        return gated(KILL_UNREAD)
    if trip is not None:
        try:
            P.latch_kill(ex.db, account, variant, trip[0], trip[1], now=now)
        except Exception as exc:             # noqa: BLE001 - not latched: still no send
            log.warning("rl-v1 kill %s on %s/%s not latched (%s)", trip[0], account, variant, type(exc).__name__)
            return gated(KILL_UNREAD)
        log.warning("rl-v1 %s tripped on %s/%s (%s): latched, RL sends nothing; shadow continues", trip[0], account,
                    variant, trip[1])
        return gated(KILLED)
    try:
        if _breaker(ex.db, account, variant, now):
            return gated(BREAKER)
    except Exception as exc:                 # noqa: BLE001 - unknown: fail closed
        log.warning("rl-v1 breaker unread on %s/%s (%s): fail closed", account, variant, type(exc).__name__)
        return gated(BREAKER)
    if ts is None:
        return gated(STALE)
    if ts.gate is not None:
        return gated(ts.gate)
    arm_lost = week_lost = None
    cap: str | None = None
    if ts.f_a > 0 and ex.broker == VANTAGE:
        try:
            cap, arm_lost, week_lost = _vantage(eng, ex, arm, now)
        except Exception as exc:             # noqa: BLE001 - section 7c: no vantage RL order until a read succeeds
            log.warning("rl-v1 ledger unread on %s (%s): rl_ledger_unread", account, type(exc).__name__)
            return gated(LEDGER_GATE, LEDGER_UNREAD)
    try:
        written = _record(ex, eng, arm, s, pid, variant, now, post=post, ts=ts, gate=None)
    except Exception as exc:                 # noqa: BLE001 - no propensity row, no send (R6)
        log.warning("rl-v1 decision row of %s not written (%s): not sent", pid, type(exc).__name__)
        return None, LOG_UNWRITABLE
    if not written:
        return None, DECIDED                 # decided once already (a restart): never decided again
    if ts.f_a == 0.0:
        return None, SKIP + variant
    if cap is not None:
        return None, cap
    return RlRung(variant=variant, f=ts.f_a, explore=ts.explore, propensity=send_propensity(ts), mu=ts.mu,
                  posterior_sha=ts.posterior_sha, vantage_arm_lost=arm_lost, vantage_week_lost=week_lost), None


def send_propensity(ts: P.TsOut) -> float:
    """P(the variant sends | x) = 1 - mu(skip) = 1 - (1 - eps) p_TS(skip): the candidate row's mu (as a DP rung's
    propensity), before the higher senders' P(no send) is multiplied in by the caller."""
    return max(0.0, min(1.0, 1.0 - (1.0 - ts.epsilon) * ts.p_ts[0]))


def skip_propensity(eng: Engine, ex: Exploration, pid: str) -> float | None:
    """The candidate row's mu of a refused `rl_skip:` decision: its logged P(send) from the decision row; None
    when it cannot be read."""
    try:
        with ex.db.connection() as conn:
            row = conn.execute("SELECT epsilon, p_ts_skip FROM rl_decisions WHERE candidate_id = ? AND "
                               "variant_id = ?", (pid, str(eng.cfg.rl_variant))).fetchone()
    except Exception:                        # noqa: BLE001 - unknown: the caller logs 0
        return None
    return None if row is None else max(0.0, min(1.0, 1.0 - (1.0 - float(row[0])) * float(row[1])))


def vantage_rooms(rung: RlRung | None, *, held_arm: float, held_rl: float, cost: float) -> dict[str, float]:
    """Section 7c's money caps as `_send` rooms (what the new trade may lose at its stop): GBP 15 per arm since
    activation and GBP 35 per ISO week across the RL arms, each less realised loss, open risk at the stops and this
    trade's round trip. Empty off vantage."""
    if rung is None or rung.vantage_arm_lost is None or rung.vantage_week_lost is None:
        return {}
    return {V_ARM_LOSS: VANTAGE_CAPS.arm_loss_gbp - rung.vantage_arm_lost - held_arm - cost,
            V_WEEK_LOSS: VANTAGE_CAPS.week_loss_gbp - rung.vantage_week_lost - held_rl - cost}


def journal(rung: RlRung | None) -> dict[str, Any]:
    """The candidate's rl-v1 facts for its decision record."""
    if rung is None:
        return {"rl_propensity": 0.0}
    return {"rl_variant": rung.variant, "size_scale": rung.f, "rl_explored": rung.explore,
            "rl_propensity": round(rung.propensity, 6), "rl_mu": round(rung.mu, 6), "template": rung.template,
            "spec_version": SPEC_VERSION, "posterior_sha": rung.posterior_sha[:12]}


# ------------------------------------------------------------------------------------------------ the engine wiring
def engine_bars(eng: Engine) -> Any:
    """dp-v1's `bars(arm_id, tf)` provider on this engine (dp_serve module docstring): the engine's 1m bars as of now,
    resampled to `tf`; 1d is the long daily history joined to the engine's own days (`long_bars.joined`, the 1d arms'
    warm-up), else its own days. None when nothing is there. `available_utc` absent: each bar enters at `visible_at`
    (the engine's bars are written as they close)."""
    from goldbot.data.resample import resample_bars
    from goldbot.engine import long_bars

    def bars(arm_id: str, tf: str) -> pd.DataFrame | None:
        b1 = getattr(eng, "bars_1m", None)
        if b1 is None or not len(b1):
            return None
        if tf == "1m":
            return b1
        if tf != "1d":
            return resample_bars(b1, tf)
        through = pd.Timestamp(b1["visible_at"].iloc[-1])
        hist = long_bars.LongHistory(getattr(eng.cfg, "long_history_dir", None), eng.cfg.release_symbol).history()
        got = long_bars.joined(hist, b1, through) if hist is not None else long_bars.GAP
        return long_bars.daily_from_1m(b1) if isinstance(got, str) else got
    return bars


def engine_native_of(ex: Exploration) -> Any:
    """dp-v1's `native_of(arm_id)`: the configured arm's timeframe, None for an arm not configured."""
    def native_of(arm_id: str) -> str | None:
        a = ex.arms.get(arm_id)
        return None if a is None else str(a.tf)
    return native_of


def wire(eng: Engine, models_dir: str, load: Any) -> None:
    """Attach dp-v1's served PCs (`load(models_dir, bars=, native_of=)`, `ops.services.engine.load_dp_serve`) to the
    engine's exploration block when this account serves an rl-v1 variant. Never raises: a failure leaves it None,
    so every RL decision is `rl_gate:stale` and the engine goes on (section 7, R8)."""
    ex = getattr(eng, "exploration", None)
    if ex is None or getattr(eng.cfg, "rl_variant", None) is None or not rl_arms(ex):
        return
    try:
        ex.dp_serve = load(models_dir, bars=engine_bars(eng), native_of=engine_native_of(ex))
    except Exception as exc:                 # noqa: BLE001 - no PCs: RL fails closed, nothing else changes
        log.warning("dp-v1 serving for rl-v1 not loaded on %s (%s): RL sends nothing", eng.cfg.account_id,
                    type(exc).__name__)
        ex.dp_serve = None


__all__ = ["GATES", "RL_REFUSALS", "SKIP", "STOP_CAP", "LOT_CAP", "VANTAGE_CAPS", "RlRung", "VantageCaps", "breaker_trips",
           "decide", "engine_bars", "engine_native_of", "fill_net_r", "journal", "kill_rule", "kr1_trips", "permitted",
           "send_propensity", "skip_propensity", "vantage_rooms", "wire"]
