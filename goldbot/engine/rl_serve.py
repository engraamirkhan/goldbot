"""rl-v1 serving on the engine (H-112, docs/research/prereg-2026-11-30-rl-v1.md sections 3, 4, 7, 7a, 7c, 9;
TRACEABILITY R201 slice A): an `<ARM>RL` row's pre-gate decision in `exploration._send`, where the deep policy's
ladder stands for a DP row.

`decide(eng, ex, arm, s, pid, now=...) -> (RlRung | None, refusal | None)` never raises. In order:

1. **Demo now** (7a R1: "rl-v1 acts only when, at each decision, `cfg.mode == "demo"`, `is_demo(...)` holds and
   `real_money()` is false"): the account's served variant (`EngineConfig.rl_variant`, set only on a demo account
   whose accounts.yaml names `rl_policy`, `services.engine.engine_rl_variant`), then the demo facts read now.
2. **Learning, not cohort** (7a R7: "`<ARM>RL` is `role: learning`, not cohort"), again here after the load refusals.
3. **The kill latch** (section 9: "A restart reads the latch before any RL send, and a missing or unreadable latch
   counts as a kill"): a latch row is `rl_gate:killed`; an unreadable store `rl_gate:kill_unread`. A kill latched for
   ANY variant on the account refuses too, until a signed amendment clears it (trading-safety L5).
4. **KR1 / KR2 from the fill ledger** (section 9: "KR1 and KR2 are evaluated from the fill ledger before every
   `<ARM>RL` send. Until the first successful read since the engine started, and after any failed read, no `<ARM>RL`
   order is sent (`rl_gate:kill_unread`)"): `label_fill_r_v2` net R (with the engine's swap spec) per closed RL
   trade of this account, over every arm with a served rl_decisions row there (a removed RL arm too), an unreadable
   or NULL row and an unrecorded close at -(1 + round trip), section 2; KR1 an anytime-valid empirical-Bernstein bound
   (alpha 0.05, rows clipped at +-10 R) on the mean < 0, KR2 the sum <= -40 R. A trip is latched (`rl_kill_latch`)
   before this decision returns.
5. **The breaker** (section 7: "More than 60 non-explore takes in the trailing 200 candidates of that variant on that
   account ..., or more than max(3, 0.30 x that UTC day's candidates) in one UTC day -> fail closed, explore included,
   until the next posterior passes the pre-serve check. No floor"): counted on this engine's own `rl_decisions` rows
   before this candidate; a trip is written to `rl_breaker_trips` and holds until a posterior published after it
   passed the pre-serve check is served (`rl_gate:breaker`); counting then restarts at that posterior (quant LOW 10).
6. **The posterior** (7a R1: "Each posterior carries the account id and its sha, and the engine refuses one that is
   not its own (`rl_gate:stale`)"): `rl_posterior.read_served`, account and variant bound, sha recomputed, 49 h stale.
7. **The inputs** (section 3): dp-v1's served PCs (`DpServe.pcs`, PC1-PC4; None is `rl_gate:stale`: section 7 "a
   missing vector ... means `<ARM>RL` sends nothing"), side, the arm's intercept, the decision-time cost(x) in R at
   f 1 (`live_cost`: `sr_v4.live_cost_x` on the sr-v4 gate's inputs; any missing or stale input is `rl_gate:stale`,
   quant HIGH 1) and the broker's fill gap (`rl_gap.estimate`, card section 3: Hajek IPW over the RL fills of
   (broker, arm) resolved by the served posterior's cutoff, shrunk to 0 with 30 pseudo-rows; 0 with no RL fill; an
   estimator that cannot be read or any non-finite input is `rl_gate:stale`, never a guessed 0, quant MEDIUM 6; read
   once per posterior and targets mark, trading-safety G1; the value is logged on the decision row, `gap_r`, beside
   P(no higher sender sent), `p_none`, which makes a fill's propensity mu x p_none, quant G2). The feasibility (`feasibility`: d_cap, the minimum lot, the 0.01
   lot) masks every take when infeasible (card T1; the row's gate `rl_gate:infeasible`, the refusal the mask). Then
   `rl_posterior.thompson`; a non-finite input or score is `rl_gate:nonfinite` (R9).
8. **vantage section 7c** (on the `vantage` broker only): "frozen spec caps ... not account config, so ADR 0097 `free`
   never lifts them": one open per arm, 20 fills a UTC day across the RL arms, 3 a clock hour, 4 per arm a day
   (here); GBP 15 per arm since activation and GBP 35 per ISO week to Monday (rooms `_send` judges on the trade's
   loss at its stop + round trip + open risk); "No vantage `<ARM>RL` order is sent until the rl-v1 ledger read of that
   account has succeeded ... (`rl_ledger_unread`)": the read gates every draw, a skip included (quant LOW 8). The
   0.01 lot binds RL rows on every account (trading-safety L6).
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
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import pandas as pd
from pydantic import Field

from goldbot.base import FrozenRecord
from goldbot.data.timeutil import epoch_ns
from goldbot.research import rl_gap as G
from goldbot.research import rl_posterior as P
from goldbot.research.rl_log import REPLAY_SIZES, Feasibility, RlDecision, record_decision, record_feasibility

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
INFEASIBLE = P.INFEASIBLE                      # card T1: every take masked (the row's gate; the refusal is the mask)
GROWTH = "rl_gate:growth"                      # trading-safety L6: an RL arm is never sized by growth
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
                          DECIDED, LOG_UNWRITABLE, INFEASIBLE, GROWTH)
RL_REFUSALS: tuple[str, ...] = (*GATES, LEDGER_UNREAD, STOP_CAP, LOT_CAP, V_DAY, V_HOUR, V_ARM_DAY, V_OPEN, V_ARM_LOSS,
                             V_WEEK_LOSS)

# card section 11 (frozen; a change is a new SPEC_VERSION and K +1)
CLIP_R = 10.0                                  # CLIP_R
ALPHA = 0.05                                   # KR1: one-sided, anytime valid
LAMBDA_CAP = 0.5                               # the plug-in bet's cap (sr_v4_harm's)
KR2_FLOOR_R = -40.0                            # KR2_FLOOR_R per account
UNKNOWN_ROUND_TRIP_R = 1.0     # implementation default (R201): an unreadable row with no round trip, -(1 + 1) R
BREAKER_WINDOW = 200                           # BREAKER_TAKE_MAX: 60 of the trailing 200 candidates
BREAKER_TAKE_MAX = 60
BREAKER_DAY_MIN = 3                            # ... daily max(3, 0.30 x day candidates)
BREAKER_DAY_SHARE = 0.30
VANTAGE = "vantage"                            # the broker key section 7c binds on
COST_FALLBACK_BROKER = "icm"                   # ruling (b): the arm's v0 broker when the decision's has none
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


def kr1_steps(net_r: Sequence[float]) -> Iterator[tuple[float, float, float]]:
    """KR1's wealth process, one step per trade: (xi_t, mu_{t-1}, log M_t). The exact rule (quant C1 on slice A,
    reverting 9(c)):
        xi_t = -clip(v_t / CLIP_R, -1, 1)
        lambda_t = min(sqrt(2 ln(1/alpha) / (sigma2_{t-1} t ln(1 + t))), LAMBDA_CAP)
        log M_t = sum[lambda_t xi_t - psi_E(lambda_t) (xi_t - mu_{t-1})^2],   psi_E(l) = -ln(1 - l) - l
        mu_t = max(-1, min(0, sum_{s<=t} xi_s / (t + 1))),  mu_0 = 0
        sigma2_t = (1 + sum_{s<=t} (xi_s - mu_s)^2) / (t + 1),  sigma2_0 = 1
    Under H0 (E[xi_t | past] <= 0), xi_t - mu_{t-1} >= -1 (xi >= -1, mu <= 0) and lambda in [0, 1) make M a
    nonnegative supermartingale (Fan et al. 2015), so Ville's inequality bounds the false-trip rate by alpha."""
    log_m, s_xi, s_sq, mu, sigma2 = 0.0, 0.0, 0.0, 0.0, 1.0
    for s, v in enumerate(net_r, start=1):
        xi = -max(-1.0, min(1.0, float(v) / CLIP_R))
        lam = min(math.sqrt(2.0 * math.log(1.0 / ALPHA) / (sigma2 * s * math.log(1.0 + s))), LAMBDA_CAP)
        psi = -math.log(1.0 - lam) - lam
        log_m += lam * xi - psi * (xi - mu) ** 2
        yield xi, mu, log_m
        s_xi += xi
        mu = max(-1.0, min(0.0, s_xi / (s + 1)))
        s_sq += (xi - mu) ** 2
        sigma2 = (1.0 + s_sq) / (s + 1)


def kr1_trips(net_r: Sequence[float]) -> bool:
    """KR1: the anytime-valid one-sided empirical-Bernstein test (Waudby-Smith & Ramdas 2024, predictable plug-in, as
    goldbot/research/sr_v4_harm.py) of H0 "mean net R per trade >= 0", on rows clipped at +-CLIP_R and scaled to
    [-1, 1], betting on a negative mean (`kr1_steps`): True once log M_t >= ln(1 / ALPHA), i.e. the alpha upper
    confidence bound on the mean is below 0 at some trade. The predictable centre is clipped to [-1, 0] (quant C1)."""
    return any(log_m >= math.log(1.0 / ALPHA) for _, _, log_m in kr1_steps(net_r))


def _round_trip_r(rec: ExplorationRecord) -> float:
    return float(rec.cost) / float(rec.stop_loss) if rec.cost is not None and rec.stop_loss else UNKNOWN_ROUND_TRIP_R


def fill_net_r(rec: ExplorationRecord, server_tz: str | None, swap_spec: Any = None) -> float:
    """A closed `<ARM>RL` row's net R for KR1/KR2: `label_fill_r_v2` (quant M2) with the engine's swap spec (quant LOW
    9(a)), an unreadable or NULL row at -(1 + round trip) (card section 2 `UNREADABLE_FILL`; an unknown round trip at
    UNKNOWN_ROUND_TRIP_R, the implementation default recorded in R201)."""
    from goldbot.research import fill_label
    fn = fill_label.label_fill_r_v2(rec, side=int(rec.side), stop_dist=float(rec.atr_usd), swap_spec=swap_spec,
                                    server_tz=server_tz)
    if fn.net_r is not None and math.isfinite(fn.net_r):
        return float(fn.net_r)
    return -1.0 - _round_trip_r(rec)


def kill_rule(nets: Sequence[float]) -> tuple[Literal["KR1", "KR2"], str] | None:
    """Section 9: KR2 (cumulative <= -40 R) first, then KR1; None when neither trips."""
    total = float(sum(nets))
    if total <= KR2_FLOOR_R + 1e-12:
        return "KR2", f"cumulative {total:.3f} R over {len(nets)} RL trades <= {KR2_FLOOR_R}"
    if kr1_trips(nets):
        return "KR1", f"anytime-valid upper bound on the mean of {len(nets)} RL trades < 0"
    return None


def kill_arm_ids(eng: Engine, ex: Exploration) -> list[str]:
    """Trading-safety L5 / quant LOW 9(b): every arm KR reads on this account: the configured `<ARM>RL` rows and every
    arm with a served rl_decisions row of the account (a removed RL arm's fills still count). Raises when unreadable."""
    ids = {a.arm_id for a in rl_arms(ex)}
    with ex.db.connection() as conn:
        ids |= {str(r[0]) for r in conn.execute("SELECT DISTINCT arm_id FROM rl_decisions WHERE account_id = ? AND "
                                                "served = 1", (str(eng.cfg.account_id),))}
    return sorted(ids)


def _ledger_rows(eng: Engine, ex: Exploration) -> list[ExplorationRecord]:
    """This account's RL ledger rows (`kill_arm_ids`) in send order. Raises when the ledger cannot be read."""
    from goldbot.engine.exploration import LEDGER
    ids = kill_arm_ids(eng, ex)
    if not ids:
        return []
    with ex.db.connection() as conn:
        rows = LEDGER.select(conn, f"account_id = ? AND arm_id IN ({', '.join('?' * len(ids))})",
                             (eng.cfg.account_id, *ids))
    return sorted(rows, key=lambda r: (pd.Timestamp(r.sent_utc), r.client_order_id))


def _swap_spec(eng: Engine) -> Any:
    """The engine's swap spec as its own swap charge reads it (`Engine._swap_usd_per_oz`): measured rates, else the
    shipped prior, on the account's server clock; None when it cannot be read."""
    try:
        from goldbot.ops.cost_imputation import account_swap
        return account_swap(eng._cost_table(), eng.cfg.swap_prior.model_copy(update={"server_tz": eng.cfg.server_tz}))
    except Exception:                        # noqa: BLE001 - unknown: the label imputes nothing (flagged NULL)
        return None


def _closed_nets(eng: Engine, rows: Sequence[ExplorationRecord]) -> list[float]:
    """KR's rows: each closed RL fill's net R, and (trading-safety L4) each RL close whose record has not landed
    (`exploration.unrecorded`) at -(1 + round trip), never as nothing."""
    from goldbot.engine import exploration
    filled = [r for r in rows if r.exit_utc is not None and (r.position_id is not None or r.fill_price is not None)]
    filled.sort(key=lambda r: (r.exit_utc or pd.Timestamp(0, tz="UTC"), r.client_order_id))
    swap = _swap_spec(eng)
    out = [fill_net_r(r, getattr(eng.cfg, "server_tz", None), swap) for r in filled]
    pending = exploration.unrecorded(eng)
    out += [-1.0 - _round_trip_r(r) for r in rows if r.exit_utc is None and r.position_id in pending]
    return out


def breaker_counts(db: Database, account_id: str, variant: str, day_start_ns: int, since_ns: int = -1
                   ) -> tuple[int, int, int]:
    """(non-explore takes in the trailing BREAKER_WINDOW candidates, today's candidates, today's non-explore takes)
    of this engine's own decisions (`served` rows of the account and variant) decided at or after `since_ns`."""
    take = "action = 'take' AND explore = 0 AND gate IS NULL"
    with db.connection() as conn:
        window = conn.execute(f"SELECT COALESCE(SUM({take}), 0) FROM (SELECT action, explore, gate FROM rl_decisions "
                              "WHERE account_id = ? AND variant_id = ? AND served = 1 AND decided_ns >= ? ORDER BY "
                              "decided_ns DESC, candidate_id DESC LIMIT ?)",
                              (account_id, variant, since_ns, BREAKER_WINDOW)).fetchone()[0]
        day, day_takes = conn.execute(f"SELECT COUNT(*), COALESCE(SUM({take}), 0) FROM rl_decisions WHERE "
                                      "account_id = ? AND variant_id = ? AND served = 1 AND decided_ns >= ?",
                                      (account_id, variant, max(day_start_ns, since_ns))).fetchone()
    return int(window), int(day), int(day_takes)


def breaker_trips(window_takes: int, day_candidates: int, day_takes: int) -> bool:
    """Section 7: more than 60 non-explore takes in the trailing 200, or more than max(3, 0.30 x the day's
    candidates) in one UTC day."""
    return window_takes > BREAKER_TAKE_MAX or day_takes > max(BREAKER_DAY_MIN, BREAKER_DAY_SHARE * day_candidates)


def _breaker(db: Database, account_id: str, variant: str, now: pd.Timestamp) -> bool:
    """Whether the breaker holds this decision: a trip after the served posterior was published, or a new one now
    (written before returning). After a trip, a posterior that passed the pre-serve check clears it and the window
    and the day count only from that posterior's publication (quant LOW 10). Raises when the store cannot be read or
    written (the caller fails closed)."""
    row = P.served_row(db, account_id, variant)
    published = -1 if row is None else row[2]
    with db.connection() as conn:
        held = conn.execute("SELECT 1 FROM rl_breaker_trips WHERE account_id = ? AND variant_id = ? AND "
                            "tripped_ns >= ? LIMIT 1", (account_id, variant, published)).fetchone()
        # trading-safety N1: count from the first passing posterior after the LATEST trip (not from every later one,
        # which would reset the window at each publication and never let the 60-of-200 rule fire again)
        cleared = conn.execute("SELECT MIN(published_ns) FROM rl_posteriors WHERE account_id = ? AND variant_id = ? "
                               "AND preserve_ok = 1 AND published_ns > (SELECT MAX(tripped_ns) FROM rl_breaker_trips "
                               "WHERE account_id = ? AND variant_id = ?)",
                               (account_id, variant, account_id, variant)).fetchone()
    if held is not None:
        return True
    day0 = pd.Timestamp(now).tz_convert("UTC").normalize()
    since = int(cleared[0]) if cleared is not None and cleared[0] is not None else -1
    if not breaker_trips(*breaker_counts(db, account_id, variant, _ns(day0), since)):
        return False
    with db.write() as conn:
        conn.execute("INSERT OR IGNORE INTO rl_breaker_trips (account_id, variant_id, tripped_ns, posterior_sha) "
                     "VALUES (?, ?, ?, ?)", (account_id, variant, max(_ns(now), published), row[0] if row else "none"))
    log.warning("rl-v1 breaker tripped on %s/%s: no RL entry until the next posterior passes the pre-serve check",
                account_id, variant)
    return True


def _pcs(ex: Exploration, arm: Arm, s: Pending) -> dict[str, float] | None:
    serve = getattr(ex, "dp_serve", None)
    if serve is None or not hasattr(serve, "pcs"):
        return None
    got = serve.pcs(arm.arm_id, s)
    if got is None:
        return None
    v = np.asarray(got, dtype=float).ravel()
    if v.size < 4:
        return None
    return {f"pc{i + 1}": float(v[i]) for i in range(4)}


# ------------------------------------------------------------------------------------------------ cost(x), feasibility
class CostRead(FrozenRecord):
    """Quant HIGH 1: the decision-time cost(x) in R at f 1 (card section 3, "the decision-time cost(x) in R (sr-v4 §2
    live rule) is an offset"), read with the sr-v4 gate's inputs, and the base row's served sr-v4 model (its version
    and its input columns, for the section 3 feature cap)."""
    cost_r: float = Field(ge=0, allow_inf_nan=False)
    model_version: str
    base_columns: tuple[str, ...] = ()
    broker: str = ""                 # the broker whose sr-v4 v0 gave night_share, the priors check and the columns


def _live_cost(eng: Engine, ex: Exploration, arm: Arm, s: Pending) -> CostRead | None:
    """cost(x) = `sr_v4.live_cost_x` on the inputs of the sr-v4 gate (`shadow_scoring.gate`): the base row's served
    sr-v4 v0 (`load_models`, `primary(is_bound=True)`) and its serving params' night_share, the broker's live slip
    as of the decision, DTB3, the decision quote from the engine's 1m bars and the arm's hold; the gate's cost priors
    must be the fit's. None (the caller refuses rl_gate:stale) when any input is missing, stale, non-finite or
    negative: never the engine's own cost estimate."""
    from goldbot.engine import long_bars, shadow_scoring
    from goldbot.engine import sr_v4_inputs as V
    from goldbot.research import sr_v4
    from goldbot.research.sr_v4_live import engine_hold_s
    # ruling (b) (quant sign-off): the arm's sr-v4 v0 on the decision's broker (load_models, the serving params and
    # the slip are keyed by broker, so a second account of a broker reads that broker's v0); with none there, the
    # arm's v0 on `icm` gives night_share, the cost-priors check and the base columns, while the quote, the slip cell
    # and DTB3 are the decision broker's own (a missing slip row of that broker is stale)
    base = str(arm.spec.base_arm)
    source = ex.broker
    head = shadow_scoring.primary(shadow_scoring.load_models(ex.db, source)[0].get(base, ()), is_bound=True)
    if head is None and source != COST_FALLBACK_BROKER:
        source = COST_FALLBACK_BROKER
        head = shadow_scoring.primary(shadow_scoring.load_models(ex.db, source)[0].get(base, ()), is_bound=True)
    if head is None:
        return None
    decision = pd.Timestamp(long_bars.origin(arm.tf, s.bar_ts, s.decision_utc)).tz_convert("UTC")
    try:
        with ex.db.read() as conn:
            params = V.serving_params(conn, head.model_version, int(decision.value))
            slip = V.live_slip(conn, ex.broker, decision)
            rate = V.dtb3(conn, decision)
        quote = V.decision_quote(eng.bars_1m, decision)
    except V.InputStale as exc:
        log.info("rl-v1 cost(x) of %s stale (%s)", arm.arm_id, exc)
        return None
    dc = sr_v4.DecisionCost()
    if params.cost_priors_sha != sr_v4.cost_priors_sha256(dc):
        return None
    hold_s = float(engine_hold_s(np.array([int(s.hold_bars) - 1]), arm.tf)[0])
    row = pd.DataFrame({"side": [float(s.side)], "stop_dist": [float(s.stop_usd)], "spread_dec_usd": [quote.spread_usd],
                        "price_dec": [quote.mid], "dtb3_pct": [rate.rate_pct], "max_hold_s": [hold_s],
                        "decision_utc": [decision]})
    cost = float(sr_v4.live_cost_x(row, night_share=params.night_share_v0, slip_ub95_usd=slip.per_leg_usd, dc=dc)[0])
    if not (math.isfinite(cost) and cost >= 0):
        return None
    return CostRead(cost_r=cost, model_version=head.model_version, broker=source,
                    base_columns=tuple(str(c) for c in getattr(head.model, "inputs", ()) or ()))


live_cost = _live_cost


def feasibility(eng: Engine, ex: Exploration, arm: Arm, s: Pending, now: pd.Timestamp) -> Feasibility:
    """Card T1 / quant HIGH 2 / trading-safety M2: the candidate's deterministic feasibility at the decision: d_cap =
    `RiskGate.max_stop_distance` of the minimum-lot exploration intent (the minimum-lot stop cap, within the arm's
    per-trade cap `exploration_arms[arm]` at the minimum lot, without the ADR 0097 exception), the minimum lot of the
    terms and the 0.01 lot rl-v1 rows trade (section 7c, trading-safety L6). Unknown pieces are None (infeasible)."""
    from goldbot.engine.exploration import _intent
    lot_cap = VANTAGE_CAPS.lot
    try:
        tick = eng._last_tick
        if tick is None:
            return Feasibility(lot_cap=lot_cap)          # no quote yet: nothing is feasible
        price = float(tick.ask if s.side > 0 else tick.bid)
        terms = eng._sizing_terms(int(s.side), price, float(s.stop_usd), cycle=s.bar_ts)
        vm = terms.get("volume_min")
        intent = _intent(eng, arm, int(s.side), price, s, now, terms, 0.0, None)
        d_cap = None if intent is None else eng.gate.max_stop_distance(intent, eng.state)
        return Feasibility(d_cap=d_cap if d_cap is not None and math.isfinite(d_cap) else None,
                           min_lot=float(vm) if vm else None, lot_cap=lot_cap)
    except Exception as exc:                 # noqa: BLE001 - unknown: nothing is feasible
        log.warning("rl-v1 feasibility of %s unknown (%s): every take masked", arm.arm_id, type(exc).__name__)
        return Feasibility(lot_cap=lot_cap)


def note_feasibility(eng: Engine, ex: Exploration, arm: Arm, s: Pending, candidate_id: str,
                     now: pd.Timestamp) -> None:
    """Quant HIGH 2: log the feasibility on an rl-v1 base arm's candidate row (`rl_feasibility`), so the update's
    shadow rows of every variant carry the d_cap the engine saw. Best effort: never raises."""
    from goldbot.engine import exit_policy, long_bars
    try:
        record_feasibility(ex.db, candidate_id=candidate_id, account_id=str(eng.cfg.account_id), broker=ex.broker,
                           base_arm=exit_policy.base_of(arm),       # N2: the family's event key (base_arm)
                           decision_close=long_bars.origin(arm.tf, s.bar_ts, s.decision_utc),
                           side=int(s.side), f=feasibility(eng, ex, arm, s, now))
    except Exception as exc:                 # noqa: BLE001 - the shadow row is then masked as unknown
        log.warning("rl-v1 feasibility of %s not logged (%s)", candidate_id, type(exc).__name__)


# trading-safety G1: one estimate per (store, broker, base arm, as_of, targets mark, the RL arm's closed-fill
# fingerprint, swap spec, server clock, RL arm): exact by the frontier (nothing past the mark reaches it) and by the
# fingerprint (a fill recorded late or repaired changes it: TS Low); bounded, oldest out. A failed read is never cached
_GAP_CACHE: dict[tuple[Any, ...], float] = {}
GAP_CACHE_MAX = 64


def fill_gap(eng: Engine, ex: Exploration, arm: Arm, post: P.Posterior) -> float | None:
    """Card section 3 (R201 Phase B gate): the fill gap of (broker, the arm's base arm) per unit risk "as of the
    posterior that scored i (fills resolved by the previous cutoff only)" (`rl_gap.estimate` at the served posterior's
    `as_of_utc`, with the engine's swap spec as KR reads it), read once per posterior and targets mark (`_GAP_CACHE`);
    None (the caller's `rl_gate:stale`) when the estimator cannot be read or an input is not finite. Never raises."""
    base = str(arm.spec.base_arm)
    try:
        swap = _swap_spec(eng)
        tz = getattr(eng.cfg, "server_tz", None)
        with ex.db.connection() as conn:
            mark = G.frontier(conn, ex.broker, post.as_of_utc)
            fills = G.fill_fingerprint(conn, [arm.arm_id])          # TS Low: a late or repaired fill invalidates it
        key = (str(ex.db.path), ex.broker, base, int(post.as_of_utc.value), mark, fills,
               None if swap is None else swap.model_dump_json(), tz, arm.arm_id)
        if key in _GAP_CACHE:
            return _GAP_CACHE[key]
        est = G.estimate(ex.db, broker=ex.broker, arm=base, as_of=post.as_of_utc, swap_spec=swap, server_tz=tz,
                         rl_arm_ids=(arm.arm_id,))
    except Exception as exc:                 # noqa: BLE001 - quant MEDIUM 6: an unknown gap is never read as 0
        log.warning("rl-v1 fill gap of %s/%s unreadable (%s: %s): rl_gate:stale", ex.broker, base,
                    type(exc).__name__, exc)
        return None
    if not math.isfinite(est.gap_r):
        return None
    while len(_GAP_CACHE) >= GAP_CACHE_MAX:
        del _GAP_CACHE[next(iter(_GAP_CACHE))]
    _GAP_CACHE[key] = est.gap_r
    return est.gap_r


def higher_p_none(eng: Engine, ex: Exploration, arm: Arm, s: Pending) -> float | None:
    """Quant G2 on the gap: P(no higher sender of the family sent | x) as the claim reads it in this pass
    (`exit_policy.higher_refusal`, no side effect; 1 with no higher sender), logged on the decision row so a fill's
    propensity is mu x p_none; None when it cannot be read (such a fill is never weighted). Never raises."""
    from goldbot.engine import exit_policy
    try:
        _, p_none = exit_policy.higher_refusal(ex, arm, exit_policy.candidate_key(eng, arm, s))
    except Exception as exc:                 # noqa: BLE001 - unknown: logged NULL, the gap refuses such a fill
        log.warning("rl-v1 higher senders of %s unread (%s): p_none not logged", arm.arm_id, type(exc).__name__)
        return None
    return float(p_none) if math.isfinite(p_none) else None


def _score(eng: Engine, ex: Exploration, arm: Arm, s: Pending, pid: str, variant: str, now: pd.Timestamp,
           feas: Feasibility) -> tuple[P.Posterior | None, P.TsOut | None, CostRead | None, float | None, bool]:
    """The posterior served now, the Thompson decision on this candidate, its cost read, the fill gap it used and
    whether the gap could not be read (a None decision: stale: no posterior, no vector, no intercept, no cost(x), base
    columns over the cap, or a fill gap that cannot be read)."""
    post = P.read_served(ex.db, str(eng.cfg.account_id), variant, now=now)
    if post is None:
        return None, None, None, None, False
    pcs = _pcs(ex, arm, s)
    if pcs is None:
        return post, None, None, None, False
    try:
        x = P.design(post.columns, arm=str(arm.spec.base_arm), side=int(s.side), pcs=pcs)
    except KeyError:
        return post, None, None, None, False
    cost = live_cost(eng, ex, arm, s)
    if cost is None or len(cost.base_columns) > BASE_SR_V4_MAX:
        return post, None, cost, None, False
    from goldbot.research import model
    # card section 3: "the composite distinct inputs are rl-v1's 7 (the arm's intercept + 6 slopes) + the base row's
    # sr-v4 columns (<= 8), within 40; `check_feature_cap` asserts it at serve time" (the base's served columns)
    mine = [c for c in post.columns if not c.startswith("arm:") or c == f"arm:{arm.spec.base_arm}"]
    model.check_feature_cap([*mine, *cost.base_columns])
    gap = fill_gap(eng, ex, arm, post)
    if gap is None:
        return post, None, cost, None, True
    masked = REPLAY_SIZES if feas.infeasible(float(s.stop_usd)) is not None else ()
    return post, P.thompson(post, x, cost.cost_r, gap, variant, pid, masked=masked), cost, gap, False


def _vantage(eng: Engine, ex: Exploration, arm: Arm, now: pd.Timestamp
             ) -> tuple[str | None, float | None, float | None]:
    """Section 7c counts on vantage: (refusal or None, the arm's net loss since activation, the RL arms' net loss this
    ISO week). Raises when the ledger cannot be read (the caller refuses `rl_ledger_unread`)."""
    from goldbot.engine import exploration_cohort, exploration_learning
    from goldbot.engine.exploration import PREFIX, realised
    caps = VANTAGE_CAPS
    tags = {PREFIX + a.arm_id for a in rl_arms(ex)}
    rows = _ledger_rows(eng, ex)
    since = exploration_learning.since_of(arm) or pd.Timestamp(0, tz="UTC")
    arm_lost = realised(eng, ex, since).get(arm.arm_id, 0.0)
    week = realised(eng, ex, exploration_cohort.week_start(now))
    week_lost = sum(week.get(a.arm_id, 0.0) for a in rl_arms(ex))
    if sum(1 for t in eng.open.values() if t.agent_id == PREFIX + arm.arm_id) + sum(
            1 for o in eng._orders.values() if o.agent_id == PREFIX + arm.arm_id and o.status == "sending") \
            >= caps.open_per_arm:
        return V_OPEN, arm_lost, week_lost
    day0 = pd.Timestamp(now).tz_convert("UTC").normalize()
    hour0 = pd.Timestamp(now).tz_convert("UTC").floor("h")
    sent = [r for r in rows if r.position_id is not None or r.fill_price is not None]
    flying = [o for o in eng._orders.values() if o.agent_id in tags and o.status == "sending"]
    today = [r for r in sent if pd.Timestamp(r.sent_utc) >= day0]
    if len(today) + len(flying) >= caps.fills_day:
        return V_DAY, arm_lost, week_lost
    if sum(1 for r in today if pd.Timestamp(r.sent_utc) >= hour0) + len(flying) >= caps.fills_hour:
        return V_HOUR, arm_lost, week_lost
    if sum(1 for r in today if r.arm_id == arm.arm_id) + sum(1 for o in flying if o.agent_id == PREFIX + arm.arm_id) \
            >= caps.fills_arm_day:
        return V_ARM_DAY, arm_lost, week_lost
    return None, float(arm_lost), float(week_lost)


def _record(ex: Exploration, eng: Engine, arm: Arm, s: Pending, pid: str, variant: str, now: pd.Timestamp, *,
            post: P.Posterior | None, ts: P.TsOut | None, gate: str | None, feas: Feasibility | None,
            cost: CostRead | None, gap: float | None = None, p_none: float | None = None) -> bool:
    """Write the decision row (raises on a store that cannot be written). A gated decision is a skip at mu 1 that
    keeps the variant's p_TS when it exists (quant G1); without one (stale, non-finite) p_TS(skip) is 1. The row
    carries the feasibility (d_cap, the minimum lot, the 7c lot), cost(x) and the fill gap the decision read (no gap
    on a stale or non-finite row: no Q was computed)."""
    from goldbot.engine import long_bars
    eps = P.EPSILON[variant]
    u = ts.explore_u if ts is not None else P.explore_u(pid, variant)
    p = ts.p_ts if ts is not None and (gate is None or gate not in (STALE, NONFINITE)) else (1.0, 0.0, 0.0, 0.0)
    f = feas or Feasibility()
    base: dict[str, Any] = dict(
        candidate_id=pid, variant_id=variant, account_id=str(eng.cfg.account_id), broker=ex.broker, arm_id=arm.arm_id,
        base_arm_id=str(arm.spec.base_arm), side=int(s.side),
        decision_close_utc=long_bars.origin(arm.tf, s.bar_ts, s.decision_utc), served=True, decided_utc=now,
        epsilon=eps, explore_u=u, p_ts_skip=p[0], p_ts_f025=p[1], p_ts_f050=p[2], p_ts_f100=p[3],
        posterior_sha=ts.posterior_sha if ts is not None else post.sha if post is not None else "none",
        d_cap=f.d_cap, min_lot=f.min_lot, lot_cap=f.lot_cap, cost_r=None if cost is None else cost.cost_r,
        cost_model_version=None if cost is None else cost.model_version,
        cost_broker=None if cost is None or not cost.broker else cost.broker,
        gap_r=None if ts is None or gate in (STALE, NONFINITE) else gap, p_none=p_none)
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
    feas = feasibility(eng, ex, arm, s, now)
    p_none = higher_p_none(eng, ex, arm, s)
    try:
        post, ts, cost, gap, gap_unread = _score(eng, ex, arm, s, pid, variant, now, feas)
    except Exception as exc:                 # noqa: BLE001 - an input fault is a stale artifact (section 7)
        log.warning("rl-v1 inputs of %s unusable (%s): rl_gate:stale", pid, type(exc).__name__)
        post, ts, cost, gap, gap_unread = None, None, None, None, False

    def gated(gate: str, refusal: str | None = None) -> tuple[None, str]:
        # quant allowance (a) on the gap: a kill or breaker row whose gap could not be read has no p_TS, so it is
        # recorded rl_gate:stale (E3 excludes it); the refusal stays the kill or the breaker
        row_gate = STALE if gap_unread and gate in (KILLED, KILL_UNREAD, BREAKER) else gate
        try:
            _record(ex, eng, arm, s, pid, variant, now, post=post, ts=ts, gate=row_gate, feas=feas, cost=cost,
                    gap=gap, p_none=p_none)
        except Exception as exc:             # noqa: BLE001 - refused either way; the row is best effort here
            log.warning("rl-v1 decision row of %s not written (%s)", pid, type(exc).__name__)
        return None, refusal or gate

    state = P.kill_state(ex.db, account, variant)
    if state == "clear":
        state = P.account_kill_state(ex.db, account)      # trading-safety L5: a kill of any variant on the account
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
    if ts.gate == INFEASIBLE:
        return gated(INFEASIBLE, feas.infeasible(float(s.stop_usd)) or STOP_CAP)
    if ts.gate is not None:
        return gated(ts.gate)
    arm_lost = week_lost = None
    cap: str | None = None
    if ex.broker == VANTAGE:
        # section 7c, quant LOW 8: the ledger read gates every draw on vantage, a skip included
        try:
            cap, arm_lost, week_lost = _vantage(eng, ex, arm, now)
        except Exception as exc:             # noqa: BLE001 - section 7c: no vantage RL order until a read succeeds
            log.warning("rl-v1 ledger unread on %s (%s): rl_ledger_unread", account, type(exc).__name__)
            return gated(LEDGER_GATE, LEDGER_UNREAD)
    try:
        written = _record(ex, eng, arm, s, pid, variant, now, post=post, ts=ts, gate=None, feas=feas, cost=cost,
                          gap=gap, p_none=p_none)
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
def engine_bars(eng: Engine, long: Any = None) -> Any:
    """dp-v1's `bars(arm_id, tf)` provider on this engine (dp_serve module docstring): the engine's 1m bars as of now,
    resampled to `tf`; 1d is the long daily history (`long`, one `long_bars.LongHistory` per engine, trading-safety L3)
    joined to the engine's own days (`long_bars.joined`, the 1d arms' warm-up), else its own days. None when nothing
    is there. `available_utc` absent: each bar enters at `visible_at` (the engine's bars are written as they close; a
    forming bar's close is after the decision, so it never enters a view)."""
    from goldbot.data.resample import resample_bars
    from goldbot.engine import long_bars
    history = long if long is not None else long_bars.LongHistory(getattr(eng.cfg, "long_history_dir", None),
                                                                  eng.cfg.release_symbol)

    def bars(arm_id: str, tf: str) -> pd.DataFrame | None:
        b1 = getattr(eng, "bars_1m", None)
        if b1 is None or not len(b1):
            return None
        if tf == "1m":
            return b1
        if tf != "1d":
            return resample_bars(b1, tf)
        through = pd.Timestamp(b1["visible_at"].iloc[-1])
        hist = history.history()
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
    engine's exploration block when this account serves an rl-v1 variant, with one daily-history reader built here
    (trading-safety L3). Never raises: a failure leaves it None, so every RL decision is `rl_gate:stale` and the
    engine goes on (section 7, R8)."""
    ex = getattr(eng, "exploration", None)
    if ex is None or getattr(eng.cfg, "rl_variant", None) is None or not rl_arms(ex):
        return
    from goldbot.engine import long_bars
    try:
        long = long_bars.LongHistory(getattr(eng.cfg, "long_history_dir", None), eng.cfg.release_symbol)
        ex.dp_serve = load(models_dir, bars=engine_bars(eng, long), native_of=engine_native_of(ex))
    except Exception as exc:                 # noqa: BLE001 - no PCs: RL fails closed, nothing else changes
        log.warning("dp-v1 serving for rl-v1 not loaded on %s (%s): RL sends nothing", eng.cfg.account_id,
                    type(exc).__name__)
        ex.dp_serve = None


__all__ = ["GATES", "RL_REFUSALS", "SKIP", "STOP_CAP", "LOT_CAP", "VANTAGE_CAPS", "CostRead", "RlRung", "VantageCaps",
           "breaker_trips", "decide", "engine_bars", "engine_native_of", "feasibility", "fill_net_r", "journal",
           "kill_arm_ids", "kill_rule", "kr1_trips", "live_cost", "note_feasibility", "permitted", "fill_gap", "higher_p_none",
           "send_propensity", "skip_propensity", "vantage_rooms", "wire"]
