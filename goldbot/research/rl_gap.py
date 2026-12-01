"""The rl-v1 fill-gap estimator (H-112; prereg-2026-11-30-rl-v1.md section 3 "Fill-gap term", section 11 `GAP`; R201
Phase B entry gate): the broker's measured fill-vs-replay gap per (broker, arm), the `+ f_a gap` term of every take's
action value Q_a(x) = z_a(x) - f_a cost(x) + f_a gap.

"gap uses RL fills only; fills of sr-v4/DP senders are excluded. gap_l = r_l^fill - r2 net, with r^fill normalised to
the intended f_a (fill net R per unit risk x f_a), and the realised lot logged; weight 1/mu_l(a | x) of the RL logger
that sent it. Hajek mean, shrunk to 0 with 30 pseudo-rows: gap = (sum w)/(sum w + 30) . sum w gap / sum w. q(x_i, a)
uses gap as of the posterior that scored i (fills resolved by the previous cutoff only)" (card section 3).

How each clause is read here (an implementation reading for the quant sign-off, recorded in R201):

* **RL fills only.** A fill is a closed `exploration_trades` row whose client order id is the candidate id of a served
  `take` in `rl_decisions` (gate NULL), sent by the arm that decided it. sr-v4 and DP senders never write a
  `rl_decisions` row, so they cannot enter. Every logger of the broker is pooled (A, B and C where they serve one
  broker), each fill weighted by its own logger's mu: the gap is a property of the broker's execution, not of a
  variant (section 11 `EVIDENCE_KEY` (broker, arm); "the RL logger that sent it").
* **arm** is the sr-v4 base arm (`rl_decisions.base_arm_id`): the arm whose intercept Q_a carries and whose candidate
  the RL row decided, the key `rl_update.RlInputs.gap(broker, arm)` reads.
* **Units.** `label_fill_r_v2` (quant M2) net R is per unit risk of the arm's stop (`atr_usd`), lot-free, so the
  realised lot never rescales it; the r2 net (`policy_replay_targets.net_r`) is per unit risk too. With r^fill =
  f_a x fill net and the r2 net at the same f_a, gap_l / f_a = fill net - r2 net: the per-unit gap that Q_a and the DR
  direct term q(x_i, a) = f_a (r2 net_i + gap) multiply by f_a once. That per-unit gap is what is averaged.
* **As of the scoring posterior.** The frontier is the broker's latest `targets` mark (`rl_job_marks`) with a cutoff
  at or before `as_of` (the served posterior's `as_of_utc`, its 21:00 UTC cutoff): fills closed by that cutoff whose
  replay target was written by the time that mark was (what rl_update read for that posterior). A target written
  later waits (`pending`); the tables are append-only, so the same `as_of` gives the same gap forever, and the OPE
  can recompute the gap a decision was scored with (it is also logged on the row: `rl_decisions.gap_r`).

Fail closed (`GapUnreadable`; the engine logs `rl_gate:stale`, never a guessed 0): a store that cannot be read, an RL
fill with no logged propensity (an unweighted fill would bias the mean if dropped), RL fills closed by `as_of` with no
targets mark to resolve them against, and any non-finite or NULL input (a NULL `label_fill_r_v2`, a non-finite r2
net, a mu outside (0, 1]). Without a closed RL fill the gap is 0 (section 3: nothing measured yet, fully shrunk).

Isolation: reads only `rl_decisions`, the RL fills (`exploration_trades`, `exploration_obs` for an RL fill's broker),
`policy_replay_targets` and `rl_job_marks`; never `policy_rewards`; never imports `rl_reward`
(tests/test_entry_refusals.py `RL_SERVING`); sends nothing, sizes nothing.
"""
from __future__ import annotations

import math
from collections.abc import Collection
from typing import TYPE_CHECKING

import pandas as pd
from pydantic import Field, FiniteFloat

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.data.timeutil import epoch_ns
from goldbot.db.connection import Database
from goldbot.research.fill_label import label_fill_r_v2
from goldbot.research.rl_log import REWARD_VERSION

if TYPE_CHECKING:
    from goldbot.labels.triple_barrier import SwapSpec

PSEUDO_ROWS = 30.0                      # card section 11 GAP: shrunk to 0 with 30 pseudo-rows (frozen under rl-v1)


class GapUnreadable(RuntimeError):
    """The gap cannot be estimated honestly; the engine fails closed (`rl_gate:stale`)."""


class GapEstimate(FrozenRecord):
    """The fill gap of (broker, arm) as of a posterior's cutoff: `gap_r` per unit risk (Q_a adds f_a x gap_r), the
    fills it averaged (`n_fills`, weights `sum_w`), the fills closed by the cutoff whose replay target had not landed
    by the targets mark (`pending`) and the frontier's cutoff (None: no mark, and no fill to need one)."""
    broker: str
    arm: str
    as_of_utc: UtcTimestamp
    gap_r: FiniteFloat
    n_fills: int = Field(ge=0)
    sum_w: float = Field(ge=0, allow_inf_nan=False)
    pending: int = Field(ge=0)
    cutoff_utc: UtcTimestamp | None = None


def hajek_shrunk(weights: Collection[float], gaps: Collection[float]) -> float:
    """Card section 3: (sum w)/(sum w + PSEUDO_ROWS) . sum w gap / sum w = sum w gap / (sum w + PSEUDO_ROWS); 0 with
    no rows."""
    w, g = list(weights), list(gaps)
    if len(w) != len(g):
        raise ValueError("one weight per gap")
    return sum(wi * gi for wi, gi in zip(w, g)) / (sum(w) + PSEUDO_ROWS) if w else 0.0


def _ns(ts: pd.Timestamp) -> int:
    return int(epoch_ns(pd.DatetimeIndex([pd.Timestamp(ts)]))[0])


def estimate(db: Database, *, broker: str, arm: str, as_of: pd.Timestamp, swap_spec: SwapSpec | None = None,
             server_tz: str | None = None, rl_arm_ids: Collection[str] = ()) -> GapEstimate:
    """The fill gap of (`broker`, base `arm`) as of `as_of` (module docstring). `swap_spec` / `server_tz` are the
    label's swap inputs (`label_fill_r_v2`); `rl_arm_ids` the `<ARM>RL` arms of `arm` the caller knows (the engine's
    configured row), beside every arm that logged an RL decision of it, whose closed fills must each carry a logged
    propensity. Raises `GapUnreadable` (or the store's error) when it cannot be estimated honestly."""
    from goldbot.engine.exploration import LEDGER  # lazy: research reads the ledger as cost_of_record does
    as_of_ns = _ns(as_of)
    with db.connection() as conn:
        mark = conn.execute("SELECT cutoff_ns, written_ns FROM rl_job_marks WHERE job = 'targets' AND broker = ? AND "
                            "cutoff_ns <= ? ORDER BY cutoff_ns DESC LIMIT 1", (broker, as_of_ns)).fetchone()
        horizon = int(mark[0]) if mark is not None else as_of_ns
        arms = {str(r[0]) for r in conn.execute(
            "SELECT DISTINCT arm_id FROM rl_decisions WHERE broker = ? AND base_arm_id = ?", (broker, arm))}
        arms |= set(rl_arm_ids)
        decided = {str(r[0]): (str(r[1]), str(r[2]), str(r[3]), float(r[4])) for r in conn.execute(
            "SELECT candidate_id, arm_id, variant_id, event_key, mu FROM rl_decisions WHERE broker = ? AND "
            "base_arm_id = ? AND served = 1 AND action = 'take' AND gate IS NULL", (broker, arm))}
        fills = [] if not arms else LEDGER.select(
            conn, f"closed = 1 AND exit_ns <= ? AND arm_id IN ({', '.join('?' * len(arms))}) AND (client_order_id IN "
            "(SELECT candidate_id FROM rl_decisions WHERE broker = ?) OR client_order_id IN (SELECT candidate_id FROM "
            "exploration_obs WHERE broker = ?))", (horizon, *sorted(arms), broker, broker))
        targets: dict[tuple[str, str], float] = {}
        keys = sorted({decided[r.client_order_id][2] for r in fills if r.client_order_id in decided})
        if keys and mark is not None:            # the fills' own events only (the table grows by every candidate)
            for ek, variant, net in conn.execute(
                    "SELECT event_key, variant_id, net_r FROM policy_replay_targets WHERE broker = ? AND "
                    f"reward_version = ? AND written_ns <= ? AND event_key IN ({', '.join('?' * len(keys))})",
                    (broker, REWARD_VERSION, int(mark[1]), *keys)):
                targets.setdefault((str(ek), str(variant)), float(net) if net is not None else math.nan)
    cutoff = None if mark is None else pd.Timestamp(int(mark[0]), unit="ns", tz="UTC")
    if not fills:
        return GapEstimate(broker=broker, arm=arm, as_of_utc=as_of, gap_r=0.0, n_fills=0, sum_w=0.0, pending=0,
                           cutoff_utc=cutoff)
    if mark is None:
        raise GapUnreadable(f"{len(fills)} RL fills of ({broker}, {arm}) closed by {as_of} and no targets mark to "
                            "resolve them")
    weights: list[float] = []
    gaps: list[float] = []
    pending = 0
    for rec in fills:
        d = decided.get(rec.client_order_id)
        if d is None or d[0] != rec.arm_id:
            raise GapUnreadable(f"RL fill {rec.client_order_id} of ({broker}, {arm}) has no logged propensity")
        _, variant, ek, mu = d
        if (ek, variant) not in targets:
            pending += 1                     # its replay target has not landed by the frontier: it waits
            continue
        fn = label_fill_r_v2(rec, side=int(rec.side), stop_dist=float(rec.atr_usd), swap_spec=swap_spec,
                             server_tz=server_tz)
        if fn.net_r is None:
            raise GapUnreadable(f"RL fill {rec.client_order_id}: label_fill_r_v2 NULL ({', '.join(fn.flags)})")
        r2 = targets[(ek, variant)]
        if not (math.isfinite(fn.net_r) and math.isfinite(r2) and math.isfinite(mu) and 0.0 < mu <= 1.0):
            raise GapUnreadable(f"RL fill {rec.client_order_id}: an input is not finite (fill {fn.net_r}, r2 {r2}, "
                                f"mu {mu})")
        weights.append(1.0 / mu)
        gaps.append(float(fn.net_r) - r2)
    gap = hajek_shrunk(weights, gaps)
    if not math.isfinite(gap):
        raise GapUnreadable(f"gap of ({broker}, {arm}) is not finite")
    return GapEstimate(broker=broker, arm=arm, as_of_utc=as_of, gap_r=gap, n_fills=len(weights), sum_w=sum(weights),
                       pending=pending, cutoff_utc=cutoff)
