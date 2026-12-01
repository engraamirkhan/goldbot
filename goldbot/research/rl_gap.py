"""The rl-v1 fill-gap estimator (H-112; prereg-2026-11-30-rl-v1.md section 3 "Fill-gap term", section 11 `GAP`,
erratum E5; R201 Phase B entry gate): the broker's measured fill-vs-replay gap per (broker, arm), the `+ f_a gap` term
of every take's action value Q_a(x) = z_a(x) - f_a cost(x) + f_a gap.

"gap uses RL fills only; fills of sr-v4/DP senders are excluded. gap_l = r_l^fill - r2 net, with r^fill normalised to
the intended f_a (fill net R per unit risk x f_a), and the realised lot logged; weight 1/mu_l(a | x) of the RL logger
that sent it. Hajek mean, shrunk to 0 with 30 pseudo-rows: gap = (sum w)/(sum w + 30) . sum w gap / sum w. q(x_i, a)
uses gap as of the posterior that scored i (fills resolved by the previous cutoff only)" (card section 3). Erratum E5:
"each fill's gap row ... is a row in the sense of section 2 and is clipped at +-`CLIP_R`. A row whose unclipped
|gap_l| exceeds `CLIP_R` has not reconciled (section 2 'unreadable fill'): gap for that (broker, arm) is unreadable".

How each clause is read (quant sign-off 2026-12-01: all five readings hold; recorded in R201):

* **RL fills only.** A fill is a closed `exploration_trades` row whose client order id is the candidate id of a served
  `take` in `rl_decisions` (gate NULL), sent by the arm that decided it. sr-v4 and DP senders never write a
  `rl_decisions` row, so they cannot enter. Every logger of the broker is pooled (A, B and C where they serve one
  broker), each fill weighted by its own logger's propensity: the gap is a property of the broker's execution, not of
  a variant (section 11 `EVIDENCE_KEY` (broker, arm); "the RL logger that sent it").
* **The weight** is 1 / (mu x p_none) (quant G2): an `<ARM>RL` row is a lower sender, sent only where no higher
  sender of its family sent, so the probability the fill was sent is its action's mu times P(no higher sender sent),
  logged on the decision row (`rl_decisions.p_none`, `exit_policy.higher_refusal` in the same pass).
* **arm** is the sr-v4 base arm (`rl_decisions.base_arm_id`): the arm whose intercept Q_a carries and whose candidate
  the RL row decided, the key `rl_update.RlInputs.gap(broker, arm, as_of)` reads.
* **Units ("normalised to the intended f_a").** `label_fill_r_v2` (quant M2) net R is per unit risk of the arm's stop
  (`atr_usd`), lot-free, so the realised lot never rescales it; the r2 net (`policy_replay_targets.net_r`) is per unit
  risk too. With r^fill = f_a x fill net and the r2 net at the same f_a, gap_l / f_a = fill net - r2 net: the per-unit
  gap that Q_a and the DR direct term q(x_i, a) = f_a (r2 net_i + gap) multiply by f_a once.
* **As of the scoring posterior.** The frontier is the broker's latest `targets` mark (`rl_job_marks`) with a cutoff
  at or before `as_of` (the served posterior's `as_of_utc`, its 21:00 UTC cutoff): fills closed by that cutoff whose
  replay target was written by the time that mark was (what rl_update read for that posterior). A target written
  later waits (`pending`; `unresolvable` once it closed more than UNRESOLVABLE_AFTER before the cutoff). Nothing past
  the frontier reaches the gap (quant G1); a ledger row of a fill closed before the cutoff that is recorded or
  repaired later does, so the gap a decision used is logged on its row (`rl_decisions.gap_r`) for the OPE.

Fail closed (`GapUnreadable`; the engine logs `rl_gate:stale`, never a guessed 0): a store that cannot be read, an RL
fill with no logged propensity or p_none (an unweighted fill would bias the mean if dropped), RL fills closed by
`as_of` with no targets mark to resolve them against, any non-finite or NULL input (a NULL `label_fill_r_v2`, a
non-finite r2 net, a propensity outside (0, 1]) and an unreconciled row beyond CLIP_R (E5). Without a closed RL fill
the gap is 0 (section 3: nothing measured yet, fully shrunk).

Isolation: reads only `rl_decisions`, the RL fills (`exploration_trades`, `exploration_obs` for an RL fill's broker),
`policy_replay_targets` and `rl_job_marks`; never `policy_rewards`; never imports `rl_reward`
(tests/test_entry_refusals.py `RL_SERVING`); sends nothing, sizes nothing.
"""
from __future__ import annotations

import math
import sqlite3
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, Any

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
# quant G4: a pending fill (closed by the cutoff, no replay target by the mark) older than LABEL_WAIT (7 d, erratum
# E1) + 1 day of settling will not resolve on its own: reported `unresolvable` (the health watch WARNs above 5 %)
UNRESOLVABLE_AFTER = pd.Timedelta(days=8)


class GapUnreadable(RuntimeError):
    """The gap cannot be estimated honestly; the engine fails closed (`rl_gate:stale`)."""


class GapEstimate(FrozenRecord):
    """The fill gap of (broker, arm) as of a posterior's cutoff: `gap_r` per unit risk (Q_a adds f_a x gap_r), the
    fills it averaged (`n_fills`, weights `sum_w`, the largest single weight `max_w`), the fills closed by the cutoff
    whose replay target had not landed by the targets mark (`pending`), of which `unresolvable` closed more than
    UNRESOLVABLE_AFTER before the cutoff, and the frontier's cutoff (None: no mark, and no fill to need one).

    `n_events` is the number of distinct event keys among the averaged fills: the sample size. `n_fills` must never be
    used as a sample size: one signal sent by two loggers (A on one account, B on another) is two fills but one event
    (quant C1 (a) / C2 of 2026-12-01, the rule `fill_check` counts its threshold by; quant condition on #588)."""
    broker: str
    arm: str
    as_of_utc: UtcTimestamp
    gap_r: FiniteFloat
    n_fills: int = Field(ge=0)
    n_events: int = Field(0, ge=0)          # distinct event keys among the n_fills: the sample size, never n_fills
    sum_w: float = Field(ge=0, allow_inf_nan=False)
    max_w: float = Field(0.0, ge=0, allow_inf_nan=False)
    pending: int = Field(ge=0)
    unresolvable: int = Field(0, ge=0)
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


def frontier(conn: sqlite3.Connection, broker: str, as_of: pd.Timestamp) -> tuple[int, int] | None:
    """The broker's latest `targets` mark with a cutoff at or before `as_of`: (cutoff ns, written ns), or None. With
    as_of it fixes what the estimate reads (part of the engine's cache key, trading-safety G1)."""
    row = conn.execute("SELECT cutoff_ns, written_ns FROM rl_job_marks WHERE job = 'targets' AND broker = ? AND "
                       "cutoff_ns <= ? ORDER BY cutoff_ns DESC LIMIT 1", (broker, _ns(as_of))).fetchone()
    return None if row is None else (int(row[0]), int(row[1]))


def fills_where(arms: Sequence[str], *, broker: str, horizon_ns: int) -> tuple[str, tuple[Any, ...]]:
    """The RL fills' filter over `exploration_trades` (trading-safety G1): closed by the horizon, sent by one of
    `arms`, of `broker` by its decision row or its candidate row, each found by a correlated lookup on that table's
    key (never a SCAN of exploration_obs: the engine runs this in the pass that also runs exits)."""
    where = (f"closed = 1 AND exit_ns <= ? AND arm_id IN ({', '.join('?' * len(arms))}) AND ("
             "EXISTS (SELECT 1 FROM rl_decisions d WHERE d.candidate_id = exploration_trades.client_order_id AND "
             "d.broker = ?) OR EXISTS (SELECT 1 FROM exploration_obs o WHERE o.candidate_id = "
             "exploration_trades.client_order_id AND o.broker = ?))")
    return where, (horizon_ns, *arms, broker, broker)


def fingerprint_sql(arms: Sequence[str]) -> tuple[str, tuple[Any, ...]]:
    """The closed RL fills' fingerprint (trading-safety Low on a217285f): count, latest exit and total body size of the
    closed `exploration_trades` rows of `arms`, a range read of the (arm_id, closed, exit_ns) index (aux migration 52).
    A fill recorded late, or repaired (a commission or swap filled in), changes it, so the engine's cached gap is
    invalidated at the next decision instead of a posterior later."""
    return (f"SELECT COUNT(*), MAX(exit_ns), TOTAL(length(body)) FROM exploration_trades WHERE arm_id IN "
            f"({', '.join('?' * len(arms))}) AND closed = 1", tuple(arms))


def fill_fingerprint(conn: sqlite3.Connection, arms: Sequence[str]) -> tuple[int, int | None, float]:
    """`fingerprint_sql` read: (closed fills, latest exit ns, total body size)."""
    sql, params = fingerprint_sql(arms)
    n, last, size = conn.execute(sql, params).fetchone()
    return int(n), None if last is None else int(last), float(size or 0.0)


def engine_swap_spec(state_dir: Any, account_id: str, server_tz: str | None, prior: SwapSpec) -> SwapSpec:
    """The swap spec the engine of `account_id` reads (`rl_serve._swap_spec`, `Engine._swap_usd_per_oz`) without an
    engine (quant P2): its cost table's measured rates (`<state_dir>/costs_<account>.json`, the gold book's) on the
    account's server clock, else the prior on that clock (`cost_imputation.account_swap`). For the update's
    `LedgerGap` and the health watch, so they read an overnight fill as the engine does."""
    from pathlib import Path

    from goldbot.execution.costs import CostTable
    from goldbot.ops.cost_imputation import account_swap
    path = Path(state_dir, f"costs_{account_id}.json")
    try:
        table = CostTable.load(path) if path.exists() else None
    except (ValueError, OSError):            # as the engine: a bad file falls back to the prior
        table = None
    return account_swap(table, prior.model_copy(update={"server_tz": server_tz}))


def estimate(db: Database, *, broker: str, arm: str, as_of: pd.Timestamp, swap_spec: SwapSpec | None = None,
             server_tz: str | None = None, rl_arm_ids: Collection[str] = ()) -> GapEstimate:
    """The fill gap of (`broker`, base `arm`) as of `as_of` (module docstring). `swap_spec` / `server_tz` are the
    label's swap inputs (`label_fill_r_v2`); `rl_arm_ids` the `<ARM>RL` arms of `arm` the caller knows (the engine's
    configured row), beside every arm that logged an RL decision of it, whose closed fills must each carry a logged
    propensity. Raises `GapUnreadable` (or the store's error) when it cannot be estimated honestly."""
    with db.connection() as conn:
        return estimate_conn(conn, broker=broker, arm=arm, as_of=as_of, swap_spec=swap_spec, server_tz=server_tz,
                             rl_arm_ids=rl_arm_ids)


def estimate_conn(conn: sqlite3.Connection, *, broker: str, arm: str, as_of: pd.Timestamp,
                  swap_spec: SwapSpec | None = None, server_tz: str | None = None,
                  rl_arm_ids: Collection[str] = ()) -> GapEstimate:
    """`estimate` on an open connection (the health watch reads aux.db read-only)."""
    from goldbot.engine.exploration import LEDGER  # lazy: research reads the ledger as cost_of_record does
    from goldbot.engine.rl_serve import CLIP_R  # erratum E5: the card's CLIP_R, defined once (lazy: no cycle)
    mark = frontier(conn, broker, as_of)
    horizon = mark[0] if mark is not None else _ns(as_of)
    arms = {str(r[0]) for r in conn.execute(
        "SELECT DISTINCT arm_id FROM rl_decisions WHERE broker = ? AND base_arm_id = ?", (broker, arm))}
    arms |= set(rl_arm_ids)
    decided: dict[str, tuple[str, str, str, float, float | None]] = {
        str(r[0]): (str(r[1]), str(r[2]), str(r[3]), float(r[4]), None if r[5] is None else float(r[5]))
        for r in conn.execute(
            "SELECT candidate_id, arm_id, variant_id, event_key, mu, p_none FROM rl_decisions WHERE broker = ? AND "
            "base_arm_id = ? AND served = 1 AND action = 'take' AND gate IS NULL", (broker, arm))}
    fills = []
    if arms:
        where, params = fills_where(sorted(arms), broker=broker, horizon_ns=horizon)
        fills = LEDGER.select(conn, where, params)
    targets: dict[tuple[str, str], float] = {}
    keys = sorted({decided[r.client_order_id][2] for r in fills if r.client_order_id in decided})
    if keys and mark is not None:            # the fills' own events only (the table grows by every candidate)
        for ek, variant, net in conn.execute(
                "SELECT event_key, variant_id, net_r FROM policy_replay_targets WHERE broker = ? AND "
                f"reward_version = ? AND written_ns <= ? AND event_key IN ({', '.join('?' * len(keys))})",
                (broker, REWARD_VERSION, mark[1], *keys)):
            targets.setdefault((str(ek), str(variant)), float(net) if net is not None else math.nan)
    cutoff = None if mark is None else pd.Timestamp(mark[0], unit="ns", tz="UTC")
    if not fills:
        return GapEstimate(broker=broker, arm=arm, as_of_utc=as_of, gap_r=0.0, n_fills=0, sum_w=0.0, pending=0,
                           cutoff_utc=cutoff)
    if mark is None:
        raise GapUnreadable(f"{len(fills)} RL fills of ({broker}, {arm}) closed by {as_of} and no targets mark to "
                            "resolve them")
    old_ns = mark[0] - int(UNRESOLVABLE_AFTER.value)
    weights: list[float] = []
    gaps: list[float] = []
    events: set[str] = set()
    pending = unresolvable = 0
    for rec in fills:
        d = decided.get(rec.client_order_id)
        if d is None or d[0] != rec.arm_id:
            raise GapUnreadable(f"RL fill {rec.client_order_id} of ({broker}, {arm}) has no logged propensity")
        _, variant, ek, mu, p_none = d
        if (ek, variant) not in targets:
            pending += 1                     # its replay target has not landed by the frontier: it waits
            unresolvable += int(rec.exit_utc is not None and _ns(rec.exit_utc) < old_ns)
            continue
        if p_none is None:
            raise GapUnreadable(f"RL fill {rec.client_order_id}: no logged p_none (P(no higher sender sent))")
        fn = label_fill_r_v2(rec, side=int(rec.side), stop_dist=float(rec.atr_usd), swap_spec=swap_spec,
                             server_tz=server_tz)
        if fn.net_r is None:
            raise GapUnreadable(f"RL fill {rec.client_order_id}: label_fill_r_v2 NULL ({', '.join(fn.flags)})")
        r2 = targets[(ek, variant)]
        prop = mu * p_none
        if not (math.isfinite(fn.net_r) and math.isfinite(r2) and math.isfinite(prop) and 0.0 < prop <= 1.0):
            raise GapUnreadable(f"RL fill {rec.client_order_id}: an input is not finite (fill {fn.net_r}, r2 {r2}, "
                                f"mu {mu}, p_none {p_none})")
        g = float(fn.net_r) - r2
        if abs(g) > CLIP_R:
            # erratum E5: a row beyond CLIP_R has not reconciled (section 2 "unreadable fill"): stale until replaced
            raise GapUnreadable(f"RL fill {rec.client_order_id}: unreconciled, gap row {g:.3f} R beyond +-{CLIP_R}")
        weights.append(1.0 / prop)           # quant G2: the product propensity mu x P(no higher sender sent)
        gaps.append(max(-CLIP_R, min(CLIP_R, g)))
        events.add(ek)
    gap = hajek_shrunk(weights, gaps)
    if not math.isfinite(gap):
        raise GapUnreadable(f"gap of ({broker}, {arm}) is not finite")
    return GapEstimate(broker=broker, arm=arm, as_of_utc=as_of, gap_r=gap, n_fills=len(weights),
                       n_events=len(events), sum_w=sum(weights), max_w=max(weights, default=0.0), pending=pending,
                       unresolvable=unresolvable, cutoff_utc=cutoff)
