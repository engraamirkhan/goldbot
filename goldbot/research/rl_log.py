"""The rl-v1 decision log (H-112; prereg-2026-11-30-rl-v1.md section 3): the `RlDecision` record, its propensity rule
and its append-only aux.db table `rl_decisions` (aux migration 47), plus the event key every replay reader works on.

"Propensity is logged before the send, for every candidate: mu(a | x) = (1 - eps) p_TS(a | x) + eps/3 for each take
size, (1 - eps) p_TS(skip | x) for skip; p_TS by 256 deterministic posterior draws, and p_TS is logged beside mu"
(card section 3). One row per (candidate, variant): the variant's served action where it serves, otherwise its
shadow-sampled one (explore draws included); a skip is f 0.

Split out of `rl_reward` (R201 slice B) so that the engine's rl-v1 path and the daily update can write and read the
log without importing the offline reward module (`tests/test_entry_refusals.py`
`test_no_engine_or_serving_module_imports_rl_reward`). `rl_reward` re-exports every name, unchanged. The frozen
reward constants the policy also reads (REWARD_VERSION, LAMBDA_OVERSHOOT, REPLAY_SIZES) live here for the same reason.
"""
from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Literal

import pandas as pd
from pydantic import Field, model_validator

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.data.timeutil import epoch_ns
from goldbot.db.connection import Database, now_ns

REWARD_VERSION = "rl-v1"
# prereg-2026-11-30-rl-v1.md section 2 (H-112), fixed under REWARD_VERSION rl-v1
LAMBDA_OVERSHOOT = 1.0          # lambda_os, per R of gross gap through the stop (at size f)
REPLAY_SIZES: tuple[float, ...] = (0.25, 0.5, 1.0)     # the take sizes f: the actions and the replay targets (H3(c))
MU_TOL = 1e-9
# quant G1: the gates under which no p_TS exists (a stale artifact, a non-finite input): recorded p_TS(skip) 1. The OPE
# reports, per cell, the share of candidates in them beside the DM-only share
NO_P_TS_GATES: frozenset[str] = frozenset({"rl_gate:stale", "rl_gate:nonfinite"})
_P_COLUMN: dict[float, int] = {0.0: 0, 0.25: 1, 0.5: 2, 1.0: 3}


def mu_of(f_a: float, p_ts: Sequence[float], epsilon: float) -> float:
    """Card section 3: the logged propensity of action f_a (0: skip) from p_TS over (skip, 0.25, 0.5, 1) and the
    exploration floor: (1 - eps) p_TS(a) + eps / 3 for a take size, (1 - eps) p_TS(skip) for skip."""
    return (1.0 - epsilon) * float(p_ts[_P_COLUMN[float(f_a)]]) + (epsilon / 3.0 if f_a > 0 else 0.0)


def event_key(broker: str, base_arm: str, decision_close: pd.Timestamp, side: int) -> str:
    """Quant F1: one broker signal whatever account recorded it: sha1 of (broker, base arm, decision close in epoch
    ns, side), the candidate-claim key (`exit_policy.candidate_key`) without the account."""
    ns = int(epoch_ns(pd.DatetimeIndex([pd.Timestamp(decision_close)]))[0])
    return hashlib.sha1(f"{broker}|{base_arm}|{ns}|{int(side)}".encode()).hexdigest()


class RlDecision(FrozenRecord):
    """One variant's logged decision on one candidate (`rl_decisions`): its served action where it serves, otherwise
    its shadow-sampled one (explore draws included). `f_a` 0 is a skip; `arm_id` the `<ARM>RL` arm, `base_arm_id` the
    arm whose candidate it is."""
    candidate_id: str
    variant_id: str = Field(min_length=1)
    account_id: str
    broker: str
    arm_id: str
    base_arm_id: str
    side: Literal[-1, 1]
    decision_close_utc: UtcTimestamp        # the candidate's decision close (`long_bars.origin`): the event's clock
    action: Literal["skip", "take"]
    f_a: float
    served: bool
    explore: bool
    # quant F2, card section 3: the full propensity record, logged before any send. p_TS over (skip, 0.25, 0.5, 1)
    # sums to 1; mu is the logged action's mu(a | x) = (1 - eps) p_TS(a) + [take] eps / 3. A gated decision (`gate`,
    # an rl_gate:* reason) is a skip at mu 1 (a gated take at mu 0): every take's propensity 0. It keeps the variant's
    # computed p_TS whenever the posterior and inputs exist (kill latch, breaker, suspension, an unread kill or
    # ledger: quant G1); only NO_P_TS_GATES (a stale artifact, a non-finite input) record p_TS(skip) 1
    p_ts_skip: float = Field(ge=0, le=1, allow_inf_nan=False)
    p_ts_f025: float = Field(ge=0, le=1, allow_inf_nan=False)
    p_ts_f050: float = Field(ge=0, le=1, allow_inf_nan=False)
    p_ts_f100: float = Field(ge=0, le=1, allow_inf_nan=False)
    epsilon: float = Field(ge=0, le=1, allow_inf_nan=False)
    explore_u: float = Field(ge=0, lt=1, allow_inf_nan=False)
    posterior_sha: str = Field(min_length=1)
    mu: float = Field(ge=0, le=1, allow_inf_nan=False)
    gate: str | None = Field(None, pattern=r"^rl_gate:")
    decided_utc: UtcTimestamp
    # quant R2: the candidate's feasibility as the decision saw it (None: not known): `RiskGate.max_stop_distance`
    # (the minimum-lot arithmetic at the account's risk, USD/oz), the instrument's minimum lot and the section 7c lot
    d_cap: float | None = Field(None, ge=0, allow_inf_nan=False)
    min_lot: float | None = Field(None, gt=0, allow_inf_nan=False)
    lot_cap: float | None = Field(None, gt=0, allow_inf_nan=False)
    # quant HIGH 1 (slice A review): the decision-time cost(x) in R at f 1 the engine read (`sr_v4.live_cost_x` on the
    # sr-v4 gate's inputs), reused by the update's contexts for decided events; None on a shadow row (aux migration 50)
    cost_r: float | None = Field(None, allow_inf_nan=False)
    # ruling (b) on slice A: the sr-v4 v0 (version, broker) cost_r was read with (on vantage, the arm's icm v0)
    cost_model_version: str | None = None
    cost_broker: str | None = None
    # card section 3 (R201 Phase B gate): the fill gap per unit risk the decision's Q_a used (`rl_gap.estimate` as of
    # the served posterior's cutoff), so the OPE's q(x_i, a) reads the gap "as of the posterior that scored i"; None
    # when no gap was read (a gate before scoring, a stale or unreadable estimate, a non-finite input) (aux 51)
    gap_r: float | None = Field(None, allow_inf_nan=False)
    # quant G2 on the gap: P(no higher sender of the family sent | x) as the decision saw it (`exit_policy.
    # higher_refusal` in the same pass; 1 with no higher sender), so a fill's propensity is mu x p_none; None when it
    # could not be read or on a shadow row (a fill without it is never weighted: the gap is unreadable) (aux 51)
    p_none: float | None = Field(None, ge=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def _skip_is_f0(self) -> RlDecision:
        if self.f_a not in (0.0, *REPLAY_SIZES):
            raise ValueError(f"f_a {self.f_a} is not 0 or one of {REPLAY_SIZES}")
        if (self.action == "skip") != (self.f_a == 0.0):
            raise ValueError("a skip is f 0 and a take has f > 0")
        p_ts = (self.p_ts_skip, self.p_ts_f025, self.p_ts_f050, self.p_ts_f100)
        if abs(sum(p_ts) - 1.0) > MU_TOL:
            raise ValueError(f"p_TS {p_ts} does not sum to 1")
        if self.gate is not None:
            if self.action == "take" and self.mu != 0.0:
                raise ValueError("a fail-closed (rl_gate) take has propensity 0")
            if self.action == "skip" and self.mu != 1.0:
                raise ValueError("a fail-closed (rl_gate) skip has mu 1")
            if self.gate in NO_P_TS_GATES and self.p_ts_skip != 1.0:
                raise ValueError(f"{self.gate}: no p_TS exists, so p_TS(skip) is recorded as 1")
        elif abs(self.mu - mu_of(self.f_a, p_ts, self.epsilon)) > MU_TOL:
            raise ValueError(f"mu {self.mu} is not (1 - eps) p_TS(a) + [take] eps / 3")
        return self


_DECISION_COLS = ("candidate_id", "variant_id", "event_key", "account_id", "broker", "arm_id", "base_arm_id", "side",
                  "decision_close_ns", "action", "f_a", "served", "explore", "mu", "d_cap", "min_lot", "lot_cap",
                  "p_ts_skip", "p_ts_f025", "p_ts_f050", "p_ts_f100", "epsilon", "explore_u", "posterior_sha", "gate",
                  "decided_ns", "written_ns", "cost_r", "cost_model_version", "cost_broker", "gap_r", "p_none")


def record_decision(db: Database, d: RlDecision) -> bool:
    """Append one variant's decision on a candidate; False when (candidate, variant) is already logged (the first
    record stands: a decision is never rewritten)."""
    vals = (d.candidate_id, d.variant_id, event_key(d.broker, d.base_arm_id, d.decision_close_utc, d.side),
            d.account_id, d.broker, d.arm_id, d.base_arm_id, int(d.side), int(d.decision_close_utc.value), d.action,
            float(d.f_a), int(d.served), int(d.explore), float(d.mu), d.d_cap, d.min_lot, d.lot_cap,
            d.p_ts_skip, d.p_ts_f025, d.p_ts_f050, d.p_ts_f100, d.epsilon, d.explore_u, d.posterior_sha, d.gate,
            int(d.decided_utc.value), now_ns(), d.cost_r, d.cost_model_version, d.cost_broker, d.gap_r, d.p_none)
    with db.write() as conn:
        return conn.execute(f"INSERT OR IGNORE INTO rl_decisions ({', '.join(_DECISION_COLS)}) "
                            f"VALUES ({', '.join('?' * len(_DECISION_COLS))})", vals).rowcount == 1


class Feasibility(FrozenRecord):
    """Card T1 / quant HIGH 2: a candidate's deterministic feasibility as the engine saw it at the decision: d_cap
    (`RiskGate.max_stop_distance` of the minimum-lot intent: the minimum-lot stop cap within the arm's per-trade
    cap, USD/oz), the instrument's minimum lot and the section 7c lot. None: not known (nothing is feasible then)."""
    d_cap: float | None = Field(None, ge=0, allow_inf_nan=False)
    min_lot: float | None = Field(None, gt=0, allow_inf_nan=False)
    lot_cap: float | None = Field(None, gt=0, allow_inf_nan=False)

    def infeasible(self, stop_dist: float) -> str | None:
        """Why no take of a candidate with this stop could be sent (a mask: rl_stop_above_cap, lot_cap_7c), or None."""
        if self.min_lot is None or (self.lot_cap is not None and self.min_lot > self.lot_cap + 1e-9):
            return "lot_cap_7c"
        if self.d_cap is None or not stop_dist <= self.d_cap + 1e-9:
            return "rl_stop_above_cap"
        return None


def record_feasibility(db: Database, *, candidate_id: str, account_id: str, broker: str, base_arm: str,
                       decision_close: pd.Timestamp, side: int, f: Feasibility) -> bool:
    """Append one candidate's feasibility (aux migration 50 `rl_feasibility`); the first record stands."""
    with db.write() as conn:
        return conn.execute(
            "INSERT OR IGNORE INTO rl_feasibility (candidate_id, event_key, account_id, broker, d_cap, min_lot, "
            "lot_cap, written_ns) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (candidate_id, event_key(broker, base_arm, decision_close, side), account_id, broker, f.d_cap, f.min_lot,
             f.lot_cap, now_ns())).rowcount == 1


def read_feasibility(db: Database, accounts: Sequence[str]) -> dict[str, Feasibility]:
    """Candidate id -> its logged feasibility, for the candidates of `accounts`."""
    if not accounts:
        return {}
    with db.connection() as conn:
        rows = conn.execute(f"SELECT candidate_id, d_cap, min_lot, lot_cap FROM rl_feasibility WHERE account_id IN "
                            f"({', '.join('?' * len(accounts))})", tuple(accounts)).fetchall()
    return {str(c): Feasibility(d_cap=d, min_lot=m, lot_cap=lc) for c, d, m, lc in rows}
