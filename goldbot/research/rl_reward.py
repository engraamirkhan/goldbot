"""The RL policy's reward, version rl-v1 (RL plan item B1), and its append-only aux.db table `policy_rewards` (aux
migration 47). One row per exploration candidate (`exploration_obs`) and reward version, scored with the costs of the
broker whose account recorded it (ADR 0043 amendment: "evidence and costs are keyed by BROKER ... never pooled across
brokers").

The rule, in R of the candidate's own stop distance (`exploration_obs.stop_dist`):

* taken trade: r = net R = gross - spread - commission - slippage (that broker's measured cost) - swap
                 - lambda_os x max(0, -gross - 1) on a stop exit     (the gross gap through the stop, H3(a))
                 - lambda_dd x (the trade's share of the day's drawdown beyond 1 R, H3(b)), at size f:
  r = f x net - lambda_os x f x o - lambda_dd x dd. An `<ARM>RL` row (a take the scored variant served, `rl_decisions`)
  is scored at its logged intended f_a, its realised lot in the components; any other taken row at ON_POLICY_F and
  with no drawdown term (`no_rl_path`: the card's path is the variant's own RL rows; quant R5). The day is the UTC risk
  day of the exit (`timeutil.risk_day`, as risk/adaptive.py), its path the variant's RL rows on that broker in exit
  order at f x net R, an unreadable fill at f x -(1 + round trip); DD is its peak-to-trough (peak from 0) and each
  loser carries (its loss / the day's total loss) x max(0, DD - 1 R). An RL day is scored once it has ended
  (DAY_SETTLE after 24:00 UTC); a row whose net R is unknown leaves its day's drawdown unknown.
  Gross, spread and slippage come together from the broker's fill prices (`fill_r`: the spread and slippage the
  account really paid are inside them, charged once); commission and swap from the broker's deals
  (`exploration_trades.commission` / `.swap`, account currency, at the order's fx and contract size). Swap is the
  PAID swap only, never credited: the same net R as `exploration_obs.label_fill_r` (`exploration._observe`), so with
  every lambda 0 the reward reproduces it.
* cap/RiskGate refusal: -c_cap for proposing it (`refused`: an explicit allowlist, REFUSED_REASONS). A
  deterministic infeasibility is `masked`: no reward, a mask, flagged with its reason and arm. The candidate's own
  row decides, whatever was decided (quant R2, `mask_of`): its stop against the d_cap its decision logged
  (`rl_decisions`, the minimum-lot arithmetic at the account's risk) and the minimum lot against the section 7c lot;
  the block reason (MASK_REASONS) is the cross-check (`mask_mismatch`), and decides alone only while no d_cap is
  logged (`feasibility_unlogged`). A masked candidate has no replay target. An operational block (OPERATIONAL_REASONS: stale, unread, the RL gate, the
  multi-sender cut, netting) is `skipped` at 0 and named. An unknown reason is `unclassified`, reward NULL.
* skipped candidate: 0, and its r2 counterfactual (`read_obs(replay_version="r2").label_sim_r`, the replay under that
  broker's measured per-leg costs) is logged beside it, as on every other block. `skipped` is the policy's or its
  rule's own choice (SKIP_REASONS, a model gate) or an operational block.
* unreadable fill P&L (no broker P&L, fill or exit price): the loss at the stop plus the round trip, -1 -
  cost / stop_loss, both the row's own figures at send (the engine's measured round trip and its loss at the gate's
  stop, account currency). Neither penalty is added to that imputation.
* missing swap: flagged (`swap_missing`), never read as 0. With the broker's rate (`SwapSpec`) the paid swap is
  imputed per rollover held (`swap_imputed`); without one the reward is NULL. A hold that crossed no server midnight
  owes none: 0, unflagged (quant L4). A missing commission, fx or contract size leaves it NULL the same way
  (flagged). The net R is `label_fill_r_v2` (quant M2); `exploration_obs.label_fill_r` (v1) stays as recorded.

LAMBDA_OVERSHOOT 1.0, LAMBDA_DRAWDOWN 0.5 and C_CAP 0.02 R are the rl-v1 card's (prereg-2026-11-30-rl-v1.md section 2); a change of any of them,
or of the rule, is a new REWARD_VERSION, never a rewrite (the table is append-only). Every row carries the lambdas it
was scored with.

Replay targets (quant review H3(c), `score_replay`, append-only aux.db `policy_replay_targets`): what the trainer
reads. One per candidate and size f in REPLAY_SIZES, on its r2 replay label (every candidate but a masked one, whose
action did not exist):

    z_f = f x r2net - lambda_os x f x o_r2 - lambda_dd x ddelta_r2(f)

o_r2 the gross gap through the stop on a replay stop exit (`exploration_replay` entry and exit prices, the overshoot
in the stop's fill; charges excluded); ddelta_r2(f) candidate i's share (`day_drawdown_shares`) of the drawdown beyond
1 R of the path P_v(day) u {i at f}, in label exit order (quant R1; card section 2): P_v the variant's own logged
takes that UTC risk day on that broker (`rl_decisions`: its served action where it serves, otherwise its
shadow-sampled one, explore draws included, each at its logged f; a skip is f 0 and off the path; only the variant's
arms); i's own logged take, if any, replaced by f. With no logged decision (before Phase A) the path is {i}. Every
target names its variant (`score_replay` refuses none). Settlement (quant R4): i's UTC risk day settles at the
earliest of (a) its end + DAY_SETTLE once i and every P_v member that may exit on it have resolved (a take decided
before the day's end whose decision + max hold + DAY_SETTLE reaches the day), and (b) its end + LABEL_WAIT. A label
that resolves later is scored on the full current path; a written row is never revised. `policy_rewards` stays the on-policy record (what happened);
no c_cap in a target.

The decision log `rl_decisions` (aux migration 47, append-only, one row per (candidate, variant)) is the contract the
rl-v1 decision code writes (`record_decision`) and these readers read.

Events (quant F1): a candidate id hashes the account (`exploration.make_order_id`), so one signal of a broker is one
candidate per account. Every replay reader works on the EVENT, `event_key` = sha1 of (broker, base arm, decision close
per `long_bars.origin`, side): the candidate-claim key without the account. One decision per (event, variant) is on
P_v and one target per (event, variant, f) is written: the serving account's row where the variant serves on that
broker (a `served` decision there), else the row of the lowest account id. The event's label, mask and logged
feasibility are that row's (an r2 label is the same on every account of a broker:
`test_r2_label_identical_across_accounts_of_one_broker`). The §6.2 fill check (`fill_check`, `rl_fill_gaps`) keeps
every RL fill of the broker, counts its 100 in distinct event keys and clusters its standard error by event key
(prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md, quant C1 (a), C2).

Isolation: research only. Nothing here sends, sizes, gates or exits an order, and no engine decision reads the table.
"""
from __future__ import annotations

import json
import logging
import math
from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import pandas as pd
from pydantic import Field

from goldbot.base import FrozenRecord
from goldbot.data.timeutil import risk_day
from goldbot.db.connection import Database, now_ns
from goldbot.labels.triple_barrier import SwapSpec
from goldbot.research.exploration_data import REPLAY_V2, read_obs

# R201 slice B: the decision log and the fill label moved to modules the serving path may import; re-exported unchanged
from goldbot.research.fill_label import FillNet as FillNet
from goldbot.research.fill_label import label_fill_r_v2 as label_fill_r_v2
from goldbot.research.rl_log import LAMBDA_OVERSHOOT as LAMBDA_OVERSHOOT
from goldbot.research.rl_log import MU_TOL as MU_TOL
from goldbot.research.rl_log import NO_P_TS_GATES as NO_P_TS_GATES
from goldbot.research.rl_log import REPLAY_SIZES as REPLAY_SIZES
from goldbot.research.rl_log import REWARD_VERSION as REWARD_VERSION
from goldbot.research.rl_log import RlDecision as RlDecision
from goldbot.research.rl_log import event_key as event_key
from goldbot.research.rl_log import mu_of as mu_of
from goldbot.research.rl_log import record_decision as record_decision

if TYPE_CHECKING:
    from goldbot.engine.exploration import ExplorationRecord

log = logging.getLogger("goldbot.rl_reward")

# prereg-2026-11-30-rl-v1.md section 2 (H-112), fixed under REWARD_VERSION rl-v1 (REWARD_VERSION, LAMBDA_OVERSHOOT and
# REPLAY_SIZES are rl_log's, re-exported above)
LAMBDA_DRAWDOWN = 0.5           # lambda_dd, per R of the trade's share of its day's drawdown beyond 1 R
C_CAP = 0.02                    # c_cap, R charged for proposing what a cap or the RiskGate refused (training only)
# the engine's Friday cut (EngineConfig.weekend_cut; no account can change it): the weekend masks read it on each
# account's own server clock (`account_clocks`: every rl-v1 account runs NY+7). Quant G2: there is no default
# clock; an account whose clock cannot be read has an unknown mask (`clock_unknown`) and no zero-night swap rule
WEEKEND_CUT = "21:30"
DD_FREE_R = 1.0                 # the day's drawdown up to 1 R is not penalised (H3(b); 1 R = 1 % of balance, ADR 0106)
ON_POLICY_F = 1.0               # an exploration trade's size fraction: the arm's own lot, all of it
DAY_SETTLE = pd.Timedelta(hours=1)     # a UTC risk day's taken trades are scored this long after it ends
# a skipped or refused candidate is written once its r2 counterfactual resolves, or after this long without one
LABEL_WAIT = pd.Timedelta(days=7)

Action = Literal["taken", "refused", "skipped", "masked", "unclassified"]
Klass = Literal["skip", "operational", "mask", "refused", "unclassified"]
# Every blocked reason is in exactly one class (quant review M3, card T1); tests/test_rl_reward_actions.py reads every
# reason the engine can record and fails on one no class names. A gate decision joining several reasons
# (`cost_probe._place`: ",".join(gd.reasons)) takes the first class of its tokens in CLASS_ORDER.
#
# skip (0): the policy's or its rule's own "not this one": a control's admission draw, a replay-only control, the
# rule's stop band and its own screens (arm_rules), any model or deep-policy gate (prefixes).
SKIP_REASONS: frozenset[str] = frozenset({
    "control_thinned", "replay_only", "stop_lt_floor", "spread_wide", "no_next_box", "har_low_range"})
# Quant ruling on e20fadcf (card erratum E6): a definite broker reject is a refusal, never a taken candidate; the engine
# records it `broker_rejected:<retcode>` (taken 0, its propensity kept). Classed by an explicit retcode allowlist:
# invalid price, stops or volume (10014-10016) are masks the pre-send refusals should make rare (flagged mask_mismatch,
# alerted by `score`); requote, the broker's refusal, market closed, no money, too many requests and no connection are
# operational; never `refused`; any other retcode is unclassified (reward NULL)
BROKER_REJECTED = "broker_rejected:"
BROKER_REJECT_MASK: frozenset[int] = frozenset({10014, 10015, 10016})
BROKER_REJECT_OPERATIONAL: frozenset[int] = frozenset({10004, 10006, 10018, 10019, 10024, 10031})
BROKER_NO_FILL = "broker_no_fill"       # an ambiguous send the look-up settled as no trade (engine/unconfirmed.py)
# rl-v1 slice A (engine/rl_serve.py): `rl_skip:<variant>` is the variant's own Thompson skip
# geo-v1 (engine/geo_serve.py): `geo_skip:<model>` is the model's own skip (q20 < 0, not passed through)
SKIP_PREFIXES: tuple[str, ...] = ("model_gate:", "dp_fallback:", "dp_rejected:", "rl_skip:", "geo_skip:")
# operational (0, flagged `blocked:<reason>`): the engine could not or would not propose (stale, unsettled, retired,
# unread state, fail-closed unknowns, the bracket check), the RL gate, the one-order-per-candidate claim (a later
# sender refused by a claim or an undecided higher sender, an unreadable claim: engine/exit_policy.py) and the family
# netting refusal (quant M3 addendum, trading-safety M1): nothing a cap judged, so never charged c_cap
OPERATIONAL_REASONS: frozenset[str] = frozenset({
    # `arm_unqualified`: the arm lost its evidence (its K row, qualification or learning block) after its signal was queued:
    # refused like a retired arm whatever the candidate, no cap judged it and no feature of the row shows it (not a mask)
    "stale", "order_unsettled", "arm_retired", "arm_unqualified", "book_warming", "duplicate", "arm_status_unread",
    "stop_exit_read_unread", "hold_elapsed", "learning_unread", "cohort_unread", "cohort_shadow_unread",
    "cost_suspended", "cap_unknown",
    "loss_unknown", "open_risk_unknown", "probe_loss_unknown", "not_auto", "gate_unsupported", "stop_move_failed",
    "registry_unverified", "not_demo", "bracket_void", "broker_bar_late", "group_unknown", "group_closed",
    "add_stop_through_price", "positions_unknown", "thin_cell_complete", "har_unavailable", "family_netting_second_order",
    "candidate_claim_unreadable", "rl_ledger_unread", "deep_policy_off", "deep_policy_not_demo", BROKER_NO_FILL,
    *(f"{BROKER_REJECTED}{c}" for c in BROKER_REJECT_OPERATIONAL)})
OPERATIONAL_PREFIXES: tuple[str, ...] = ("rl_gate:", "candidate_claimed:", "candidate_higher_undecided:",
                                         "refusal_error:", "bracket_late:", "bracket_unreadable:", "bracket_mismatch:",
                                         "geo_off:")     # geo-v1 failed closed (engine/geo_serve.py): nothing judged
# mask (no reward, flagged `mask:<reason>` and `arm:<arm>`; card T1): deterministic infeasibility, the action did not
# exist: a stop above its cap (d_cap), the minimum-lot arithmetic, the sec. 7c lot. Counted by the report per
# (account, arm), never a penalty
# Quant R3: the pre-registered time windows, the ICM-only learning rule and the market weekend are deterministic from
# the decision time and the broker (TIME_MASKS, evaluated from the row by `time_mask`); a weekend hold is a mask only
# when the row shows the hold crossing the Friday cut, else a refusal
# Card erratum E6 (quant ruling 2026-12-01): "Deterministic feasibility also includes the broker's minimum stop and
# target distance and a non-zero box height". The row shows a stop or target below the instrument floor
# (`geometry_mask`); a box height or a broker stops level above the floor is not on the row, so there the block reason
# decides alone (`geometry_unlogged`)
GEOMETRY_MASKS: frozenset[str] = frozenset({"degenerate_box", "stop_below_min", "target_below_min"})
TIME_MASKS: frozenset[str] = frozenset({"window_0207", "f1_pit", "asia_5m", "learning_icm_only", "weekend"})
MASK_REASONS: frozenset[str] = frozenset({
    "stop_gt_cap", "stop_above_cap", "dp_stop_above_cap", "native_stop_above_cap", "probe_loss_above_cap",
    "cost_measurement_stop_above_cap", "pilot_stop_above_cap", "pilot_trade_risk_above_cap", "above_minimum_lot",
    "min_lot_exceeds_risk", "invalid_volume", "exploration_not_min_lot", "learning_probe_not_min_lot",
    # rl-v1 slice A (engine/rl_serve.py): an RL stop above d_cap (7a R4) and a minimum lot above the section 7c lot
    "rl_stop_above_cap", "lot_cap_7c",
    # geo-v1 (engine/geo_serve.py GEO_REFUSALS): the stop cap, shadow before the history PASS, and the load backstops
    "geo_stop_above_cap", "geo_shadow", "geo_not_learning", "geo_in_cohort",
    # card erratum E6: the broker's minimum stop and target distance and a non-zero box height (engine/entry_refusals.py)
    *GEOMETRY_MASKS,
    # quant ruling on e20fadcf: a definite broker reject of the price, the stops or the volume
    *(f"{BROKER_REJECTED}{c}" for c in BROKER_REJECT_MASK),
    *TIME_MASKS})
# refused (-c_cap): the explicit allowlist of the exploration caps (slots, budgets, rooms, loss caps, the daily entry
# budget, the cohort's caps, the pause) and the RiskGate's reasons (risk/gate.py and the book check, engine/books.py)
REFUSED_REASONS: frozenset[str] = frozenset({
    # exploration caps and rooms (engine/exploration.py `_send`, exploration_budget, exploration_cohort)
    "global_cap", "probe_slot", "pot_slots", "arm_max_open", "learning_slots", "weekend_hold", "same_side", "arm_cap",
    "arm_runaway", "family_runaway", "arm_budget", "budget", "pot", "learning_loss_cap", "paused_dd",
    "cohort_max_open",
    "cohort_daily_entries", "cohort_hourly_entries", "cohort_loss_cap", "cohort_week_cap", "daily_entries",
    "hourly_entries", "session_entries", "thin_controls", "scalp_day_cap",
    # rl-v1 section 7c vantage caps (engine/rl_serve.py: counts in `decide`, the GBP rooms in `_send`)
    "rl_vantage_day", "rl_vantage_hour", "rl_vantage_arm_day", "rl_vantage_open", "rl_vantage_arm_loss",
    "rl_vantage_week_loss",
    # the RiskGate
    "account_class_unknown", "account_disabled", "bridge_incompatible", "calendar_unavailable", "capacity_ceiling",
    "cost_measurement_budget", "cost_measurement_hold", "cost_measurement_terminal_not_demo", "daily_cap",
    "data_quality_error", "data_recovering", "day_start_unknown", "demo_equity_floor", "demo_margin_floor",
    "drawdown_halt", "drift_system_halt", "equity_unconfirmed", "exploration_arm_cap", "exploration_arm_unregistered",
    "exploration_growth_lots", "exploration_not_demo", "exploration_terminal_not_demo", "exposure_unknown",
    "fx_conversion_unavailable", "heat_cap", "holiday_thin", "instrument_terms_missing", "invalid_state",
    "learning_probe_not_demo", "margin_level_floor", "market_closed", "max_positions", "negative_ev",
    "negative_gross_edge", "news_blackout", "owner_halt", "pilot_lot_unavailable", "pilot_record_unknown",
    "pilot_signal_only", "pilot_stop", "pilot_stop_projected", "pilot_timeframe", "pilot_trade_limit",
    "reopen_window", "rm_daily_projected", "rm_daily_stop", "rm_day_start_unknown", "rm_drawdown_halt", "rollover",
    "same_direction_cap", "server_clock_mismatch", "spread_over_stop", "spread_too_wide", "stale_data",
    "standard_account_15m", "standard_account_edge", "supervisor_halt", "target_below_cost_floor",
    "terminal_account_changed", "throttle_entry_rate", "throttle_loss_streak", "throttle_unknown", "tick_error",
    "tick_from_future", "tier2_blackout", "time_exit_ev_unsupported", "unconfirmed_order_pending", "weekly_cap",
    # the book check (engine/books.py)
    "account_notional_cap", "spread_cap_missing", "symbol_mismatch"})
REFUSED_PREFIXES: tuple[str, ...] = ("invalid:",)       # the gate's invalid:<field>
# a joined decision's class: unknown first (never guessed), then infeasible, then a real refusal
CLASS_ORDER: tuple[Klass, ...] = ("unclassified", "mask", "refused", "operational", "skip")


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


def take_propensities(d: RlDecision) -> dict[float, float]:
    """Every take size's mu(a | x) under the decision's policy: 0 for each on a fail-closed (`gate`) decision."""
    p_ts = (d.p_ts_skip, d.p_ts_f025, d.p_ts_f050, d.p_ts_f100)
    return {f: 0.0 if d.gate is not None else mu_of(f, p_ts, d.epsilon) for f in REPLAY_SIZES}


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


_NO_REWARD = Scored(reward=None, components={})          # a mask or an unclassified block: never a 0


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


_CLASSES: tuple[tuple[frozenset[str], tuple[str, ...], Klass], ...] = (
    (SKIP_REASONS, SKIP_PREFIXES, "skip"), (OPERATIONAL_REASONS, OPERATIONAL_PREFIXES, "operational"),
    (MASK_REASONS, (), "mask"), (REFUSED_REASONS, REFUSED_PREFIXES, "refused"))


def _token_class(why: str) -> Klass:
    for names, prefixes, klass in _CLASSES:
        if why in names or why.startswith(prefixes):
            return klass
    return "unclassified"


def classify(blocked_reason: str) -> Klass:
    """A blocked reason's class (module constants); a joined gate decision by its first class in CLASS_ORDER."""
    got = {_token_class(t.strip()) for t in str(blocked_reason).split(",")}
    return next(k for k in CLASS_ORDER if k in got)


def action_of(taken: bool, blocked_reason: str | None, *, arm_id: str) -> tuple[Action, tuple[str, ...]]:
    """A candidate's action and the flags naming its block: an operational block `blocked:<reason>`, a mask
    `mask:<reason>` and `arm:<arm>`, an unknown reason `blocked_unclassified` and `blocked:<reason>`."""
    if taken:
        return "taken", ()
    why = str(blocked_reason or "")
    klass = classify(why)
    if klass == "skip":
        return "skipped", ()
    if klass == "operational":
        return "skipped", (f"blocked:{why}",)
    if klass == "mask":
        return "masked", (f"mask:{why}", f"arm:{arm_id}")
    if klass == "refused":
        return "refused", ()
    return "unclassified", ("blocked_unclassified", f"blocked:{why}")


# ------------------------------------------------------------------------------------------- feasibility (R2)
LOT_CAP_MASK = "lot_cap_7c"     # the row's minimum lot above the section 7c lot


def feasibility_mask(*, stop_dist: float, d_cap: float | None, min_lot: float | None,
                     lot_cap: float | None) -> str | None:
    """Quant R2: the candidate row's deterministic infeasibility: its stop beyond the logged d_cap
    (`stop_above_cap`: the minimum-lot arithmetic at the account's risk) or the minimum lot above the section 7c lot
    (LOT_CAP_MASK); None when feasible. An unknown d_cap is never read as feasible: the caller asks only with one."""
    if d_cap is None:
        raise ValueError("feasibility needs the logged d_cap")
    if not float(stop_dist) <= float(d_cap) + 1e-9:
        return "stop_above_cap"
    if lot_cap is not None and min_lot is not None and float(min_lot) > float(lot_cap) + 1e-12:
        return LOT_CAP_MASK
    return None


Logged = tuple[float | None, float | None, float | None]


def infeasible_rows(db: Database, *, broker: str) -> set[str]:
    """The candidates of `broker` with a decided row gated `rl_gate:infeasible` (every take masked)."""
    with db.connection() as conn:
        return {str(r[0]) for r in conn.execute("SELECT candidate_id FROM rl_decisions WHERE broker = ? AND gate = ?",
                                                (broker, INFEASIBLE_GATE))}


def logged_feasibility(db: Database, *, broker: str) -> dict[str, Logged]:
    """Each candidate's (d_cap, min_lot, lot_cap) from its decisions on `broker` (the first that logged a d_cap)."""
    with db.connection() as conn:
        rows = conn.execute("SELECT candidate_id, d_cap, min_lot, lot_cap FROM rl_decisions WHERE broker = ? "
                            "ORDER BY d_cap IS NULL, decided_ns", (broker,)).fetchall()
    out: dict[str, Logged] = {}
    for cid, d_cap, min_lot, lot_cap in rows:
        out.setdefault(str(cid), (d_cap, min_lot, lot_cap))
    return out


class ArmFacts(FrozenRecord):
    """What the time and broker masks read of an arm: its id, timeframe, instrument, role and whether it is an rl-v1
    `<ARM>RL` row (its spec row; N-1a's carve-out reads `rl_policy`, prereg-amendment-2026-12-01-n1a-rl-variant-c.md)."""
    arm_id: str
    tf: str
    instrument: str
    role: str = "strategy"
    rl_policy: bool = False


def load_arm_facts() -> dict[str, ArmFacts]:
    """Every spec row's facts (config/spec_arms.yaml, then config/exploration_arms.yaml: an ARM-SPEC row wins an id
    both name, as `arms.arm_instruments`)."""
    import yaml

    from goldbot.instruments import arm_instrument
    from goldbot.research.arms import REPO_ROOT
    out: dict[str, ArmFacts] = {}
    for path in (REPO_ROOT / "config" / "spec_arms.yaml", REPO_ROOT / "config" / "exploration_arms.yaml"):
        if not path.exists():
            continue
        for r in (yaml.safe_load(path.read_text()) or {}).get("arms", []):
            if isinstance(r, dict) and "id" in r:
                out[str(r["id"])] = ArmFacts(arm_id=str(r["id"]), tf=str(r.get("timeframe", "")),
                                             instrument=arm_instrument(r.get("params") or {}),
                                             role=str(r.get("role", "strategy")),
                                             rl_policy=r.get("rl_policy") is True)
    return out


def account_clocks() -> dict[str, str]:
    """Each account's server clock (config/accounts.yaml `server_tz`, required and validated at load; NY+7 on every
    rl-v1 account). Empty when the file cannot be read (logged): every clock is then unknown, never a default."""
    from goldbot.ops.accounts import load_accounts
    try:
        return {a: acc.server_tz for a, acc in load_accounts(logins=False).items()}
    except (OSError, ValueError, KeyError) as exc:
        log.warning("accounts unreadable (%s): every server clock unknown, masks unknown (clock_unknown)",
                    type(exc).__name__)
        return {}


def time_mask(*, arm_id: str, decision_utc: pd.Timestamp, max_hold_s: int, broker: str,
              facts: ArmFacts | None, server_tz: str | None,
              account_id: str | None = None) -> tuple[str | None, bool, bool]:
    """Quant R3: (the time or broker mask the row shows, whether the arm-dependent refusals could be read, whether the
    server clock was known: None leaves the weekend and the weekend hold unread, quant G2). The
    engine's own static refusals (`entry_refusals.static_refusal`, the STATIC ones: window_0207, f1_pit, asia_5m,
    learning_icm_only) run on the decision time and broker; then the market weekend (server Friday from the cut to
    Monday) and a hold that reaches the Friday cut (`exploration.crosses_friday`), both on the account's server clock
    (`server_tz`) and the engine's cut (WEEKEND_CUT). The stand-ins carry the row's `account_id` and the arm's
    `rl_policy`, so N-1a's carve-out (`refusals_novel.rl_variant_c`) agrees with the engine (trading-safety N1); they
    are demo and probe_only because only such an account records exploration candidates (load refuses an exploration
    block elsewhere, the RiskGate `exploration_not_demo`). No account: the carve-out cannot hold."""
    from types import SimpleNamespace

    from goldbot.data.timeutil import server_wall
    from goldbot.engine import entry_refusals
    from goldbot.engine.exploration import crosses_friday
    at = pd.Timestamp(decision_utc)
    cut = WEEKEND_CUT
    if facts is not None:
        eng: Any = SimpleNamespace(cfg=SimpleNamespace(weekend_window=None, broker_name=broker, account_id=account_id,
                                                       mode="demo", probe_only=True))
        arm: Any = SimpleNamespace(arm_id=arm_id, tf=facts.tf, instrument=facts.instrument,
                                   spec=SimpleNamespace(role=facts.role, rl_policy=facts.rl_policy))
        got = entry_refusals.static_refusal(eng, arm, at)     # the sanctioned offline accessor; fails closed
        if got is not None:                                    # (a refusal that raises is refusal_error:<name>)
            return got.reason, True, server_tz is not None
    if server_tz is None:
        return None, facts is not None, False
    srv = server_wall(pd.DatetimeIndex([at]), server_tz)[0]
    h, m = (int(x) for x in cut.split(":"))
    if srv.weekday() >= 5 or (srv.weekday() == 4 and srv.hour * 60 + srv.minute >= h * 60 + m):
        return "weekend", facts is not None, True
    stub: Any = SimpleNamespace(cfg=SimpleNamespace(always_open=False, demo_weekend_flat=False, weekend_cut=cut,
                                                    server_tz=server_tz))
    if crosses_friday(stub, at, int(max_hold_s)):
        return "weekend_hold", facts is not None, True
    return None, facts is not None, True


def geometry_mask(o: Mapping[Any, Any], facts: ArmFacts | None) -> str | None:
    """Card erratum E6, from the row: its stop (`stop_below_min`) or target (`target_below_min`) distance below the
    engine's instrument floor (`entry_refusals.MIN_BRACKET_POINTS` of the instrument's point); None when both clear it
    or the arm's instrument is unknown. The broker's stops level and the box height are not on the row."""
    from goldbot.engine.entry_refusals import MIN_BRACKET_POINTS, STOP_BELOW_MIN, TARGET_BELOW_MIN
    from goldbot.instruments import point_of
    if facts is None:
        return None
    try:
        floor = MIN_BRACKET_POINTS * float(point_of(facts.instrument))
    except KeyError:
        return None
    if not float(o["stop_dist"]) >= floor - 1e-9:
        return STOP_BELOW_MIN
    target = o.get("target_dist")
    if target is not None and pd.notna(target) and not float(target) >= floor - 1e-9:
        return TARGET_BELOW_MIN
    return None


class Mask(FrozenRecord):
    """A candidate's mask verdict: `reason` (None: feasible), its flags, `contradiction` when a mask block reason is
    contradicted by the row (left unscored), and `unknown` when the row cannot be read (no server clock: quant G2; no
    replay target)."""
    reason: str | None = None
    flags: tuple[str, ...] = ()
    contradiction: bool = False
    unknown: bool = False


INFEASIBLE_GATE = "rl_gate:infeasible"    # rl-v1 slice A: a decided row on which every take was masked (card T1)


def mask_of(o: Mapping[Any, Any], logged: Mapping[str, Logged], *, facts: Mapping[str, ArmFacts],
            broker: str, clocks: Mapping[str, str] | None = None, infeasible: Collection[str] = ()) -> Mask:
    """Quant R2/R3: the row decides, whatever was decided: its time and broker mask (`time_mask`), then its stop
    against the logged d_cap and the section 7c lot (`feasibility_mask`). The block reason is the cross-check: a take
    on an infeasible row, or a mask reason the row can read and does not show, is `mask_mismatch` (the latter left
    unscored); a mask reason the row cannot read (no logged d_cap: `feasibility_unlogged`; an arm without facts:
    `arm_facts_unknown`) decides alone. A candidate in `infeasible` (its decided row gated `rl_gate:infeasible`) is a
    mask even with no d_cap logged, flagged `feasibility_unlogged` (quant, slice A sign-off)."""
    cid, arm, taken = str(o["candidate_id"]), str(o["arm_id"]), bool(o["taken"])
    tz = (clocks or {}).get(str(o.get("account_id", "")))     # the account's own server clock; never a default
    timed, readable, clocked = time_mask(arm_id=arm, decision_utc=pd.Timestamp(o["decision_utc"]),
                                         max_hold_s=int(o["max_hold_s"]), broker=broker, facts=facts.get(arm),
                                         server_tz=tz, account_id=str(o["account_id"]) if o.get("account_id")
                                         else None)
    d_cap, min_lot, lot_cap = logged.get(cid, (None, None, None))
    row = timed or geometry_mask(o, facts.get(arm)) or \
        (None if d_cap is None else feasibility_mask(stop_dist=float(o["stop_dist"]), d_cap=d_cap, min_lot=min_lot,
                                                     lot_cap=lot_cap))
    why = None if taken else str(o.get("blocked_reason") or "")
    said = why is not None and classify(why) == "mask"
    if said and why is not None and why.startswith(BROKER_REJECTED) and row is None:
        # quant ruling on e20fadcf: the broker said the action did not exist, which the pre-send refusals should have
        # caught: a mask flagged mask_mismatch (alerted by `score`), with no replay target
        return Mask(reason=why, flags=(f"mask:{why}", f"arm:{arm}", "mask_mismatch"))
    if row is not None:
        extra = ("mask_mismatch",) if taken else ()
        return Mask(reason=row, flags=(f"mask:{row}", f"arm:{arm}", *extra))
    if cid in infeasible and d_cap is None:
        extra = ("mask_mismatch",) if taken else ()
        return Mask(reason=INFEASIBLE_GATE, flags=(f"mask:{INFEASIBLE_GATE}", f"arm:{arm}", "feasibility_unlogged",
                                                   *extra))
    if not clocked:
        return Mask(unknown=True, flags=("clock_unknown", *((f"blocked:{why}",) if said else ())))
    if not said:
        return Mask()
    assert why is not None
    if why in GEOMETRY_MASKS:       # the row cleared the floor: the box height or the broker's stops level decided it
        return Mask(reason=why, flags=(f"mask:{why}", f"arm:{arm}", "geometry_unlogged"))
    unread = "feasibility_unlogged" if why not in TIME_MASKS and d_cap is None else \
        "arm_facts_unknown" if why in TIME_MASKS and why != "weekend" and not readable else None
    if unread is None:
        return Mask(flags=("mask_mismatch", f"blocked:{why}"), contradiction=True)
    return Mask(reason=why, flags=(f"mask:{why}", f"arm:{arm}", unread))


# ------------------------------------------------------------------------------------------- a ledger row's reward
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
          swap_spec: SwapSpec | None = None, variant_id: str | None = None,
          arm_facts: Mapping[str, ArmFacts] | None = None, clocks: Mapping[str, str] | None = None) -> int:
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
    days: dict[pd.Timestamp, list[tuple[Mapping[Any, Any], ExplorationRecord, FillNet]]] = {}
    rl_f = served_takes(db, broker=broker, variant_id=variant_id) if variant_id else {}
    rows: list[PolicyReward] = []
    logged = logged_feasibility(db, broker=broker)
    infeasible = infeasible_rows(db, broker=broker)
    facts = load_arm_facts() if arm_facts is None else arm_facts
    clock = account_clocks() if clocks is None else clocks
    masks: dict[str, Mask] = {}
    for o in obs.to_dict("records"):
        cid, account = str(o["candidate_id"]), str(o["account_id"])
        masks[cid] = mk = mask_of(o, logged, facts=facts, broker=broker, clocks=clock, infeasible=infeasible)
        action, flags = action_of(bool(o["taken"]), o.get("blocked_reason"), arm_id=str(o["arm_id"]))
        if action != "taken":
            action, flags = ("masked", mk.flags) if mk.reason is not None else \
                ("unclassified", mk.flags) if mk.contradiction else \
                (action, (*flags, *mk.flags)) if mk.unknown else (action, flags)
        if action == "taken":
            if account not in ledgers:
                ledgers[account] = _ledger(db, account)
            rec = ledgers[account].get(cid)
            if rec is None or rec.exit_utc is None:
                continue                                        # still open, or never filled: not scored yet
            fn = label_fill_r_v2(rec, side=int(o["side"]), stop_dist=float(o["stop_dist"]), swap_spec=swap_spec,
                                 server_tz=clock.get(account))
            if cid in rl_f:                                     # the variant's RL row: on its day's path
                days.setdefault(risk_day(pd.DatetimeIndex([rec.exit_utc]))[0], []).append((o, rec, fn))
            elif cid not in done:
                s = trade_reward(rec, fn, penalties=pen, size_f=ON_POLICY_F, drawdown_r=0.0)
                rows.append(_row(o, broker, variant_id, "taken", _with_lots(s, rec),
                                 (*s.flags, "no_rl_path", *mk.flags), _counterfactual(o),
                                 swap_missing="swap_missing" in s.flags))
            continue
        if cid in done:
            continue
        cf = _counterfactual(o)
        if cf is None and now - pd.Timestamp(o["decision_utc"]) < LABEL_WAIT:
            continue
        s = {"skipped": skipped_reward(), "refused": refused_reward(pen)}.get(action, _NO_REWARD)
        rows.append(_row(o, broker, variant_id, action, s, (*s.flags, *flags), cf, swap_missing=False))
    for day, members in days.items():
        if now < pd.Timestamp(day, tz="UTC") + pd.Timedelta(days=1) + DAY_SETTLE:
            continue                                            # the day's path is not complete yet
        members.sort(key=lambda m: (m[1].exit_utc, m[1].client_order_id))
        steps = [(m[1].client_order_id, path_r(m[1], m[2], size_f=rl_f[m[1].client_order_id])) for m in members]
        known = None if any(v is None for _, v in steps) else \
            day_drawdown_shares([(k, float(v)) for k, v in steps if v is not None])
        for row, rec, fn in members:
            cid = rec.client_order_id
            if cid in done:
                continue
            s = trade_reward(rec, fn, penalties=pen, size_f=rl_f[cid],
                             drawdown_r=None if known is None else known[cid])
            rows.append(_row(row, broker, variant_id, "taken", _with_lots(s, rec), (*s.flags, *masks[cid].flags),
                             _counterfactual(row), swap_missing="swap_missing" in s.flags, size_f=rl_f[cid]))
    written = sum(record_reward(db, r) for r in rows)
    if written:
        log.info("rl reward %s: %d rows written for broker %s", REWARD_VERSION, written, broker)
    _alert_broker_rejects(rows, db, broker)
    warn_geometry_unlogged(db, broker=broker, arm_facts=facts, clocks=clock)
    return written


def reject_shares(db: Database, *, broker: str) -> dict[tuple[str, str], tuple[int, int, float]]:
    """Quant ruling on e20fadcf: the reject share per (account, arm) of `broker`: (definite broker rejects, sends,
    rejects / sends), a send being a taken candidate, a definite reject or an ambiguous send settled as no trade."""
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT account_id, arm_id, SUM(blocked_reason LIKE ?), COUNT(*) FROM exploration_obs WHERE broker = ? "
            "AND (taken = 1 OR blocked_reason LIKE ? OR blocked_reason = ?) GROUP BY account_id, arm_id",
            (BROKER_REJECTED + "%", broker, BROKER_REJECTED + "%", BROKER_NO_FILL)).fetchall()
    return {(str(a), str(m)): (int(r), int(n), int(r) / int(n)) for a, m, r, n in rows if n}


# quant condition on #588: WARN when more than 5 % of a cell's candidates are masked by a geometry refusal the row
# cannot show (`geometry_unlogged`: box height and the broker's stops level are not on the candidate). Until the
# exploration_obs migration logs both (BACKLOG obs-geometry-columns, before the first OPE statistic), such a mask rests
# on the block reason alone, and a large share of them is a share of the action space the replay cannot verify
GEOMETRY_UNLOGGED_WARN_SHARE = 0.05


def geometry_unlogged_shares(db: Database, *, broker: str, arm_facts: Mapping[str, ArmFacts] | None = None,
                             clocks: Mapping[str, str] | None = None) -> dict[tuple[str, str], tuple[int, int, float]]:
    """The `geometry_unlogged` share per (account, arm) of `broker`, beside `reject_shares`: (candidates `mask_of`
    flags geometry_unlogged, candidates, share), over every candidate of the cell `score` would read (its logged
    feasibility and `rl_gate:infeasible` rows, the arm facts and server clocks)."""
    obs = read_obs(db, broker=broker, replay_version=REPLAY_V2)
    if obs.empty:
        return {}
    logged = logged_feasibility(db, broker=broker)
    infeasible = infeasible_rows(db, broker=broker)
    facts = load_arm_facts() if arm_facts is None else arm_facts
    clock = account_clocks() if clocks is None else clocks
    seen: dict[tuple[str, str], list[int]] = {}
    for o in obs.to_dict("records"):
        mk = mask_of(o, logged, facts=facts, broker=broker, clocks=clock, infeasible=infeasible)
        cell = seen.setdefault((str(o["account_id"]), str(o["arm_id"])), [0, 0])
        cell[0] += int("geometry_unlogged" in mk.flags)
        cell[1] += 1
    return {k: (u, n, u / n) for k, (u, n) in sorted(seen.items())}


def warn_geometry_unlogged(db: Database, *, broker: str, arm_facts: Mapping[str, ArmFacts] | None = None,
                           clocks: Mapping[str, str] | None = None) -> dict[str, str]:
    """The cells of `broker` whose geometry_unlogged share exceeds GEOMETRY_UNLOGGED_WARN_SHARE ("account/arm" ->
    "flagged/candidates"), logged as one WARNING; {} when none. Reporting only: never raises (an unreadable store is
    logged and returns {})."""
    try:
        shares = geometry_unlogged_shares(db, broker=broker, arm_facts=arm_facts, clocks=clocks)
    except Exception as exc:                 # noqa: BLE001 - the report never stops the scoring
        log.warning("geometry_unlogged shares of %s unreadable (%s)", broker, type(exc).__name__)
        return {}
    over = {f"{a}/{m}": f"{u}/{n}" for (a, m), (u, n, s) in shares.items() if s > GEOMETRY_UNLOGGED_WARN_SHARE}
    if over:
        log.warning("rl reward %s: geometry_unlogged above %.0f%% of a cell's candidates on %s (masked on the block "
                    "reason alone: box height and stops level are not logged): %s", REWARD_VERSION,
                    100 * GEOMETRY_UNLOGGED_WARN_SHARE, broker, over)
    return over


def _alert_broker_rejects(rows: Sequence[PolicyReward], db: Database, broker: str) -> None:
    """The alert on a masked broker reject (mask_mismatch: the pre-send refusals should make them rare), with the
    reject share of each (account, arm) that has one. Reporting only: never raises."""
    hits = sum(1 for r in rows if r.action == "masked" and any(f.startswith("mask:" + BROKER_REJECTED) for f in r.flags))
    if not hits:
        return
    try:
        shares = {k: v for k, v in reject_shares(db, broker=broker).items() if v[0]}
    except Exception as exc:                 # noqa: BLE001 - the alert never stops the scoring
        shares = {}
        log.warning("reject shares of %s unreadable (%s)", broker, type(exc).__name__)
    log.warning("rl reward %s: %d broker rejects masked on %s (mask_mismatch: the pre-send refusals missed them); "
                "reject share by (account, arm): %s", REWARD_VERSION, hits, broker,
                {f"{a}/{m}": f"{r}/{n}" for (a, m), (r, n, _) in sorted(shares.items())})


def served_takes(db: Database, *, broker: str, variant_id: str) -> dict[str, float]:
    """The takes `variant_id` served on `broker` (its `<ARM>RL` rows): candidate id -> the intended f_a."""
    with db.connection() as conn:
        return {str(c): float(f) for c, f in conn.execute(
            "SELECT candidate_id, f_a FROM rl_decisions WHERE broker = ? AND variant_id = ? AND action = 'take' AND "
            "served = 1", (broker, variant_id))}


def _with_lots(s: Scored, rec: ExplorationRecord) -> Scored:
    """`s` with the realised lot in its components (quant R5: the reward is at the intended f, the lot is logged)."""
    return s.model_copy(update={"components": {**s.components, "realised_lots": float(rec.lots)}})


def _counterfactual(o: Mapping[Any, Any]) -> float | None:
    v = o.get("label_sim_r")
    return None if v is None or pd.isna(v) else _finite(float(v))


def _row(o: Mapping[Any, Any], broker: str, variant_id: str | None, action: Action, s: Scored,
         flags: Sequence[str], cf: float | None, *, swap_missing: bool, size_f: float = ON_POLICY_F) -> PolicyReward:
    return PolicyReward(candidate_id=str(o["candidate_id"]), account_id=str(o["account_id"]), broker=broker,
                        variant_id=variant_id, action=action, reward=s.reward, components=s.components,
                        counterfactual=cf, counterfactual_version=REPLAY_V2 if cf is not None else None,
                        swap_missing=swap_missing, size_f=size_f,
                        flags=(*flags, *(() if cf is not None else ("counterfactual_unresolved",))),
                        decision_ns=int(pd.Timestamp(o["decision_utc"]).value))


# ------------------------------------------------------------------------------------------- replay targets (H3(c))
_TARGET_COLS = ("candidate_id", "event_key", "reward_version", "variant_id", "account_id", "broker", "size_f", "target", "net_r",
                "overshoot_r", "drawdown_r", "components", "risk_day", "label_exit_ns", "decision_ns", "written_ns")


def _replay_legs(db: Database, ids: Sequence[str]) -> dict[str, tuple[float, float, str]]:
    """(entry price, exit price, barrier) of each candidate's r2 replay."""
    out: dict[str, tuple[float, float, str]] = {}
    with db.connection() as conn:
        for k in range(0, len(ids), 500):
            chunk = list(ids[k:k + 500])
            out.update({str(r[0]): (float(r[1]), float(r[2]), str(r[3])) for r in conn.execute(
                "SELECT candidate_id, entry_price, exit_price, barrier FROM exploration_replay WHERE replay_version = "
                f"? AND candidate_id IN ({', '.join('?' * len(chunk))})", (REPLAY_V2, *chunk))})
    return out


def variant_events(db: Database, *, broker: str, variant_id: str) -> tuple[dict[str, Mapping[str, Any]], str | None]:
    """Quant F1: the variant's one decision per event on `broker` (event key -> its row) and the account it serves on
    there (an account with a `served` decision; None while it serves nowhere). The serving account's row wins an
    event, else the lowest account id's."""
    with db.connection() as conn:
        conn.row_factory = _dict_row
        rows = conn.execute("SELECT * FROM rl_decisions WHERE broker = ? AND variant_id = ? ORDER BY account_id",
                            (broker, variant_id)).fetchall()
    serving = min((str(r["account_id"]) for r in rows if r["served"]), default=None)
    out: dict[str, Mapping[str, Any]] = {}
    for r in rows:                                   # lowest account first: a later row replaces it only if serving
        k = str(r["event_key"])
        if k not in out or (str(r["account_id"]) == serving and str(out[k]["account_id"]) != serving):
            out[k] = r
    return out, serving


def _dict_row(cursor: Any, row: tuple[Any, ...]) -> dict[str, Any]:
    return {d[0]: v for d, v in zip(cursor.description, row, strict=True)}


def obs_event(o: Mapping[Any, Any], broker: str) -> str:
    """A candidate row's event key (its arm is the base arm of its family; `decision_utc` is its decision close)."""
    return event_key(broker, str(o["arm_id"]), pd.Timestamp(o["decision_utc"]), int(o["side"]))


def replay_drawdown_r(path: Sequence[tuple[pd.Timestamp, str, float]], candidate: tuple[pd.Timestamp, str, float]
                      ) -> float:
    """Quant R1: candidate i's share of the drawdown beyond 1 R of P_v(day) u {i at f}. `path` holds the variant's
    resolved takes of i's day as (label exit, event key, f_logged x r2 net); `candidate` is i's own (exit, event key,
    f x r2 net), which replaces i's logged take when its event is on the path."""
    steps = sorted([p for p in path if p[1] != candidate[1]] + [candidate], key=lambda p: (p[0], p[1]))
    return day_drawdown_shares([(k, v) for _, k, v in steps])[candidate[1]]


def day_settled(start: pd.Timestamp, now: pd.Timestamp,
                open_takes: Sequence[tuple[pd.Timestamp, pd.Timestamp]]) -> bool:
    """Quant R4: the UTC risk day from `start` has settled at `now`: (a) it ended DAY_SETTLE ago and no unresolved
    take (decision, latest exit + DAY_SETTLE) can still exit on it, or (b) it ended LABEL_WAIT ago."""
    end = start + pd.Timedelta(days=1)
    if now >= end + LABEL_WAIT:
        return True
    return now >= end + DAY_SETTLE and not any(dec < end and last >= start for dec, last in open_takes)


def score_replay(db: Database, *, broker: str, variant_id: str, now: pd.Timestamp,
                 penalties: Penalties | None = None, arms: Collection[str] | None = None,
                 arm_facts: Mapping[str, ArmFacts] | None = None, clocks: Mapping[str, str] | None = None,
                 decided_from: pd.Timestamp | None = None) -> int:
    """Append the replay targets of `variant_id` on `broker` (module docstring): one per event of its arms (`arms`,
    every arm when None) and size, once the event's UTC risk day has settled; returns the rows written. An (event,
    size) already written for this version and variant is left as it stands. Refuses a missing variant: a target's
    drawdown is the variant's own. `decided_from` (quant HIGH 3 on slice A): only events decided at or after it (the
    variant's activation on the broker) get a target; a target is permanent, so none is written before activation."""
    if not variant_id:
        raise ValueError("score_replay needs the variant whose path the drawdown is measured on")
    pen = penalties or Penalties()
    every = read_obs(db, broker=broker, replay_version=REPLAY_V2)
    if every.empty:
        return 0
    decided, serving = variant_events(db, broker=broker, variant_id=variant_id)
    # one candidate row per event: the serving account's, else the lowest account id's
    chosen: dict[str, Mapping[Any, Any]] = {}
    for cand in sorted(every.to_dict("records"), key=lambda r: str(r["account_id"])):
        k = obs_event(cand, broker)
        if k not in chosen or (str(cand["account_id"]) == serving and str(chosen[k]["account_id"]) != serving):
            chosen[k] = cand
    resolved = {k: o for k, o in chosen.items() if pd.notna(o["label_sim_r"]) and pd.notna(o["label_exit_utc"])}
    if decided_from is not None:
        resolved = {k: o for k, o in resolved.items() if pd.Timestamp(o["decision_utc"]) >= pd.Timestamp(decided_from)}
    legs = _replay_legs(db, [str(o["candidate_id"]) for o in resolved.values()])
    with db.connection() as conn:
        done = {(str(r[0]), float(r[1])) for r in conn.execute(
            "SELECT event_key, size_f FROM policy_replay_targets WHERE broker = ? AND reward_version = ? AND "
            "variant_id = ?", (broker, REWARD_VERSION, variant_id))}
    takes = {k: float(r["f_a"]) for k, r in decided.items()
             if r["action"] == "take" and (arms is None or str(r["base_arm_id"]) in arms)}
    # P_v by UTC risk day of the label exit: (exit, event, f_logged x net) of each resolved take
    by_day: dict[pd.Timestamp, list[tuple[pd.Timestamp, str, float]]] = {}
    for k, f_logged in takes.items():
        if (m := resolved.get(k)) is not None:
            at = pd.Timestamp(m["label_exit_utc"])
            by_day.setdefault(risk_day(pd.DatetimeIndex([at]))[0], []).append(
                (at, k, f_logged * float(m["label_sim_r"])))
    # the variant's takes without a resolved label: (decision, the latest exit its hold allows)
    open_takes = [(pd.Timestamp(o["decision_utc"]),
                   pd.Timestamp(o["decision_utc"]) + pd.Timedelta(seconds=int(o["max_hold_s"])) + DAY_SETTLE)
                  for k, o in chosen.items() if k in takes and k not in resolved]
    # the event's feasibility is the d_cap the variant's chosen decision logged (quant F1)
    logged: dict[str, Logged] = {str(resolved[k]["candidate_id"]): (r["d_cap"], r["min_lot"], r["lot_cap"])
                                 for k, r in decided.items() if k in resolved}
    infeasible = {str(resolved[k]["candidate_id"]) for k, r in decided.items()
                  if k in resolved and r.get("gate") == INFEASIBLE_GATE}
    facts = load_arm_facts() if arm_facts is None else arm_facts
    clock = account_clocks() if clocks is None else clocks
    settled: dict[pd.Timestamp, bool] = {}
    rows: list[tuple[Any, ...]] = []
    for k, o in resolved.items():
        cid = str(o["candidate_id"])
        if cid not in legs or (arms is not None and str(o["arm_id"]) not in arms):
            continue
        mk = mask_of(o, logged, facts=facts, broker=broker, clocks=clock, infeasible=infeasible)
        if mk.reason is not None or mk.unknown:
            continue                                            # masked (the action did not exist) or unreadable
        at = pd.Timestamp(o["label_exit_utc"])
        day = risk_day(pd.DatetimeIndex([at]))[0]
        if day not in settled:
            settled[day] = day_settled(pd.Timestamp(day, tz="UTC"), now, open_takes)
        if not settled[day]:
            continue                                            # a path member may still exit on the day
        entry, exit_, barrier = legs[cid]
        over = overshoot_r(int(o["side"]) * (exit_ - entry) / float(o["stop_dist"])) if barrier == "stop" else 0.0
        net = float(o["label_sim_r"])
        for f in REPLAY_SIZES:
            if (k, f) in done:
                continue
            dd = replay_drawdown_r(by_day.get(day, []), (at, k, f * net))
            z = f * net - pen.overshoot * f * over - pen.drawdown * dd
            comp = {"lambda_os": pen.overshoot, "lambda_dd": pen.drawdown,
                    "path_takes": float(len(by_day.get(day, [])))}
            rows.append((cid, k, REWARD_VERSION, variant_id, str(o["account_id"]), broker, f, z, net, over, dd,
                         json.dumps(comp, sort_keys=True), str(pd.Timestamp(day).date()), int(at.value),
                         int(pd.Timestamp(o["decision_utc"]).value), now_ns()))
    if not rows:
        return 0
    with db.write() as conn:
        written = sum(conn.execute(f"INSERT OR IGNORE INTO policy_replay_targets ({', '.join(_TARGET_COLS)}) "
                                   f"VALUES ({', '.join('?' * len(_TARGET_COLS))})", r).rowcount for r in rows)
    log.info("rl replay targets %s: %d rows written for broker %s variant %s", REWARD_VERSION, written, broker,
             variant_id)
    return written


# ------------------------------------------------------------------------------------------- the fill check (§6.2)
FILL_CHECK_MIN_EVENTS = 100     # card section 6.2 (quant M4): "on >= 100 RL fills of that broker", counted in events
FILL_CHECK_FLOOR_R = -0.05      # ... "the 90 % CI lower bound of the mean gap (label_fill_r_v2 - r2) > -0.05 R"
Z_90 = 1.6448536269514722       # the two-sided 90 % interval's lower bound


class FillCheck(FrozenRecord):
    """One broker's §6.2 fill check over its RL fills (prereg-2026-11-30-rl-v1.md section 6.2, quant M4, as amended
    2026-12-01: prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md section 3, quant C1 (a) and C2). `status`:
    `pass` / `fail` on >= FILL_CHECK_MIN_EVENTS distinct events; below that `snips_needed` (PASS then also needs the
    SNIPS read on fills); `empty` with no readable fill."""
    broker: str
    n_fills: int                    # every readable RL fill, each account's (none dropped by account)
    n_events: int                   # distinct event keys among them: what the threshold counts
    n_unreadable: int = 0           # RL fills with no readable net R: left out of the gap, counted here
    mean_gap_r: float | None = None
    se_r: float | None = None       # clustered by event key
    lower_90: float | None = None
    status: Literal["pass", "fail", "snips_needed", "empty"]


def fill_check(fills: pd.DataFrame, *, broker: str) -> FillCheck:
    """The §6.2 fill check on `fills` (one row per RL fill: `event_key`, `gap_r` = label_fill_r_v2 - r2; NaN gap:
    unreadable). Quant C1 (a) / C2 of 2026-12-01: every fill keeps its row (one icm event served by A on icm-probe and
    B on icm-demo is two fills), the count threshold counts DISTINCT event keys, and the standard error is clustered by
    event key (CR1: G/(G-1) x sum over events of (sum of the event's residuals)^2 / n^2), so two accounts' fills of one
    signal are never read as two independent observations."""
    gap = pd.to_numeric(fills["gap_r"], errors="coerce") if len(fills) else pd.Series(dtype=float)
    ok = fills[gap.notna().to_numpy()] if len(fills) else fills
    unreadable = int(len(fills) - len(ok))
    if ok.empty:
        return FillCheck(broker=broker, n_fills=0, n_events=0, n_unreadable=unreadable, status="empty")
    x = pd.to_numeric(ok["gap_r"]).to_numpy(dtype=float)
    keys = ok["event_key"].astype(str).to_numpy()
    n, mean = len(x), float(x.mean())
    sums = pd.Series(x - mean).groupby(keys).sum().to_numpy(dtype=float)
    g = len(sums)
    se = math.sqrt(g / (g - 1) * float((sums ** 2).sum())) / n if g > 1 else None
    lower = mean - Z_90 * se if se is not None else None
    status: Literal["pass", "fail", "snips_needed", "empty"] = "snips_needed"
    if g >= FILL_CHECK_MIN_EVENTS and lower is not None:
        status = "pass" if lower > FILL_CHECK_FLOOR_R else "fail"
    return FillCheck(broker=broker, n_fills=n, n_events=g, n_unreadable=unreadable, mean_gap_r=mean, se_r=se,
                     lower_90=lower, status=status)


def rl_fill_gaps(db: Database, *, broker: str, reward_version: str = REWARD_VERSION) -> pd.DataFrame:
    """The broker's RL fills for the fill check: every taken `policy_rewards` row a variant served as an `<ARM>RL`
    take (`rl_decisions` served = 1, action take), each account's, with its event key (the decision log's) and its gap
    = net R (`components.net_r`, label_fill_r_v2) - its r2 counterfactual (NaN when either is unknown)."""
    with db.connection() as conn:
        got = conn.execute(
            "SELECT p.candidate_id, p.account_id, p.components, p.counterfactual, d.event_key FROM policy_rewards p "
            "JOIN (SELECT DISTINCT candidate_id, event_key FROM rl_decisions WHERE broker = ? AND served = 1 AND "
            "action = 'take') d ON d.candidate_id = p.candidate_id WHERE p.broker = ? AND p.reward_version = ? AND "
            "p.action = 'taken' ORDER BY p.decision_ns, p.candidate_id", (broker, broker, reward_version)).fetchall()
    rows = []
    for cid, account, comp, cf, key in got:
        net = json.loads(comp).get("net_r")
        gap = float(net) - float(cf) if net is not None and cf is not None else math.nan
        rows.append({"candidate_id": str(cid), "account_id": str(account), "event_key": str(key), "gap_r": gap})
    return pd.DataFrame(rows, columns=["candidate_id", "account_id", "event_key", "gap_r"])


def read_replay_targets(db: Database, *, broker: str, variant_id: str,
                        reward_version: str = REWARD_VERSION) -> pd.DataFrame:
    """One broker's replay targets of one version and variant (the trainer's only input), in decision order."""
    with db.connection() as conn:
        return pd.read_sql_query(
            "SELECT * FROM policy_replay_targets WHERE broker = ? AND reward_version = ? AND variant_id = ? "
            "ORDER BY decision_ns, candidate_id, size_f", conn, params=(broker, reward_version, variant_id))
