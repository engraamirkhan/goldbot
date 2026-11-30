"""The RL policy's reward, version rl-v1 (RL plan item B1), and its append-only aux.db table `policy_rewards` (aux
migration 47). One row per exploration candidate (`exploration_obs`) and reward version, scored with the costs of the
broker whose account recorded it (ADR 0043 amendment: "evidence and costs are keyed by BROKER ... never pooled across
brokers").

The rule, in R of the candidate's own stop distance (`exploration_obs.stop_dist`):

* taken trade: r = net R = gross - spread - commission - slippage (that broker's measured cost) - swap
                 - lambda_os x max(0, -gross - 1) on a stop exit     (the gross gap through the stop, H3(a))
                 - lambda_dd x (the trade's share of the day's drawdown beyond 1 R, H3(b)), at size f:
  r = f x net - lambda_os x f x o - lambda_dd x dd. The day is the UTC risk day of the exit (`timeutil.risk_day`, as
  risk/adaptive.py), its path the account's (one variant per account) taken rows in exit order at f x net R, an
  unreadable fill at f x -(1 + round trip); DD is its peak-to-trough (peak from 0) and each loser carries (its loss /
  the day's total loss) x max(0, DD - 1 R). A day is scored once it has ended (DAY_SETTLE after 24:00 UTC); a row
  whose net R is unknown leaves its day's drawdown unknown. On-policy f is ON_POLICY_F (the exploration ledger holds
  no size fraction yet).
  Gross, spread and slippage come together from the broker's fill prices (`fill_r`: the spread and slippage the
  account really paid are inside them, charged once); commission and swap from the broker's deals
  (`exploration_trades.commission` / `.swap`, account currency, at the order's fx and contract size). Swap is the
  PAID swap only, never credited: the same net R as `exploration_obs.label_fill_r` (`exploration._observe`), so with
  every lambda 0 the reward reproduces it.
* cap/RiskGate refusal: -c_cap for proposing it (`refused`: any block that is not the policy's own choice and not
  operational).
* skipped candidate: 0, and its r2 counterfactual (`read_obs(replay_version="r2").label_sim_r`, the replay under that
  broker's measured per-leg costs) is logged beside it. `skipped` is the policy's own choice (SKIP_REASONS, a model
  gate) or an operational block that proposed nothing a cap could refuse (OPERATIONAL_REASONS).
* unreadable fill P&L (no broker P&L, fill or exit price): the loss at the stop plus the round trip, -1 -
  cost / stop_loss, both the row's own figures at send (the engine's measured round trip and its loss at the gate's
  stop, account currency). Neither penalty is added to that imputation.
* missing swap: flagged (`swap_missing`), never read as 0. With the broker's rate (`SwapSpec`) the paid swap is
  imputed per rollover held (`swap_imputed`); without one the reward is NULL. A hold that crossed no server midnight
  owes none: 0, unflagged (quant L4). A missing commission, fx or contract size leaves it NULL the same way
  (flagged). The net R is `label_fill_r_v2` (quant M2); `exploration_obs.label_fill_r` (v1) stays as recorded.

LAMBDA_OVERSHOOT, LAMBDA_DRAWDOWN and C_CAP are 0 until the RL pre-registration fixes them; a change of any of them,
or of the rule, is a new REWARD_VERSION, never a rewrite (the table is append-only). Every row carries the lambdas it
was scored with.

Isolation: research only. Nothing here sends, sizes, gates or exits an order, and no engine decision reads the table.
"""
from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import pandas as pd
from pydantic import Field

from goldbot.base import FrozenRecord
from goldbot.data.timeutil import risk_day
from goldbot.db.connection import Database, now_ns
from goldbot.labels.triple_barrier import SwapSpec, rollover_nights
from goldbot.research.exploration_data import REPLAY_V2, read_obs

if TYPE_CHECKING:
    from goldbot.engine.exploration import ExplorationRecord

log = logging.getLogger("goldbot.rl_reward")

REWARD_VERSION = "rl-v1"
# the pre-registration fixes these; until then every term beyond net R is off
LAMBDA_OVERSHOOT = 0.0          # lambda_os, per R of loss beyond the stop
LAMBDA_DRAWDOWN = 0.0           # lambda_dd, per R of the trade's share of the day's excess drawdown
C_CAP = 0.0                     # c_cap, R charged for proposing what a cap or the RiskGate refused
# the server clock a hold's rollovers are counted on when the broker's SwapSpec is not given (SwapSpec's own default:
# ICM and Vantage run NY+7, Athens time); only to tell "crossed no midnight" (swap 0, nothing missing) from "held over"
DEFAULT_SERVER_TZ = SwapSpec.model_fields["server_tz"].default
DD_FREE_R = 1.0                 # the day's drawdown up to 1 R is not penalised (H3(b); 1 R = 1 % of balance, ADR 0106)
ON_POLICY_F = 1.0               # an exploration trade's size fraction: the arm's own lot, all of it
DAY_SETTLE = pd.Timedelta(hours=1)     # a UTC risk day's taken trades are scored this long after it ends
# a skipped or refused candidate is written once its r2 counterfactual resolves, or after this long without one
LABEL_WAIT = pd.Timedelta(days=7)

Action = Literal["taken", "refused", "skipped"]
# the policy's own "not this one" (engine/exploration.py: a control's admission draw, a replay-only control) and any
# model-gate refusal (shadow_scoring.GATE_REFUSAL): skipped, never a cap refusal
SKIP_REASONS: frozenset[str] = frozenset({"control_thinned", "replay_only"})
SKIP_PREFIXES: tuple[str, ...] = ("model_gate:",)
# blocks that proposed nothing a cap could refuse (too late, an order still settling, a retired arm, a warming book,
# a duplicate): skipped with the reason in the flags, never charged c_cap
OPERATIONAL_REASONS: frozenset[str] = frozenset({"stale", "order_unsettled", "arm_retired", "book_warming",
                                                 "duplicate"})


class Penalties(FrozenRecord):
    """The rl-v1 lambdas: the module constants unless a test or a pre-registered variant passes its own."""
    overshoot: float = Field(LAMBDA_OVERSHOOT, ge=0, allow_inf_nan=False)
    drawdown: float = Field(LAMBDA_DRAWDOWN, ge=0, allow_inf_nan=False)
    cap: float = Field(C_CAP, ge=0, allow_inf_nan=False)


class Scored(FrozenRecord):
    """One decision's reward (None: not scorable honestly, see `flags`), its terms and its flags."""
    reward: float | None
    components: dict[str, float | None]
    flags: tuple[str, ...] = ()


class PolicyReward(FrozenRecord):
    """One `policy_rewards` row."""
    candidate_id: str
    account_id: str
    broker: str
    variant_id: str | None = None
    action: Action
    reward: float | None
    components: dict[str, float | None]
    counterfactual: float | None = None
    counterfactual_version: str | None = None
    swap_missing: bool = False
    size_f: float = ON_POLICY_F
    flags: tuple[str, ...] = ()
    decision_ns: int
    reward_version: str = REWARD_VERSION


# ------------------------------------------------------------------------------------------- the rule
def overshoot_r(gross_r: float) -> float:
    """The gap through the stop, in R: max(0, -gross - 1), on the GROSS R of a stop exit (the fill against its level,
    before commission and swap; quant H3(a)). Costs are never overshoot."""
    return max(0.0, -float(gross_r) - 1.0)


def day_drawdown_shares(path: Sequence[tuple[str, float]]) -> dict[str, float]:
    """Quant H3(b): each row's share of one day's excess drawdown, in R. `path` is (key, f x net R) in exit order; DD
    is the deepest fall of the cumulative sum from its running peak (from 0); each loser carries (its loss / the
    day's total loss) x max(0, DD - DD_FREE_R), a winner 0."""
    vals = np.array([float(v) for _, v in path])
    if not len(vals):
        return {}
    cum = np.cumsum(vals)
    dd = float(np.max(np.maximum.accumulate(np.maximum(cum, 0.0)) - cum))
    excess = max(0.0, dd - DD_FREE_R)
    loss = float(-vals[vals < 0].sum())
    return {k: (-float(v) / loss * excess if v < 0 and loss > 0 else 0.0) for k, v in path}


def taken_reward(*, fill_r: float, commission_r: float, swap_r: float | None, drawdown_r: float | None,
                 stopped: bool, size_f: float, penalties: Penalties) -> Scored:
    """A taken trade's reward (module docstring) from its terms in R: `fill_r` from the broker's fill prices (spread
    and slippage inside them), `commission_r` and `swap_r` (paid, >= 0; None: missing) beside them; `drawdown_r` from
    `day_drawdown_shares` (None: unknown, which leaves the reward NULL only while lambda_dd is not 0). The overshoot
    is `overshoot_r(fill_r)` on a stop exit (`stopped`), else 0; net and overshoot scale with `size_f`."""
    comp: dict[str, float | None] = {"fill_r": fill_r, "commission_r": commission_r, "swap_r": swap_r,
                                     "size_f": size_f, "lambda_os": penalties.overshoot,
                                     "lambda_dd": penalties.drawdown}
    flags: list[str] = []
    if swap_r is None:
        flags.append("swap_missing")
        comp.update(net_r=None, overshoot_r=None, drawdown_r=drawdown_r)
        return Scored(reward=None, components=comp, flags=tuple(flags))
    net = fill_r - commission_r - swap_r
    over = overshoot_r(fill_r) if stopped else 0.0
    comp.update(net_r=net, overshoot_r=over, drawdown_r=drawdown_r)
    if drawdown_r is None:
        flags.append("drawdown_unknown")
        if penalties.drawdown != 0:
            return Scored(reward=None, components=comp, flags=tuple(flags))
    dd = 0.0 if drawdown_r is None else float(drawdown_r)
    return Scored(reward=size_f * net - penalties.overshoot * size_f * over - penalties.drawdown * dd,
                  components=comp, flags=tuple(flags))


def refused_reward(penalties: Penalties) -> Scored:
    """A cap or RiskGate refusal: -c_cap for proposing it."""
    return Scored(reward=-penalties.cap, components={"cap_r": -penalties.cap})


def skipped_reward() -> Scored:
    """A candidate the policy (or an operational block) did not take: 0; its counterfactual is logged beside it."""
    return Scored(reward=0.0, components={})


def unreadable_reward(round_trip_r: float, *, size_f: float = 1.0, drawdown_r: float | None = 0.0,
                      penalties: Penalties | None = None) -> Scored:
    """A taken trade whose fill P&L cannot be read: the loss at the stop plus the round trip, f x (-1 - round_trip_r),
    less its drawdown share (it is a loser in its day's path, L4); no overshoot is imputed."""
    pen = penalties or Penalties()
    comp: dict[str, float | None] = {"stop_r": -1.0, "round_trip_r": float(round_trip_r), "size_f": size_f,
                                     "drawdown_r": drawdown_r, "lambda_dd": pen.drawdown}
    if drawdown_r is None and pen.drawdown != 0:
        return Scored(reward=None, components=comp, flags=("pnl_unreadable", "drawdown_unknown"))
    dd = 0.0 if drawdown_r is None else float(drawdown_r)
    flags = ("pnl_unreadable",) + (("drawdown_unknown",) if drawdown_r is None else ())
    return Scored(reward=size_f * (-1.0 - float(round_trip_r)) - pen.drawdown * dd, components=comp, flags=flags)


def action_of(taken: bool, blocked_reason: str | None) -> tuple[Action, tuple[str, ...]]:
    """A candidate's action and the flag naming an operational block."""
    if taken:
        return "taken", ()
    why = str(blocked_reason or "")
    if why in SKIP_REASONS or why.startswith(SKIP_PREFIXES):
        return "skipped", ()
    if why in OPERATIONAL_REASONS:
        return "skipped", (f"blocked:{why}",)
    return "refused", ()


# ------------------------------------------------------------------------------------------- a ledger row's reward
def _contract(symbol: str) -> float | None:
    from goldbot.instruments import contract_size
    try:
        return float(contract_size(symbol))
    except (KeyError, OSError, ValueError):
        return None


class FillNet(FrozenRecord):
    """A closed ledger row's fill label v2 in R (`label_fill_r_v2`): `net_r` None when a cost is missing (`flags`)."""
    net_r: float | None
    fill_r: float | None = None
    commission_r: float | None = None
    swap_r: float | None = None
    flags: tuple[str, ...] = ()


def _paid_swap_per_oz(rec: ExplorationRecord, oz: float, swap_spec: SwapSpec | None) -> tuple[float | None, list[str]]:
    """USD per oz of swap paid (never credited): the broker's booked swap; else 0 when the hold crossed no server
    midnight (no swap is owed, so nothing is missing: quant L4), counted on the spec's server clock or
    DEFAULT_SERVER_TZ, weekend midnights included; else imputed from the broker's rate per rollover held (flagged
    `swap_missing`, `swap_imputed`), else None (`swap_missing`)."""
    fx = float(rec.fx_acct_per_usd or 0.0)
    if rec.swap is not None:
        return max(0.0, -float(rec.swap)) / (oz * fx), []
    if rec.exit_utc is None:
        return None, ["swap_missing"]
    entry, exit_ = pd.DatetimeIndex([rec.sent_utc]), pd.DatetimeIndex([rec.exit_utc])
    tz = swap_spec.server_tz if swap_spec is not None else DEFAULT_SERVER_TZ
    if int(rollover_nights(entry, exit_, tz, 0, seven_night=True)[0]) == 0:
        return 0.0, []
    if swap_spec is None:
        return None, ["swap_missing"]
    nights = int(rollover_nights(entry, exit_, swap_spec.server_tz, swap_spec.triple_weekday,
                                 swap_spec.seven_night)[0])
    rate = float(swap_spec.usd_per_oz(np.array([rec.side]))[0])
    return max(0.0, -rate) * nights, ["swap_missing", "swap_imputed"]


def label_fill_r_v2(rec: ExplorationRecord, *, side: int, stop_dist: float, swap_spec: SwapSpec | None) -> FillNet:
    """The fill label v2 (quant review M2): `exploration_obs.label_fill_r`'s net R (fill prices, less commission and
    paid swap per oz at the row's fx and contract size), but a missing cost is never read as 0. A missing commission,
    fx or contract size, or an unreadable fill, is None (flagged); a swap the deals did not book is imputed from the
    broker's rate per rollover held (`swap_missing`, `swap_imputed`), None without one. v1 stays as recorded."""
    if rec.pnl is None or rec.fill_price is None or rec.exit_price is None:
        return FillNet(net_r=None, flags=("pnl_unreadable",))
    contract = _contract(rec.symbol)
    problems = tuple(f for f, bad in (("fx_unknown", not rec.fx_acct_per_usd), ("contract_unknown", not contract),
                                      ("commission_missing", rec.commission is None)) if bad)
    if problems:
        return FillNet(net_r=None, flags=problems)
    assert contract is not None and rec.commission is not None and rec.fx_acct_per_usd is not None
    oz = rec.lots * contract
    fill_r = side * (float(rec.exit_price) - float(rec.fill_price)) / float(stop_dist)
    comm_r = float(rec.commission) / (oz * float(rec.fx_acct_per_usd)) / float(stop_dist)
    swap, flags = _paid_swap_per_oz(rec, oz, swap_spec)
    swap_r = None if swap is None else swap / float(stop_dist)
    return FillNet(net_r=None if swap_r is None else fill_r - comm_r - swap_r, fill_r=fill_r, commission_r=comm_r,
                   swap_r=swap_r, flags=tuple(flags))


def _round_trip_r(rec: ExplorationRecord) -> float | None:
    """The row's measured round trip in R of its loss at the gate's stop (both at send, account currency)."""
    return None if rec.cost is None or not rec.stop_loss else float(rec.cost) / float(rec.stop_loss)


def path_r(rec: ExplorationRecord, fn: FillNet, *, size_f: float) -> float | None:
    """The row's step on its day's path (H3(b)): f x net R, an unreadable fill at f x -(1 + round trip); None when
    either is unknown."""
    if "pnl_unreadable" in fn.flags:
        rt = _round_trip_r(rec)
        return None if rt is None else size_f * (-1.0 - rt)
    return None if fn.net_r is None else size_f * fn.net_r


def trade_reward(rec: ExplorationRecord, fn: FillNet, *, penalties: Penalties, drawdown_r: float | None,
                 size_f: float = ON_POLICY_F) -> Scored:
    """A closed exploration ledger row's reward from its `label_fill_r_v2` (`fn`): `taken_reward`, or
    `unreadable_reward` when its fill P&L cannot be read; NULL when a cost is missing (flagged)."""
    if "pnl_unreadable" in fn.flags:
        rt = _round_trip_r(rec)
        if rt is None:
            return Scored(reward=None, components={}, flags=("pnl_unreadable", "round_trip_unknown"))
        return unreadable_reward(rt, size_f=size_f, drawdown_r=drawdown_r, penalties=penalties)
    if fn.fill_r is None or fn.commission_r is None:
        return Scored(reward=None, components={}, flags=fn.flags)
    s = taken_reward(fill_r=fn.fill_r, commission_r=fn.commission_r, swap_r=fn.swap_r, drawdown_r=drawdown_r,
                     stopped=rec.exit_reason == "stop", size_f=size_f, penalties=penalties)
    flags = [f for f in s.flags if f != "swap_missing"]
    return s.model_copy(update={"flags": (*fn.flags, *flags, *(("censored",) if rec.censored else ()))})


# ------------------------------------------------------------------------------------------- the table
_COLS = ("candidate_id", "reward_version", "account_id", "broker", "variant_id", "action", "reward", "components",
         "counterfactual", "counterfactual_version", "swap_missing", "size_f", "flags", "decision_ns",
         "written_ns")


def _finite(v: float | None) -> float | None:
    return None if v is None or not math.isfinite(float(v)) else float(v)


def _ledger(db: Database, account: str) -> dict[str, ExplorationRecord]:
    """One account's exploration ledger rows (aux.db `exploration_trades`) by client order id = candidate id."""
    from goldbot.engine.exploration import LEDGER
    with db.connection() as conn:
        return {r.client_order_id: r for r in LEDGER.select(conn, "account_id = ?", (account,))}


def record_reward(db: Database, row: PolicyReward) -> bool:
    """Append one reward; False when (candidate_id, reward_version) is already written (the first record stands)."""
    vals = (row.candidate_id, row.reward_version, row.account_id, row.broker, row.variant_id, row.action,
            _finite(row.reward), json.dumps({k: _finite(v) for k, v in row.components.items()}, sort_keys=True),
            _finite(row.counterfactual), row.counterfactual_version, int(row.swap_missing), float(row.size_f),
            json.dumps(list(row.flags)), int(row.decision_ns), now_ns())
    with db.write() as conn:
        cur = conn.execute(f"INSERT OR IGNORE INTO policy_rewards ({', '.join(_COLS)}) "
                           f"VALUES ({', '.join('?' * len(_COLS))})", vals)
        return cur.rowcount == 1


def read_rewards(db: Database, *, broker: str, reward_version: str = REWARD_VERSION) -> pd.DataFrame:
    """One broker's rewards of one version, in decision order (`components` and `flags` as JSON text)."""
    with db.connection() as conn:
        df = pd.read_sql_query("SELECT * FROM policy_rewards WHERE broker = ? AND reward_version = ? "
                               "ORDER BY decision_ns, candidate_id", conn, params=(broker, reward_version))
    df["swap_missing"] = df["swap_missing"].astype(bool)
    return df


def score(db: Database, *, broker: str, now: pd.Timestamp, penalties: Penalties | None = None,
          swap_spec: SwapSpec | None = None, variant_id: str | None = None) -> int:
    """Score every unscored, unquarantined candidate of `broker` and append its reward; returns the rows written.
    A taken candidate waits for its closed ledger row and the end of its exit's UTC risk day (+ DAY_SETTLE: its
    drawdown is the whole day's); a skipped or refused one for its r2 counterfactual, at most LABEL_WAIT after its
    decision (then written with `counterfactual_unresolved`). `swap_spec`: the broker's swap rate, imputing a swap
    the deals did not book."""
    pen = penalties or Penalties()
    obs = read_obs(db, broker=broker, replay_version=REPLAY_V2)
    if obs.empty:
        return 0
    with db.connection() as conn:
        done = {r[0] for r in conn.execute("SELECT candidate_id FROM policy_rewards WHERE broker = ? AND "
                                           "reward_version = ?", (broker, REWARD_VERSION))}
    ledgers: dict[str, dict[str, ExplorationRecord]] = {}
    days: dict[tuple[str, pd.Timestamp], list[tuple[Mapping[Any, Any], ExplorationRecord, FillNet]]] = {}
    rows: list[PolicyReward] = []
    for o in obs.to_dict("records"):
        cid, account = str(o["candidate_id"]), str(o["account_id"])
        action, flags = action_of(bool(o["taken"]), o.get("blocked_reason"))
        if action == "taken":
            if account not in ledgers:
                ledgers[account] = _ledger(db, account)
            rec = ledgers[account].get(cid)
            if rec is None or rec.exit_utc is None:
                continue                                        # still open, or never filled: not scored yet
            day = risk_day(pd.DatetimeIndex([rec.exit_utc]))[0]
            fn = label_fill_r_v2(rec, side=int(o["side"]), stop_dist=float(o["stop_dist"]), swap_spec=swap_spec)
            days.setdefault((account, day), []).append((o, rec, fn))     # every row of the day: its path
            continue
        if cid in done:
            continue
        cf = _counterfactual(o)
        if cf is None and now - pd.Timestamp(o["decision_utc"]) < LABEL_WAIT:
            continue
        s = skipped_reward() if action == "skipped" else refused_reward(pen)
        rows.append(_row(o, broker, variant_id, action, s, (*s.flags, *flags), cf, swap_missing=False))
    for (_, day), members in days.items():
        if now < pd.Timestamp(day, tz="UTC") + pd.Timedelta(days=1) + DAY_SETTLE:
            continue                                            # the day's path is not complete yet
        members.sort(key=lambda m: (m[1].exit_utc, m[1].client_order_id))
        steps = [(m[1].client_order_id, path_r(m[1], m[2], size_f=ON_POLICY_F)) for m in members]
        known = None if any(v is None for _, v in steps) else \
            day_drawdown_shares([(k, float(v)) for k, v in steps if v is not None])
        for row, rec, fn in members:
            if rec.client_order_id in done:
                continue
            s = trade_reward(rec, fn, penalties=pen, size_f=ON_POLICY_F,
                             drawdown_r=None if known is None else known[rec.client_order_id])
            rows.append(_row(row, broker, variant_id, "taken", s, s.flags, _counterfactual(row),
                             swap_missing="swap_missing" in s.flags))
    written = sum(record_reward(db, r) for r in rows)
    if written:
        log.info("rl reward %s: %d rows written for broker %s", REWARD_VERSION, written, broker)
    return written


def _counterfactual(o: Mapping[Any, Any]) -> float | None:
    v = o.get("label_sim_r")
    return None if v is None or pd.isna(v) else _finite(float(v))


def _row(o: Mapping[Any, Any], broker: str, variant_id: str | None, action: Action, s: Scored,
         flags: Sequence[str], cf: float | None, *, swap_missing: bool) -> PolicyReward:
    return PolicyReward(candidate_id=str(o["candidate_id"]), account_id=str(o["account_id"]), broker=broker,
                        variant_id=variant_id, action=action, reward=s.reward, components=s.components,
                        counterfactual=cf, counterfactual_version=REPLAY_V2 if cf is not None else None,
                        swap_missing=swap_missing, size_f=ON_POLICY_F,
                        flags=(*flags, *(() if cf is not None else ("counterfactual_unresolved",))),
                        decision_ns=int(pd.Timestamp(o["decision_utc"]).value))
