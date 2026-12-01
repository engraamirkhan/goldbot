"""The rl-v1 daily update (H-112; prereg-2026-11-30-rl-v1.md sections 3, 4, 5, 7, 7a R1): shadow decisions, one
Bayesian ridge per take size per (broker, variant), the pre-serve check, and one published posterior per (account,
variant) in aux.db `rl_posteriors` (goldbot/research/rl_posterior.py).

"Daily update. 21:15 UTC on every candidate of that broker resolved by 21:00 UTC (replay label final), taken or not,
every action (full feedback). A candidate unresolved at the cutoff waits for the next day" (section 3). Run by the
scheduler's `rl_update` job; `update_and_publish(db, now)` uses the latest 21:00 UTC at or before `now` as its cutoff.

* Replay only. "The trainer reads only replay targets; `policy_rewards.reward` never enters a posterior" (section 2).
  The learning targets are `policy_replay_targets` rows (written and label exited by the cutoff); of
  `exploration_obs` only the decision-time columns are read (which candidate, account, arm, side, when). No reward,
  fill or ledger column is read (tests/test_rl_update.py `test_rl_trainer_reads_no_reward_or_fill_column`).
* Model (section 3). Inputs x: one intercept per arm of the broker (ARMS) + the dp-v1 PC slopes the broker's parity
  kept (`RlInputs.slopes`), d <= 14; cost(x) an offset. Per take size f: target y = z_f + f cost(x); Gaussian
  posterior with precision RIDGE_ROWS I + TAU X_h' W_h X_h + X' X (the history prior "2010-01-01..2017-12-31 ... raised
  to a power-prior weight tau = 0.25"; its targets f net - lambda_os f o + f cost, no drawdown: quant M5) and a
  plug-in residual variance sigma2; cov = sigma2 x precision^-1.
* Variant B (section 4): ES_a, "the mean of the worst 10 %" of f_a net - lambda_os f_a o "over the trailing 2,000
  resolved broker candidates"; with none, B publishes nothing (it would only skip on a non-finite score).
* Shadow decisions (section 4, erratum E2; quant M4 on slice A): "Every account shadow-scores every variant", one row
  per (event, variant), enforced by a unique index (aux migration 50). The engine writes its account's served variant
  at the decision; `shadow_step` (the scheduler's rl_shadow, 21:05 UTC) fills every event with no row for a variant: a
  variant no account serves at the first cutoff after the decision, on the lowest account id; a serving variant one
  cutoff later (an event its engine never reached), on the serving account's candidate where it has one, gated
  `rl_gate:not_reached`. Each is drawn deterministically from the seed with the posterior served at the candidate's
  decision (none yet: not written; stale or no vector: rl_gate:stale), masked by the feasibility the engine logged on
  the candidate (`rl_feasibility`, quant HIGH 2; none logged is masked, quant C2). `served` 0. A not_reached row on
  another account's candidate carries that account's d_cap (a known approximation: R201).
* The daily chain (quant HIGH 3, M5): rl_shadow 21:05 -> rl_targets 21:10 -> rl_update 21:15, each waiting for the
  previous step's mark (`mark`, `marked`; aux `rl_job_marks`). The fit reads the targets the targets step wrote for
  this cutoff, label exited by it and decided at or after the variant's activation (its first published posterior on
  the broker that passed the pre-serve check, `activation`, quant C3); for an event the engine decided, the context's cost(x) is the one its decision logged
  (`logged_costs`, quant HIGH 1).
* Pre-serve check (section 7): "Finite parameters; deterministic artifact; the posterior's account id and sha match;
  parity of inputs on the last 500 vectors; p_TS take share on the last 4 weeks of candidates <= 0.30"; a posterior
  that fails is recorded with `preserve_ok` 0 and its parent stays served.
* R1 (7a): "The daily update builds and publishes no posterior for an account that fails the same predicate": only an
  enabled `mode: demo`, `probe_only` account gets a posterior or a shadow decision.
* "If dp-v1 v0 does not exist, rl-v1 does not start" (section 3): with no served dp-v1 vectors for a broker
  (`RlInputs.slopes` None, DpV1Unserved the default until the dp-v1 lane serves them), or no history prior rows,
  nothing is published there.

Daily posteriors are learning versions: 0 K, never evidence (section 10). This module never imports `rl_reward`.
"""
from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from typing import Any, Literal, Protocol

import numpy as np
import pandas as pd
from pydantic import Field, FiniteFloat

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.data.timeutil import epoch_ns
from goldbot.db.connection import Database
from goldbot.research import rl_posterior as P
from goldbot.research.rl_log import (
    LAMBDA_OVERSHOOT,
    REPLAY_SIZES,
    REWARD_VERSION,
    Feasibility,
    RlDecision,
    event_key,
    read_feasibility,
    record_decision,
)

log = logging.getLogger("goldbot.rl_update")

# card section 11 (frozen; a change is a new SPEC_VERSION and K +1)
ARMS: dict[str, tuple[str, ...]] = {        # ARMS (icm) and VANTAGE_ARMS
    "icm": ("Z2P", "Z9D", "Z10D", "Z5P", "Z3D", "S1A", "S1B", "RBR15"),
    "vantage": ("RBR15", "Z3D", "Z5P", "Z9D", "Z10D", "S1A", "S1B"),
}
SLOPES: tuple[str, ...] = ("pc1", "side_pc1", "pc2", "side_pc2", "pc3", "pc4")   # INPUTS: parity drops only
VARIANTS: tuple[P.Variant, ...] = ("A", "B", "C")
RIDGE_ROWS = 540.0                          # RIDGE_ROWS
TAU = 0.25                                  # PRIOR: power-prior weight
CVAR_LEVEL = 0.10                           # CVAR (B): the worst 10 %
CVAR_WINDOW = 2000                          # ... of the trailing 2,000 resolved broker candidates per action
CUTOFF_HOUR = 21                            # UPDATE: candidates resolved by 21:00 UTC
PRESERVE_TAKE_MAX = 0.30                    # pre-serve: p_TS take share on the last 4 weeks <= 0.30
PRESERVE_WINDOW = pd.Timedelta(weeks=4)
NOT_REACHED = "rl_gate:not_reached"         # quant M4: the serving variant's row for an event the engine never decided
SERVED_FILL_AFTER = pd.Timedelta(days=1)    # ... filled one cutoff after the event's decision close
MARK_JOBS = ("shadow", "targets")           # quant HIGH 3 / M5: rl_shadow 21:05 -> rl_targets 21:10 -> rl_update 21:15


class Context(FrozenRecord):
    """A candidate's decision-time inputs (dp-v1 section 2.1, bars as of `available_utc` via `asof_join`, built by
    the dp-v1 serving side): its base arm, side, cost(x) in R at f 1 and its standardised PCs (`pc1`..`pc4`)."""
    arm_id: str
    side: Literal[-1, 1]
    cost_r: FiniteFloat
    pcs: dict[str, FiniteFloat]


class HistoryRow(FrozenRecord):
    """One history-prior row (sr-v4 history replay, 2010-17, vol-matched): decision-time inputs, the r2 net and the
    gross overshoot in R, and its uniqueness weight normalised to the charge-A n_eff."""
    decision_utc: UtcTimestamp
    max_hold_s: int = Field(ge=0)
    horizon_end_utc: UtcTimestamp
    label_exit_utc: UtcTimestamp
    arm_id: str
    side: Literal[-1, 1]
    pcs: dict[str, FiniteFloat]
    cost_r: FiniteFloat
    net_r: FiniteFloat
    overshoot_r: float = Field(ge=0, allow_inf_nan=False)
    weight: float = Field(ge=0, allow_inf_nan=False)


class RlInputs(Protocol):
    """What the update reads from the dp-v1 serving side and the fill ledger (never the reward table)."""

    def contexts(self, db: Database, broker: str, candidate_ids: Sequence[str]) -> dict[str, Context]: ...

    def history(self, broker: str) -> Sequence[HistoryRow]: ...

    def slopes(self, broker: str) -> tuple[str, ...] | None:
        """The PC slopes dp-v1's parity kept on `broker` (a subset of SLOPES, in order); None: dp-v1 v0 not served."""
        ...

    def parity_ok(self, broker: str) -> bool: ...

    def gap(self, broker: str, arm: str, as_of: pd.Timestamp) -> float:
        """The broker's fill gap for the base arm as of `as_of`, the as_of of the posterior that scores the candidate
        (card section 3: RL fills only, Hajek IPW, 30 pseudo-rows; quant G3): the engine's `rl_gap.estimate`, so a
        shadow row and the engine read the same gap (`LedgerGap`). Raises when it cannot be read (the row is stale)."""
        ...


class DpV1Unserved:
    """The inputs while dp-v1 v0 is not served (R201 is blocked on it): no vectors, so rl-v1 does not start."""

    def contexts(self, db: Database, broker: str, candidate_ids: Sequence[str]) -> dict[str, Context]:
        return {}

    def history(self, broker: str) -> Sequence[HistoryRow]:
        return ()

    def slopes(self, broker: str) -> tuple[str, ...] | None:
        return None

    def parity_ok(self, broker: str) -> bool:
        return False

    def gap(self, broker: str, arm: str, as_of: pd.Timestamp) -> float:
        return 0.0


class LedgerGap:
    """The production `RlInputs.gap` (quant G3, trading-safety G2): `rl_gap.estimate` at the posterior's as_of on the
    store the update runs on, with the swap inputs the engine's KR reads (`swap_spec`, `server_tz`; give the same, or
    a fill whose swap the deals did not book reads NULL here and the shadow row goes stale where the engine did not).
    Raises `rl_gap.GapUnreadable` (or the store's error) when the gap cannot be read."""

    def __init__(self, db: Database, *, swap_spec: Any = None, server_tz: str | None = None) -> None:
        self.db, self.swap_spec, self.server_tz = db, swap_spec, server_tz

    def gap(self, broker: str, arm: str, as_of: pd.Timestamp) -> float:
        from goldbot.research import rl_gap
        return rl_gap.estimate(self.db, broker=broker, arm=arm, as_of=as_of, swap_spec=self.swap_spec,
                               server_tz=self.server_tz).gap_r


def ledger_gap_for(db: Database, *, state_dir: Any, account_id: str, server_tz: str | None, prior: Any) -> LedgerGap:
    """The production `LedgerGap` constructor (quant P2; R201 Phase B condition): the swap spec the engine of
    `account_id` reads (`rl_gap.engine_swap_spec`: its cost table on its server clock, else the prior; the same value
    as `rl_serve._swap_spec(eng)`) and that server clock, so the update reads an overnight fill as the engine does.
    The production RlInputs builds its gap with this, from the broker's serving account."""
    from goldbot.research import rl_gap
    return LedgerGap(db, swap_spec=rl_gap.engine_swap_spec(state_dir, account_id, server_tz, prior),
                     server_tz=server_tz)


class _Policy(Protocol):
    @property
    def variant(self) -> str: ...


class AccountLike(Protocol):
    """The account fields R1 reads (goldbot.ops.accounts.Account)."""

    @property
    def account_id(self) -> str: ...
    @property
    def broker(self) -> str: ...
    @property
    def mode(self) -> str: ...
    @property
    def probe_only(self) -> bool: ...
    @property
    def enabled(self) -> bool: ...
    @property
    def rl_policy(self) -> _Policy | None: ...


def eligible(acc: AccountLike) -> bool:
    """Card 7a R1: the update builds, publishes and shadow-scores only for an enabled demo probe_only account."""
    return bool(acc.enabled and acc.mode == "demo" and acc.probe_only)


def cutoff_of(now: pd.Timestamp) -> pd.Timestamp:
    """The latest 21:00 UTC at or before `now`."""
    t = pd.Timestamp(now).tz_convert("UTC")
    c = t.normalize() + pd.Timedelta(hours=CUTOFF_HOUR)
    return c if c <= t else c - pd.Timedelta(days=1)


def _ns(ts: pd.Timestamp) -> int:
    return int(epoch_ns(pd.DatetimeIndex([pd.Timestamp(ts)]))[0])


def _ts(ns: int) -> pd.Timestamp:
    return pd.Timestamp(int(ns), unit="ns", tz="UTC")


# ------------------------------------------------------------------------------------------- the daily chain
def mark(db: Database, job: str, broker: str, cutoff: pd.Timestamp, *, at: pd.Timestamp | None = None) -> None:
    """Quant HIGH 3 / M5: record that `job` (shadow, targets) finished its step for (broker, cutoff); append-only."""
    if job not in MARK_JOBS:
        raise ValueError(f"unknown chain step {job!r}")
    written = _ns(at) if at is not None else int(pd.Timestamp.now(tz="UTC").value)
    with db.write() as conn:
        conn.execute("INSERT OR IGNORE INTO rl_job_marks (job, broker, cutoff_ns, written_ns) VALUES (?, ?, ?, ?)",
                     (job, broker, _ns(cutoff), written))


def marked(db: Database, job: str, broker: str, cutoff: pd.Timestamp) -> int | None:
    """When `job` finished its step for (broker, cutoff) (epoch ns), or None."""
    with db.connection() as conn:
        row = conn.execute("SELECT written_ns FROM rl_job_marks WHERE job = ? AND broker = ? AND cutoff_ns = ?",
                           (job, broker, _ns(cutoff))).fetchone()
    return None if row is None else int(row[0])


def activation(db: Database, broker: str, variant: str) -> int | None:
    """Quant HIGH 3 / C3: the variant's activation on the broker, its first published posterior that passed the
    pre-serve check (epoch ns), or None."""
    with db.connection() as conn:
        row = conn.execute("SELECT MIN(published_ns) FROM rl_posteriors WHERE broker = ? AND variant_id = ? AND "
                           "preserve_ok = 1", (broker, variant)).fetchone()
    return None if row is None or row[0] is None else int(row[0])


def logged_costs(db: Database, broker: str, event_keys: Sequence[str]) -> dict[str, float]:
    """Quant HIGH 1: the cost(x) the engine's decision logged for each decided event (`rl_decisions.cost_r`)."""
    keys = sorted(set(event_keys))
    out: dict[str, float] = {}
    with db.connection() as conn:
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            for k, c in conn.execute(f"SELECT event_key, cost_r FROM rl_decisions WHERE broker = ? AND cost_r IS NOT "
                                     f"NULL AND event_key IN ({', '.join('?' * len(part))}) ORDER BY served DESC, "
                                     "decided_ns", (broker, *part)):
                out.setdefault(str(k), float(c))
    return out


# ------------------------------------------------------------------------------------------- reads
def _targets(db: Database, broker: str, variant: str, cutoff_ns: int, *, written_by_ns: int | None = None,
             activation_ns: int | None = None) -> pd.DataFrame:
    """The variant's replay targets on `broker` resolved by the cutoff: label exited by it, written by it (or, in the
    daily chain, by the targets step of this cutoff, `written_by_ns`), and decided at or after the variant's
    activation on the broker (quant HIGH 3)."""
    with db.connection() as conn:
        return pd.read_sql_query(
            "SELECT candidate_id, event_key, size_f, target, net_r, overshoot_r, decision_ns FROM policy_replay_targets "
            "WHERE broker = ? AND reward_version = ? AND variant_id = ? AND written_ns <= ? AND label_exit_ns <= ? "
            "AND decision_ns >= ? ORDER BY decision_ns, candidate_id, size_f", conn,
            params=(broker, REWARD_VERSION, variant, cutoff_ns if written_by_ns is None else written_by_ns, cutoff_ns,
                    -1 if activation_ns is None else activation_ns))


def _candidates(db: Database, broker: str, accounts: Sequence[str], lo_ns: int, hi_ns: int) -> list[dict[str, Any]]:
    """Decision-time columns of the candidates of `accounts` on `broker` decided in (lo, hi], by account then time."""
    if not accounts:
        return []
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT candidate_id, account_id, arm_id, side, decision_ns, stop_dist FROM exploration_obs WHERE "
            f"broker = ? AND account_id IN ({', '.join('?' * len(accounts))}) AND decision_ns > ? AND "
            "decision_ns <= ? ORDER BY account_id, decision_ns, candidate_id", (broker, *accounts, lo_ns, hi_ns)
        ).fetchall()
    return [{"candidate_id": str(c), "account_id": str(a), "arm_id": str(m), "side": int(s), "decision_ns": int(d),
             "stop_dist": None if sd is None else float(sd)} for c, a, m, s, d, sd in rows]


def _decided_events(db: Database, broker: str, variant: str) -> set[str]:
    with db.connection() as conn:
        return {str(r[0]) for r in conn.execute("SELECT DISTINCT event_key FROM rl_decisions WHERE broker = ? AND "
                                                "variant_id = ?", (broker, variant))}


# ------------------------------------------------------------------------------------------- the fit
def _x(columns: Sequence[str], arm: str, side: int, pcs: Mapping[str, float]) -> list[float] | None:
    try:
        return P.design(columns, arm=arm, side=side, pcs=dict(pcs))
    except KeyError:
        return None


def _history_design(rows: Sequence[HistoryRow], columns: Sequence[str]) -> tuple[np.ndarray, list[HistoryRow]]:
    """The sealed history rows' inputs (rows whose arm or PCs the columns cannot read are left out)."""
    from goldbot.research.history_rows import assert_sealed
    assert_sealed(pd.DataFrame([{"decision_utc": r.decision_utc, "max_hold_s": r.max_hold_s,
                                 "horizon_end_utc": r.horizon_end_utc, "label_exit_utc": r.label_exit_utc}
                                for r in rows]))
    xs, kept = [], []
    for r in rows:
        if (x := _x(columns, r.arm_id, r.side, r.pcs)) is not None:
            xs.append(x)
            kept.append(r)
    return np.asarray(xs, dtype=float).reshape(len(xs), len(columns)), kept


def _ridge(x: np.ndarray, y: np.ndarray, xh: np.ndarray, yh: np.ndarray, wh: np.ndarray
           ) -> tuple[np.ndarray, np.ndarray, float]:
    """Posterior mean, Sigma (the precision's inverse) and the plug-in residual variance."""
    d = x.shape[1]
    prec = RIDGE_ROWS * np.eye(d) + xh.T @ (wh[:, None] * xh) + x.T @ x
    sigma = np.linalg.inv(prec)
    mean = sigma @ (xh.T @ (wh * yh) + x.T @ y)
    n = len(y) + float(wh.sum())
    sse = float(((y - x @ mean) ** 2).sum() + (wh * (yh - xh @ mean) ** 2).sum())
    sigma2 = max(sse / n, 1e-12) if n > 0 else 1.0
    return mean, (sigma + sigma.T) / 2.0, sigma2


def _es(targets: pd.DataFrame, f: float) -> float | None:
    """B's expected shortfall at size f: the mean of the worst CVAR_LEVEL of f (net - lambda_os o) over the trailing
    CVAR_WINDOW resolved candidates (None when there are none)."""
    rows = targets[targets["size_f"] == f].tail(CVAR_WINDOW)
    if rows.empty:
        return None
    vals = np.sort(f * (rows["net_r"].to_numpy(float) - LAMBDA_OVERSHOOT * rows["overshoot_r"].to_numpy(float)))
    return float(vals[:max(1, math.ceil(CVAR_LEVEL * len(vals)))].mean())


def fit(*, broker: str, variant: P.Variant, account_id: str, cutoff: pd.Timestamp, columns: tuple[str, ...],
        targets: pd.DataFrame, contexts: Mapping[str, Context], history: Sequence[HistoryRow]) -> P.Posterior | None:
    """One (broker, variant)'s posterior, bound to `account_id` (None: B without ES). Deterministic in its inputs."""
    from goldbot.data import holdout_guard
    holdout_guard.refuse(pd.DatetimeIndex([_ts(n) for n in targets["decision_ns"]]), what="rl-v1 forward targets")
    xh, hist = _history_design(history, columns)
    acts = []
    for f in REPLAY_SIZES:
        rows = targets[targets["size_f"] == f]
        xs, ys = [], []
        for cid, z in zip(rows["candidate_id"], rows["target"], strict=True):
            c = contexts.get(str(cid))
            if c is None or (x := _x(columns, c.arm_id, c.side, c.pcs)) is None:
                continue
            xs.append(x)
            ys.append(float(z) + f * c.cost_r)
        x_arr = np.asarray(xs, dtype=float).reshape(len(xs), len(columns))
        yh = np.asarray([f * r.net_r - LAMBDA_OVERSHOOT * f * r.overshoot_r + f * r.cost_r for r in hist], dtype=float)
        wh = TAU * np.asarray([r.weight for r in hist], dtype=float)
        mean, sigma, sigma2 = _ridge(x_arr, np.asarray(ys, dtype=float), xh, yh, wh)
        es = _es(targets, f) if variant == "B" else None
        if variant == "B" and es is None:
            return None
        acts.append(P.ActionPosterior(f=f, mean=tuple(float(v) for v in mean),
                                      cov=tuple(tuple(float(v) for v in r) for r in sigma2 * sigma),
                                      sigma2=sigma2, es=es, n_rows=len(ys), prior_rows=float(wh.sum())))
    return P.Posterior(account_id=account_id, broker=broker, variant_id=variant, as_of_utc=cutoff, columns=columns,
                       actions=tuple(acts))


# ------------------------------------------------------------------------------------------- shadow decisions
def _shadow(db: Database, *, broker: str, variant: P.Variant, accounts: Sequence[AccountLike], cutoff_ns: int,
            inputs: RlInputs) -> int:
    """Write the variant's rows on `broker` for every event that has none (module docstring; quant M4: one row per
    (event, variant), the serving variant's included): for a variant no account here serves, its shadow-sampled
    decision on the lowest account's candidate; for the serving variant, an event its engine never decided, one cutoff
    after the decision close, on the serving account: served 0, `rl_gate:not_reached`, p_TS from the posterior served
    at the decision. The candidate's logged feasibility masks every take when infeasible (quant HIGH 2). Returns the
    rows written."""
    serving = sorted(a.account_id for a in accounts if a.rl_policy is not None and a.rl_policy.variant == variant)
    ids = sorted(a.account_id for a in accounts)
    rows = [r for r in _candidates(db, broker, ids, -1, cutoff_ns) if r["arm_id"] in ARMS[broker]]
    if not rows:
        return 0
    done = _decided_events(db, broker, variant)
    feas = read_feasibility(db, ids)
    order = sorted(rows, key=lambda r: (r["account_id"] not in serving, r["account_id"], r["decision_ns"]))
    pending = [r for r in order if not serving or r["decision_ns"] <= cutoff_ns - int(SERVED_FILL_AFTER.value)]
    ctx = inputs.contexts(db, broker, [r["candidate_id"] for r in pending])
    gaps: dict[tuple[str, int], float | None] = {}
    written = 0
    for r in pending:                                # serving account first, then the lowest account id
        at = _ts(r["decision_ns"])
        ek = event_key(broker, r["arm_id"], at, r["side"])
        if ek in done:
            continue
        acct = r["account_id"]
        try:
            ever = P.served_row(db, acct, variant, at_ns=r["decision_ns"]) is not None
        except Exception:    # noqa: BLE001 - an unreadable store writes nothing; the next run retries
            log.warning("rl shadow: posterior store unreadable for %s/%s", acct, variant)
            return written
        if not ever:
            continue                                 # before the first posterior: no forward row (card section 5)
        post = P.read_served(db, acct, variant, now=at)
        c = ctx.get(r["candidate_id"])
        x = None if post is None or c is None else _x(post.columns, r["arm_id"], r["side"], c.pcs)
        u = P.explore_u(r["candidate_id"], variant)
        logged_f = feas.get(r["candidate_id"])          # quant C2: none logged is masked (feasibility unknown)
        f = logged_f or Feasibility()
        base: dict[str, Any] = dict(candidate_id=r["candidate_id"], variant_id=variant, account_id=acct,
                                    broker=broker, arm_id=f"{r['arm_id']}RL", base_arm_id=r["arm_id"],
                                    side=r["side"], decision_close_utc=at, served=False, decided_utc=at,
                                    epsilon=P.EPSILON[variant], explore_u=u, d_cap=f.d_cap, min_lot=f.min_lot,
                                    lot_cap=f.lot_cap)
        gap = None if post is None or x is None else _gap_of(inputs, broker, r["arm_id"], post.as_of_utc, gaps)
        if post is None or c is None or x is None or gap is None:
            d = RlDecision(**base, action="skip", f_a=0.0, explore=False, p_ts_skip=1.0, p_ts_f025=0.0,
                           p_ts_f050=0.0, p_ts_f100=0.0, mu=1.0, gate="rl_gate:stale",
                           posterior_sha="none" if post is None else post.sha)
        else:
            stop = float(r.get("stop_dist") or 0.0)
            masked = REPLAY_SIZES if logged_f is None or logged_f.infeasible(stop) is not None else ()
            o = P.thompson(post, x, c.cost_r, gap, variant, r["candidate_id"], masked=masked)
            gate = NOT_REACHED if serving and o.gate is None else o.gate
            gap_r = None if o.gate == P.NONFINITE else gap      # quant G3: the gap its draw used, as the engine logs
            if gate is not None:
                d = RlDecision(**base, action="skip", f_a=0.0, explore=False, p_ts_skip=o.p_ts[0],
                               p_ts_f025=o.p_ts[1], p_ts_f050=o.p_ts[2], p_ts_f100=o.p_ts[3], mu=1.0, gate=gate,
                               posterior_sha=o.posterior_sha, gap_r=gap_r)
            else:
                d = RlDecision(**base, action=o.action, f_a=o.f_a, explore=o.explore, p_ts_skip=o.p_ts[0],
                               p_ts_f025=o.p_ts[1], p_ts_f050=o.p_ts[2], p_ts_f100=o.p_ts[3], mu=o.mu, gate=None,
                               posterior_sha=o.posterior_sha, gap_r=gap_r)
        written += int(record_decision(db, d))
        done.add(ek)
    return written


# ------------------------------------------------------------------------------------------- pre-serve check
def _take_share(db: Database, post: P.Posterior, *, broker: str, accounts: Sequence[str], cutoff_ns: int,
                inputs: RlInputs) -> float | None:
    """p_TS take share of `post` on the broker's candidates of the last PRESERVE_WINDOW, one per event, over the
    candidates that have a p_TS (quant P1, consistent with E3): a vector, a readable gap and a finite draw, in the
    numerator and the denominator. None (undefined: the pre-serve check fails) when no candidate has one."""
    rows = _candidates(db, broker, accounts, cutoff_ns - int(PRESERVE_WINDOW.value), cutoff_ns)
    seen: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r["arm_id"] in ARMS[broker]:
            seen.setdefault(event_key(broker, r["arm_id"], _ts(r["decision_ns"]), r["side"]), r)
    if not seen:
        return None
    ctx = inputs.contexts(db, broker, [r["candidate_id"] for r in seen.values()])
    gaps: dict[tuple[str, int], float | None] = {}
    share, n = 0.0, 0
    for r in seen.values():
        c = ctx.get(r["candidate_id"])
        x = None if c is None else _x(post.columns, r["arm_id"], r["side"], c.pcs)
        if c is None or x is None:
            continue
        gap = _gap_of(inputs, broker, r["arm_id"], post.as_of_utc, gaps)
        if gap is None:
            continue                         # an unreadable gap: the engine would be stale there, no p_TS
        o = P.thompson(post, x, c.cost_r, gap, post.variant_id, r["candidate_id"])
        if o.gate == P.NONFINITE:
            continue                         # no p_TS either
        share += 1.0 - o.p_ts[0]
        n += 1
    return share / n if n else None


def _gap_of(inputs: RlInputs, broker: str, arm: str, as_of: pd.Timestamp,
            memo: dict[tuple[str, int], float | None]) -> float | None:
    """`inputs.gap` at the scoring posterior's as_of (quant G3), once per (arm, as_of) in a run; None when it cannot be
    read or is not finite (the engine's rl_gate:stale)."""
    key = (arm, int(pd.Timestamp(as_of).value))
    if key not in memo:
        try:
            g = float(inputs.gap(broker, arm, as_of))
            memo[key] = g if math.isfinite(g) else None
        except Exception as exc:             # noqa: BLE001 - the row is stale, as the engine's would be
            log.warning("rl gap of %s/%s as of %s unreadable (%s)", broker, arm, as_of, type(exc).__name__)
            memo[key] = None
    return memo[key]


def preserve_problems(post: P.Posterior, again: P.Posterior | None, *, account_id: str, take_share: float | None,
                      parity_ok: bool) -> list[str]:
    """The pre-serve check's failures (card section 7); empty: the posterior may serve."""
    out = []
    if again is None or post.body() != again.body():
        out.append("not_deterministic")
    sha = post.sha
    back = P.Posterior.model_validate_json(post.body())
    if back.account_id != account_id or back.sha != sha:
        out.append("account_or_sha_mismatch")
    if not parity_ok:
        out.append("parity")
    if take_share is None:
        out.append("take_share:undefined")        # quant P1: no candidate with a p_TS, so the share is unknown
    elif take_share > PRESERVE_TAKE_MAX:
        out.append(f"take_share:{take_share:.3f}")
    return out


# ------------------------------------------------------------------------------------------- the job
def shadow_step(db: Database, now: pd.Timestamp, *, accounts: Sequence[AccountLike] | None = None,
                inputs: RlInputs | None = None) -> dict[str, Any]:
    """The scheduler's rl_shadow step (21:05 UTC; quant M5): every eligible broker's rows for every variant
    (`_shadow`), then its `shadow` mark for the cutoff, which rl_targets waits for. Returns the rows written."""
    if accounts is None:
        from goldbot.ops.accounts import load_accounts
        accounts = list(load_accounts(logins=False).values())
    src: RlInputs = inputs if inputs is not None else DpV1Unserved()
    cutoff = cutoff_of(now)
    ok = [a for a in accounts if eligible(a)]
    out: dict[str, Any] = {"cutoff": cutoff.isoformat(), "shadow": 0, "marked": []}
    for broker in sorted({a.broker for a in ok}):
        if broker not in ARMS:
            continue
        mine = sorted((a for a in ok if a.broker == broker), key=lambda a: a.account_id)
        for v in VARIANTS:
            out["shadow"] += _shadow(db, broker=broker, variant=v, accounts=mine, cutoff_ns=_ns(cutoff), inputs=src)
        mark(db, "shadow", broker, cutoff, at=now)
        out["marked"].append(broker)
    return out


def update_and_publish(db: Database, now: pd.Timestamp, *, accounts: Sequence[AccountLike] | None = None,
                       inputs: RlInputs | None = None, shadow: bool = True,
                       require_targets: bool = False) -> dict[str, Any]:
    """The daily rl-v1 update at `now` (module docstring): shadow decisions (unless `shadow` is False: the daily chain
    runs them in rl_shadow), then per eligible account and variant one posterior on the targets resolved by the
    cutoff and decided at or after the variant's activation, published once per cutoff. With `require_targets` (the
    scheduler's chain, quant M5) a broker is fitted only once rl_targets marked this cutoff, and the targets that step
    wrote after 21:00 are read. Returns counts and per-row checks."""
    if accounts is None:
        from goldbot.ops.accounts import load_accounts
        accounts = list(load_accounts(logins=False).values())
    src: RlInputs = inputs if inputs is not None else DpV1Unserved()
    cutoff = cutoff_of(now)
    cutoff_ns = _ns(cutoff)
    ok = [a for a in accounts if eligible(a)]
    out: dict[str, Any] = {"cutoff": cutoff.isoformat(), "refused": sorted(a.account_id for a in accounts
                                                                           if not eligible(a)),
                           "published": 0, "shadow": 0, "rows": [], "not_started": []}
    for broker in sorted({a.broker for a in ok}):
        mine = sorted((a for a in ok if a.broker == broker), key=lambda a: a.account_id)
        ids = [a.account_id for a in mine]
        if broker not in ARMS:
            out["not_started"].append(f"{broker}:not_an_rl_v1_broker")
            continue
        slopes = src.slopes(broker)
        history = list(src.history(broker))
        if slopes is None or not history:
            out["not_started"].append(f"{broker}:{'dp_v1_unserved' if slopes is None else 'history_prior_missing'}")
            log.info("rl update: %s not started (%s)", broker, out["not_started"][-1])
            continue
        if not set(slopes) <= set(SLOPES):
            raise ValueError(f"{broker}: slopes {slopes} are not a subset of {SLOPES}")
        columns = (*(f"arm:{a}" for a in ARMS[broker]), *(s for s in SLOPES if s in slopes))
        written_by: int | None = None
        if require_targets:
            written_by = marked(db, "targets", broker, cutoff)
            if written_by is None:
                out["not_started"].append(f"{broker}:targets_pending")
                log.info("rl update: %s waits for rl_targets of %s", broker, cutoff.isoformat())
                continue
        if shadow:
            for v in VARIANTS:
                out["shadow"] += _shadow(db, broker=broker, variant=v, accounts=mine, cutoff_ns=cutoff_ns,
                                         inputs=src)
        parity = src.parity_ok(broker)
        for v in VARIANTS:
            targets = _targets(db, broker, v, cutoff_ns, written_by_ns=written_by,
                               activation_ns=activation(db, broker, v))
            ctx = dict(src.contexts(db, broker, sorted(set(targets["candidate_id"].astype(str)))))
            logged = logged_costs(db, broker, list(targets["event_key"].astype(str)))
            for cid, ek in zip(targets["candidate_id"].astype(str), targets["event_key"].astype(str), strict=True):
                if cid in ctx and ek in logged:      # quant HIGH 1: the cost the engine's decision read
                    ctx[cid] = ctx[cid].model_copy(update={"cost_r": logged[ek]})
            for acc in mine:
                with db.connection() as conn:
                    if conn.execute("SELECT 1 FROM rl_posteriors WHERE account_id = ? AND variant_id = ? AND "
                                    "published_ns >= ? LIMIT 1", (acc.account_id, v, cutoff_ns)).fetchone():
                        continue                     # this cutoff is already published
                kw: dict[str, Any] = dict(broker=broker, variant=v, account_id=acc.account_id, cutoff=cutoff,
                                          columns=columns, targets=targets, contexts=ctx, history=history)
                post = fit(**kw)
                if post is None:
                    out["rows"].append({"account": acc.account_id, "variant": v, "published": False,
                                        "why": "no_expected_shortfall"})
                    continue
                share = _take_share(db, post, broker=broker, accounts=ids, cutoff_ns=cutoff_ns, inputs=src)
                problems = preserve_problems(post, fit(**kw), account_id=acc.account_id, take_share=share,
                                             parity_ok=parity)
                parent = P.served_row(db, acc.account_id, v)
                sha = P.publish(db, post, preserve_ok=not problems, parent_sha=None if parent is None else parent[0],
                                now=now)
                out["published"] += 1
                out["rows"].append({"account": acc.account_id, "variant": v, "sha": sha, "take_share": share,
                                    "n_rows": post.actions[0].n_rows, "preserve_ok": not problems,
                                    "problems": problems})
                if problems:
                    log.warning("rl update %s/%s: pre-serve check failed %s, the parent stays", acc.account_id, v,
                                problems)
    return out
