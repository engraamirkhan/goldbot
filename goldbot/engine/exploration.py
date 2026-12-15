"""Exploration arms: minimum-lot demo entries that trade a simple rule to MEASURE its edge on the broker (plan
2026-10-25, lane L2; the RiskGate's purpose `exploration`, lane L1).

The plan's rules, as built here:

* An arm (`Arm`) is a frozen ARM-SPEC rule (config/exploration_arms.yaml, hash-checked; `research.arm_rules`) as an
  account registers it (style, control share, per-trade cap: `config_for`). Each candidate carries the rule's own
  stop, target and hold. "Every signal is sent at the minimum lot with its own stop, hold and target", or refused and
  journalled; never resized, never with a tightened stop.
* When: arms on 15m and above decide at the engine's bar closes (`step`), after the engine's own decisions, so the
  live agents' decisions are the same with exploration on. Arms on 1m and 5m decide on the engine's pass (`on_pass`)
  "reading only already-complete minutes (bars_1m + ticks_to_1m(eng.ticks) at close + 1.5 s)": a minute joins once
  its close is GRACE_S behind the clock; with broker bars on, a minute's fetched broker bar replaces its sampled one
  and the minute just closed waits for its bar as a decision close does (`_minutes`). Nothing here writes `bars_1m`,
  `ticks` or `_closed_through`.
* Sending: at most PER_PASS orders a pass, "FIFO with fair rotation across arms" (`_order`); a signal older than its
  staleness (10 s on 1m, 30 s on 5m, 60 s on 15m and above) is dropped and journalled `exploration_stale`. Each order
  goes through the cost probe's order core (`cost_probe._place`: `RiskGate.check`, the only path to an order, then
  `Engine._execute`), on an Intent of purpose `exploration` carrying its `arm_id`, so the gate's fence applies (demo
  probe_only account, demo terminal, the minimum lot, a registered arm, the arm's per-trade cap).
* Caps the engine enforces (the gate does not; trading-safety review of L1, 2026-10-25):
  - global: open exploration positions at most min(`max_open_total`, floor(CAP_SHARE x min(notional cap, margin
    cap))), read live: the notional cap is NOTIONAL_X x equity / the minimum lot's notional, the margin cap the number
    of minimum lots that keep the margin level at MARGIN_LEVEL (300%) on the larger of the broker's margin and 1:20;
  - the exploration budget: `budget_share` x the day's loss limit, against today's realised exploration loss + the open
    exploration positions' loss at their stops + the new entry's (as the cost probe's `budget_refusal`);
  - each arm's day: its share of that budget (`weights`: the research weights when lane L3's reader is there, equal
    shares until then), never above the arm's own ceiling `daily_gbp`;
  - each arm's trade: the loss at the stop PLUS the measured round trip (spread, slippage, commission: the engine's
    `_cost_atr`) within the arm's per-trade cap (`RiskLimits.exploration_arms`), which the gate checks on the loss at
    the stop alone (trading-safety LOW, 2026-10-25);
  - `max_open` positions of one arm;
  - the account's daily entry budget (`exploration.daily`, owner decision 2026-10-30: demo 150-250 fills a day in
    total): fills a day, an hour and a session (sub-budgets), paired controls admitted per pair by matched-time thinning, unpaired per-instrument controls
    capped and stopped at their cost cell's 30 fills (`exploration_budget`; prereg-amendment-2026-11-06-control-
    thinning.md).
  An unknown figure (equity, the conversion, a position's stop loss, the ledger) refuses: fail closed.
* Engine-level entry refusals (prereg-amendment-2026-11-07-kill-only.md, `entry_refusals`): "applied after the arm's
  rule has produced the signal and before any room, slot or cap check", in `_send` only (gold 02:00-07:00 UTC
  `window_0207`, the F-1 pit window `f1_pit`); fail closed (`refusal_error:<name>`); each refused signal is recorded
  blocked through `candidate`, the shadow log. Exits, `_pyramid`'s stop moves and the Friday rule never call it.
* Exits are never gated: the engine's server stop and target, its stop check, the Friday cut and the kill switch act
  on exploration positions as on any of this engine's magic range (`Engine._own`). A 1m/5m arm's hold is judged on the
  host clock on every pass with or without a quote (`exits`, from `Engine._retry_closes`), halted or not; a 15m+ arm's
  is the engine's time barrier. A position whose arm is unknown (no longer configured) is closed at once.
* H-80 (prereg-exits-adaptive-2026-10-26.md): a BXR position (`box_next`, exit `runner`) has its stop trailed at
  each of its bar closes by the history walk on the same bars (`trail`: break-even at +1 R, then 2.5 ATR behind the
  best price), through the engine's own stop move, only ever tighter; its virtual twins BXT/BXF (`TwinRecord`, aux
  `exploration_twins`) are scored on its fill's 1m path and never place an order.
* XC15 on a netting host (arms 8.9/8.13): while KA15 is open its signal waits (`defer`) and enters at the next 15m
  close KA15 is not open (`release_shifted`), recorded `shifted` with its decision close (excluded from pairing).
* Retired arms (daily learning-ops review, goldbot/research/daily_review.py): an arm retired at its pre-registered
  stop (config/arm_stops.yaml: H-61, a family's, or H-81's cost stop) (aux.db `exploration_arm_status`, this host's broker) is read once a minute (`refresh_retired`); from then
  on it queues no signal and its waiting signals are recorded blocked `arm_retired`. It stays configured, so its open
  positions keep their stop, target, hold and every exit (never closed as an orphan). An unreadable table keeps the
  arms already known retired (a retirement is never undone by a read error); until the first read after a start
  succeeds no exploration entry is sent (its signals are recorded blocked `arm_status_unread`; trading-safety
  2026-10-26: a restart must not trade an arm it cannot know is not retired). Exits are never affected. An arm whose
  frozen spec row records a retirement (`retired_day`/`retired_rule`, e.g. A2 readability 2026-10-30) is retired the
  same way from the start (`spec_retired`, journalled `exploration_arm_retired` with its rule), on every account.
  BACKLOG 187: once a reconciliation's broker read finds such an arm flat (no position, no order in flight, no
  signal waiting) it is de-registered (`exploration_deregister`: no signal or bar work, journalled once
  `exploration_arm_deregistered`); it stays known to the exits and adoption, so nothing is ever closed as an orphan.
* Qualification before demo (owner rule 2026-10-30, ADR 0061: "every strategy should have been back tested and
  qualified before it is tested and learn from live trades that are taken on demo accounts"): a strategy arm without a
  passing `qualification` on its row (a screen AND a confirm, verdict pass, measured costs) is refused the same way,
  from the start, on every account (`entry_refused`: the loader's stamp, then the row read again here; journalled
  `exploration_arm_unqualified` with the reason). The random controls and the cost arms (`role` control/cost) run.
  A cost arm (F1A, G1A) runs only until its prereg cost read has its admissible fills (200, 100; quant ruling
  2026-10-30), counted once a minute in this host's ledger (`refresh_cost_reads`); then it and its paired control are
  refused the same way (journalled `exploration_arm_cost_read_complete`, "cost read complete, qualify first"). An
  unreadable count keeps them running and warns (`exploration_cost_read_unread`, once until a read succeeds).
  A control whose registered read counts stop exits (`research.arms.STOP_EXIT_READS`: S0R, "Read once at n = 100
  stop exits", arms-2026-10-25.md section 4) is exempt from control thinning (propensity 1) and stops the same way at
  that count (amendment 2026-11-15, `exploration_arm_cost_read_complete` with `stop_exits`).
* Replay-only controls (docs/research/prereg-amendment-2026-11-15-replay-only-controls.md: "an unpaired gold random
  control is replay_only"; the row's `control_mode`): every candidate is recorded (`candidate`, blocked
  `replay_only`, mu 0) and labelled by the r2 replay like any other; `_send` refuses it before any check, so it never
  reaches the budget, the RiskGate, an order intent or the order core. Since amendment 2026-11-24
  (docs/research/prereg-amendment-2026-11-24-replay-only-retired-arms.md: "a retired or no-evidence gold arm of any
  role may record replay_only") a replay-only arm's candidates are recorded at its signal (`_signal`), never queued;
  a retired, unqualified or otherwise refused arm with the mode (`Exploration.recording`) keeps its rule running for
  that record only (not when hash-refused, invalid or dark), is never dormant nor de-registered, and its records are
  capped at REPLAY_RETIRED_DAILY_CAP a UTC day per book (journalled `exploration_replay_cap` once a day).
* Refused for good (SRE diagnosis 2026-11-09, fixes 3 and 4b; `terminal_refusal`): an arm in `retired` (`arm_retired`)
  or an unpaired per-instrument control whose cost cell is complete (`thin_cell_complete`) can take no new entry
  again. A stale signal of such an arm is recorded with that refusal, never `exploration_stale`, so the stale count is
  the entries staleness really cost. A 1m/5m arm refused for good is `dormant` (`refresh_dormant`, once a minute;
  journalled `exploration_arm_dormant` once): `_minutes` reads no minute for it and `due` never runs its book early
  for it. Entries only: its book's exits, reconciliation and position reads run every pass, its open positions keep
  every exit.
* Identity: magic_base + 95 (`goldbot.engine.magic`), order id and MT5 comment `ex<arm5>-<epoch10>-<h8>` (27 chars,
  inside MT5's 29). After a restart a position is adopted by its order row or its comment and its hold resumes from
  the broker's open time.
* Pyramid adds (growth sprint 2026-11-01 section 3; `exploration_pyramid`): an arm registered with `adds` adds a
  unit at each +1 R from its first unit's entry, each through `_send` and the RiskGate like any signal, the earlier
  stops moved first so the group never loses more than one unit at its stops; an add carries `group_id`.
* The record: one `ExplorationRecord` per order in aux.db `exploration_trades`, never closed_trades.jsonl. A close for
  any reason but the arm's own stop, target or hold (the Friday cut, a kill switch, a moved stop, a manual close) is
  `censored`: the label did not run to its own barrier.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import math
import re
import time
from collections import deque
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, cast

import numpy as np
import pandas as pd
import yaml
from pydantic import Field, ValidationError, model_validator

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.config import tf_seconds
from goldbot.data.resample import resample_bars, ticks_to_1m
from goldbot.data.timeutil import epoch_ns
from goldbot.db import Database, RecordRepo
from goldbot.engine import (
    arm_snapshot,
    auto_entry,
    cost_probe,
    entry_refusals,
    exit_policy,
    geo_serve,
    long_bars,
    order_send,
    rl_serve,
    shadow_scoring,
    weekend_lane,
)
from goldbot.engine.cost_record import version as cost_version_of
from goldbot.engine.long_bars import LONG_TFS, LongHistory, is_bar_close
from goldbot.engine.store import Resolution
from goldbot.instruments import GOLD, arm_instrument, contract_size
from goldbot.labels.triple_barrier import BarrierSpec, SwapSpec
from goldbot.ops.accounts import DailyEntries, LearningCohort
from goldbot.research.arms import (
    COST_ARMS,
    COST_CONTROLS,
    COST_READ_DONE,
    LEARNING_RULE,
    OWNER_EXPERIMENT_RULE,
    SPEC_RULE,
    SPEC_RULES,
    STOP_EXIT_READ_DONE,
    STOP_EXIT_READS,
    arm_hash,
    dedicated_control_of,
    evidence_reference_refusal,
    load_arms,
    owner_experiment_refusal,
    owner_experiment_until,
    qualification_refusal,
    ruling_1113_refusal,
    stamp_qualification,
)
from goldbot.research.arms import Arm as SpecArm

if TYPE_CHECKING:
    from goldbot.engine.runner import Engine
    from goldbot.engine.store import OpenTrade
    from goldbot.execution.broker import OrderResult, Position, Tick
    from goldbot.ops.accounts import Account
    from goldbot.risk import Intent
    from goldbot.risk.gate import GateDecision
    from goldbot.specialists.base import Specialist

log = logging.getLogger(__name__)

PREFIX = "explore:"                 # an exploration trade's tag (open trade, order row, journal): never an agent id
COMMENT = "ex"                      # its client order id, and so its MT5 comment, starts with this
HOLD_EXIT = "exploration_hold"      # a 1m/5m arm's hold, on the host clock
ORPHAN_EXIT = "exploration_orphan"  # a position whose arm is not configured: no rule to hold it to, closed at once
PER_PASS = 4                        # orders a pass at most (plan: "<= 4 entries per pass")
CAP_SHARE = 0.9                     # the global cap's share of the notional and margin caps
NOTIONAL_X = 6.0                    # notional cap: 6 x equity
MARGIN_LEVEL = 3.0                  # margin cap: the margin level kept at 300%
FALLBACK_LEVERAGE = 20.0            # the gate's 1:20 margin figure: the margin used is never below it
GRACE_S = 1.5                       # a minute is complete GRACE_S after its close
# live 2026-10-26: a bar closing more than this after the host clock is a clock fault, never a candidate
CLOCK_AHEAD_S = 60.0
LOOKBACK = 200                      # bars of an arm's timeframe its rule reads, unless the rule declares more
# and never more than this many minutes of bars: the engine's whole 1m memory (EngineConfig.max_bars_in_memory, ~62
# trading days; a test holds them equal and every declared lookback inside them)
LOOKBACK_MAX_1M = 90_000
LOOKBACK_1M = 1_000                 # and at least this many minutes (S5's 15m EMA50 reads 750)
SUB_15M = ("1m", "5m")
# amendment 2026-11-24: replay records a UTC day per book (the engine clock's day) from arms that may send no entry (`Exploration.recording`
# less the runnable ones); the estimate is ~280 a day over all hosts, so the cap only stops a runaway rule (2-core brain)
REPLAY_RETIRED_DAILY_CAP = 1000
MAX_NET_LOTS = 0.10                 # ADR 0043 X3: net same-side lots on gold's book; other books net_lot_cap
MAX_NET_MIN_LOTS = 10               # the same cap in minimum lots, for an instrument whose minimum lot is not gold's 0.01
DD_WARN, DD_PAUSE = 0.06, 0.08      # ADR 0043 section 2: drawdown from the mark: warn, pause
# ADR 0097 (trading-safety M5) on a demo account without limits: no pause; a warning at half the mark, well before the
# demo floor (`risk.demo_floor`, 80 %), and one arm's day held within a tenth of the mark (containment, not a cap:
# £1,000 a day on a £10,000 demo is 30-200 minimum-lot stops, only a fault reaches it)
DD_WARN_UNLIMITED, ARM_RUNAWAY_FRAC = 0.5, 0.10
LIMITS_EPOCH = "unlimited"          # ADR 0097: the evidence tag of every entry on such an account (`limits_epoch`)
PI_RANDOM = 1.0                     # champion zero: the random branch takes every admissible candidate (mu = 1)
# ADR 0057: a strategy arm's day holds at least this many of its per-trade cap plus the round trip, never more than
# SHARE_CAP x its pot (quant C4: a wide-stop arm takes no disproportionate slice). 17 scalp arms in the 55% the controls
# leave of a £138 pot had £4.47 each: one $3 loss spent the day (live 2026-10-27). A room floor, not a share: the
# bandit's shares (the logged propensities) are unchanged; the pot, the host budget, the per-trade cap and the
# RiskGate still bind. Controls keep their fixed share (the null). Journalled once at start (`exploration_room_floor`:
# the switch time of prereg-2026-10-27-scalp-volume.md amendment (d) 10.2).
ARM_ROOM_LOSSES = 3
SHARE_FLOOR, SHARE_CAP = 0.05, 0.30  # H-61's bounds on a strategy arm's share (L3 `bounded_shares`), fallback included
SPEC_PATH = Path(__file__).parents[2] / "config" / "exploration_arms.yaml"   # the frozen ARM-SPEC (hash-checked)
# ADR 0058: discovered arms (rule `spec_rule`), hash-checked like the ARM-SPEC and loaded on demo accounts only
SPEC_ARMS_PATH = Path(__file__).parents[2] / "config" / "spec_arms.yaml"
# a close by the arm's own barrier: anything else censors the label (`trail_close`: a runner arm's own trailed stop,
# reached before the broker had it; no other arm trails)
NATURAL = frozenset({HOLD_EXIT, "time_exit", "stop", "target", "engine_stop_close", "trail_close"})
# the exits a stop-exit read counts (`stop_exits`; daily_review.STOP_EXITS): the resting stop and the engine's stop close
STOP_EXIT_REASONS = frozenset({"stop", "engine_stop_close"})
# prereg-2026-10-27-scalp-volume.md amendment (d): a volume rule's candidate on a minute whose broker bar missed the
# hold is blocked with this reason (as `spread_wide`); each minute the pass waited for, or decided without, its broker
# bar is journalled WAIT_ACTION with `hold_ms` and `late` (trading-safety LOW 2; the daily review's late rate)
BROKER_BAR_LATE = "broker_bar_late"
WAIT_ACTION = "exploration_broker_bar_wait"
SHIFT_TF = "15m"                    # arms 8.9: a shifted XC15 enters "at the next 15m close" KA15 is not open
OWNER_EXPERIMENT_ACTION = "exploration_arm_owner_experiment"   # journalled at start for each running owner experiment
CUT_EXIT = "weekend_close_loser"    # the Friday cut's loser close (`Engine._weekend_rule`): natural for a rule following it
# demo-limits ADR (owner 2026-11-02): with the account's `demo_weekend_flat` the Friday cut closes every position, so an
# entry is refused only this close to the cut (`crosses_friday`); without it a hold that reaches the cut is refused
WEEKEND_ENTRY_BUFFER_S = 900
# the evidence class a record carries (the arm's role at send; a strategy arm sends only when it qualified)
EVIDENCE_CLASS = {"strategy": "qualified"}
# EVIDENCE-AT-LOAD: the rule a sending row without an evidence reference is demoted under (`evidence_refusal`)
EVIDENCE_RULE = "EVIDENCE-ONLY-ORDERS"
DEMOTED_ACTION = "exploration_arm_demoted"   # journalled at start for each row demoted at load (`demote_at_load`)


def stale_s(tf: str) -> float:
    """How old a signal may be when its order is sent: 10 s on 1m, 30 s on 5m, 60 s on 15m and above."""
    return 10.0 if tf == "1m" else 30.0 if tf == "5m" else 60.0


class Arm(FrozenRecord):
    """One exploration arm: its frozen rule (`spec`, config/exploration_arms.yaml, ARM-SPEC 2026-10-25: rule,
    timeframe, params, max_open, hash-checked) and the account's registration of it (config/accounts.yaml
    `exploration.arms`): the ADR 0043 sleeve (`style`) and, for a random control, its fixed share of it (controls are
    the null: never allocated by results). Each candidate carries its own stop, target and hold from the rule."""
    spec: SpecArm
    style: str
    control_share: float | None = Field(None, gt=0, le=1)
    # growth sprint 2026-11-01: pyramid adds at +1 R steps of the first unit's entry, at most this many
    # (`exploration_pyramid`; accounts.yaml `adds`, growth-sized arms only). 0: the arm never adds
    adds: int = Field(0, ge=0, le=3)
    # quant Q2 2026-11-01: the most lots a growth unit takes (accounts.yaml `unit_lots`); None = the gate's sizing
    unit_lots: float | None = Field(None, gt=0)

    @model_validator(mode="after")
    def _dp_first_unit_only(self) -> Arm:
        """dp-v1 section 7 Scope: "dp-v1 acts on the first unit of a new entry only ... It never touches a cap, kill
        switch, pyramid add, stop or exit": a deep_policy arm registered with pyramid adds is refused at load (G3: a
        pyramid moves its units' stops, a second stop-mover on the ticket). rl-v1 card 7 RL_ROW: an `<ARM>RL` row is
        `adds: 0` the same way."""
        if self.spec.policy_row and self.adds > 0:      # geo-v1: a GEO row the same (one mover: geo-v1)
            kind = "deep_policy" if self.spec.deep_policy else "rl_policy" if self.spec.rl_policy else "geo_policy"
            raise ValueError(f"{self.arm_id}: a {kind} arm never pyramids (dp-v1 G3 / rl-v1 card 7: one stop-mover "
                             "per ticket)")
        return self

    @property
    def arm_id(self) -> str:
        return self.spec.id

    @property
    def instrument(self) -> str:
        """The instrument the arm's frozen row trades (`params.instrument`, a config/instruments.yaml key: S0-<key>,
        I0-<key>, lane L1); XAUUSD when the row names none (every arm before the multi-instrument plan)."""
        return arm_instrument(self.spec.params)

    @property
    def tf(self) -> str:
        return self.spec.timeframe

    @property
    def max_open(self) -> int:
        return self.spec.max_open

    @property
    def family(self) -> str:
        """The arm's rule: the family the RiskGate and the engine's own rule checks read (`Intent.family`)."""
        return self.spec.rule

    @property
    def ledger_family(self) -> str:
        """The family its rows and candidates are recorded under: the rule, or a `specialist` arm's specialist
        (`research.arms.Arm.family`); rows recorded as "specialist" before 2026-10-30 read the same through the views,
        which label an arm from its registry row (`api.strategy_labels.arm_family`)."""
        return self.spec.family

    @property
    def key(self) -> str:
        """Five hex characters of the arm id: its part of the order id and MT5 comment (adoption by comment)."""
        return hashlib.sha1(self.arm_id.encode()).hexdigest()[:5]

    @property
    def tag(self) -> str:
        return PREFIX + self.arm_id

    @property
    def hold_s(self) -> int:
        """A 1m/5m arm's hold on the host clock: the spec's `hold_bars` of its timeframe (every sub-15m rule has one)."""
        return int(self.spec.params.get("hold_bars", 1)) * tf_seconds(self.tf)

    @property
    def config_hash(self) -> str:
        """The frozen spec's hash (lane L3 `arm_config_hash`): a changed rule is a different arm's evidence."""
        return self.spec.config_hash or arm_hash(self.spec)


class Pot(FrozenRecord):
    """ADR 0043 section 1: a style's sleeve. Today's realised loss + open risk at the stops + the new trade's loss at
    its stop <= `gbp` (account currency); at most `max_open` of its arms' positions open. `gbp` None: no £ sleeve (an
    account without pot budgets, demo-limits ADR 2026-11-02); its slots still bind."""
    gbp: float | None = Field(None, gt=0)
    max_open: int = Field(ge=1)


class ExplorationConfig(FrozenRecord):
    """The engine's exploration block (`config_for`): the account's `exploration` (enabled, budget_share,
    max_open_total, pots) with each registered arm's frozen rule; `dropped` names the registered arms left out (not
    in the spec), which the engine journals at its start."""
    enabled: bool = False
    budget_share: float = Field(0.1, gt=0, le=1)
    max_open_total: int = Field(1, ge=1)
    pots: dict[str, Pot] = Field(default_factory=dict)
    arms: tuple[Arm, ...] = ()
    dropped: tuple[str, ...] = ()
    # ARM-SPEC rows whose `config_hash` does not match the row (`config_for`): kept configured with their entries
    # refused, journalled at the engine's start (`exploration_arm_hash_mismatch`); never an abort
    hash_refused: tuple[str, ...] = ()
    # BACKLOG 117: the arms whose row is bad (validation, a duplicate id, a bad twin, missing, an unreadable file) ->
    # why. One in `arms` is kept from its last good row with its entries refused (journalled
    # `exploration_arm_invalid`); one in `dropped` was never in a good spec (journalled dropped with why)
    invalid: dict[str, str] = Field(default_factory=dict)
    # demo-limits ADR (owner 2026-11-02): False = the pots' £ sleeves and each arm's day (its share of its pot) do not
    # bind (`_send` drops the `pot` and `arm_budget` rooms); the per-trade cap, the exploration budget, every slot and
    # the RiskGate still do. True (the default) is the ADR 0043 sleeves as before
    pot_budgets: bool = True
    # learning arms (`role: learning`, ADR 0061 amendment 2026-11-02) open at once, all together (`learning_slots`);
    # 0 (the default): no learning arm enters
    learning_max_open: int = Field(0, ge=0)
    # the account's daily entry budget (accounts.yaml `exploration.daily`, `DailyEntries`); None: no count bound
    daily: DailyEntries | None = None
    # ADR 0095: the account's demo learning cohort (accounts.yaml `exploration.cohort`, `exploration_cohort`); None: none
    cohort: LearningCohort | None = None
    # rl-v1 M3 amended (trading-safety 2026-12-01): the spec rows of the base arms an `<ARM>RL` row names that are not
    # configured on this account (`config_for`), so `exit_policy.check_families` can admit it as the sole sender
    base_specs: dict[str, SpecArm] = Field(default_factory=dict)
    # TWIN-LOAD-DEMOTE / EVIDENCE-AT-LOAD (`demote_at_load`): the rows the loader kept configured with their entries
    # refused because they could have sent and must not (an unlinked twin, no evidence reference) -> why; journalled
    # at the engine's start (DEMOTED_ACTION); never a learning cohort member (`exploration_cohort.refusal`)
    demoted: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _consistent(self) -> ExplorationConfig:
        if self.pot_budgets and (bare := sorted(k for k, p in self.pots.items() if p.gbp is None)):
            raise ValueError(f"exploration pots {bare} have no gbp while pot_budgets is on")
        ids, keys = [a.arm_id for a in self.arms], [a.key for a in self.arms]
        if len(set(ids)) != len(ids) or len(set(keys)) != len(keys):
            raise ValueError("exploration arm ids (and their 5-character keys) must be unique")
        if missing := sorted({a.style for a in self.arms} - set(self.pots)):
            raise ValueError(f"exploration arms name styles with no pot: {missing}")
        for style in self.pots:
            if sum(a.control_share or 0.0 for a in self.arms if a.style == style) > 1 + 1e-9:
                raise ValueError(f"exploration controls' shares of the {style} pot exceed 1")
        dp = {a.arm_id for a in self.arms if a.spec.policy_row}      # geo-v1: a GEO row is never a member either
        if self.cohort is not None and (both := sorted(dp & set(self.cohort.arms))):
            # dp-v1 G7 (TS LOW-5) / rl-v1 7a R7: the learning loss cap is skipped for a cohort member, so a DP or RL arm
            # never is one
            raise ValueError(f"deep_policy / rl_policy arms {both} are never learning cohort members (dp-v1 G7, "
                             "rl-v1 7a R7)")
        # code-review M1 (2026-12-15): a member demoted at load (`demote_at_load`) is refused by the cohort
        # (`exploration_cohort.refusal`), so it sends nothing and is no twin sender here
        exit_policy.check_families(self.arms, self.base_specs,    # rl-v1 card 7 (M3 amended for RL rows)
                                   set(self.cohort.arms if self.cohort is not None else ()) - set(self.demoted))
        exit_policy.assert_single_mover(self.arms)  # trading-safety L2: one stop-mover per ticket, over the block
        return self


def _load_spec_arm_rows(path: Path, *, live_class: bool) -> tuple[list[SpecArm], list[str]]:
    """The discovered-arm rows of `path`, one at a time (trading-safety L2: one bad row never stops the engine). A row
    that fails validation (`arm_rules_spec.check`, the frozen hash, `ruling_1113_refusal`) or shares its id with another row is left out, logged
    and named in the second result (journalled at the engine's start like any dropped arm); an unreadable file drops
    every row. The one hard error is a `spec_rule` row for a live-class account (ADR 0058, demo only)."""
    try:
        raw = yaml.safe_load(Path(path).read_text()) or {}
        rows = list(raw.get("arms") or [])
    except (yaml.YAMLError, OSError, AttributeError, TypeError) as exc:
        log.error("discovered-arm file %s is unreadable (%s): no discovered arm runs", path, exc)
        return [], []
    if live_class and (spec := sorted(str(r.get("id")) for r in rows if isinstance(r, dict)
                                      and r.get("rule") == SPEC_RULE)):
        raise ValueError(f"spec_rule arms {spec} load on demo accounts only (ADR 0058): refused for a live-class account")
    ids = [str(r.get("id")) for r in rows if isinstance(r, dict)]
    arms: list[SpecArm] = []
    rejected: list[str] = []
    for i, row in enumerate(rows):
        name = str(row.get("id")) if isinstance(row, dict) and row.get("id") else f"row{i}"
        try:
            arm = spec_arm_row(row)
            if ids.count(arm.id) > 1:
                raise ValueError("another row has the same id (ambiguous: neither runs)")
        except ValueError as exc:
            log.error("discovered arm %s dropped from %s: %s", name, path, exc)
            rejected.append(name)
            continue
        arms.append(arm)
    return arms, rejected


def spec_arm_row(row: Any) -> SpecArm:
    """One discovered-arm row as the loader checks it (`_load_spec_arm_rows`, and the hot-loaded registry,
    `engine.arm_registry`): it validates (`arm_rules_spec.check` for a spec_rule row), its frozen hash is its own, the
    research-director ruling 2026-11-13 does not refuse it, and it is stamped by the owner rule 2026-10-30 (ADR 0061:
    kept, entries refused if unqualified). ValueError names what fails."""
    arm = stamp_qualification(SpecArm.model_validate(row))
    if arm.config_hash != arm_hash(arm):
        raise ValueError(f"config_hash {arm.config_hash!r} does not match the arm (an arm is frozen)")
    if why := ruling_1113_refusal(arm):        # research-director ruling 2026-11-13: no new 1m arm
        raise ValueError(why)
    return arm


def spec_retired(cfg: ExplorationConfig) -> frozenset[str]:
    """The arms of `cfg` whose frozen spec row records a retirement (`research.arms.Arm.retired_day`, e.g. A2
    readability, prereg-amendment-2026-10-30-kill-rules.md: "A retired unit keeps its K, its registry row and its arm
    id"). They stay configured, so an open position keeps its stop, target, hold and every exit (an arm no longer
    configured would be closed at once); the engine queues no signal of them, as of an arm retired at its stop."""
    return frozenset(a.arm_id for a in cfg.arms if a.spec.retired)


def entry_refused(cfg: ExplorationConfig) -> dict[str, str]:
    """The arms of `cfg` that may send no demo entry under the owner rule 2026-10-30 (ADR 0061), with the reason: the
    loader's stamp (`research.arms.load_arms`), else the row read again (`qualification_refusal`), so an arm that
    reached the engine any other way is refused all the same. Like a spec retirement they stay configured: an open
    position keeps its stop, target, hold and every exit."""
    out: dict[str, str] = {}
    for a in cfg.arms:
        why = a.spec.entry_refused or qualification_refusal(a.spec)
        if why:
            out[a.arm_id] = why
    return out


def evidence_refusal(spec: SpecArm) -> str | None:
    """EVIDENCE-ONLY-ORDERS (owner 2026-11-22): "No broker fill from any arm without a history or confirm pass, nor
    from any random control". Why a row that may send has no evidence of a pass, None when it has one: a
    `qualification` record (a screen and a confirm, judged by `qualification_refusal`) or the row's `evidence`, a
    history/confirm pass naming its registry trial and the document recording it, resolved against the registry and
    the repo (`research.arms.evidence_reference_refusal`, quant C1-C2 2026-12-15). A replay_only row sends nothing and
    needs none."""
    if spec.control_mode != "broker" or spec.qualification is not None:
        return None
    if not spec.evidence.strip():
        return (f"{EVIDENCE_RULE}: control_mode broker with no evidence reference (no qualification record, no history "
                "or confirm pass); demoted at load, exits run (EVIDENCE-AT-LOAD)")
    if why := evidence_reference_refusal(spec.evidence):
        return f"{EVIDENCE_RULE}: {why}; demoted at load, exits run (EVIDENCE-AT-LOAD)"
    return None


def demote_at_load(arms: list[Arm], cohort: Collection[str] = ()) -> tuple[list[Arm], dict[str, str]]:
    """TWIN-LOAD-DEMOTE and EVIDENCE-AT-LOAD (trading-safety and quant reviews 2026-12-14): a row that could send from
    this load (`exit_policy.sends`; a retired row only as a member of the account's learning `cohort`, its one way
    back) and must not is kept configured with its entries refused (stamped `entry_refused`, as a hash-refused row
    is), never a load error: "a twin reaching the host outside CI ... stops the engine and engine-run exits (time
    barrier, weekend flat, trail, orphan stops)". First every such row without an evidence reference
    (`evidence_refusal`), then both rows of each unlinked twin still sending (`exit_policy.unlinked_twins`). Returns
    the arms and the demoted ids -> why. Exits, the RiskGate and replay_only rows are untouched."""
    def may_send(a: Arm) -> bool:
        return exit_policy.sends(a, cohort) and (not a.spec.retired or a.arm_id in cohort)

    why: dict[str, str] = {}
    for a in arms:
        if may_send(a) and (refusal := evidence_refusal(a.spec)):
            why[a.arm_id] = refusal
    stamped = [_stamped(a, why[a.arm_id]) if a.arm_id in why else a for a in arms]
    for a, b in exit_policy.unlinked_twins(stamped, lambda x: exit_policy.sends(x, cohort) and x.arm_id not in why):
        for x, other in ((a, b), (b, a)):
            why.setdefault(x.arm_id, f"{exit_policy.TWIN_RULE}: one rule body with {other.arm_id} and no base_arm link; "
                                     "both demoted at load, exits run (TWIN-LOAD-DEMOTE)")
    for arm_id, reason in sorted(why.items()):
        log.error("exploration arm %s demoted at load: %s", arm_id, reason)
    return [_stamped(a, why[a.arm_id]) if a.arm_id in why else a for a in arms], why


def _stamped(arm: Arm, why: str) -> Arm:
    return arm.model_copy(update={"spec": arm.spec.model_copy(update={"entry_refused": why})})


def qualification_by_account(accounts: list[Account]) -> dict[str, tuple[list[str], list[str]]]:
    """Per exploring account (health `qualification`): the arms that may enter (every one exempt today) and the arms
    the owner rule 2026-10-30 refuses, a spec retirement aside (those are refused already). As the engine selects:
    run status, a rule it has, a spec_rule arm on demo only."""
    from goldbot.research import arm_rules
    out: dict[str, tuple[list[str], list[str]]] = {}
    for acc in accounts:
        cfg = config_for(acc)
        if cfg is None:
            continue
        ok = {a.arm_id for a in cfg.arms if a.spec.status == "run" and a.spec.rule in arm_rules.RULE_FUNCS
              and (a.spec.rule not in SPEC_RULES or acc.mode == "demo")}
        refused, retired = set(entry_refused(cfg)), spec_retired(cfg)
        out[acc.account_id] = (sorted(ok - refused - retired), sorted((ok & refused) - retired))
    return out


def config_for(acc: Account, spec_path: Path = SPEC_PATH, spec_arms_path: Path = SPEC_ARMS_PATH,
               state_dir: str | Path | None = None) -> ExplorationConfig | None:
    """The engine's exploration block for `acc` (integration ruling 2026-10-25): None unless its `exploration` is
    enabled. Rules come from the frozen, hash-checked spec (`research.arms.load_arms`) and the discovered arms
    (`spec_arms_path`, ADR 0058: "Demo arms are data rows run by one reviewed interpreter (`spec_rule`), loaded only on
    demo accounts": on any other account they are refused, loudly; a bad row is dropped and journalled, never fatal:
    `_load_spec_arm_rows`); the account registers the
    arms it runs (style, control share; the per-trade cap reaches the RiskGate as `exploration_arms`). A registered arm
    the spec lacks or blocks is dropped and logged here, and journalled at the engine's start (`dropped`).
    An ARM-SPEC row whose frozen hash does not match ("an arm edited after it was frozen is refused") never aborts the
    start (plan 2026-11-07 WS-1, CTO): it is logged, kept configured with its entries refused (`HASH_RULE`) and
    journalled at the start (`hash_refused`). Kept, not dropped: a dropped arm's open positions would be closed at once
    as orphans; kept, they keep their stop, target, hold and every exit, as a retired arm's do.

    BACKLOG 117, "a bad exploration arm row must not stop the engine (exits keep running)", and a config defect never
    closes a healthy position (trading-safety review 2026-11-13). An ARM-SPEC row that fails validation, shares its
    id or names a bad twin is left out of the load (`load_arms(rejected=)`), as is a bad discovered row. With
    `state_dir` (the engine: `arm_snapshot`, every cleanly loaded row remembered in its aux.db, a hash mismatch aside)
    a registered arm whose row is bad or missing is kept from its last good row with its entries refused
    (`INVALID_RULE`), and an unreadable ARM-SPEC keeps every remembered arm with all entries refused; each is
    journalled at the start (`invalid`). A registered arm whose row is bad with no last good row, or an unreadable
    ARM-SPEC with a registered arm not remembered, raises: the engine refuses to start (fail loud), never closing a
    position for a config defect. Without `state_dir` (health and the tools, which place no order) a bad row's arm is dropped."""
    ex = acc.exploration
    if not ex.enabled:
        return None
    invalid: dict[str, str] = {}
    last = arm_snapshot.recall(state_dir) if state_dir is not None else None
    readable = True
    try:
        specs, hash_refused = _hash_checked(load_arms(spec_path, check_hash=False, rejected=invalid))
    except (yaml.YAMLError, OSError, AttributeError, TypeError) as exc:
        if last is None:
            raise ValueError(f"ARM-SPEC {spec_path} is unreadable ({type(exc).__name__}) and there is no last good "
                             f"snapshot: refusing to start {acc.account_id}") from exc
        log.error("ARM-SPEC %s is unreadable (%s): every arm kept from the last good snapshot, all entries refused",
                  spec_path, exc)
        specs, hash_refused, readable = {}, [], False
    rejected: list[str] = []
    if spec_arms_path.exists():
        found, rejected = _load_spec_arm_rows(spec_arms_path, live_class=acc.mode != "demo")
        for a in found:
            if a.id in specs:
                log.warning("discovered arm id %s is already an ARM-SPEC arm id: the row is dropped", a.id)
            else:
                specs[a.id] = a
    invalid.update({i: "discovered-arm row invalid (see the engine log)" for i in rejected if i not in invalid})
    if state_dir is not None:
        if readable:
            arm_snapshot.remember(state_dir, (a for a in specs.values() if a.id not in invalid and
                                              a.id not in hash_refused))
        for arm_id in ex.arms:
            if arm_id not in specs and last is not None and arm_id in last:
                why = invalid.get(arm_id) or ("ARM-SPEC unreadable" if not readable else "row missing from the spec")
                specs[arm_id] = arm_snapshot.refused(last[arm_id], why)
                invalid[arm_id] = specs[arm_id].entry_refused
                log.error("exploration arm %s on %s: %s", arm_id, acc.account_id, invalid[arm_id])
        lost = sorted(i for i in ex.arms if i not in specs)
        unnamed = any(re.fullmatch(r"row\d+", k) for k in invalid)        # a bad row with no id: any arm's
        if bad := [i for i in lost if i in invalid or unnamed or not readable]:
            raise ValueError(f"exploration arms {bad} on {acc.account_id} have a bad row and no last good row: "
                             f"refusing to start (dropping them would close their positions as orphans)")
    from goldbot.ops.accounts import shared_control_problems
    if bad_shared := shared_rl_problems(ex.arms, specs) + shared_control_problems(ex.arms, specs):
        raise ValueError(f"{acc.account_id}: {'; '.join(bad_shared)}")
    arms, dropped = [], []
    for arm_id in sorted(ex.arms):
        reg = ex.arms[arm_id]
        if arm_id not in specs or specs[arm_id].status != "run" or reg.style is None:
            log.warning("exploration arm %s is registered on %s but missing or blocked in the frozen spec: dropped",
                        arm_id, acc.account_id)
            dropped.append(arm_id)
            continue
        spec = specs[arm_id]
        geo_serve.check_row(acc, spec)          # geo-v1: a GEO row loads on a demo icm geo_policy account only
        if spec.rl_policy and (reg.sizing == "growth" or reg.adds):
            # rl-v1 card 7 RL_ROW: "never in `growth_arms`", `adds: 0`; refused at load, loudly (as a DP arm with adds)
            raise ValueError(f"{arm_id} on {acc.account_id}: an rl_policy arm is minimum-lot sizing with no pyramid "
                             "adds (rl-v1 card 7)")
        if spec.role == "learning" and (reg.sizing == "growth" or reg.adds):
            # ADR 0061 amendment 2026-11-02: a learning arm trades the minimum lot, one unit (refused, kept configured)
            why = "pyramid adds" if reg.adds else "growth sizing"
            spec = spec.model_copy(update={"entry_refused": f"{LEARNING_RULE}: a learning arm takes no {why} "
                                                            f"(registered on {acc.account_id})"})
        arms.append(Arm(spec=spec, style=reg.style, control_share=reg.control_share, adds=reg.adds,
                        unit_lots=reg.unit_lots))
    arms, demoted = demote_at_load(arms, ex.cohort.arms if ex.cohort is not None else ())
    running = {a.arm_id for a in arms}
    dropped += [i for i in invalid if i not in running and i not in dropped]
    # rl-v1 M3 amended: the spec rows of RL rows' bases not configured here (judged from this account and the spec only)
    base_specs = {a.spec.base_arm: specs[a.spec.base_arm] for a in arms
                  if a.spec.rl_policy and a.spec.base_arm and a.spec.base_arm not in running
                  and a.spec.base_arm in specs}
    return ExplorationConfig(enabled=True, budget_share=ex.budget_share, max_open_total=ex.max_open_total,
                             pots={k: Pot(gbp=v.gbp, max_open=v.max_open) for k, v in ex.pots.items()},
                             arms=tuple(arms), dropped=tuple(dropped), pot_budgets=ex.pot_budgets,
                             learning_max_open=ex.learning_max_open, daily=ex.daily, cohort=ex.cohort,
                             hash_refused=tuple(i for i in hash_refused if i in running),
                             invalid=invalid, base_specs=base_specs, demoted=demoted)


def shared_rl_problems(registered: Collection[str], specs: Mapping[str, SpecArm]) -> list[str]:
    """prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md section 3 condition 1 (trading-safety R3): a
    `SHARED_RL_ARMS` id (the ids `ops.accounts.shared_arm_problems` lets onto several variant accounts) registered here
    must be an `rl_policy: true` row, or a `control_mode: replay_only` control named in such a row's
    `learning.control`; else the in-code table would let a broker control or a plain arm run on several accounts.
    One problem per id; `config_for` raises them at engine start. An id with no spec row is dropped by the load (it
    can send nothing) and is not judged here."""
    from goldbot.ops.accounts import SHARED_RL_ARMS
    named = {str((s.learning or {}).get("control")) for s in specs.values()
             if s.rl_policy and isinstance(s.learning, dict)}
    out = []
    for arm_id in sorted(set(registered) & SHARED_RL_ARMS):
        spec = specs.get(arm_id)
        if spec is None or spec.rl_policy:
            continue
        if not (spec.role == "control" and spec.control_mode == "replay_only" and arm_id in named):
            out.append(f"shared rl-v1 id {arm_id} is neither an rl_policy row nor a replay_only control named in one's "
                       "learning.control (prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md)")
    return out


HASH_RULE = "arm hash mismatch"         # an ARM-SPEC row edited after it was frozen: entries refused (`_hash_checked`)


def _hash_checked(rows: list[SpecArm]) -> tuple[dict[str, SpecArm], list[str]]:
    """The ARM-SPEC rows by id, each row whose `config_hash` is not its own (`research.arms.arm_hash`) stamped
    `entry_refused` (HASH_RULE) and named in the second result; logged as an error, never raised."""
    out: dict[str, SpecArm] = {}
    bad: list[str] = []
    for a in rows:
        if a.config_hash != (want := arm_hash(a)):
            log.error("exploration arm %s: config_hash %r does not match the arm (expected %r); entries refused",
                      a.id, a.config_hash, want)
            a = a.model_copy(update={"entry_refused": f"{HASH_RULE}: config_hash {a.config_hash!r} != {want!r} "
                                                      f"(an arm is frozen; amend it under a new id)"})
            bad.append(a.id)
        out[a.id] = a
    return out, bad


def instrument_ok(spec: SpecArm) -> bool:
    """Whether a frozen arm may run on a non-gold instrument (plan: "random controls S0/I0 and learning-class arms per
    instrument (never pooled); no gold ML/specialists/dollar-constant arms; POS-1 only after qualification"): a control
    or learning arm with no dollar figure (`*_usd` params: gold's dollars mean nothing on another price scale)."""
    return spec.role in ("control", "learning") and not any(str(k).endswith("_usd") for k in spec.params)


def book_config(cfg: ExplorationConfig | None, instrument: str) -> ExplorationConfig | None:
    """The exploration block of one book: the account's registered arms whose row trades `instrument`
    (`Arm.instrument`; S0-<key> / I0-<key> for a non-gold one), with the account's pots and budget (counted across
    every book by `_Pass`). Gold's book never runs another instrument's arm, nor a non-gold book gold's. A non-gold
    arm that is not `instrument_ok` is dropped (journalled at its book's start). None for a non-gold book
    with none; gold keeps its block whatever is left (as before)."""
    if cfg is None or not cfg.enabled:
        return None
    mine = [a for a in cfg.arms if a.instrument == instrument]
    ok = [a for a in mine if instrument == GOLD or instrument_ok(a.spec)]
    dropped = tuple(a.arm_id for a in mine if a not in ok) + (cfg.dropped if instrument == GOLD else ())
    if instrument != GOLD and not ok and not dropped:
        return None
    return cfg.model_copy(update={"arms": tuple(ok), "dropped": dropped})


class ExplorationRecord(FrozenRecord):
    """One exploration order and, once closed, its exit (aux.db `exploration_trades`, aux migration 16). Prices USD per
    oz; money in the account currency as the broker reports it."""
    client_order_id: str
    account_id: str
    arm_id: str
    family: str
    tf: str
    side: int
    lots: float
    signal_utc: UtcTimestamp                # the signal bar's close
    sent_utc: UtcTimestamp
    atr_usd: float                          # the rule's stop distance (USD/oz): the arm's R
    stop_usd: float                         # the stop distance the gate set
    target_usd: float
    hold_s: int
    requested_price: float | None = None
    spread_usd: float | None = None
    latency_ms: float | None = None
    retcode: int | None = None
    position_id: int | None = None
    fill_price: float | None = None
    stop_loss: float | None = None          # the loss at the gate's stop when sent, account currency
    cost: float | None = None               # the measured round trip at the lots sent, account currency
    exit_utc: UtcTimestamp | None = None
    exit_price: float | None = None
    exit_reason: str | None = None
    swap: float | None = None
    commission: float | None = None
    pnl: float | None = None                # net, from the broker's deals (None: not readable)
    censored: bool | None = None            # closed by anything but the arm's own stop, target or hold
    fx_acct_per_usd: float | None = None    # the broker's account currency per USD at the order (None: not read)
    # XC15 on a netting host (arms 8.9/8.13): an entry moved past an open KA15 keeps its rule's decision close here
    # and `shifted` (logged, "excluded from pairing"); `signal_utc` is the close it entered at
    decision_utc: UtcTimestamp | None = None
    shifted: bool = False
    # growth sprint 2026-11-01 (contract with scripts/growth_sprint_read.py): a pyramid add carries the first unit's
    # client_order_id here, the first unit its own id or None; the read folds a group into one trade (R = the group's
    # P&L over the first unit's stop_loss: `research.growth_ledger.fold_groups`). In the JSON body only
    group_id: str | None = None
    # demo-limits ADR 2026-11-02, stamped at send (JSON body only; None on older rows): the arm's evidence class (its
    # role; a strategy arm is `qualified`, `learning` is unqualified demo evidence, never a qualification) and whether
    # a news blackout was in force (an account whose blackout no longer refuses entries trades through it)
    evidence_class: str | None = None
    in_blackout: bool | None = None
    blackout_kind: str | None = None        # trading-safety M2: "tier1" or "news_shock" while `in_blackout`
    # multi-instrument demo (plan 2026-11-02): the instrument the order traded (a config/instruments.yaml key); the
    # cost of record cells by it (research.cost_of_record), never pooled with XAUUSD. JSON body only; older rows XAUUSD
    symbol: str = "XAUUSD"
    # trading-safety review 2026-11-09 R2: how the look-up settled an order sent without a fill or a definite reject
    # (retcode -1, a timeout; engine/unconfirmed.py): adopted (found open), opened_closed (found already closed) or
    # unfilled (no trade). `retcode` stays as the broker answered. JSON body only (no migration); None: settled at send
    resolution: Resolution | None = None
    # research-director ruling 2026-11-13, item 4: "Record MFE and MAE (in R and USD, from fill to exit, on the engine's
    # bar/tick path that already manages exits) in each closed exploration_trades body" (`record_close`). R of the
    # initial stop distance, USD per oz like `stop_usd`; MAE <= 0 <= MFE. `excursion_approx`: part of the path came
    # from the stored 1m bars, not ticks (a restart, an adopted position). JSON body only; None on older rows, and
    # the R pair is None when the initial stop is not the trade's (`OpenTrade.risk_known`)
    mfe_r: float | None = None
    mae_r: float | None = None
    mfe_usd: float | None = None
    mae_usd: float | None = None
    excursion_approx: bool | None = None
    # finance audit 2026-11-20 (P6, engine/exit_quote.py): the quote the exit was sent on, or the first one through the
    # broker's stop or target, so exit slippage is measured (research.realised_costs); None on older rows and on a gap
    # the engine never quoted. JSON body only
    exit_bid: float | None = None
    exit_ask: float | None = None
    exit_quote_utc: UtcTimestamp | None = None
    # P5 (engine/cost_record.py `version`): the basis `cost` was charged on: an engine cost of record version,
    # `table:<day>` (the nightly legacy table) or `fallback`; None on rows before it. A read prices a row on its own
    cost_version: str | None = None
    # ADR 0097: `unlimited` when sent on a demo account without limits (sizes, concurrency and shock-window fills there
    # do not transfer to a capped or live account; reads keep or drop them by this tag), None on every other. JSON body
    limits_epoch: str | None = None
    # quant F2 (review of #454): on that epoch, the market-state reasons a capped account would have refused this entry
    # for (`order_send.capped_reasons`); `evidence_exclusions.unlimited_market_state` reads it. JSON body only
    capped_reasons: list[str] | None = None
    # loss attribution 2026-12-01 (bug 2): an order that never existed at the broker, so never an open or a closed
    # trade: a definite reject at send (`send_rejected:<retcode>`, `void_send`) or an old such row voided by the repair
    # (`repair_rejected:<retcode>:<audit reason>`, goldbot/ops/repair_records.py). Its row's `closed` column is
    # VOID_CLOSED, so no reader of open rows (closed = 0) or of closed trades (closed = 1) sees it; exit, fill and P&L
    # stay None. A real close of the order (`record_close`) or its adoption clears it. JSON body only (no migration)
    void: str | None = None
    void_utc: UtcTimestamp | None = None


class TwinRecord(FrozenRecord):
    """A BXR fill's virtual twin (H-80, exits-adaptive-targets-2026-10-26.md section 5: "BXT ... virtual (no orders),
    on each BXR fill", "BXF ... virtual, on each BXR fill"; prereg: "computed on each BXR fill's 1m path from the real
    fill price"). STRUCT (BXT, `target_r` the signal bar's next-box target) or FIXED (BXF, 2 R); stop 1 R unmoved;
    the BXR row's hold. Scored on the engine's 1m mid bars by the history walk (`arm_rules_clock_box.twin_outcome`),
    in aux.db `exploration_twins` (aux migration 20): never an order, never in the exploration ledger or its budget."""
    twin_id: str                            # <the BXR order id>:<exit mode>
    client_order_id: str                    # the BXR order it rides on
    account_id: str
    broker: str
    arm_id: str                             # BXT<tf> / BXF<tf>
    of_arm_id: str                          # BXR<tf>
    exit_mode: Literal["struct", "fixed"]
    tf: str
    side: int
    signal_utc: UtcTimestamp                # BXR's signal close: the path starts at its first minute
    entry_price: float                      # BXR's fill price
    risk_usd: float                         # 1 R: the rule's 1.5 ATR14 at the signal bar
    target_r: float
    hold_bars: int
    exit_utc: UtcTimestamp | None = None
    exit_price: float | None = None
    exit_reason: str | None = None          # stop | target | time
    gross_r: float | None = None            # side x (exit - entry) / R, before costs
    # charged like a real fill (quant review C4; `twin_charges`), USD per oz: the exit leg's half of the bid-ask at the
    # exit minute (the entry is BXR's real fill, its spread paid) and the swap of every rollover held (broker sign);
    # commission is BXR's own, per oz, at the paired read (`twin_pairs`). None: not charged (an older row)
    exit_spread_usd: float | None = None
    swap_usd: float | None = None


def _ns(ts: pd.Timestamp) -> int:
    return int(epoch_ns(pd.DatetimeIndex([ts]))[0])


VOID_CLOSED = 2                     # `exploration_trades.closed` of a void row: neither open (0) nor a closed trade (1)
LEDGER: RecordRepo[ExplorationRecord] = RecordRepo(
    "exploration_trades", ExplorationRecord, key="client_order_id", tolerant=True, columns={
        "client_order_id": lambda r: r.client_order_id, "account_id": lambda r: r.account_id,
        "arm_id": lambda r: r.arm_id, "position_id": lambda r: r.position_id, "ts_ns": lambda r: _ns(r.sent_utc),
        "signal_ns": lambda r: _ns(r.signal_utc),            # aux migrations 23-24: the daily budget counts on it
        "closed": lambda r: VOID_CLOSED if r.void is not None else int(r.exit_utc is not None),
        "exit_ns": lambda r: _ns(r.exit_utc) if r.exit_utc is not None else None})
VOID_SEND = "send_rejected"
# quant ruling on e20fadcf: the candidate of a definite broker reject, never taken (`research.rl_reward` classes it by
# retcode); an ambiguous send the look-up settles as no trade is BROKER_NO_FILL (`cost_probe.note_resolution`)
BROKER_REJECTED = "broker_rejected:"
BROKER_NO_FILL = "broker_no_fill"         # `ExplorationRecord.void` of a definite reject at send: "send_rejected:<retcode>"


def void_send(rec: ExplorationRecord, why: str, at: pd.Timestamp) -> ExplorationRecord:
    """Loss attribution 2026-12-01 (bug 2): `rec` as a void row, an order the broker never held ("a rejected send
    never leaves an open row"): `void` = `why` (the audit reason) at `at`, and no position, fill, exit or P&L, so it is
    no open trade, no closed trade and no loss to any reader. The one way a row is voided: at send (`_send`'s record of
    a definite reject) and by the repair of the rows written before (`repair_records.void_rejected`). Refuses a row
    that has a position, a fill or an exit: that order existed."""
    if rec.position_id is not None or rec.fill_price is not None or rec.exit_utc is not None:
        raise ValueError(f"exploration order {rec.client_order_id} has a position, fill or exit: never void")
    if not why.strip():
        raise ValueError("a void row needs its audit reason")
    return rec.model_copy(update={"void": why, "void_utc": at})


TWINS: RecordRepo[TwinRecord] = RecordRepo(
    "exploration_twins", TwinRecord, key="twin_id", tolerant=True, columns={
        "twin_id": lambda r: r.twin_id, "account_id": lambda r: r.account_id, "arm_id": lambda r: r.arm_id,
        "client_order_id": lambda r: r.client_order_id, "closed": lambda r: int(r.exit_utc is not None),
        "ts_ns": lambda r: _ns(r.signal_utc)})


def ledger_db(state_dir: str) -> Database:
    """aux.db, whose migration 16 holds the exploration ledger and lane L3's tables (20: BXR's virtual twins)."""
    return Database.open(state_dir, "aux")


# ------------------------------------------------------------------------------------------------ the engine's state
class Pending(FrozenRecord):
    """A candidate waiting to be sent: the rule's side, stop and target (USD/oz) and hold (bars of its timeframe)."""
    arm_id: str
    side: int
    bar_ts: UtcTimestamp                    # the signal bar's close (visible_at)
    stop_usd: float
    target_usd: float
    hold_bars: int
    struct_r: float | None = None           # BXR: the STRUCT target (R) its virtual BXT twin takes
    decision_utc: UtcTimestamp | None = None    # XC15 shifted past an open KA15: the rule's own decision close
    shifted: bool = False
    # a pyramid add (`exploration_pyramid`): its group (the first unit's client order id) and its level k (1..3);
    # `bar_ts` is the pass that saw the level reached, its id is the group's (`pending_id`)
    group_id: str | None = None
    add_no: int = 0
    # a box rule's broken box height (the red-box rule's `box_height`), judged by `entry_refusals.degenerate_box`
    # (loss attribution 2026-12-01: a zero-height box sent a $0.02 target); None for a rule without boxes
    box_height: float | None = None


class _ArmAgent:
    """What `Engine._execute` and `_adopt` read of an agent, for an arm: its tag (own magic), family, timeframe and a
    time barrier. A 15m+ candidate's barrier is its hold (base bars = hold_bars x tf / decision tf); a 1m/5m arm's is
    a backstop one base bar past its hold (the hold itself is `exits`, on the host clock). No exit policy."""

    def __init__(self, arm: Arm, decision_tf: str, hold_bars: int, target_r: float = 1.0):
        self.arm, self.agent_id, self.family, self.timeframe = arm, arm.tag, arm.family, arm.tf
        sec, base = tf_seconds(arm.tf), tf_seconds(decision_tf)
        bars = hold_bars if arm.tf not in SUB_15M else math.ceil(
            (math.ceil(hold_bars * sec / base) + 1) * base / sec)
        self.label_spec = BarrierSpec(target_atr=target_r, stop_atr=1.0, max_bars=max(0, bars - 1), name="exploration")
        self.exit_spec = None
        self.shadow_only = self.requires_tv = False


class Exploration:
    """The engine's exploration state: the arms, the ledger, the signals waiting, the rotation and what was read."""

    def __init__(self, eng: Engine, cfg: ExplorationConfig):
        from goldbot.research import arm_rules
        self.cfg = cfg
        self.broker = eng.cfg.broker_name             # the key its evidence is learnt and read under (ADR 0043 am.)
        # ADR 0058: a discovered arm (`spec_rule`) runs on a demo account only; refused here again whatever the config
        # said (the loader refuses it first, `config_for`), journalled as dropped like any arm that cannot run
        ok = [a for a in cfg.arms if a.spec.status == "run" and a.spec.rule in arm_rules.RULE_FUNCS
              and (a.spec.rule not in SPEC_RULES or eng.cfg.mode == "demo")]
        for name in [*cfg.dropped, *(a.arm_id for a in cfg.arms if a not in ok)]:
            # trading-safety L2: one bad arm never stops the engine; it is named and the others run
            # BACKLOG 117: a bad row never in a good spec is named with its reason; an engine incident of the review
            why = cfg.invalid.get(name, "not in the frozen spec, blocked there or no rule")
            log.warning("exploration arm %s dropped (%s)", name, why)
            eng.decisions.append({"ts": time.time(), "agent": PREFIX + name, "action": "exploration_arm_dropped",
                                  "arm": name, "why": why})
        self.arms = {a.arm_id: a for a in ok}
        self.by_key = {a.key: a for a in ok}
        self.db = ledger_db(eng.cfg.state_dir)
        self.queue: deque[Pending] = deque()
        self.last_arm: str | None = None
        self.last_bar: dict[str, pd.Timestamp] = {}
        self.last_close = eng._closed_through
        self.last_minute: pd.Timestamp | None = None
        self.waiting: pd.Timestamp | None = None       # the minute close whose broker bar the minute pass waits for
        # the 15m+ part a multi-book pass runs after every book's 1m/5m part (`on_pass_slow`): the tick and time its
        # 1m/5m part read and the orders that part sent
        self.slow_owed: tuple[Tick, pd.Timestamp, int] | None = None
        self.ahead_seen: pd.Timestamp | None = None   # the last bar skipped as ahead of the host clock (journalled once)
        self.open_loss: dict[int, float] = {}       # position id -> its loss at the gate's stop when sent
        self.weights_cache: tuple[pd.Timestamp, dict[str, float]] | None = None
        self.budget_cache: dict[Any, Any] = {}         # the daily budget's day and minute reads (`exploration_budget`)
        self.cost_scale: dict[str, float] = {}         # H-81 cost stop: arm -> its share's scale (`shares`)
        # ADR 0092 quant C2/C3: the engine cost of record the H-81 stop reprices on and the edge cap charges at (never
        # a live account's: it keeps the legacy table, safety review); the cap's last read (monotonic s, arms capped)
        self.cost_record: str | None = eng.cfg.cost_record if eng.cfg.mode != "live" else None
        self.edge_cap_read: tuple[float, set[str]] | None = None
        self.champion_seen: dict[str, tuple[pd.Timestamp | None, bool]] = {}
        # arms retired at their stop (`refresh_retired`), from the start every arm its spec row retires (`spec_retired`)
        self.retired: frozenset[str] = spec_retired(cfg) & frozenset(a.arm_id for a in ok)
        # a configured learning cohort member (ADR 0095) may enter again once `exploration_cohort.start` below runs:
        # its line says so instead of "no new entries" (SRE 2026-12-02; log only, the cohort itself decides)
        configured_cohort = frozenset(cfg.cohort.arms) if cfg.cohort is not None else frozenset()
        for a in sorted(self.retired):
            log.warning("exploration arm %s retired in the spec (%s): %s", a, self.arms[a].spec.retired_rule,
                        "the learning cohort decides next" if a in configured_cohort
                        else "no new entries, exits managed")
            eng.decisions.append({"ts": time.time(), "agent": PREFIX + a, "action": "exploration_arm_retired",
                                  "arm": a, "rule": self.arms[a].spec.retired_rule})
        # ADR 0061, second layer: every unqualified strategy arm, refused from the start as a spec retirement is (no new
        # entry; configured, so its open positions keep every exit); journalled once each, a spec retirement aside
        self.unqualified: dict[str, str] = {k: v for k, v in entry_refused(cfg).items() if k in self.arms}
        for a in sorted(set(cfg.hash_refused) & set(self.arms)):
            # plan 2026-11-07 WS-1: a row edited after it was frozen never stops the start; its entries are refused
            eng.decisions.append({"ts": time.time(), "agent": PREFIX + a, "action": "exploration_arm_hash_mismatch",
                                  "arm": a, "rule": self.unqualified.get(a, HASH_RULE)})
        for a in sorted(set(cfg.invalid) & set(self.arms)):
            # BACKLOG 117: kept from its last good row, entries refused, every exit managed (`arm_snapshot`)
            eng.decisions.append({"ts": time.time(), "agent": PREFIX + a, "action": "exploration_arm_invalid",
                                  "arm": a, "rule": self.unqualified.get(a, cfg.invalid[a])})
        for a in sorted(set(cfg.demoted) & set(self.arms)):
            # TWIN-LOAD-DEMOTE / EVIDENCE-AT-LOAD: could have sent and must not; entries refused, every exit managed
            eng.decisions.append({"ts": time.time(), "agent": PREFIX + a, "action": DEMOTED_ACTION, "arm": a,
                                  "rule": self.unqualified.get(a, cfg.demoted[a])})
        for a in sorted(set(self.unqualified) - self.retired - set(cfg.hash_refused) - set(cfg.invalid)
                        - set(cfg.demoted)):
            log.warning("exploration arm %s refused: %s", a, self.unqualified[a])
            eng.decisions.append({"ts": time.time(), "agent": PREFIX + a, "action": "exploration_arm_unqualified",
                                  "arm": a, "rule": self.unqualified[a]})
        self.retired = self.retired | frozenset(self.unqualified)
        # WS-4 (plan 2026-11-07): an arm whose timeframe is not in settings engine.timeframes_live (1d/1w ship dark) is
        # held as a retirement is (no new entry, exits managed); journalled once each at start
        live = set(eng.cfg.timeframes_live)
        for a in sorted(k for k, v in self.arms.items() if v.tf not in live and k not in self.retired):
            log.warning("exploration arm %s (%s) dark: its timeframe is not in engine.timeframes_live", a,
                        self.arms[a].tf)
            eng.decisions.append({"ts": time.time(), "agent": PREFIX + a, "action": "exploration_arm_dark", "arm": a,
                                  "tf": self.arms[a].tf})
            self.retired = self.retired | {a}
        # ADR 0095 (`exploration_cohort`): the account's demo learning cohort, retired arms whose order path opens
        # again inside the cohort's caps; set here, after every start refusal, so a member leaves `retired` only once
        from goldbot.engine import exploration_cohort
        self.cohort: frozenset[str] = frozenset()
        self.cohort_ok = False
        # (minute, open member positions, unrecorded closes): the cohort's read is redone when any of them changes
        self.cohort_read_at: tuple[pd.Timestamp, tuple[int, ...], tuple[int, ...]] | None = None
        self.cohort_warned = False
        self.cohort_loss: dict[str, float] = {}        # member -> its net loss since the cohort's start, last read
        self.cohort_week_loss: float | None = None     # the cohort's net loss this ISO week, last read
        self.cohort_week_told: pd.Timestamp | None = None
        # prereg-amendment-2026-11-26 (ADR 0097): the ISO weeks the journal says reached the shadow weekly cap, read
        # once per start (None: unread, every member refused on an unlimited account); a failed read journalled once
        self.cohort_shadow_weeks: frozenset[pd.Timestamp] | None = None
        self.cohort_shadow_warned = False
        exploration_cohort.start(eng, self)
        # amendment 2026-11-24: the replay-only arms whose rule still runs whatever refuses their entries (they send
        # nothing at all); not a row edited after it was frozen, a bad row kept from its last good one, nor a dark tf.
        # Never a 1d/1w arm (long_bars stamps its decision after its close; code review LOW-3), and never a dedicated
        # control without a retirement of its own: it stops with its learning arm at a runtime stop
        # (`exploration_learning._stop` puts it in `retired`), so its twin rows end with the arm's (quant C2)
        self.recording: frozenset[str] = frozenset(
            a for a, arm in self.arms.items()
            if (arm.spec.control_mode == "replay_only" or (cfg.cohort is not None and a in cfg.cohort.arms))
            and arm.tf in live
            and arm.tf not in LONG_TFS and a not in cfg.hash_refused and a not in cfg.invalid
            and not (dedicated_control_of(arm.spec) and not arm.spec.retired))
        for a in sorted(self.recording & self.retired):
            eng.decisions.append({"ts": time.time(), "agent": PREFIX + a, "action": "exploration_arm_replay_only",
                                  "arm": a, "rule": REPLAY_RULE})
        # (UTC day, replay records of refused arms that day), seeded from today's rows so a restart keeps the bound
        self.replay_day: tuple[str, int] = _replay_seed(eng, self)
        self.long: LongHistory | None = None            # the 1d/1w warm-up, read at their first close (long_bars)
        # ADR 0061 amendment 2026-11-01: each owner experiment running under its exemption, journalled once at start
        # with its last day (`research.arms.OWNER_EXPERIMENTS`); its expiry is re-read once a minute
        for a in sorted(k for k, v in self.arms.items() if v.spec.role == "owner_experiment" and k not in self.retired):
            log.warning("exploration arm %s runs as an owner experiment until %s (unqualified, ADR 0061 amendment)", a,
                        owner_experiment_until(a))
            eng.decisions.append({"ts": time.time(), "agent": PREFIX + a, "action": OWNER_EXPERIMENT_ACTION, "arm": a,
                                  "until": owner_experiment_until(a), "rule": OWNER_EXPERIMENT_RULE})
        self.owner_read: pd.Timestamp | None = None     # the minute the owner experiments' expiry was last read
        self.cost_read_at: pd.Timestamp | None = None   # the minute the cost arms' fills were last counted
        self.cost_read_warned = False                   # an unreadable count is journalled once until a read succeeds
        self.stop_exits_read = False                    # the stop-exit reads' counts were read (S0R enters only then)
        self.retired_read: pd.Timestamp | None = None
        # the 1m/5m arms refused new entries for good (`refresh_dormant`); their minute work is skipped
        self.dormant: frozenset[str] = frozenset()
        # BACKLOG 187: spec-retired arms found flat after a broker read (`exploration_deregister`): no signal or bar
        # work; still known to the exits and adoption
        self.deregistered: frozenset[str] = frozenset()
        self.dormant_read: pd.Timestamp | None = None
        self.retired_ok = False                         # a read has succeeded since the start: entries may go out
        self.lost_seen: dict[int, pd.Timestamp] = {}     # lost record -> the day it was last journalled
        # XC15 signals waiting for KA15 to close on a netting host (`shift_due`); in memory: one lost to a restart is
        # never entered, and a shifted entry is excluded from pairing anyway
        self.deferred: dict[str, Pending] = {}
        self.netting: bool | None = None                 # the terminal's margin mode, read once when first needed
        # the arms whose rule reads stored bars or a carried replica state, and what they read (exploration_context)
        from goldbot.engine.exploration_context import ArmContext, needs_context
        self.context = ArmContext(self.db, eng.store, eng.cfg.release_symbol, eng.cfg.account_id)
        self.needs_context = frozenset(a.arm_id for a in ok if needs_context(a.spec))
        self.held_back: dict[str, str] = {}             # arm -> why it is held back now (journalled once a change)
        # pyramid groups (`exploration_pyramid`): their terms from the first unit's ledger row, and the highest level
        # tried; both rebuilt from the ledger, the sent ids and the candidates after a restart
        self.groups: dict[str, Any] = {}
        self.ladder: dict[str, int] = {}
        # ADR 0061 amendment 2026-11-02 (`exploration_learning`): the learning arms and their dedicated controls send
        # nothing until a read of this host's ledger has succeeded (fail closed, as `retired_ok`); re-read once a minute
        from goldbot.engine import exploration_learning
        self.learning_group: frozenset[str] = exploration_learning.group(self)
        self.learning_ok = False
        self.learning_read_at: pd.Timestamp | None = None
        self.learning_warned = False
        self.learning_loss: dict[str, float] = {}      # arm -> realised loss since registration, from the last read
        exploration_learning.start(eng, self)
        # owner directive 2026-11-18, build 3 (`arm_registry`): the hot-loaded discovered arms. Their caps join the
        # gate's (`arm_registry.overlay`); no hot-loaded arm enters until a full validated load (`registry_ok`), and
        # until one has succeeded (`registry_settled`) no position is closed as an orphan (`exits`)
        from goldbot.engine import arm_registry
        self.hot_caps: dict[str, float] = {}
        self.hot_known: frozenset[str] = frozenset()
        self.hot_journalled: dict[str, str] = {}
        self.registry_ok = False
        self.registry_settled = False
        self.registry_fails = 0
        self.registry_read_at: pd.Timestamp | None = None
        self.registry_note: str | None = None
        self.registry_bad_since: float | None = None   # wall time the registry stopped verifying (health, R7)
        self.registry_core: Database | None = None     # core.db: the verified tip kept outside aux.db (R1)
        self.start_held: frozenset[str] = frozenset()  # remembered at a start that could not load: no entry (R3)
        self.orphan_hold_from: pd.Timestamp | None = None
        # ADR 0101: started at the first candidate queued while research.self_retrain.shadow_score is on
        self.shadow_scorer: shadow_scoring.ShadowScorer | None = None
        # the 1m/5m arms' minutes not in bars_1m yet at each decided minute (`_minutes`: the unbuilt ticks and the
        # fetched broker bars), so a scored vector reads the minutes its arm decided on (feature parity 2026-12-07)
        self.minute_tails: dict[pd.Timestamp, pd.DataFrame] = {}
        # dp-v1 (goldbot/engine/exit_policy.py): the served deep-policy heads; None in this release (no loader wired),
        # so a DP arm's ladder is `v4_only` and it sends nothing (G5)
        self.dp_heads: exit_policy.DpHeads | None = None
        # rl-v1 card 7 (`exit_policy.note_decision`): each family candidate's senders' decisions, as their logged
        # propensity of sending, so a lower sender decides only after every higher one (in memory, like the queue)
        self.family_decided: dict[exit_policy.CandidateKey, dict[str, tuple[float, bool]]] = {}
        # rl-v1 (goldbot/engine/rl_serve.py): dp-v1's served PCs for the `<ARM>RL` rows (`rl_serve.wire`, from the
        # engine service on an account that serves a variant); None: every RL decision is `rl_gate:stale`
        self.dp_serve: Any = None
        self.geo: geo_serve.GeoServe | None = None     # geo-v1 (S4 wires it on a geo_policy account); None: GEO rows off
        self.geo_store: geo_serve.GeoStore | None = None    # geo-v1's store alone: the mover reads it without `geo`
        arm_registry.init(eng, self)

    @classmethod
    def start(cls, eng: Engine) -> Exploration | None:
        cfg: ExplorationConfig | None = eng.cfg.exploration_config
        if cfg is None or not cfg.enabled:
            return None
        if eng.cfg.mode != "demo" or not eng.cfg.probe_only:
            raise ValueError("exploration runs on demo probe_only accounts only (plan 2026-10-25)")
        eng.decisions.append({"ts": time.time(), "agent": None, "action": "exploration_room_floor",
                              "losses": ARM_ROOM_LOSSES, "share_cap": SHARE_CAP})
        from goldbot.engine import exploration_pyramid
        ex = cls(eng, cfg)
        start_minute(eng, ex)
        exploration_pyramid.journal_start(eng, ex)
        return ex


def is_exploration(agent_id: str | None) -> bool:
    return bool(agent_id) and str(agent_id).startswith(PREFIX)


def agent_for(eng: Engine, tag: str | None) -> Specialist | None:
    ex = eng.exploration
    arm = ex.arms.get(str(tag).removeprefix(PREFIX)) if ex is not None and tag else None
    return _agent(eng, arm) if arm is not None else None


def _agent(eng: Engine, arm: Arm, hold_bars: int | None = None, target_r: float = 1.0) -> Specialist:
    hold = hold_bars if hold_bars is not None else int(arm.spec.params.get("hold_bars", 1))
    return cast("Specialist", _ArmAgent(arm, eng.cfg.decision_tf, hold, target_r))


def adoption(eng: Engine, p: Position) -> tuple[Specialist | None, str]:
    """An exploration position found with no order row: its arm from the comment's key (`ex<arm5>-`), else orphan
    (closed at once by `exits`)."""
    ex = eng.exploration
    c = str(p.comment or "")
    arm = ex.by_key.get(c[len(COMMENT):len(COMMENT) + 5]) if ex is not None and c.startswith(COMMENT) else None
    return (_agent(eng, arm), arm.tag) if arm is not None else (None, PREFIX + "orphan")


def order_id(eng: Engine, arm: Arm, bar_ts: pd.Timestamp) -> str:
    """`ex<arm5>-<epoch10>-<h8>`: 27 characters, the whole id fits MT5's 29-character comment (MT5_COMMENT_MAX)."""
    return make_order_id(eng.cfg.account_id, arm.arm_id, bar_ts)


def make_order_id(account_id: str, arm_id: str, bar_ts: pd.Timestamp) -> str:
    """`order_id` from the account and arm ids alone (the read decodes pyramid groups with it, no engine)."""
    h = hashlib.sha1(f"{account_id}|{arm_id}|{bar_ts.isoformat()}".encode()).hexdigest()[:8]
    key = hashlib.sha1(arm_id.encode()).hexdigest()[:5]
    return f"{COMMENT}{key}-{int(bar_ts.timestamp()):010d}-{h}"


def pending_id(eng: Engine, arm: Arm, s: Pending) -> str:
    """A candidate's id: its signal close's order id (a 1d/1w signal's decision close, `long_bars.origin`), a pyramid
    add's from its group (`exploration_pyramid.add_id`)."""
    if s.group_id is not None:
        from goldbot.engine.exploration_pyramid import add_id
        return add_id(eng, arm, s.group_id, s.add_no)
    return order_id(eng, arm, long_bars.origin(arm.tf, s.bar_ts, s.decision_utc))


def _open(eng: Engine) -> list[int]:
    return [pid for pid, t in eng.open.items() if is_exploration(t.agent_id)]


def _in_flight(eng: Engine) -> bool:
    from goldbot.engine import unconfirmed
    return any(o.status in ("sending", unconfirmed.AMBIGUOUS) and is_exploration(o.agent_id)
               for o in eng._orders.values())


# ------------------------------------------------------------------------------------------------ signals
def lookback(arm: SpecArm) -> int:
    """Bars of the arm's timeframe its rule reads live: the rule's own declared warm-up (`arm_rules.lookback_bars`:
    a `specialist` family's from its inputs, the band rules' LOOKBACK_BARS; a carried replica's context and lag,
    `exploration_context.replica_bars`), else LOOKBACK, never more than LOOKBACK_MAX_1M minutes of bars (a rule that
    needs more reads stored bars, `exploration_context.history_bars`). Arms expansion 2026-10-26, section 3: "The same function runs in the history
    matrix and live" holds only once the rule's indicators have forgotten their start; bounded, because the engine's
    whole 1m memory for every arm is ~30 s a close against L7's 10 s budget."""
    from goldbot.engine.exploration_context import replica_bars
    from goldbot.research.arm_rules import lookback_bars
    need = max(lookback_bars(arm, LOOKBACK), replica_bars(arm))
    return max(1, min(need, LOOKBACK_MAX_1M * 60 // tf_seconds(arm.timeframe)))


def _bars(frame_1m: pd.DataFrame, tf: str, through: pd.Timestamp, n: int = LOOKBACK) -> pd.DataFrame | None:
    """The store-schema bars of `tf` the rule reads, the last one closing exactly at `through`; None when that bar
    is not there. Counted in bars, never clock time (a weekend inside the window does not shorten it): the last
    (n + 1) bars' worth of 1m rows, at least LOOKBACK_1M of them; 1d reads every row."""
    return _shared_bars(frame_1m, tf, through, [n])[n]


def _shared_bars(frame_1m: pd.DataFrame, tf: str, through: pd.Timestamp,
                 ns: list[int]) -> dict[int, pd.DataFrame | None]:
    """`_bars(frame_1m, tf, through, n)` for every n in `ns`, with one resample of the longest slice (L7's 10 s a close:
    F2's 4,000 15m bars are the whole memory, and every 15m lookback used to resample its own slice of it). A shorter
    slice is the longer one's bars from the bar holding its first minute, that first bar rebuilt from the minutes the
    shorter slice has (it may start inside a bar), so each is exactly its own slice's resample (tested)."""
    rows = {n: max((n + 1) * tf_seconds(tf) // 60, LOOKBACK_1M) for n in ns}
    src = frame_1m[frame_1m["visible_at"] <= through]
    top = src if tf == "1d" else src.tail(max(rows.values(), default=0))
    full = top if tf == "1m" else resample_bars(top, tf)
    out: dict[int, pd.DataFrame | None] = {}
    for n in ns:
        bars = full
        if tf == "1m":
            bars = top.tail(rows[n])
        elif tf != "1d" and rows[n] < len(top) and not full.empty:
            sub = top.tail(rows[n])
            first = epoch_ns(pd.DatetimeIndex(sub["ts_utc"].iloc[:1]))[0]
            k = int(np.searchsorted(epoch_ns(pd.DatetimeIndex(full["ts_utc"])), first, side="right")) - 1
            rest = full.iloc[k + 1:]
            head = sub if rest.empty else sub[sub["ts_utc"] < rest["ts_utc"].iloc[0]]
            bars = pd.concat([resample_bars(head, tf), rest], ignore_index=True)
        bars = bars[bars["visible_at"] <= through].reset_index(drop=True)
        out[n] = None if bars.empty or pd.Timestamp(bars["visible_at"].iloc[-1]) != through else bars
    return out


def arm_bars(complete: pd.DataFrame, arm: SpecArm, through: pd.Timestamp) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    """What `step` hands the arm's rule at the close `through`: its `lookback` bars and the 1m bars from the first."""
    bars = _bars(complete, arm.timeframe, through, lookback(arm))
    if bars is None:
        return None
    return bars, complete[complete["ts_utc"] >= pd.Timestamp(bars["ts_utc"].iloc[0])].reset_index(drop=True)


def _signal(eng: Engine, ex: Exploration, arm: Arm, bars: pd.DataFrame, b1: pd.DataFrame,
            through: pd.Timestamp, spec_ctx: dict[str, Any] | None = None, late: bool = False,
            filter_close: pd.DatetimeIndex | None = None) -> None:
    """The arm's frozen rule (`arm_rules.screened`: its window, the common filters, its stop band) on the bars up to
    `through`; a candidate on the bar that just closed is queued with its own stop, target and hold. One its stop band
    skips is journalled and recorded blocked with its propensity (`_skipped`). A rule that raises is journalled
    (`exploration_rule_error`) and the other arms go on. `late` (the minute pass decided without the last minute's
    broker bar): a rule reading tick volume (`arm_rules.reads_volume`) has its candidate on that bar blocked
    BROKER_BAR_LATE the same way (prereg-2026-10-27-scalp-volume.md amendment (d)). `filter_close`: where the common
    filters judge each bar (a 1d/1w arm's entry closes, `long_bars.step`; ADR 0081)."""
    from goldbot.research import arm_rules
    if silent(ex, arm.arm_id) or ex.last_bar.get(arm.arm_id) == through:
        return
    ex.last_bar[arm.arm_id] = through
    try:
        ctx = arm_rules.RuleContext(bars=bars, b1=b1, blackout_lo=np.zeros(0, dtype=np.int64),
                                    blackout_hi=np.zeros(0, dtype=np.int64), spec_ctx=spec_ctx,
                                    filter_close=filter_close)
        c, skipped = arm_rules.screened(arm.spec, ctx)
    except Exception as exc:
        log.warning("exploration arm %s rule failed (%s)", arm.arm_id, type(exc).__name__)
        eng.decisions.append({"ts": time.time(), "agent": arm.tag, "action": "exploration_rule_error",
                              "error": type(exc).__name__})
        return
    if late and arm_rules.reads_volume(arm.spec):
        now_rows = c["idx"] == len(bars) - 1
        skipped = pd.concat([skipped, c[now_rows].assign(reason=BROKER_BAR_LATE)], ignore_index=True)
        c = c[~now_rows]
    for p in _pending(arm, c[c["idx"] == len(bars) - 1], through):
        # a member the demo learning cohort stopped records replay-only again (ADR 0095, `exploration_cohort.refresh`)
        if arm.spec.control_mode == "replay_only" or (arm.arm_id in ex.retired and arm.arm_id in ex.recording):
            _replay(eng, ex, arm, p)                    # recorded now, never queued: nothing can send it
        else:
            ex.queue.append(p)
    gone = skipped[skipped["idx"] == len(bars) - 1]
    for p, why in zip(_pending(arm, gone, through), gone["reason"].astype(str)):
        _skipped(eng, ex, arm, p, why)
    if arm.spec.rule in ("redbox_break", "redbox_control"):     # the red-box week's review features (journal only)
        from goldbot.engine import redbox_week
        redbox_week.journal(eng, ex, arm, c, skipped, bars, through)


REPLAY_RULE = "replay-only recording (prereg-amendment-2026-11-24-replay-only-retired-arms.md)"


def silent(ex: Exploration, arm_id: str) -> bool:
    """The arm's rule does not run: it may send no entry (`retired`) and does not record replay-only (`recording`)."""
    return arm_id in ex.retired and arm_id not in ex.recording


def _utc_day(eng: Engine) -> str:
    """The engine clock's UTC day (YYYY-MM-DD)."""
    return pd.Timestamp(eng.clock()).tz_convert("UTC").strftime("%Y-%m-%d")


def _replay_seed(eng: Engine, ex: Exploration) -> tuple[str, int]:
    """(today, the records already written today by this book's refused recording arms): the cap's counter at the
    start (code review LOW-1). Unreadable: (today, 0), logged; the cap is a load bound, not a safety one."""
    arms = sorted(ex.recording & ex.retired)
    if not arms:
        return "", 0                                   # nothing to bound: the clock is read at the first record
    day = _utc_day(eng)
    lo = pd.Timestamp(day, tz="UTC")
    try:
        with ex.db.connection() as conn:
            (n,) = conn.execute(
                f"SELECT COUNT(*) FROM exploration_obs WHERE account_id = ? AND decision_ns >= ? AND decision_ns < ? "
                f"AND arm_id IN ({','.join('?' * len(arms))})",
                (eng.cfg.account_id, _ns(lo), _ns(lo + pd.Timedelta(days=1)), *arms)).fetchone()
    except Exception as exc:
        log.warning("exploration: today's replay records unreadable (%s); the cap counts from 0", type(exc).__name__)
        return day, 0
    return day, int(n)


def _replay_room(eng: Engine, ex: Exploration, arm: Arm, at: pd.Timestamp) -> bool:
    """Whether a record of `arm` fits the day's bound: always for an arm that may enter; for a refused recording arm
    at most REPLAY_RETIRED_DAILY_CAP a UTC day per book (amendment 2026-11-24; the first record over it is journalled
    `exploration_replay_cap` at `at`, the rest dropped quietly; that day is void for every reader of these rows). The
    day is the engine clock's (trading-safety L1): bar closes of mixed timeframes interleave either side of midnight."""
    if arm.arm_id not in ex.retired or arm.arm_id not in ex.recording:
        return True
    day = _utc_day(eng)
    n = ex.replay_day[1] + 1 if ex.replay_day[0] == day else 1
    ex.replay_day = (day, n)
    if n <= REPLAY_RETIRED_DAILY_CAP:
        return True
    if n == REPLAY_RETIRED_DAILY_CAP + 1:
        log.warning("exploration: replay records of refused arms reached %d on %s; the rest of the day is not recorded",
                    REPLAY_RETIRED_DAILY_CAP, day)
        eng.decisions.append({"ts": at.isoformat(), "agent": None, "action": "exploration_replay_cap", "day": day,
                              "cap": REPLAY_RETIRED_DAILY_CAP, "arm": arm.arm_id})
    return False


def _replay(eng: Engine, ex: Exploration, arm: Arm, s: Pending) -> None:
    """A replay-only arm's candidate (amendments 2026-11-15 and 2026-11-24): journalled `exploration_refused:replay_only`
    and recorded blocked `replay_only`, mu 0, for the r2 replay to label; never queued, so no budget, RiskGate, order
    intent or order core ever sees it. A refused recording arm's records are bounded a day per book (`_replay_room`).
    While the book warms (`books.warming`) the record is blocked `book_warming` instead."""
    from goldbot.engine import books
    if not _replay_room(eng, ex, arm, s.bar_ts):
        return
    # trading-safety L3: before the book's history backfill completes, its bars are not the history run's; recorded
    # `book_warming` as a queued signal would be, so no reader takes it for a replay twin
    why = "book_warming" if books.warming(eng) else "replay_only"
    eng.decisions.append({"ts": s.bar_ts.isoformat(), "agent": arm.tag, "proposal": pending_id(eng, arm, s),
                          "action": "exploration_refused:" + why, "arm": arm.arm_id, "tf": arm.tf})
    candidate(eng, ex, s, s.bar_ts, why, mu=0.0)


def _pending(arm: Arm, rows: pd.DataFrame, through: pd.Timestamp) -> list[Pending]:
    """Candidate rows (side, risk_usd, target_r, max_bars; a BXR's struct_r) as signals with their own stop, target
    and hold. An arm with pyramid adds has no profit target (quant Q3 2026-11-01: the group exits together at its stop
    or its end), so its target is `exploration_pyramid.NO_TARGET_R` R, live and in the shadow replay alike."""
    from goldbot.engine.exploration_pyramid import NO_TARGET_R
    struct = rows["struct_r"].to_numpy(dtype=float) if "struct_r" in rows.columns else [None] * len(rows)
    box = rows["box_height"].to_numpy(dtype=float) if "box_height" in rows.columns else [None] * len(rows)
    return [Pending(arm_id=arm.arm_id, side=int(side), bar_ts=through, stop_usd=float(risk),
                    target_usd=(NO_TARGET_R if arm.adds > 0 else float(target_r)) * float(risk),
                    hold_bars=int(max_bars) + 1,
                    struct_r=None if struct_r is None else float(struct_r),
                    box_height=None if height is None else float(height))
            for side, risk, target_r, max_bars, struct_r, height in zip(rows["side"].to_numpy(dtype=int),
                                                                        rows["risk_usd"].to_numpy(dtype=float),
                                                                        rows["target_r"].to_numpy(dtype=float),
                                                                        rows["max_bars"].to_numpy(dtype=int), struct,
                                                                        box, strict=True)]


def _skipped(eng: Engine, ex: Exploration, arm: Arm, s: Pending, why: str) -> None:
    """Arms expansion 2026-10-26, section 4: "A candidate outside its £ cap or stop band is skipped and logged with its
    propensity": journalled (`exploration_skipped:<why>`, the arm's share of its pot as `propensity`, as `_send`'s
    refusals) and recorded blocked with its reason (`candidate`: mu 0, so off-policy estimates stay unbiased). Best
    effort: a failure here is logged and never stops the other arms' signals. A refused recording arm's skipped
    candidates (RBRC*, spec controls) count against its day's bound (`_replay_room`)."""
    if not _replay_room(eng, ex, arm, s.bar_ts):
        return
    try:
        share = shares(ex, s.bar_ts).get(arm.arm_id)
        eng.decisions.append({"ts": s.bar_ts.isoformat(), "agent": arm.tag, "proposal": pending_id(eng, arm, s),
                              "action": "exploration_skipped:" + why, "arm": arm.arm_id, "tf": arm.tf,
                              "style": arm.style, "stop_usd": round(s.stop_usd, 4),
                              "propensity": round(share, 4) if share is not None else None})
        candidate(eng, ex, s, s.bar_ts, why, share)
    except Exception as exc:
        log.warning("exploration arm %s: skipped candidate not logged (%s)", arm.arm_id, type(exc).__name__)


def step(eng: Engine, close_ts: pd.Timestamp) -> bool:
    """At a base bar close (after the engine's decisions): the 15m+ arms whose bar closes now queue their signals.
    False when the close is deferred: on the live clock a close more than CLOCK_AHEAD_S after the host clock is a
    broker-clock fault (live 2026-10-26: server_tz Athens after EU DST against the broker's NY+7 stamped the 06:00 bar
    07:00). It is journalled once (`exploration_clock_ahead`) and nothing is evaluated or recorded: its candidate ids
    are the real bar's, and a refused record would shadow the real candidates (first record stands). The caller
    tries again on later passes, so the bar is evaluated once the host clock reaches it."""
    ex = eng.exploration
    if ex is None:
        return True
    if eng.cfg.live_clock and (ahead := (close_ts - eng.clock()).total_seconds()) > CLOCK_AHEAD_S:
        if ex.ahead_seen != close_ts:
            ex.ahead_seen = close_ts
            log.warning("exploration: bar %s closes %.0f s after the host clock; deferred (clock fault)", close_ts,
                        ahead)
            eng.decisions.append({"ts": time.time(), "agent": None, "action": "exploration_clock_ahead",
                                  "bar": close_ts.isoformat(), "ahead_s": round(ahead, 3)})
        return False
    release_shifted(eng, ex, close_ts)
    arms = [a for a in ex.arms.values() if a.tf not in SUB_15M and a.arm_id not in ex.deregistered]
    if not arms or eng.bars_1m.empty:
        return True
    complete = eng.bars_1m[eng.bars_1m["visible_at"] <= close_ts]
    if any(a.tf in LONG_TFS for a in arms):            # 1d/1w: their warm-up and their own closes (long_bars)
        long_bars.step(eng, ex, [a for a in arms if a.tf in LONG_TFS], complete, close_ts)
        arms = [a for a in arms if a.tf not in LONG_TFS]
    for arm in (a for a in arms if a.arm_id in ex.needs_context):
        _with_context(eng, ex, arm, complete, close_ts)
    arms = [a for a in arms if a.arm_id not in ex.needs_context]
    # one resample per timeframe (`_shared_bars`), one slice per lookback, shared by the arms that read it
    for tf in sorted({a.tf for a in arms}, key=tf_seconds):
        if not is_bar_close(tf, close_ts):
            continue
        group = [a for a in arms if a.tf == tf]
        ns = sorted({lookback(a.spec) for a in group})
        for n, bars in _shared_bars(complete, tf, close_ts, ns).items():
            if bars is None:
                continue
            b1 = complete[complete["ts_utc"] >= pd.Timestamp(bars["ts_utc"].iloc[0])].reset_index(drop=True)
            for arm in (a for a in group if lookback(a.spec) == n):
                _signal(eng, ex, arm, bars, b1, close_ts)
    return True


def _anchor_open(eng: Engine, ex: Exploration) -> bool:
    """A KA15 (`clock_anchor`) position of this host is open, or its order is still being sent."""
    from goldbot.engine import unconfirmed
    ka = {PREFIX + a.arm_id for a in ex.arms.values() if a.family == "clock_anchor"}
    return any(t.agent_id in ka for t in eng.open.values()) or any(
        o.status in ("sending", unconfirmed.AMBIGUOUS) and o.agent_id in ka for o in eng._orders.values())


def _nets(eng: Engine, ex: Exploration) -> bool:
    """The terminal nets positions per symbol (MT5 margin mode netting or exchange), read once; an unreadable mode is
    hedging (no shift), the only mode the engine starts on (`accounts.verify_terminal_account`)."""
    if ex.netting is None:
        try:
            ex.netting = getattr(eng.broker.account(), "margin_mode", None) in ("netting", "exchange")
        except Exception:
            return False
    return bool(ex.netting)


def shift_due(eng: Engine, ex: Exploration, arm: Arm) -> bool:
    """Arms 8.9: "If KA15 is open on a netting host, XC15 enters at the next 15m close and the shift is recorded"
    (`arm_rules_clock_box.shift_control`). True for an XC15 (`clock_anchor_control`) signal on a netting host while a
    KA15 position is open or being sent. On a hedging host never: both are held side by side."""
    return arm.family == "clock_anchor_control" and _nets(eng, ex) and _anchor_open(eng, ex)


def defer(eng: Engine, ex: Exploration, s: Pending, now: pd.Timestamp) -> None:
    """Hold an XC15 signal behind an open KA15 (journalled `exploration_shifted`; its candidate is recorded when it
    enters): `release_shifted` queues it at the first 15m close KA15 is not open, as `shift_control` schedules it."""
    if s in ex.queue:
        ex.queue.remove(s)
    ex.deferred[s.arm_id] = s.model_copy(update={"decision_utc": s.decision_utc or s.bar_ts, "shifted": True})
    eng.decisions.append({"ts": now.isoformat(), "agent": PREFIX + s.arm_id, "action": "exploration_shifted",
                          "decision": (s.decision_utc or s.bar_ts).isoformat()})


def release_shifted(eng: Engine, ex: Exploration, close_ts: pd.Timestamp) -> None:
    """At each 15m close: a deferred XC15 whose KA15 is no longer open is queued at this close (its entry), keeping
    its decision close and `shifted` (8.13: "excluded from pairing. It is still logged"). An entry the common filters
    refuse at the new close (rollover, Friday from 19:00 UTC) is dropped and journalled `exploration_shift_dropped`."""
    import numpy as np

    from goldbot.research.arm_rules import common_filter_ok
    if not ex.deferred or int(close_ts.timestamp()) % tf_seconds(SHIFT_TF) or _anchor_open(eng, ex):
        return
    empty = np.zeros(0, dtype=np.int64)
    for arm_id, s in list(ex.deferred.items()):
        del ex.deferred[arm_id]
        if arm_id not in ex.arms or not bool(common_filter_ok(pd.DatetimeIndex([close_ts]), empty, empty)[0]):
            eng.decisions.append({"ts": close_ts.isoformat(), "agent": PREFIX + arm_id,
                                  "action": "exploration_shift_dropped", "decision": str(s.decision_utc)})
            continue
        ex.queue.append(s.model_copy(update={"bar_ts": close_ts}))
def _with_context(eng: Engine, ex: Exploration, arm: Arm, complete: pd.DataFrame, close_ts: pd.Timestamp) -> None:
    """An arm whose rule reads stored bars or a carried replica state (`exploration_context`): its inputs at this close,
    or held back (`exploration_held_back`, journalled once each time the reason changes) and nothing queued. A
    retired arm reads nothing."""
    from goldbot.engine.exploration_context import NO_BAR
    if silent(ex, arm.arm_id) or not is_bar_close(arm.tf, close_ts):
        return
    got = ex.context.inputs(arm.spec, complete, close_ts)
    if isinstance(got, str):
        if got != NO_BAR and ex.held_back.get(arm.arm_id) != got:
            ex.held_back[arm.arm_id] = got
            log.info("exploration arm %s held back at %s: %s", arm.arm_id, close_ts, got)
            eng.decisions.append({"ts": time.time(), "agent": arm.tag, "action": "exploration_held_back",
                                  "reason": got, "bar": close_ts.isoformat()})
        return
    ex.held_back.pop(arm.arm_id, None)
    _signal(eng, ex, arm, got.bars, got.b1, close_ts, got.spec_ctx)


def _minutes(eng: Engine, ex: Exploration, now: pd.Timestamp) -> None:
    """The 1m/5m arms: once a minute is GRACE_S past its close, the complete minutes (bars_1m and the engine's
    unbuilt ticks, both copied, never written) are read and the arms whose bar closed queue their signals, each on
    its own `lookback` bars (H-81's Z7 reads ten trading days of 5m closes, Z9 a 1h EMA50).
    With broker bars on (engine/broker_bars.py), every minute whose broker bar has been fetched is the broker's, and
    the pass waits for the bar of the minute just closed as a decision close does (`broker_bars.awaiting`: at most
    HOLD past close + GRACE, while no finished call has covered it). H-81's volume rules compare "v = the bar's tick
    volume (... MT5 `tick_volume` live)" with its own trailing median "on the same feed"; the unbuilt minute's
    sampled quotes (at most four a second at the 0.25 s loop) are another feed, so Z1P, whose v_t was that count set
    against the broker's tick volumes, never fired live (2026-10-27: 0 candidates against 11.7 a day). Past the hold
    the minute is decided on what is there (sampled), as the engine's own closes are, except by a volume rule: its
    candidate is blocked BROKER_BAR_LATE (amendment (d), `_signal`). A minute waited for or decided without its bar is
    journalled WAIT_ACTION with the wait (`hold_ms`, from close + GRACE_S) and `late`."""
    from goldbot.engine import broker_bars
    through = (now - pd.Timedelta(seconds=GRACE_S)).floor("min")
    if ex.last_minute is not None and through <= ex.last_minute:
        return
    arms = [a for a in ex.arms.values() if a.tf in SUB_15M and a.arm_id not in ex.dormant | ex.deregistered
            and int(through.timestamp()) % tf_seconds(a.tf) == 0]
    minute = through - pd.Timedelta(minutes=1)
    if arms and broker_bars.awaiting(eng, minute, now):
        ex.waiting = through    # the minute's broker bar is on its way: a later pass decides this close
        return
    ex.last_minute = through
    tfs = sorted({a.tf for a in arms}, key=tf_seconds)
    if not tfs:
        return
    late = broker_bars.missed(eng, minute)
    if late or ex.waiting == through:
        hold_ms = round(max(0.0, (now - through).total_seconds() - GRACE_S) * 1000)
        eng.decisions.append({"ts": now.isoformat(), "agent": None, "action": WAIT_ACTION, "bar": through.isoformat(),
                              "hold_ms": hold_ms, "late": late})
    # bars, never clock time (`_bars`)
    rows = max(max(tf_seconds(a.tf) * (lookback(a.spec) + 1) // 60 for a in arms), LOOKBACK_1M)
    b = eng.bars_1m
    extra: list[pd.DataFrame] = []
    ticks = [t for t in eng.ticks if t.ts_utc < through]
    if ticks:
        extra.append(ticks_to_1m(pd.DataFrame({"ts_utc": [t.ts_utc for t in ticks], "bid": [t.bid for t in ticks],
                                               "ask": [t.ask for t in ticks]}), weekend_lane.bar_table(eng)))
    extra.append(broker_bars.fetched(eng, through))     # last, so a minute's broker bar wins over its sampled one
    extra = [p for p in extra if not p.empty]
    shadow_scoring.note_minutes(eng, ex, through, extra)     # the scorer's vector reads these minutes too (never written)
    parts = ([b.tail(rows)] if not b.empty else []) + extra
    if not parts:
        return
    frame = pd.concat(parts, ignore_index=True) if len(parts) > 1 else parts[0]
    frame = frame.drop_duplicates("ts_utc", keep="last").sort_values("ts_utc").reset_index(drop=True)
    frame = frame[frame["visible_at"] <= through].reset_index(drop=True)
    for tf in tfs:
        group = [a for a in arms if a.tf == tf]
        for n, bars in _shared_bars(frame, tf, through, sorted({lookback(a.spec) for a in group})).items():
            if bars is not None:
                for arm in (a for a in group if lookback(a.spec) == n):
                    _signal(eng, ex, arm, bars, frame, through, late=late)


def start_minute(eng: Engine, ex: Exploration) -> None:
    """Backlog 174, at the engine's start on the host clock (`live_clock`, the engine service): every minute complete
    by now (`_minutes`' own rule) counts as decided. The last decided minute is kept in memory only, so a start inside
    the minute the previous engine decided last would decide it again, and a signal refused there (spread, heat,
    budget) could pass at a later price inside its staleness; sent ids stop only a signal that was sent. With or
    without an orders file (a fresh account restarted before its first saved close too). At most one minute's
    signals are lost to a restart, never one decided twice. The tick clock (replays, tests) has no wall time to start
    from: as before. Journalled `exploration_start_minute`."""
    if not eng.cfg.live_clock:
        return
    ex.last_minute = (eng.clock() - pd.Timedelta(seconds=GRACE_S)).floor("min")
    eng.decisions.append({"ts": time.time(), "agent": None, "action": "exploration_start_minute",
                          "minute": ex.last_minute.isoformat()})


def due(ex: Exploration | None, now: pd.Timestamp) -> bool:
    """A decision waits on this book's pass (live demo issue 2026-11-03: on 20 books the 1m controls fire together and
    "later books' S0 decisions exceed the 10 s stale limit"): a signal is queued, or a 1m/5m arm's minute is past
    its GRACE_S and not decided yet (`_minutes`; a `dormant` arm's minute never is). Read only, no broker call;
    `books.account_pass` runs due books first."""
    if ex is None:
        return False
    return bool(ex.queue) or _minute_due(ex, now)


def _minute_due(ex: Exploration, now: pd.Timestamp) -> bool:
    through = (now - pd.Timedelta(seconds=GRACE_S)).floor("min")
    if ex.last_minute is not None and through <= ex.last_minute:
        return False
    gone = ex.dormant | ex.deregistered
    return any(a.tf in SUB_15M and a.arm_id not in gone and int(through.timestamp()) % tf_seconds(a.tf) == 0
               for a in ex.arms.values())


def fast_pending(ex: Exploration | None, now: pd.Timestamp) -> bool:
    """1m/5m work waits on this book (vantage-demo refusals 2026-11-10, fix 3: "a pass that starts within GRACE_S does
    not run a non-due book's boundary work first"): a 1m/5m signal is queued (sent once its send delay is over, or
    refused stale), or a 1m/5m arm's minute has closed and is not decided yet, inside its GRACE_S too. Read only;
    `books.account_pass` starts no book's 15m+ part (`on_pass_slow`) while it holds."""
    if ex is None:
        return False
    return any(ex.arms[s.arm_id].tf in SUB_15M for s in ex.queue) or \
        _minute_due(ex, now + pd.Timedelta(seconds=GRACE_S))


SPLIT = "_exploration_split"   # set on the engine by `books.account_pass` (a `SplitPass`) while a multi-book pass runs


class SplitPass:
    """What a multi-book pass (`books.account_pass`) gives the 15m+ parts it runs after every book's 1m/5m part: the
    quote reader a send re-reads its book's quote from (code review LOW 2 / trading-safety 5), and the engine's
    `_auto_paused` when the pass started, so an order that raised on any book this pass holds every later 15m+ send
    (trading-safety 6)."""

    __slots__ = ("paused", "quote")

    def __init__(self, quote: Callable[[str], Tick], paused: tuple[pd.Timestamp, str] | None) -> None:
        self.quote, self.paused = quote, paused


def on_pass(eng: Engine, tick: Tick) -> None:
    """Every engine pass with a quote, after its exits and its bar close: queue the arms' new signals and send. Never
    raises (an error is journalled `exploration_error`; the pass and every exit go on).

    Vantage-demo refusals 2026-11-10 (SRE diagnosis, fix 2: "run _minutes/_enter for SUB_15M arms before step() and
    exploration_learning.refresh"): the 1m/5m part (`_fast`: the cheap reads, the minute's decisions and a send) runs
    first, the 15m+ part (`_slow`: the learning read, the 15m+ close step and a send) after it, so a 1m signal (10 s
    stale limit) never waits for the 2-5 s close step. In a multi-book pass (`SPLIT` set) the 15m+ part is left owed
    (`Exploration.slow_owed`) and `books.account_pass` runs it (`on_pass_slow`) once every book's 1m/5m part ran.
    Only the order changes: every refusal, gate call and journal row is the one the single step made, and a book's
    two sends together take at most PER_PASS orders."""
    ex = eng.exploration
    if ex is None:
        return
    shadow_scoring.mark_pass(ex, True)  # ADR 0101 (F1 of #463): the scoring worker waits while a pass runs
    try:
        now = eng._now(tick)
        _pyramid(eng, ex, now, tick)    # safety S3: the group stops first, in their own try, whatever fails after
        sent = _fast(eng, ex, now, tick)
        if sent is None:                # it raised: no 15m+ work this pass either, as before
            return
        if eng.__dict__.get(SPLIT):
            ex.slow_owed = (tick, now, sent)
            return
        _slow(eng, ex, tick, now, sent)
    finally:
        shadow_scoring.mark_pass(ex, False)


def on_pass_slow(eng: Engine) -> None:
    """The active book's owed 15m+ part (`on_pass`), on the tick its 1m/5m part read this pass; none owed, nothing.
    Never raises."""
    ex = eng.exploration
    if ex is None or ex.slow_owed is None:
        return
    tick, at, sent = ex.slow_owed
    ex.slow_owed = None
    shadow_scoring.mark_pass(ex, True)
    try:
        _slow(eng, ex, tick, at, sent)
    finally:
        shadow_scoring.mark_pass(ex, False)


def _fast(eng: Engine, ex: Exploration, now: pd.Timestamp, tick: Tick) -> int | None:
    """The cheap reads, the 1m/5m arms' minute and a send: the orders sent, or None when a step raised (journalled).
    The learning read runs here only when a 1m/5m arm waits on it (its entries read it), else first in `_slow`."""
    from goldbot.engine import books, exploration_cohort, exploration_learning
    try:
        with books.phase(eng, "exploration:reads"):
            refresh_retired(eng, ex, now)
            refresh_cost_reads(eng, ex, now)
            refresh_dormant(eng, ex, now)
            exploration_cohort.refresh(eng, ex, now)
        # quant C1 (review of R118): also when a learning-group signal is queued, whatever its timeframe, as this part
        # may send it
        if any(ex.arms[a].tf in SUB_15M for a in ex.learning_group - ex.retired) or \
                any(s.arm_id in ex.learning_group for s in ex.queue):
            books.timed(eng, "exploration:learning", exploration_learning.refresh, eng, ex, now)
        books.timed(eng, "exploration:reads", refresh_owner_experiments, eng, ex, now)
        books.timed(eng, "exploration:minutes", _minutes, eng, ex, now)
        return _entries(eng, ex, now, tick, PER_PASS)
    except Exception as exc:
        _failed(eng, exc)
        return None


def _slow(eng: Engine, ex: Exploration, tick: Tick, at: pd.Timestamp, sent: int) -> None:
    """The learning read (once a minute), the 15m+ close step and a send of what is left of PER_PASS. `now` is read
    again before the send (on the live clock this part runs later than the 1m/5m part, `at`, and a signal's age is
    judged on the time it is sent). An order that raised in the 1m/5m part (`_auto_paused` at `at`) or, in a
    multi-book pass, on any book since the pass started holds this part's send (trading-safety M1 and 6). In a
    multi-book pass the send prices on the book's quote read again now (`SplitPass.quote`; code review LOW 2,
    trading-safety 5); a quote that cannot be read or breaks the tick rules (`Engine._quote_fault`) holds the send to
    a later pass, the signals kept.

    Build 3: the hot-loaded arm registry is read here, first (`arm_registry.refresh`, once a minute, gold's book
    only). Its arms are 15m+ only (`StrategySpec` timeframes), so the read, its core.db tip and its terminal demo check
    never sit in front of a 1m/5m send (vantage-demo refusals 2026-11-10: the fast part stays cheap)."""
    from goldbot.engine import arm_registry, books, exploration_learning
    split: SplitPass | None = eng.__dict__.get(SPLIT)
    now = eng._now(tick)
    try:
        books.timed(eng, "exploration:reads", arm_registry.refresh, eng, ex, now)
        books.timed(eng, "exploration:learning", exploration_learning.refresh, eng, ex, now)
        ct = eng._closed_through
        if ct is not None and (ex.last_close is None or ct > ex.last_close) and \
                books.timed(eng, "exploration:step", step, eng, ct):
            ex.last_close = ct                      # a deferred close (clock ahead) is tried again next pass
        paused = eng._auto_paused
        if paused is not None and (paused[0] == at or (split is not None and paused != split.paused)):
            sent = PER_PASS
        if split is not None and ex.queue and sent < PER_PASS:
            try:
                fresh: Tick | None = split.quote(eng.cfg.symbol)
                if fresh is not None and eng._quote_fault(fresh) is not None:
                    fresh = None
            except Exception:
                fresh = None
            if fresh is None:
                log.warning("%s: quote unreadable for the 15m+ send; its signals wait for a later pass",
                            eng.cfg.symbol)
                sent = PER_PASS
            else:
                tick = fresh
        _entries(eng, ex, eng._now(tick), tick, PER_PASS - sent)
    except Exception as exc:
        _failed(eng, exc)


def _entries(eng: Engine, ex: Exploration, now: pd.Timestamp, tick: Tick, limit: int) -> int:
    """The queue's entries, at most `limit` orders (`_enter`), or every signal refused `book_warming` or
    `arm_status_unread` as before: the orders sent."""
    from goldbot.engine import books
    if ex.queue and books.warming(eng):     # the book's history backfill has not completed: no entry yet
        _block(eng, ex, list(ex.queue), now, "book_warming")
    if ex.queue and not ex.retired_ok:      # fail closed: the retired arms are not known yet
        _block(eng, ex, list(ex.queue), now, "arm_status_unread")
    elif ex.queue:
        return books.timed(eng, "exploration:entry", _enter, eng, ex, now, tick, limit)
    return 0


def _failed(eng: Engine, exc: BaseException) -> None:
    log.error("exploration pass failed; no exploration entry this pass", exc_info=exc)
    eng.decisions.append({"ts": time.time(), "agent": None, "action": "exploration_error",
                          "error": type(exc).__name__})


def _pyramid(eng: Engine, ex: Exploration, now: pd.Timestamp, tick: Tick) -> None:
    """The pyramid groups' stops and adds (`exploration_pyramid.pyramid`); an error is journalled
    (`exploration_pyramid_error`) and the pass goes on."""
    if not any(a.adds for a in ex.arms.values()):
        return
    from goldbot.engine.exploration_pyramid import pyramid
    try:
        pyramid(eng, ex, now, tick)
    except Exception as exc:
        log.exception("exploration pyramid failed; tried again next pass")
        eng.decisions.append({"ts": time.time(), "agent": None, "action": "exploration_pyramid_error",
                              "error": type(exc).__name__})


def refresh_retired(eng: Engine, ex: Exploration, now: pd.Timestamp) -> None:
    """Once a minute: the arms of this host's broker retired at their pre-registered stop (aux.db
    `exploration_arm_status`, written by the daily review). A newly retired arm is journalled
    (`exploration_arm_retired`) and its waiting signals are recorded blocked `arm_retired`. Read errors keep the set
    already known (a retirement is permanent). Entries only: nothing here touches an open position."""
    minute = now.floor("min")
    if ex.retired_read == minute:
        return
    ex.retired_read = minute
    try:
        with ex.db.connection() as conn:
            rules = {str(a): str(r) for a, r in conn.execute(
                "SELECT arm_id, rule FROM exploration_arm_status WHERE broker = ? AND status = 'retired'",
                (ex.broker,))}
    except Exception as exc:
        log.warning("exploration retired arms unreadable (%s): the known set stands%s", type(exc).__name__,
                    "" if ex.retired_ok else "; no entry until it is read")
        return
    ex.retired_ok = True
    # ADR 0095: a cohort member is retired already; its cohort caps replace the daily review's evidence stops, and
    # only those (any other retirement, e.g. the arm lifecycle's, is honoured: trading-safety L3)
    from goldbot.engine.exploration_cohort import evidence_stop, members
    got = {a for a, rule in rules.items() if a not in members(ex) or not evidence_stop(rule)}
    new = sorted((got & set(ex.arms)) - ex.retired)
    if not new:
        return
    ex.retired = ex.retired | frozenset(new)
    for arm_id in new:
        log.warning("exploration arm %s retired at its pre-registered stop: no new entries", arm_id)
        eng.decisions.append({"ts": now.isoformat(), "agent": PREFIX + arm_id, "action": "exploration_arm_retired",
                              "arm": arm_id})
    _block(eng, ex, [s for s in ex.queue if s.arm_id in ex.retired], now, "arm_retired")


def terminal_refusal(eng: Engine, ex: Exploration, arm: Arm, now: pd.Timestamp) -> str | None:
    """Why `arm` can take no new entry again, or None (SRE diagnosis 2026-11-09, fix 3: "run the terminal refusals
    (`thin_cell_complete`, spec retired, unqualified) before the staleness drop"): `arm_retired` for an arm in
    `retired` (at its stop, in its spec, unqualified, hash-refused, cost read complete: none is ever undone), and
    `thin_cell_complete` for an unpaired per-instrument control whose cost cell has its fills (the count only rises,
    `exploration_budget.cell_complete`). Raises when the ledger cannot be read."""
    if arm.arm_id in ex.retired:
        return "arm_retired"
    daily = ex.cfg.daily
    if daily is None or daily.thin_control_fills is None:
        return None
    from goldbot.engine import exploration_budget as budget
    kind = budget.entry_kind(arm)
    if kind == "thin" and budget.cell_complete(daily, kind, budget.cell_fills(eng, ex, now).get(arm.instrument, 0)):
        return "thin_cell_complete"
    return None


def refresh_dormant(eng: Engine, ex: Exploration, now: pd.Timestamp) -> None:
    """Once a minute: the 1m/5m arms refused new entries for good (`terminal_refusal`) are `dormant`, so `_minutes`
    reads no minute for them and `due` never runs their book early for them (SRE diagnosis 2026-11-09, fix 4b: "a
    non-gold book whose 1m arms are all terminally refused today should skip its 1m frame and signal work ... which
    keeps every exit, reconciliation and position read"). A newly dormant arm is journalled
    (`exploration_arm_dormant`, with its reason) once. A read that fails keeps the set known (neither reason is ever
    undone); with none yet the arms keep their minute work. Entries only: nothing here reads or touches a position."""
    minute = now.floor("min")
    if ex.dormant_read == minute:
        return
    ex.dormant_read = minute
    why: dict[str, str] = {}
    try:
        for arm in (a for a in ex.arms.values() if a.tf in SUB_15M and a.arm_id not in ex.dormant | ex.recording):
            if (r := terminal_refusal(eng, ex, arm, now)) is not None:
                why[arm.arm_id] = r
    except Exception as exc:
        log.warning("exploration: dormant arms not read (%s); the known set stands", type(exc).__name__)
        return
    if not why:
        return
    ex.dormant = ex.dormant | frozenset(why)
    for arm_id, reason in sorted(why.items()):
        log.info("exploration arm %s dormant (%s): no minute work, exits managed", arm_id, reason)
        eng.decisions.append({"ts": now.isoformat(), "agent": PREFIX + arm_id, "action": "exploration_arm_dormant",
                              "arm": arm_id, "reason": reason})


def _stale_refusal(eng: Engine, ex: Exploration, arm: Arm, now: pd.Timestamp) -> str | None:
    """`terminal_refusal`, or None when it cannot be read (the signal is then recorded stale, as before)."""
    try:
        return terminal_refusal(eng, ex, arm, now)
    except Exception as exc:
        log.warning("exploration: refusal of stale %s not read (%s); recorded stale", arm.arm_id, type(exc).__name__)
        return None


def admissible_fills(conn: Any, arm_id: str) -> int:
    """The arm's admissible fills in this host's ledger, every account: filled, closed by its own barrier (not
    censored), net P&L recorded (`telegram.labs.admissible`, the arm's n on every view)."""
    return sum(1 for t in LEDGER.select(conn, "arm_id = ? AND closed = 1", (arm_id,))
               if t.fill_price is not None and t.exit_utc is not None and t.pnl is not None and not t.censored)


def stop_exits(conn: Any, arm_id: str) -> int:
    """The arm's closed trades in this host's ledger, every account, that its stop closed (STOP_EXIT_REASONS: the
    resting broker stop or the engine's stop close): the n of a stop-exit read (S0R, arms-2026-10-25.md section 4)."""
    marks = ",".join("?" * len(STOP_EXIT_REASONS))
    (n,) = conn.execute("SELECT COUNT(*) FROM exploration_trades WHERE arm_id = ? AND closed = 1 AND json_valid(body) "
                        f"AND json_extract(body, '$.exit_reason') IN ({marks})",
                        (arm_id, *sorted(STOP_EXIT_REASONS))).fetchone()
    return int(n)


def refresh_cost_reads(eng: Engine, ex: Exploration, now: pd.Timestamp) -> None:
    """Once a minute: a cost arm (`research.arms.COST_ARMS`) whose prereg cost read has its admissible fills is
    refused new entries with its paired control (quant ruling 2026-10-30: "The cost exemption ends when the cost-read
    fills are counted"); both stay configured, so open positions keep every exit. A stop-exit read's control
    (`STOP_EXIT_READS`, S0R: "Read once at n = 100 stop exits") stops the same way at its stop exits (`stop_exits`;
    amendment 2026-11-15). An unreadable count keeps them running and warns (journalled once until a read succeeds).
    Entries only."""
    minute = now.floor("min")
    if ex.cost_read_at == minute:
        return
    ex.cost_read_at = minute
    from goldbot.engine.exploration_cohort import members
    # ADR 0095: a cohort member's cost read is not what stops it (its cohort caps do)
    due = sorted(a for a in ex.arms if a not in ex.retired and a not in members(ex) and (
        (ex.arms[a].spec.role == "cost" and a in COST_ARMS) or a in STOP_EXIT_READS))
    if not due:
        return
    try:
        with ex.db.connection() as conn:
            counts = {a: stop_exits(conn, a) if a in STOP_EXIT_READS else admissible_fills(conn, a) for a in due}
    except Exception as exc:
        # a cost arm keeps running on an unread count (unchanged); a stop-exit read's control does not: its thinning
        # exemption rests on the count, so it enters nothing until a read succeeds (trading-safety LOW, 2026-11-15)
        ex.stop_exits_read = False
        log.warning("cost-read fills unreadable (%s): cost arms %s keep running, stop-exit reads %s refused",
                    type(exc).__name__, [a for a in due if a not in STOP_EXIT_READS],
                    [a for a in due if a in STOP_EXIT_READS])
        if not ex.cost_read_warned:
            ex.cost_read_warned = True
            for a in due:
                action = "exploration_stop_exit_read_unread" if a in STOP_EXIT_READS else "exploration_cost_read_unread"
                eng.decisions.append({"ts": now.isoformat(), "agent": PREFIX + a, "action": action, "arm": a,
                                      "error": type(exc).__name__})
        return
    ex.cost_read_warned = False
    ex.stop_exits_read = True
    done = [a for a in due if counts[a] >= (STOP_EXIT_READS.get(a) or COST_ARMS[a])[1]]
    stop = sorted({*done, *(COST_CONTROLS[a] for a in done if COST_CONTROLS.get(a) in ex.arms)} - ex.retired)
    if not stop:
        return
    ex.retired = ex.retired | frozenset(stop)
    for a in stop:
        rule = STOP_EXIT_READ_DONE if a in STOP_EXIT_READS else COST_READ_DONE
        ex.unqualified[a] = rule
        log.warning("exploration arm %s refused: %s", a, rule)
        eng.decisions.append({"ts": now.isoformat(), "agent": PREFIX + a,
                              "action": "exploration_arm_cost_read_complete", "arm": a, "rule": rule,
                              "stop_exits" if a in STOP_EXIT_READS else "fills": counts.get(a)})
    _block(eng, ex, [s for s in ex.queue if s.arm_id in ex.retired], now, "arm_retired")


def refresh_owner_experiments(eng: Engine, ex: Exploration, now: pd.Timestamp) -> None:
    """Once a minute: an owner experiment (`role: owner_experiment`) past its last day in OWNER_EXPERIMENTS is refused
    new entries like an unqualified arm (journalled `exploration_arm_unqualified` with the reason), so the expiry binds
    without a restart; so is every control whose `params.control` names it (GS1C stops with GS1: a control has no
    purpose once its arm stops). They stay configured: open positions keep every exit. Entries only."""
    minute = now.floor("min")
    if ex.owner_read == minute:
        return
    ex.owner_read = minute
    stop: dict[str, str] = {}
    for a, arm in ex.arms.items():
        if arm.spec.role == "owner_experiment" and a not in ex.retired:
            why = owner_experiment_refusal(arm.spec, now)
            if why:
                stop[a] = why
    for a, arm in ex.arms.items():
        named = arm.spec.params.get("control")
        if arm.spec.role != "control" or a in ex.retired or a in stop or not isinstance(named, str) \
                or owner_experiment_until(named) is None:
            continue
        # its experiment stopped now, or was already refused (at load, after a restart past the expiry)
        why = stop.get(named) or ex.unqualified.get(named) or qualification_refusal(arm.spec, now=now)
        if why:
            stop[a] = f"{why} (the control of {named} stops with it)"
    if not stop:
        return
    ex.retired = ex.retired | frozenset(stop)
    for a, why in sorted(stop.items()):
        ex.unqualified[a] = why
        log.warning("exploration arm %s refused: %s", a, why)
        eng.decisions.append({"ts": now.isoformat(), "agent": PREFIX + a, "action": "exploration_arm_unqualified",
                              "arm": a, "rule": why})
    _block(eng, ex, [s for s in ex.queue if s.arm_id in ex.retired], now, "arm_retired")


# ------------------------------------------------------------------------------------------------ entries
def _order(ex: Exploration) -> list[Pending]:
    """The queue in sending order: rounds over the arms, one signal of each per round, arms ordered by their oldest
    signal (FIFO) and then by the rotation (the first arm id after the last one served)."""
    by_arm: dict[str, deque[Pending]] = {}
    for s in ex.queue:
        by_arm.setdefault(s.arm_id, deque()).append(s)
    last = ex.last_arm

    def rank(arm_id: str) -> tuple[pd.Timestamp, int, str]:
        return by_arm[arm_id][0].bar_ts, 0 if last is None or arm_id > last else 1, arm_id

    order = sorted(by_arm, key=rank)
    out: list[Pending] = []
    while any(by_arm.values()):
        out += [by_arm[a].popleft() for a in order if by_arm[a]]
    return out


def shares(ex: Exploration, now: pd.Timestamp) -> dict[str, float]:
    """Each arm's share of its pot (ADR 0043 "within a sleeve"): a control its fixed `control_share` (controls are the
    null, never allocated by results); a strategy arm its research share of the style's budget (lane L3's
    `exploration_data.weights` for ONE style's strategy arms on this host's broker: its newest bandit run held in
    [5%, 30%]; equal shares in the same bounds when it is missing, stale or unreadable, here too) scaled by what the
    controls leave (1 - their shares; quant Q3). The pot's £ stays the backstop. Read at most once a minute.
    H-81 cost stop (prereg-2026-10-27-scalp-volume.md 4, goldbot/research/arm_stops.py): a registered stratum whose
    95% UB of signal-time cost per R is above 0.10 at >= 30 fills has its share "halved (ADR 0047 ladder)", above 0.20
    it is 0 here and the daily review suspends it (no entry at all). The share freed is not handed on. A read error
    keeps the scales last read. Entries only: no open position is touched."""
    from goldbot.research.exploration_data import STYLES, weights
    minute = now.floor("min")
    if ex.weights_cache is not None and ex.weights_cache[0] == minute:
        return ex.weights_cache[1]
    out: dict[str, float] = {}
    for style in ex.cfg.pots:
        arms = [a for a in ex.arms.values() if a.style == style]
        # ADR 0061 amendment 2026-11-02: a learning arm is never allocated by results (the bandit sets it apart):
        # equal shares among the style's learning arms, in the same bounds
        learn = [a.arm_id for a in arms if a.control_share is None and a.spec.role == "learning"]
        strat = [a.arm_id for a in arms if a.control_share is None and a.arm_id not in learn]
        rest = max(0.0, 1.0 - sum(a.control_share or 0.0 for a in arms))
        try:
            # quant Q5: the bandit never learns a style outside STYLES (the growth pot): equal shares, no read
            w = weights(ex.db, strat, broker=ex.broker, now=now) if strat and style in STYLES else \
                {a: min(SHARE_CAP, max(SHARE_FLOOR, 1.0 / len(strat))) for a in strat}
        except Exception as exc:                    # the reader falls back itself; this is the last line
            log.warning("exploration weights unreadable (%s): equal shares", type(exc).__name__)
            w = {a: min(SHARE_CAP, max(SHARE_FLOOR, 1.0 / len(strat))) for a in strat}
        w = {**w, **{a: min(SHARE_CAP, max(SHARE_FLOOR, 1.0 / len(learn))) for a in learn}}
        if (tot := sum(float(v) for v in w.values())) > 1.0:
            # quant ruling 2026-11-02 (4): the strategy and learning shares together never pass the style's rest
            w = {a: float(v) / tot for a, v in w.items()}
        for a in arms:
            v = a.control_share if a.control_share is not None else rest * float(w.get(a.arm_id, 0.0))
            out[a.arm_id] = v if math.isfinite(v) and v >= 0 else 0.0
    scale = _cost_scale(ex)
    out = {a: v * scale.get(a, 1.0) for a, v in out.items()} if scale else out
    ex.weights_cache = (minute, out)
    return out


class StopRulesUnreadable(RuntimeError):
    """config/arm_stops.yaml is missing or invalid: no exploration entry goes out (its own refusal reason)."""


EDGE_CAP_EVERY_S = 3600.0          # quant C3: the edge cap needs >= 200 fills, so an hourly read is current enough


def _cost_scale(ex: Exploration) -> dict[str, float]:
    """The H-81 cost stop's scale of each registered stratum this host runs, below 1 only (`shares`), every row
    repriced on the engine cost of record in force (quant C2); and 0 for every arm the edge cap suspends (quant C3,
    `arm_stops.edge_cap_states`, read at most hourly: the same `cost_suspended` refusal). The scales last read on a
    ledger read error. An unreadable rules file raises `StopRulesUnreadable` (fail closed: the stops cannot be known)."""
    from goldbot.research.arm_stops import COST_SCALE, cost_states, load_stop_rules
    try:
        rules = load_stop_rules()
    except (OSError, ValueError) as exc:
        raise StopRulesUnreadable(type(exc).__name__) from exc
    mine = set(ex.arms) & set(rules.cost_stop.arms)
    path = getattr(ex, "cost_record", None)            # a stand-in state without the record reads none (no cap)
    if not mine and (rules.edge_cap is None or not path):
        return {}
    from goldbot.engine.cost_record import _load
    record = _load(path) if path else None
    try:
        with ex.db.connection() as conn:
            got = cost_states(conn, mine, rules=rules, record=record) if mine else {}
            capped = _edge_capped(ex, conn, rules, record)
    except Exception as exc:                        # the scales last read stand
        log.warning("exploration cost stop unreadable (%s): the scales last read stand", type(exc).__name__)
        return ex.cost_scale
    ex.cost_scale = {a: COST_SCALE[st] for a, st in got.items() if st != "ok"} | {a: 0.0 for a in capped}
    return ex.cost_scale


def _edge_capped(ex: Exploration, conn: Any, rules: Any, record: Any) -> set[str]:
    """Quant C3: this host's arms the edge cap suspends (controls and cost arms exempt), read at most hourly."""
    from goldbot.research.arm_stops import edge_cap_states
    now = time.monotonic()
    last = getattr(ex, "edge_cap_read", None)
    if record is None:
        return set()
    if last is not None and now - last[0] < EDGE_CAP_EVERY_S:
        return last[1]
    exempt = {a for a, arm in ex.arms.items() if arm.control_share is not None or arm.spec.role in ("control", "cost")}
    got = edge_cap_states(conn, set(ex.arms), record=record, rules=rules, exempt=exempt)
    ex.edge_cap_read = (now, got)
    return got


def realised(eng: Engine, ex: Exploration, since: pd.Timestamp,
             lost: list[tuple[int, str]] | None = None) -> dict[str, float]:
    """arm id -> today's realised loss (>= 0, net of the arm's profits): every arm with a trade closed since `since`,
    at 0 when it is flat or up (so the keys are the arms that have traded today, `_arm_room`'s first trade). A row
    closed with no P&L counts at its loss at the stop plus its cost.

    An exploration close whose record is not in the ledger yet (`unrecorded`: queued by the reconcile's sweep or a bar
    close's exit, which are written after `on_pass`; a write being retried; or given up as lost) counts the same way,
    never optimistically: at its ledger row's loss at the stop plus its cost, else its arm's per-trade cap (which
    bounds both), until its record lands, then from the ledger only (no double count) (trading-safety HIGH
    2026-10-26). It counts on its own day only (its close time; for a lost id after a restart, its row's sent time
    plus its hold); on a later day its arm stays a key at 0: spent (its share binds, no first trade) and never charged
    again. An id with no exploration ledger row and no exploration trade is another ledger's (a strategy's or a cost
    probe's) and is skipped (trading-safety MEDIUM). The given-up records counted go to `lost` (position, arm).
    Raises when the ledger cannot be read (the caller refuses: fail closed)."""
    pending = unrecorded(eng)
    with ex.db.connection() as conn:
        rows = LEDGER.select(conn, "account_id = ? AND closed = 1 AND exit_ns >= ?",
                             (eng.cfg.account_id, _ns(since)))
        charges, _bare = pending_charges(eng, conn, pending)
    pnl: dict[str, float] = {}
    for r in rows:
        v = r.pnl if r.pnl is not None else -((r.stop_loss or 0.0) + (r.cost or 0.0))
        pnl[r.arm_id] = pnl.get(r.arm_id, 0.0) + v
    for c in charges:
        if c.at < since:
            pnl.setdefault(c.arm_id, 0.0)       # an earlier day's: spent, never charged again
        else:
            pnl[c.arm_id] = pnl.get(c.arm_id, 0.0) - c.loss
        if c.lost and lost is not None:
            lost.append((c.position_id, c.arm_id))
    return {a: max(0.0, -v) for a, v in pnl.items()}


class PendingCharge(NamedTuple):
    """An exploration close whose record is not in the ledger yet (`unrecorded`), as a loss charged until it lands."""
    position_id: int
    arm_id: str
    at: pd.Timestamp            # its close time; for a lost id after a restart, its row's sent time plus its hold
    loss: float                 # its ledger row's loss at the stop plus its cost, else its arm's per-trade cap
    lost: bool                  # given up (`Engine._records_lost`)


def pending_charges(eng: Engine, conn: Any, pending: Mapping[int, tuple[str | None, pd.Timestamp | None, bool]]
                    ) -> tuple[list[PendingCharge], list[int]]:
    """`realised`'s never-optimistic charge of each unrecorded close (trading-safety HIGH 2026-10-26), shared with the
    demo learning cohort's caps (`exploration_cohort.refresh`, ADR 0095): the charges, and the bare ids (given up in an
    earlier process with no exploration ledger row: arm unknown, another ledger's to `realised`). A close whose record
    has landed is left out (the ledger counts it: no double count)."""
    marks = ",".join("?" * len(pending))
    mine = LEDGER.select(conn, f"account_id = ? AND position_id IN ({marks})",
                         (eng.cfg.account_id, *pending)) if pending else []
    done = {r.position_id for r in mine if r.exit_utc is not None}
    sent = {r.position_id: r for r in mine if r.exit_utc is None}
    caps = eng.gate.limits.exploration_arms
    out: list[PendingCharge] = []
    bare: list[int] = []
    for pid, (arm_id, at, gone) in pending.items():
        row = sent.get(pid)
        if pid in done:
            continue                            # recorded: counted from the ledger
        if row is None and arm_id is None:
            bare.append(pid)                    # not this ledger's as far as can be told
            continue
        if row is not None:
            arm_id = row.arm_id
            at = at if at is not None else row.sent_utc + pd.Timedelta(seconds=row.hold_s)
        if arm_id is None or at is None:        # unreachable: a bare id is kept only with its ledger row
            continue
        if row is not None and row.stop_loss is not None and row.cost is not None:
            loss = row.stop_loss + row.cost
        else:
            loss = caps.get(arm_id, max(caps.values(), default=0.0))
        out.append(PendingCharge(pid, arm_id, at, float(loss), gone))
    return out, bare


def unrecorded(eng: Engine) -> dict[int, tuple[str | None, pd.Timestamp | None, bool]]:
    """position id -> (arm id, close time, given up) of every close whose record is not written: queued
    (`Engine._closes`; exploration trades only), given up in this process (`_throttle_lost`, the same) and given up
    in an earlier process (`_records_lost`: only the id survives a restart, any trade's; arm and time unknown)."""
    out: dict[int, tuple[str | None, pd.Timestamp | None, bool]] = {}
    gone, queued = set(eng._records_lost), [*eng._closes, *eng._throttle_lost]
    for c in queued:
        if is_exploration(c.trade.agent_id):
            out[c.position_id] = (c.trade.agent_id.removeprefix(PREFIX), c.at, c.position_id in gone)
    for pid in gone - {c.position_id for c in queued}:
        out[pid] = (None, None, True)
    return {pid: v for pid, v in out.items() if pid not in eng._recorded}


def drawdown(eng: Engine) -> float | None:
    """The account's drawdown from its high-water mark (the gate's stage measure), 0.06 = -6%; None when unknown."""
    st = eng.state
    if not (math.isfinite(st.equity) and math.isfinite(st.balance_closed_hwm) and st.balance_closed_hwm > 0):
        return None
    return max(0.0, 1.0 - st.equity / st.balance_closed_hwm)


def paused(eng: Engine, now: pd.Timestamp) -> bool:
    """ADR 0043 section 2 (X4): on a probe_only account at a drawdown of DD_PAUSE (8%, the gate's SIZE_DOWN) or more,
    every exploration and mirror-probe entry pauses (`exploration_paused_dd`; the scheduled cost probes go on); at
    DD_WARN (6%) a warning is journalled once a day. An unknown drawdown pauses (fail closed). Exits are never
    gated. False on any other account (the rule is the probe host's). The pause ends at the ADR 0049 demo roll
    (engine/demo_roll.py: mark = equity at a 00:00 UTC risk-day roll once flat except P0) or a recovery above -8%."""
    if not eng.cfg.probe_only:
        return False
    dd = drawdown(eng)
    free = eng.gate.unlimited()            # ADR 0097: no pause (the demo floor binds); an unknown drawdown still pauses
    if dd is None or (dd >= DD_PAUSE - 1e-12 and not free):
        return True
    day = now.floor("D")
    if dd >= (DD_WARN_UNLIMITED if free else DD_WARN) - 1e-12 and _warned.get(id(eng)) != day:
        _warned[id(eng)] = day
        eng.decisions.append({"ts": now.isoformat(), "agent": None, "action": "exploration_dd_warning",
                              "drawdown": round(dd, 4)})
    return False


_warned: dict[int, pd.Timestamp] = {}


def crosses_friday(eng: Engine, now: pd.Timestamp, hold_s: int, follows_cut: bool = False) -> bool:
    """ADR 0043 X3: an entry whose maximum hold reaches the Friday weekend cut (server time).

    `follows_cut`: the arm's rule declares the cut part of its own exit (`arm_rules.follows_friday_cut`; WFRI,
    prereg-2026-10-26-time-structure.md section 4, amendment 1: "at the cut a losing WFRI is closed and a winning one
    has its stop tightened ... then held to the 16:30 New York time exit"). Its entry may hold across the cut, which
    acts on it as on every position of the engine (`Engine._weekend_rule`, unchanged), but never into the weekend:
    refused when its hold reaches the server's Saturday 00:00, or when it would be sent after the week's cut.

    `demo_weekend_flat` (demo-limits ADR 2026-11-02; a demo probe_only account): the cut closes every position of the
    engine, winners too (`weekend_lane.weekday_rule`, censored), so a hold may reach it; an entry is refused only from
    WEEKEND_ENTRY_BUFFER_S (15 min) before the week's cut until the week ends. A rule that follows the cut keeps its
    rule above."""
    from goldbot.data.timeutil import server_wall
    if getattr(eng.cfg, "always_open", False):   # ADR 0062: no Friday cut; a weekend_only account's own cut instead
        return weekend_lane.crosses_cut(eng.cfg, now, hold_s)
    end = now + pd.Timedelta(seconds=hold_s)
    h, m = (int(x) for x in eng.cfg.weekend_cut.split(":"))
    srv_now, srv_end = server_wall(pd.DatetimeIndex([now, end]), eng.cfg.server_tz)
    at_cut = pd.Timedelta(hours=h, minutes=m)
    if follows_cut:
        saturday = srv_now.normalize() + pd.Timedelta(days=(5 - srv_now.weekday()) % 7)
        past_cut = srv_now.weekday() == 5 or (srv_now.weekday() == 4 and srv_now >= srv_now.normalize() + at_cut)
        return bool(past_cut or srv_end >= saturday)
    if getattr(eng.cfg, "demo_weekend_flat", False):
        # this week's cut (Saturday and Sunday read the Friday before: past it)
        week_cut = srv_now.normalize() + pd.Timedelta(days=4 - srv_now.weekday()) + at_cut
        if srv_now >= week_cut - pd.Timedelta(seconds=WEEKEND_ENTRY_BUFFER_S):
            return True
        windows = early_close_windows(eng, now, end)
        if windows is not None:
            return any(now < hi and end >= lo for lo, hi in windows)
        # trading-safety M3: early closes unknown (holiday list unusable): the old hold rule below
    cut = srv_now.normalize() + pd.Timedelta(days=(4 - srv_now.weekday()) % 7) + at_cut
    if cut <= srv_now:
        cut += pd.Timedelta(days=7)
    return bool(srv_end >= cut)


def early_close_windows(eng: Engine, start: pd.Timestamp, end: pd.Timestamp
                        ) -> list[tuple[pd.Timestamp, pd.Timestamp]] | None:
    """Trading-safety M3 (`demo_weekend_flat`): [effective cut, reopen) UTC of every listed thin day (the holiday list,
    config/holidays_cme_metals.yaml: 27 Nov, 24 and 31 Dec included) from the day before `start` to the day after
    `end`. The effective cut is the earliest CME holiday halt (12:00 Chicago) less WEEKEND_ENTRY_BUFFER_S, the reopen
    17:00 Chicago; an entry whose hold reaches a cut, or sent inside a window, is refused. None when the list cannot be
    read or does not cover the span (the caller falls back to the old hold rule: fail closed)."""
    from goldbot.data.cme_holidays import CHICAGO, EARLY_HALT, REOPEN
    hl = eng._holiday_list()
    first, last = (start - pd.Timedelta(days=1)).date(), (end + pd.Timedelta(days=1)).date()
    if hl is None or not (hl.covers(first) and hl.covers(last)):
        return None
    out = []
    for d in pd.date_range(first, last, freq="D").date:
        if hl.thin(d) is not None:
            halt = pd.Timestamp.combine(d, EARLY_HALT).tz_localize(CHICAGO).tz_convert("UTC")
            out.append((halt - pd.Timedelta(seconds=WEEKEND_ENTRY_BUFFER_S),
                        pd.Timestamp.combine(d, REOPEN).tz_localize(CHICAGO).tz_convert("UTC")))
    return out


def _held(eng: Engine, ex: Exploration, pid: int, tr: OpenTrade) -> float | None:
    """A position's loss at its current stop (0 at or past its entry), the figure sent when the stop is unmoved."""
    if pid in ex.open_loss and tr.sl == tr.initial_sl:
        return ex.open_loss[pid]
    entry = tr.open_price if tr.open_price is not None else tr.entry
    if tr.sl is None or entry is None:
        return None
    dist = tr.side * (entry - tr.sl)
    return 0.0 if dist <= 0 else cost_probe.stop_loss(eng, tr.side, entry, dist, tr.lots)


def global_cap(eng: Engine, ex: Exploration, price: float, terms: Mapping[str, Any]) -> int | None:
    """min(max_open_total, floor(CAP_SHARE x min(notional cap, margin cap))) from equity now; None when unknown."""
    from goldbot.risk.gate import broker_margin
    eq, lot, oz, fx = eng.state.equity, terms.get("volume_min"), terms.get("contract_oz"), terms.get("acct_per_usd")
    if not (math.isfinite(eq) and eq > 0) or lot is None or oz is None or fx is None:
        return None
    notional = price * float(oz) * float(lot) * float(fx)
    fn = broker_margin(eng.broker, eng.cfg.symbol)
    try:
        broker = fn(1, float(lot), price) if fn is not None else None
    except Exception:
        broker = None
    margin = max(float(broker) if broker is not None and math.isfinite(broker) else 0.0,
                 notional / FALLBACK_LEVERAGE)
    if not (notional > 0 and margin > 0):
        return None
    cap = math.floor(CAP_SHARE * min(NOTIONAL_X * eq / notional, eq / (MARGIN_LEVEL * margin)))
    return min(ex.cfg.max_open_total, cap)


def probe_slot(eng: Engine) -> int:
    """ADR 0043 section 1 ("one of 18 kept for the scheduled probe"): 1 when this host runs scheduled cost probes,
    else 0. `max_open_total` counts exploration positions only, so it cannot keep that slot once mirror probes (or any
    other position) are open; this holds it against every position but an open scheduled probe. It only ever
    lowers what exploration may take; the host's max_positions is never raised."""
    return int(eng.cfg.cost_probe and eng.cfg.cost_probe_scheduled.enabled)


def _add(d: dict[str, float | None], k: str, v: float | None) -> None:
    before = d.get(k, 0.0)
    d[k] = None if v is None or before is None else before + v


LEARNING_SLOT = "learning"          # `_Pass.count` key: open learning positions (`learning_slots`)


class _Pass:
    """What one pass reads once: the budgets, today's realised loss and the open risk, by arm, by pot and in all."""

    def __init__(self, eng: Engine, ex: Exploration, now: pd.Timestamp):
        from goldbot.engine.limits_apply import daily_allowance
        limit = daily_allowance(eng.gate, eng.state)["daily_loss_limit"]
        self.total = ex.cfg.budget_share * limit if limit is not None and limit > 0 else None
        since = eng._last_reset if eng._last_reset is not None else now.floor("D")
        lost: list[tuple[int, str]] = []
        self.lost = realised(eng, ex, since, lost)
        day = now.floor("D")
        for pid, arm_id in lost:                    # once a day per record: the owner repairs it (RUNBOOK)
            if ex.lost_seen.get(pid) != day:
                ex.lost_seen[pid] = day
                log.warning("exploration: arm %s held by the lost record of position %s", arm_id, pid)
                eng.decisions.append({"ts": now.isoformat(), "agent": PREFIX + arm_id,
                                      "action": "exploration_blocked_lost_record", "position": pid, "arm": arm_id})
        self.share = shares(ex, now)
        self.held: dict[str, float | None] = {}
        # "host": every position the RiskGate's max_positions counts (this engine's and foreign ones on the symbol)
        # but an open scheduled probe, whose slot `_send` keeps free (ADR 0043: one of 18 kept for it)
        # multi-instrument plan (lane L3): the budgets, pots and slots are the account's, so every book's exploration
        # trades count, each valued on its own book; gold alone: this engine's, as before
        self.arms: dict[str, Arm] = dict(ex.arms)
        self.count: dict[str, int] = {"host": 0}
        gone: frozenset[str] = ex.retired                   # every book's retired arms (the session shares)
        from goldbot.engine import books
        from goldbot.engine.exploration_pyramid import counts_as_slot
        for book in eng.books.values():
            with books.using(eng, book):
                bx = eng.exploration
                self.count["host"] += len(eng._foreign) + sum(t.agent_id != cost_probe.SCHEDULED_ID
                                                              for t in eng.open.values())
                if bx is None:
                    continue
                self.arms.update(bx.arms)
                gone = gone | bx.retired
                for pid in _open(eng):
                    tr = eng.open[pid]
                    arm = bx.arms.get(tr.agent_id.removeprefix(PREFIX))
                    loss = _held(eng, bx, pid, tr)
                    slot = counts_as_slot(eng, arm, tr)         # a pyramid add joins its group's arm and pot slot
                    for k in ("*", *((arm.arm_id, "pot:" + arm.style) if arm is not None else ())):
                        _add(self.held, k, loss)
                        if k == "*" or slot:
                            self.count[k] = self.count.get(k, 0) + 1
                    if arm is not None and arm.spec.role == "learning":
                        self.count[LEARNING_SLOT] = self.count.get(LEARNING_SLOT, 0) + 1
        self.cap: int | None = -1                   # -1: not read yet (the first signal's terms read it)
        self.why: str | None = None                 # the last signal's refusal
        self.mu: float | None = None                # the last control's admission propensity (`budget`)
        # the daily entry budget (`exploration_budget`), read only when the account has one
        from goldbot.engine import exploration_budget as budget
        # the budget's day is the risk day, the UTC date (`capital_flows.roll_risk_period`), from its midnight: a first
        # start's reset time (the first tick) would leave out the day's earlier fills
        self.since = now.tz_convert("UTC").floor("D")
        self.entries: dict[str, int] = {}
        self.sessions: dict[str, int] = {}
        self.pairs: dict[str, tuple[str, ...]] = {}
        self.active: frozenset[str] = frozenset()
        from goldbot.engine.exploration_cohort import members
        if ex.cfg.daily is not None or members(ex):        # ADR 0095: the cohort's own day and hour read them too
            self.entries = budget.entries_today(eng, ex, self.since, now, self.arms)
        if ex.cfg.daily is not None:
            self.pairs = budget.pairs(self.arms)
            cohort = members(ex) - ex.retired              # ADR 0095: a live cohort member enters though retired
            self.active = frozenset(a for a, arm in self.arms.items() if a in cohort or (
                not arm.spec.retired and a not in ex.retired and not (arm.spec.entry_refused
                                                                      or qualification_refusal(arm.spec))))
            # the session shares count only arms that can still enter: every book's retirements, not this book's alone,
            # so each book of the account reads the same split
            self.sessions = budget.session_budgets(eng, ex, ex.cfg.daily, self.since,
                                                   {a: self.arms[a] for a in self.active - gone})

    def lost_in(self, ex: Exploration, style: str | None = None) -> float:
        return sum(v for a, v in self.lost.items() if style is None or (a in self.arms and self.arms[a].style == style))

    def note(self, arm: Arm, loss: float, slot: bool = True) -> None:
        for k in ("*", arm.arm_id, "pot:" + arm.style):
            _add(self.held, k, loss)
            if k == "*" or slot:
                self.count[k] = self.count.get(k, 0) + 1
        if arm.spec.role == "learning":
            self.count[LEARNING_SLOT] = self.count.get(LEARNING_SLOT, 0) + 1
        self.count["host"] += 1


def _enter(eng: Engine, ex: Exploration, now: pd.Timestamp, tick: Tick, limit: int = PER_PASS) -> int:
    """The queue's stale signals refused, then at most `limit` orders sent (PER_PASS a book's pass in all,
    `on_pass`; the budget reads timed `exploration:budget`): the number sent."""
    from goldbot.engine import books
    # amendment 2026-11-15: a replay-only control's signals never wait on the room, an unsettled order or the pause;
    # each is recorded at once (blocked replay_only, mu 0) with its journal row, and none reaches `_send`. Since
    # 2026-11-24 `_signal` records them and never queues one; this sweep stays as the guard for any other path in
    for s in [s for s in ex.queue if ex.arms[s.arm_id].spec.control_mode == "replay_only"]:
        ex.queue.remove(s)
        arm = ex.arms[s.arm_id]
        eng.decisions.append({"ts": now.isoformat(), "agent": arm.tag, "proposal": pending_id(eng, arm, s),
                              "action": "exploration_refused:replay_only", "arm": arm.arm_id, "tf": arm.tf})
        candidate(eng, ex, s, now, "replay_only", mu=0.0)
    keep: deque[Pending] = deque()
    for s in ex.queue:
        age = (now - s.bar_ts).total_seconds()
        if age > stale_s(ex.arms[s.arm_id].tf):
            # SRE 2026-11-09 fix 3: a signal its arm could never have entered is that refusal, not a stale one, so
            # `exploration_stale` counts only the entries staleness cost. Dropped either way: no order changes
            why = _stale_refusal(eng, ex, ex.arms[s.arm_id], now)
            eng.decisions.append({"ts": now.isoformat(), "agent": PREFIX + s.arm_id, "age_s": round(age, 3),
                                  **({"action": "exploration_stale"} if why is None else
                                     {"action": "exploration_refused:" + why, "arm": s.arm_id})})
            candidate(eng, ex, s, now, why or "stale")
        else:
            keep.append(s)
    ex.queue = keep
    # ADR 0101: a model-gated demo signal also waits (at most GATE_WAIT_S) for its vector, built off the tick
    due = [s for s in ex.queue if not _waits(ex, s, now) and not shadow_scoring.gate_waits(eng, ex, s, now)
           and not geo_serve.waits(eng, ex, s, now)]
    # rl-v1 card 7: a lower sender (DP, RL) waits with its candidate's higher sender, which decides first; base before
    # DP before RL in the sending order (a stable sort: the rotation is kept within each rank)
    waiting = [s for s in ex.queue if s not in due]
    for s in sorted(due, key=lambda s: exit_policy.rank(ex.arms[s.arm_id])):
        if exit_policy.waits_on_higher(ex, s, waiting):
            due.remove(s)
            waiting.append(s)
    if not due or limit <= 0 or _unsettled(eng, now):
        return 0
    if paused(eng, now):
        for s in ex.queue:
            eng.decisions.append({"ts": now.isoformat(), "agent": PREFIX + s.arm_id,
                                  "action": "exploration_paused_dd", "drawdown": drawdown(eng)})
            candidate(eng, ex, s, now, "paused_dd")
        ex.queue.clear()
        return 0
    try:
        with books.phase(eng, "exploration:budget"):
            ps = _Pass(eng, ex, now)
    except StopRulesUnreadable as exc:
        log.warning("exploration stop rules unreadable (%s): no exploration entry", exc)
        eng.decisions.append({"ts": now.isoformat(), "agent": None,
                              "action": "exploration_refused:stop_rules_unreadable"})
        return 0
    except Exception as exc:
        log.warning("exploration ledger unreadable (%s): no exploration entry", type(exc).__name__)
        eng.decisions.append({"ts": now.isoformat(), "agent": None, "action": "exploration_refused:ledger_unreadable"})
        return 0
    sent = 0
    order = [s for s in _order(ex) if s in due]
    if any(ex.arms[s.arm_id].family == "clock_anchor_control" for s in order) and _nets(eng, ex):
        order.sort(key=lambda s: ex.arms[s.arm_id].family == "clock_anchor_control")   # KA15 first: its fill shifts XC15
    order.sort(key=lambda s: exit_policy.rank(ex.arms[s.arm_id]))     # rl-v1 card 7: base, then DP, then RL
    for i, s in enumerate(order):
        if sent >= limit:
            break
        if _unsettled(eng, now):
            # trading-safety M1: an order that raised or came back ambiguous is in no count yet (global cap, net
            # lots, slots), so nothing else goes out until it is settled; the rest are blocked candidates now
            _block(eng, ex, order[i:], now, "order_unsettled")
            return sent
        if (why := order_send.entry_yield(eng)) is not None:
            # ADR 0097 (trading-safety H1): exits, the entry duty ceiling or the broker's capacity go first; the rest
            # stay queued for the next pass (their staleness limit still applies), never refused for it
            order_send.note_yield(eng, why, len(order) - i)
            return sent
        arm = ex.arms[s.arm_id]
        if shift_due(eng, ex, arm):
            defer(eng, ex, s, now)
            continue
        res = _send(eng, ex, ps, arm, s, now, tick)
        if res == "cap":
            _block(eng, ex, order[i:], now, ps.why or "global_cap")   # quant Q1: recorded now, never left to go stale
            return sent
        ex.queue.remove(s)
        if ps.why == "duplicate":
            # its order id was sent before (no candidate row again): for the family it is a send in this pass, so a
            # lower sender is refused claimed by it, never left undecided (trading-safety follow-up 2026-11-30)
            _note_family(eng, ex, arm, s, 1.0, sent=True)
        else:
            # a control's admission draw (quant Q1 2026-11-06): its p is the propensity, taken or thinned
            # ADR 0101: a model-gate refusal carries the exploration sample's propensity (ADR 0098 section 3)
            mu = ps.mu if res == "sent" or ps.why == "control_thinned" or \
                (ps.why or "").startswith((shadow_scoring.GATE_REFUSAL, rl_serve.SKIP, BROKER_REJECTED,
                                           *exit_policy.PROPENSITY_REFUSALS)) else None
            candidate(eng, ex, s, now, None if res == "sent" else ps.why, ps.share.get(arm.arm_id), mu=mu)
        if res == "sent":
            sent += 1
            ex.last_arm = arm.arm_id
    return sent


def _waits(ex: Exploration, s: Pending, now: pd.Timestamp) -> bool:
    """A 1m/5m signal of a quarter-hour close waits its arm's `arms.send_delay_s` (3-7 s) before it is sent, so the
    scalp sends leave the 15m+ close work and sends behind (SRE 2026-10-27); its decision bar stays `bar_ts`."""
    from goldbot.research.arms import send_delay_s
    wait = send_delay_s(s.arm_id, ex.arms[s.arm_id].tf, s.bar_ts)
    return wait > 0 and now < s.bar_ts + pd.Timedelta(seconds=wait)


def _unsettled(eng: Engine, now: pd.Timestamp) -> bool:
    """An exploration order still sending or ambiguous, or an order that raised in this pass (`_auto_paused`)."""
    return _in_flight(eng) or (eng._auto_paused is not None and eng._auto_paused[0] == now)


def _block(eng: Engine, ex: Exploration, signals: list[Pending], now: pd.Timestamp, why: str) -> None:
    for s in signals:
        if s in ex.queue:
            ex.queue.remove(s)
        candidate(eng, ex, s, now, why)


def policy(ex: Exploration, style: str, now: pd.Timestamp) -> str:
    """The branch that chooses a style's candidates (quant ruling 2026-10-25, "champion zero"): `random` until lane
    L3's `serving_model` returns a champion for the style; no meta_p is ever served from a shadow model. The ranked
    branch is not built here yet, so with a champion the engine stays on the random branch and says so
    (`exploration_ranked_not_built`, once a minute at most): it never ranks on a model it cannot score."""
    from goldbot.research.exploration_data import serving_model
    minute = now.floor("min")
    if ex.champion_seen.get(style, (None, False))[0] != minute:
        try:
            champ = serving_model(ex.db, style, now, broker=ex.broker) is not None
        except Exception:
            champ = False
        ex.champion_seen[style] = (minute, champ)
        if champ:
            log.warning("exploration: a %s champion is served but the ranked branch is not built; random branch", style)
    return "random"


def draw(candidate_id: str) -> float:
    """The candidate's seeded uniform u in [0, 1): its id hashed, so a replay draws the same."""
    return int(hashlib.sha1(candidate_id.encode()).hexdigest()[:13], 16) / float(16 ** 13)


def candidate(eng: Engine, ex: Exploration, s: Pending, now: pd.Timestamp, blocked: str | None,
              share: float | None = None, mu: float | None = None) -> None:
    """Every candidate, taken or not, to lane L3's `exploration_data.record_candidate` with its propensity: the random
    branch takes an admissible candidate when u < PI_RANDOM (mu = PI_RANDOM); a candidate a cap, the budget, the gate,
    staleness or the pause stopped is `blocked` with mu 0 and its reason (research E6: off-policy estimates stay
    unbiased). The arm's share of its pot goes with it (quant Q3). The feature snapshot is not built in the engine
    yet (None). Once the row is written the candidate is queued for shadow scoring (engine/shadow_scoring.py, ADR 0101:
    its frozen models' scores are logged on it later and no decision reads them). Best effort: never raises."""
    from goldbot.research.arm_rule_versions import rule_version
    from goldbot.research.exploration_data import record_candidate
    arm = ex.arms[s.arm_id]
    cid = pending_id(eng, arm, s)
    branch = policy(ex, arm.style, now)
    u = draw(cid)
    taken = blocked is None
    decision = long_bars.origin(arm.tf, s.bar_ts, s.decision_utc)
    _note_family(eng, ex, arm, s, mu if mu is not None else PI_RANDOM if taken else 0.0, sent=taken)
    try:
        record_candidate(ex.db, candidate_id=cid, account_id=eng.cfg.account_id, broker=ex.broker, arm_id=arm.arm_id,
                         family=arm.ledger_family, style=arm.style, tf=arm.tf, side=s.side,
                         decision_utc=decision, stop_dist=s.stop_usd, target_dist=s.target_usd, max_hold_s=s.hold_bars * tf_seconds(arm.tf),
                         taken=taken, is_control=arm.control_share is not None, arm_config_hash=arm.config_hash,
                         blocked_reason=blocked, branch=branch if taken else "blocked", u=u,
                         mu=mu if mu is not None else PI_RANDOM if taken else 0.0, pi_rand_arm=PI_RANDOM,
                         arm_share=share if share is not None else shares(ex, now).get(arm.arm_id),
                         arm_rule_version=rule_version(arm.spec.rule),      # BACKLOG 105
                         boot_id=eng.cfg.boot_id)              # the deciding start (ADR 0091)
    except Exception as exc:
        log.warning("exploration candidate %s not recorded (%s)", cid, type(exc).__name__)
        return
    if s.group_id is None and (arm.spec.rl_policy or arm.arm_id in rl_update_arms(ex.broker)):
        # rl-v1 quant HIGH 2: the base candidate's feasibility (d_cap, minimum lot, 7c lot) for the update's shadow rows
        rl_serve.note_feasibility(eng, ex, arm, s, cid, now)
    shadow_scoring.submit(eng, ex, arm, s, cid, decision)      # after the record: nothing here reads a score


def rl_update_arms(broker: str) -> tuple[str, ...]:
    """The rl-v1 base arms of a broker (card section 11 ARMS / VANTAGE_ARMS: `research.rl_update.ARMS`)."""
    from goldbot.research.rl_update import ARMS
    return ARMS.get(broker, ())


def _note_family(eng: Engine, ex: Exploration, arm: Arm, s: Pending, p_send: float, *, sent: bool) -> None:
    """rl-v1 card 7: a family sender's decision on its candidate (`exit_policy.note_decision`), for the lower senders
    after it. Never raises (trading-safety L2): a failure is logged and the decision stays missing, so a lower sender
    is refused `candidate_higher_undecided` (fail closed)."""
    try:
        if s.group_id is None and (arm.spec.base_arm or exit_policy.in_family(ex, arm)):
            exit_policy.note_decision(ex, exit_policy.candidate_key(eng, arm, s), arm.arm_id, p_send, sent=sent)
    except Exception as exc:
        log.warning("exploration: family decision of %s not noted (%s); its lower senders are refused",
                    arm.arm_id, type(exc).__name__)



def _arm_room(share_gbp: float, lost: float, held: float, arm_cap: float, first: bool, floor_gbp: float = 0.0) -> float:
    """An arm's room today: its day (its share of the pot, at least `floor_gbp`) less today's realised loss and open
    risk. Its `first` trade of the day (none closed since the day's reset, none open) may always go, up to its
    per-trade cap: a share below one trade's loss (W1A 0.20 x £40 = £8 against ≈ £29 at the stop, live 2026-10-26)
    otherwise refused it on every bar. "First" is by trades, never by P&L: a trade closed flat or in profit nets to no
    loss, and used to make the arm fresh again, trading at its cap on every bar. `floor_gbp` (ADR 0057): a strategy
    arm's ARM_ROOM_LOSSES x (its per-trade cap + the round trip), at most SHARE_CAP x its pot (`_room_floor`). The pot, the host budget and the RiskGate still bind."""
    room = max(share_gbp, floor_gbp) - lost - held
    return max(room, arm_cap) if first else room

def net_lot_cap(volume_min: float | None) -> float:
    """ADR 0043 X3's same-side cap on one book: MAX_NET_LOTS (gold, minimum lot 0.01: 10 of them), or 10 minimum lots
    of an instrument whose minimum is larger (multi-instrument demo: JP225 and the bond futures trade whole lots, the
    indices and softs 0.1), so its first lot is not refused by gold's figure. The notional caps still bind."""
    return max(MAX_NET_LOTS, MAX_NET_MIN_LOTS * float(volume_min or 0.0))


def _room_floor(arm: Arm, arm_cap: float, cost: float, pot_gbp: float) -> float:
    """ADR 0057: a strategy arm's day is at least ARM_ROOM_LOSSES x (its per-trade cap + the round trip), never above
    SHARE_CAP x its pot; a control's is its fixed share only (0)."""
    if arm.control_share is not None:
        return 0.0
    return min(ARM_ROOM_LOSSES * (arm_cap + cost), SHARE_CAP * pot_gbp)


def _send(eng: Engine, ex: Exploration, ps: _Pass, arm: Arm, s: Pending, now: pd.Timestamp,
          tick: Tick) -> Literal["sent", "refused", "cap"]:
    """One signal's checks, in order, each refusal journalled with its reason and the arm's share of its pot (the
    propensity, ADR 0043 / research E6), then the order core. "cap": the global cap is full. The checks before the
    gate use the rule's stop; the gate may floor it wider (stops level, spread), so the order core judges the same
    bounds again on the loss at the gate's stop, and that loss is the position's open risk (trading-safety L1)."""
    from goldbot.research import arm_rules
    tag, side, pot = arm.tag, s.side, ex.cfg.pots[arm.style]
    pid = pending_id(eng, arm, s)
    price = tick.ask if side > 0 else tick.bid
    # BACKLOG 254: a 1d/1w hold runs to the history run's exit from its decision close (`long_bars.hold_s`)
    stop_d, target_d, hold_s = s.stop_usd, s.target_usd, long_bars.hold_s(arm.tf, s.hold_bars, s.bar_ts,
                                                                          s.decision_utc, now)
    applied: dict[str, Any] = {"arm": arm.arm_id, "tf": arm.tf, "style": arm.style, "stop_usd": round(stop_d, 4),
                               "propensity": round(ps.share.get(arm.arm_id, 0.0), 4)}

    gated: shadow_scoring.GateVerdict | None = None

    def refuse(why: str) -> None:
        ps.why = why
        if gated is not None and gated.stale is None and (gated.keep or gated.sample):
            # prereg rev 7 (3): a kept or explore candidate a later cap refuses is logged cap_refused with its
            # propensity (the gate's decision row) and is left out of the P4 fills
            applied.update(cap_refused=True)
            shadow_scoring.cap_refused(eng, ex, gated, pid, why)
        eng.decisions.append({"ts": now.isoformat(), "agent": tag, "proposal": pid,
                              "action": "exploration_refused:" + why, **applied})

    ps.why = None
    # ADR 0097 (owner 2026-11-25: "there are no limits anymore for demo accounts", "allow absolutely anything"): on an
    # unlimited demo account no account-configured count, slot, room or loss cap below refuses. What the arm's frozen,
    # registered spec says stays (its max_open and a learning arm's loss cap: the protocol its evidence is judged on),
    # as do replay_only, the registry, the entry refusals, retirements, the Friday cut, the demo/auto lock, the
    # per-arm runaway containment (ARM_RUNAWAY_FRAC) and the RiskGate
    free = eng.gate.unlimited()
    if arm.spec.control_mode == "replay_only":
        # amendment 2026-11-15: recorded and labelled, never sent (`_enter` records them first; this is the guard).
        # First of all checks, so nothing below (the budget, the gate, `_intent`, the order core) ever sees it
        refuse("replay_only")
        return "refused"
    from goldbot.engine import arm_registry
    if (why := arm_registry.entry_refusal(eng, ex, arm.arm_id, s, now)) is not None:
        # trading-safety 2026-11-18: a hot-loaded arm enters only while its registry verifies and the account is demo
        # by the one predicate (`risk.gate.is_demo`), read at the signal; the RiskGate's fence checks again
        refuse(why)
        return "refused"
    if arm.arm_id in STOP_EXIT_READS and not ex.stop_exits_read:
        # its thinning exemption rests on its stop-exit count: unread, no entry (fail closed)
        refuse("stop_exit_read_unread")
        return "refused"
    if pid in eng.sent_ids:
        ps.why = "duplicate"
        return "refused"
    if arm.tf in long_bars.LONG_TFS and s.decision_utc is not None and hold_s <= 0:
        # trading-safety review 2026-11-14: a 1d/1w send at or after its history exit would be closed by the time
        # exit at once; refused, never sent
        refuse("hold_elapsed")
        return "refused"
    ps.mu = None
    # prereg-amendment-2026-11-07 (`entry_refusals`): the engine-level refusals of the signal the rule produced, before
    # any room, slot or cap check; fail closed (a refusal that raises refuses as `refusal_error:<name>`). The journal
    # row carries the quote at the refusal (amendment 3.2, informational); the candidate is the shadow log
    if (no := entry_refusals.first_refusal(eng, arm, s)) is not None:
        applied.update(bid=tick.bid, ask=tick.ask, **({"error": no.error} if no.error else {}))
        refuse(no.reason)
        return "refused"
    if (daily := ex.cfg.daily) is not None:
        # the daily entry budget (owner decision 2026-10-30; `exploration_budget`): the day, the hour or the session
        # spent stops every signal of this pass ("cap": recorded blocked at once); the rest stop this signal only
        from goldbot.engine import exploration_budget as budget
        from goldbot.research.arm_rules import hash_u
        kind = budget.entry_kind(arm)
        if not free and (why := budget.daily_refusal(daily, kind, ps.entries, segment=budget.day_segment(s.bar_ts),
                                        budgets=ps.sessions,
                                        cell_fills=budget.cell_fills(eng, ex, now).get(arm.instrument, 0),
                                        fast=arm.tf in budget.FAST_TFS, prior_day=s.bar_ts < ps.since)) is not None:
            refuse(why)
            return "cap" if budget.pass_wide(why, s.bar_ts, now, ps.since) else "refused"
        if kind != "edge":
            paired = arm.arm_id in ps.pairs
            arms_of = tuple(a for a in ps.pairs.get(arm.arm_id, ()) if a in ps.active)
            # amendment 2026-11-15: a stop-exit read's control (S0R) is exempt until its read (then it stops itself)
            ps.mu = 1.0 if arm.arm_id in STOP_EXIT_READS else 0.0 if paired and not arms_of else \
                budget.control_propensity(eng, ex, arm.arm_id, arms_of, s.bar_ts, ps.since, daily.controls_per_edge)
            applied["admission_p"] = round(ps.mu, 4)
            if hash_u(arm.arm_id, s.bar_ts) >= ps.mu:
                refuse("control_thinned")
                return "refused"
    if arm.arm_id in ex.learning_group and not ex.learning_ok:
        # ADR 0061 amendment 2026-11-02: its fills and loss are not known (no read of the ledger yet, or it failed)
        refuse("learning_unread")
        return "refused"
    # ADR 0101 / 0111 (demo `model_gate` accounts, GATE_SPECS sr-v2): a demo arm's gating model keeps the
    # candidate, or rejects it; a rejected one is still sent as an exploration sample when its draw is under
    # EXPLORE_P (propensity logged, evidence explore_sample), else refused here, before the RiskGate. None: not gated
    # or a fail-open, the existing rule decides. Drop-only: it never adds an order or changes a size
    sampled = kept = False
    rung: exit_policy.Rung | None = None
    if arm.spec.deep_policy:
        # dp-v1 (goldbot/engine/exit_policy.py, G4/G5/G7): demo now or nothing is gated, sampled or scaled; never a
        # cohort member; the fallback ladder, each level journalled. A DP arm is never model-gated (`arm_gateable`)
        rung, why = exit_policy.decide(eng, ex, arm, s, pid)
        applied.update(exit_policy.journal(rung))
        if rung is not None and rung.propensity > 0:      # kept 1.0, rejected EXPLORE_P; failed closed stays blocked
            ps.mu = (ps.mu if ps.mu is not None else PI_RANDOM) * rung.propensity
        if why is not None and ps.mu is not None:     # quant review 1: its own x P(no higher sender sent)
            ps.mu = exit_policy.joint_mu(eng, ex, arm, s, ps.mu, pid)
        if why is not None or rung is None:
            refuse(why or exit_policy.FALLBACK_REFUSAL + "refuse")
            return "refused"
        kept, sampled = not rung.explored, rung.explored
        if sampled:
            eng.decisions.append({"ts": now.isoformat(), "agent": tag, "proposal": pid,
                                  "action": "exploration_dp_sample", **applied})
    rl_rung: rl_serve.RlRung | None = None
    if arm.spec.rl_policy:
        # rl-v1 (goldbot/engine/rl_serve.py, 7a R1/R6/R8/R10): demo now or nothing is decided; the kill latch, KR1/KR2,
        # the breaker, the account-bound posterior, the dp-v1 PCs, Thompson and the vantage caps, its decision row
        # written before this returns (so before the claim and the send). An RL arm is never model-gated
        rl_rung, why = rl_serve.decide(eng, ex, arm, s, pid, now=now)
        applied.update(rl_serve.journal(rl_rung))
        if why is not None and why.startswith(rl_serve.SKIP):
            # the policy's own skip: the candidate row carries its logged P(send) (quant F2), x the higher senders'
            # P(no send) below
            ps.mu = (ps.mu if ps.mu is not None else PI_RANDOM) * (rl_serve.skip_propensity(eng, ex, pid) or 0.0)
        elif rl_rung is not None:
            ps.mu = (ps.mu if ps.mu is not None else PI_RANDOM) * rl_rung.propensity
        if why is not None and ps.mu is not None:     # card 7: its own x P(no higher sender sent)
            ps.mu = exit_policy.joint_mu(eng, ex, arm, s, ps.mu, pid)
        if why is not None or rl_rung is None:
            refuse(why or rl_serve.STALE)
            return "refused"
        kept, sampled = not rl_rung.explore, rl_rung.explore
        if sampled:
            eng.decisions.append({"ts": now.isoformat(), "agent": tag, "proposal": pid,
                                  "action": "exploration_rl_sample", **applied})
    # geo-v1 (engine/geo_serve.py): demo now, the model and its suspension fail closed, the decision written once
    # before the claim; its bracket replaces the arm's for every check below (never wider); shadow before the PASS
    geo = geo_serve.decide(eng, ex, ps, arm, s, pid, applied) if arm.spec.geo_policy else None
    if geo is not None and (geo.refusal is not None or geo.decision is None):
        refuse(geo.refusal or geo_serve.OFF + "no_decision")
        return "refused"
    if geo is not None and geo.decision is not None:
        s = s.model_copy(update={"stop_usd": geo.decision.stop_usd, "target_usd": geo.decision.target_usd})
        stop_d, target_d, kept, sampled = s.stop_usd, s.target_usd, geo.kept, geo.explored
    gv = None if arm.spec.policy_row else shadow_scoring.gate(eng, ex, arm, s, pid)
    if gv is not None and gv.ghat is not None:
        applied.update(ghat=round(gv.ghat, 6), cost_x=None if gv.cost_x is None else round(gv.cost_x, 6))
    if gv is not None and gv.stale is not None:
        # the sr-v4 gate (SR_V4_GATED, prereg rev 7 (2)): it cannot decide, so no entry, propensity 0, no draw, no
        # RiskGate call; never the pre-model rule
        applied.update(model_version=gv.model_version or None, admission_p=0.0)
        ps.mu = 0.0
        refuse(shadow_scoring.GATE_REFUSAL + shadow_scoring.V4_STALE + gv.stale)
        return "refused"
    gated = gv
    if gv is not None and gv.keep:
        # quant C1 on #536: a kept fill is "arm + filter", never the arm's edge evidence (evidence class model_kept);
        # the decision record names the model that kept it
        applied.update(meta_p=round(gv.score, 6), model_version=gv.model_version)
        kept = True
    elif gv is not None:
        # F6 of #463: the draw is journalled; `pid` is the candidate id, so research can recompute it (`explore_u`)
        applied.update(meta_p=round(gv.score, 6), model_version=gv.model_version, admission_p=gv.propensity,
                       explore_u=None if gv.u is None else round(gv.u, 9))
        base = ps.mu if ps.mu is not None else PI_RANDOM
        ps.mu = base * (gv.propensity if gv.propensity is not None else shadow_scoring.EXPLORE_P)
        if not gv.sample:
            refuse(shadow_scoring.GATE_REFUSAL + gv.model_version)
            return "refused"
        sampled = True
        eng.decisions.append({"ts": now.isoformat(), "agent": tag, "proposal": pid,
                              "action": "exploration_model_sample", **applied})
    # trading-safety L1: a row naming a base_arm always checks and writes the claim, complete family or not
    family = exit_policy.candidate_key(eng, arm, s) if s.group_id is None and (
        arm.spec.base_arm or exit_policy.in_family(ex, arm)) else None
    if family is not None:
        # rl-v1 card 7 (trading-safety HIGH-1): at most one order per candidate per account across the base row, DP and
        # RL. A lower sender decides only after every higher one (missing counts as sending), and every sender after a
        # claim is refused `candidate_claimed:<arm>` here, before the RiskGate; a claim with no order (a restart)
        # still stands. A refused lower sender's propensity is its own x P(no higher sender sent)
        why, p_none = exit_policy.higher_refusal(ex, arm, family)
        if why is None:
            try:
                holder = exit_policy.claimed_by(ex.db, family)
            except Exception as exc:              # noqa: BLE001 - fail closed: no entry; exits never read it
                log.warning("candidate claims unreadable (%s): no entry of %s", type(exc).__name__, arm.arm_id)
                why, p_none = exit_policy.CLAIM_UNREADABLE, 0.0
            else:
                why = None if holder is None else exit_policy.CLAIMED + holder
        if why is not None:
            ps.mu = (ps.mu if ps.mu is not None else PI_RANDOM) * p_none
            refuse(why)
            return "refused"
        if exit_policy.rank(arm) > 0:
            # prereg-amendment-2026-12-01: a lower sender sends only where every higher one did not, so its logged
            # propensity is its own x P(no higher sender sent) = 1 - the sum of theirs (quant review 2), sent or refused
            ps.mu = (ps.mu if ps.mu is not None else PI_RANDOM) * p_none
    from goldbot.engine import exploration_cohort
    in_cohort = arm.arm_id in exploration_cohort.members(ex)
    if in_cohort and not ex.cohort_ok and not free:
        # ADR 0095: the cohort's losses are not known (no read of the ledger yet, or it failed)
        refuse("cohort_unread")
        return "refused"
    if in_cohort and free and (why := exploration_cohort.shadow_refusal(ex, arm.arm_id)) is not None:
        # prereg-amendment-2026-11-26 (ADR 0097): the shadow end rule's weeks are not known (journal unread), fail closed
        refuse(why)
        return "refused"
    if ex.cost_scale.get(arm.arm_id) == 0.0 and not in_cohort:
        # ADR 0095: a cohort member is exempt (its cohort caps replace the evidence stops it was retired by)
        # H-81 cost stop above 0.20: suspended. Refused before any room check, so no first-trade-of-the-day bypass
        # (trading-safety 2026-10-27 b); the daily review records the suspension for good
        refuse("cost_suspended")
        return "refused"
    terms = eng._sizing_terms(side, price, stop_d, cycle=s.bar_ts)
    lot = terms.get("volume_min")
    if ps.cap == -1 and not free:
        ps.cap = global_cap(eng, ex, price, terms)
    if ps.cap is None and not free:
        refuse("cap_unknown")
        return "refused"
    if not free and ps.count.get("*", 0) >= (ps.cap or 0):
        refuse("global_cap")
        return "cap"
    if not free and ps.count["host"] >= eng.gate.limits.max_positions - probe_slot(eng):
        refuse("probe_slot")
        return "cap"
    add = s.group_id is not None                    # a pyramid add joins its group's slots (`exploration_pyramid`)
    if not free and not add and ps.count.get("pot:" + arm.style, 0) >= pot.max_open:
        refuse("pot_slots")
        return "refused"
    if not add and ps.count.get(arm.arm_id, 0) >= arm.max_open:      # the frozen spec's: kept (ADR 0097)
        refuse("arm_max_open")
        return "refused"
    if not free and not add and \
            (why := exploration_cohort.max_open_refusal(ex, arm.arm_id, ps.count.get(arm.arm_id, 0))):
        refuse(why)
        return "refused"
    if not free and arm.spec.role == "learning" and ps.count.get(LEARNING_SLOT, 0) >= ex.cfg.learning_max_open:
        refuse("learning_slots")
        return "refused"
    # quant Q2: every style, swing included; a rule whose exit is the cut may hold across it, never into the weekend
    if crosses_friday(eng, now, hold_s, arm_rules.follows_friday_cut(arm.spec)):
        refuse("weekend_hold")
        return "refused"
    if lot is None:
        refuse("loss_unknown")
        return "refused"
    net = sum(t.side * t.lots for t in eng.open.values()) + side * float(lot)
    if not free and abs(net) > net_lot_cap(lot) + 1e-9:
        refuse("same_side")
        return "refused"
    if (why := exit_policy.family_netting_refusal(eng, ex, arm)) is not None:
        # rl-v1 card 7 / dp-v1 G3: another family member's position or order on a netting host: this order would merge
        # into its ticket, so it is refused
        refuse(why)
        return "refused"
    if eng.cfg.mode != "demo" or not auto_entry.permitted(eng, now):
        refuse("not_auto")
        return "refused"
    loss = cost_probe.stop_loss(eng, side, price, stop_d, float(lot))
    cost = cost_probe.stop_loss(eng, side, price, eng._cost_atr(stop_d, now, tf=arm.tf) * stop_d, float(lot))
    cost_version = cost_version_of(eng, now, arm.tf)
    if loss is None or cost is None:
        refuse("loss_unknown")
        return "refused"
    applied.update(stop_loss=round(loss, 2), cost=round(cost, 2))
    arm_cap = eng.gate.limits.exploration_arms.get(arm.arm_id)
    held_arm, held_pot, held_all = ps.held.get(arm.arm_id, 0.0), ps.held.get("pot:" + arm.style, 0.0), \
        ps.held.get("*", 0.0)
    if arm_cap is None:
        refuse("arm_cap")
        return "refused"
    if held_arm is None or held_pot is None or held_all is None:
        refuse("open_risk_unknown")
        return "refused"
    if arm.spec.role == "learning" and not in_cohort:           # the registered kill rule: kept (ADR 0097)
        # trading-safety L1: realised loss (since registration) + this arm's open risk at its stops + the new trade's
        # loss at its stop and round trip may not reach the arm's loss cap; an arm not read yet is refused
        from goldbot.engine.exploration_learning import loss_cap
        lost, cap_l = ex.learning_loss.get(arm.arm_id), loss_cap(arm)
        if lost is None or cap_l is None:
            refuse("learning_unread")
            return "refused"
        if lost + held_arm + loss + cost >= cap_l - 1e-9:
            refuse("learning_loss_cap")
            return "refused"
    if in_cohort and not free and (why := exploration_cohort.send_refusal(ex, arm.arm_id, loss + cost, ps.held,
                                                               ps.entries)) is not None:
        # ADR 0095: the member's own cap and the cohort's weekly cap, each on realised loss + open risk + this trade
        refuse(why)
        return "refused"
    plan = None
    if add:
        # the earlier units go to the add's level before it is sent (`before_send`): the bounds count them there
        from goldbot.engine import exploration_pyramid
        got = exploration_pyramid.plan(eng, ex, arm, s, tick, price, float(lot))
        if isinstance(got, str):
            refuse(got)
            return "refused"
        plan = got
        held_arm, held_pot, held_all = held_arm + plan.delta, held_pot + plan.delta, held_all + plan.delta
        applied.update(group=plan.group.group_id, add=s.add_no, group_sl=plan.stop)
    # what the new trade may lose at its stop under each bound, in the order they are journalled
    rooms = {"arm_cap": arm_cap - cost,              # trading-safety LOW: the round trip counts too
             "budget": (ps.total - ps.lost_in(ex) - held_all) if ps.total is not None else 0.0,
             # ADR 0095: a member's cohort caps, judged again on the loss at the gate's stop by the order core
             **exploration_cohort.rooms(ex, arm.arm_id, cost, ps.held)}
    if pot.gbp is not None:
        # the ADR 0043 sleeves. Without pot budgets (demo-limits ADR 2026-11-02: "drop pot and arm_budget when
        # pot_budgets is false. Keep arm_cap and budget") only a pot that still names its £ keeps them (trading-safety
        # M1: the GS1/GS1C growth pot, the ADR 0061 amendment of 2026-11-01); a pot without one is slots only
        rooms["pot"] = pot.gbp - ps.lost_in(ex, arm.style) - held_pot
        rooms["arm_budget"] = _arm_room(ps.share.get(arm.arm_id, 0.0) * pot.gbp, ps.lost.get(arm.arm_id, 0.0),
                                        held_arm, arm_cap,
                                        first=arm.arm_id not in ps.lost and not ps.count.get(arm.arm_id),
                                        floor_gbp=_room_floor(arm, arm_cap, cost, pot.gbp))

    volume_max = float(lot)
    growth = arm.arm_id in eng.gate.limits.growth_arms
    if free and not growth:
        # ADR 0097: no configured room binds a minimum-lot entry (a growth arm keeps its rooms: its sizing). Trading-
        # safety M5: one runaway arm (a rule or sizing fault, gaps on 1d/1w) may not take the shared demo to its floor
        # and halt every arm's learning: the arm's realised loss today + its open risk at its stops + this trade's
        # loss and round trip stay within ARM_RUNAWAY_FRAC of the closed-balance high-water mark
        rooms = {"arm_runaway": ARM_RUNAWAY_FRAC * eng.state.balance_closed_hwm - ps.lost.get(arm.arm_id, 0.0)
                 - held_arm - cost}
    if exit_policy.in_family(ex, arm):
        # rl-v1 card 7 (dp-v1 G3, TS MEDIUM-3): base, DP and RL together within ONE arm's runaway room (realised loss
        # today + open risk at the stops of every member + this trade), on every account: ADR 0097 `free` skips the
        # same-side and slot caps that would otherwise bound the family. A room like the others: a growth unit is cut
        # to fit, a minimum-lot one refused, judged again at the gate's stop. A member's unknown risk or order in
        # flight: refused
        ids = [a.arm_id for a in exit_policy.members(ex.arms, exit_policy.base_of(arm))]
        held = {a: ps.held.get(a, 0.0) for a in ids}
        if plan is not None and held.get(arm.arm_id) is not None:
            held[arm.arm_id] = float(held[arm.arm_id] or 0.0) + plan.delta    # the add's earlier units at its level
        fam = exit_policy.family_room(eng.state.balance_closed_hwm, ids, lost=ps.lost, held=held,
                                      in_flight=exit_policy.family_in_flight(eng, ex, arm), cost=cost)
        if fam is None:
            refuse("open_risk_unknown")
            return "refused"
        rooms[exit_policy.FAMILY_ROOM] = fam
    if rl_rung is not None:
        # rl-v1 (trading-safety L6): an RL arm trades the 0.01 lot on every account, never growth-sized; a minimum lot
        # or a lot ceiling above it is refused (the decision already masked a minimum lot above 0.01: a backstop)
        if growth:
            refuse(rl_serve.GROWTH)
            return "refused"
        if max(float(lot), float(volume_max)) > rl_serve.VANTAGE_CAPS.lot + 1e-9:
            refuse(rl_serve.LOT_CAP)
            return "refused"
    if rl_rung is not None and ex.broker == rl_serve.VANTAGE:
        # rl-v1 section 7c (frozen spec caps, never lifted by ADR 0097 `free`): the GBP 15 per arm and GBP 35 per ISO
        # week rooms on realised loss + open risk at the stops + this trade's loss and round trip
        held_rl = [ps.held.get(a.arm_id, 0.0) for a in rl_serve.rl_arms(ex)]
        if held_arm is None or any(h is None for h in held_rl):
            refuse("open_risk_unknown")
            return "refused"
        rooms.update(rl_serve.vantage_rooms(rl_rung, held_arm=float(held_arm),
                                            held_rl=float(sum(h or 0.0 for h in held_rl)), cost=cost))
    if growth:
        sized = growth_lots(rooms, arm_cap, loss / float(lot), cost / float(lot), terms, side,
                            sum(t.side * t.lots for t in eng.open.values()),
                            max_lots=min((x for x in (arm.unit_lots, plan.group.lots if plan is not None else None)
                                          if x is not None), default=None))
        if sized is not None:
            volume_max, loss, cost = sized
            rooms["arm_cap"] = arm_cap - cost
            applied.update(stop_loss=round(loss, 2), cost=round(cost, 2), growth_lots=volume_max)

    def binding(at_stop: float) -> str | None:
        return next((k for k, room in rooms.items() if at_stop > room + 1e-9), None)

    if (why := binding(loss)) is not None:
        refuse(why)
        return "refused"
    room = min(rooms.values(), default=math.inf)
    intent = _intent(eng, arm, side, price, s, now, terms, room, volume_max)
    if intent is None:
        refuse("gate_unsupported")
        return "refused"
    d_cap: float | None = None
    if rl_rung is not None:
        # rl-v1 7a R1/R3/R4: template 0 only (the arm's own bracket), within the minimum-lot stop cap WITHOUT the demo
        # exception (above it, no send); the Intent is `deep_policy` (the RiskGate refuses it off demo and re-checks
        # its own floored stop) and carries f as `size_scale` (never the multiplier)
        d_cap = eng.gate.max_stop_distance(intent, eng.state)
        if not exit_policy.feasible([exit_policy.Bracket(template=rl_rung.template, stop_usd=stop_d,
                                                         target_usd=target_d)], d_cap):
            refuse(rl_serve.STOP_CAP)
            return "refused"
        intent = intent.model_copy(update={"deep_policy": True, "size_scale": rl_rung.size_scale})
    if rung is not None:
        # dp-v1 G2/G8: template 0 (the arm's own bracket: stop_d, target_d) only until xl-v1 is signed for DP, kept
        # only when its stop is within the minimum-lot stop cap WITHOUT the demo exception; the Intent carries the size
        # fraction (never the multiplier, G1) and `deep_policy`, so the RiskGate re-checks its own floored stop and
        # demo at check time. `max_stop` makes the order core refuse a stop the gate floored past the cap too
        d_cap = eng.gate.max_stop_distance(intent, eng.state)
        if not exit_policy.feasible([exit_policy.Bracket(template=rung.template, stop_usd=stop_d,
                                                         target_usd=target_d)], d_cap):
            refuse("dp_stop_above_cap")
            return "refused"
        intent = intent.model_copy(update={"deep_policy": True, "size_scale": rung.size_scale})
    if geo is not None:
        # geo-v1 section 1.3: the chosen bracket within the stop cap (no demo exception), `deep_policy` + f
        geo_intent = geo_serve.intent(eng, intent, geo)
        if isinstance(geo_intent, str):
            refuse(geo_intent)
            return "refused"
        intent, d_cap = geo_intent
    at_gate: list[float] = []
    broker_rejected: list[int] = []         # a definite reject's retcode (quant ruling on e20fadcf: never taken)

    def record(res: OrderResult, gd: GateDecision, filled: bool, at_stop: float, sent: pd.Timestamp,
               latency_ms: float) -> ExplorationRecord:
        at_gate.append(at_stop)
        scaled = rung if rung is not None else rl_rung if rl_rung is not None else geo
        if scaled is not None:   # dp-v1 G1 / rl-v1 7a R3 / geo-v1 reading 4: "The realised f after lot rounding is logged"
            eng.decisions.append({"ts": now.isoformat(), "agent": tag, "proposal": pid, "action": "exploration_" + (
                                  "dp" if rung is not None else "rl" if rl_rung is not None else "geo") + "_size",
                                  "size_scale": scaled.size_scale, "realised_f": gd.size_scale,
                                  "note": gd.size_scale_note, "lots": gd.lots})
        rec = ExplorationRecord(
            client_order_id=pid, account_id=eng.cfg.account_id, arm_id=arm.arm_id, family=arm.ledger_family, tf=arm.tf,
            side=side, lots=float(res.filled_lots if filled else gd.lots), signal_utc=s.bar_ts, sent_utc=sent,
            atr_usd=stop_d, stop_usd=gd.stop_distance, target_usd=target_d, hold_s=hold_s,
            requested_price=price, spread_usd=round(tick.ask - tick.bid, 6), latency_ms=round(latency_ms, 3),
            retcode=res.retcode, position_id=res.position_id if filled else None,
            fill_price=(res.price if res.price is not None else price) if filled else None,
            stop_loss=round(at_stop, 2), cost=round(cost, 2), cost_version=cost_version,
            fx_acct_per_usd=terms.get("acct_per_usd"),
            decision_utc=s.decision_utc, shifted=s.shifted, group_id=s.group_id,
            evidence_class=shadow_scoring.EXPLORE_EVIDENCE if sampled else
            exploration_cohort.EVIDENCE_CLASS if in_cohort else shadow_scoring.KEPT_EVIDENCE if kept else
            EVIDENCE_CLASS.get(arm.spec.role, arm.spec.role), in_blackout=bool(eng.state.in_blackout),
            blackout_kind=eng.state.blackout_kind if eng.state.in_blackout else None,
            symbol=eng.cfg.instrument,      # the instrument KEY (never the store symbol): never pooled with XAUUSD
            limits_epoch=LIMITS_EPOCH if free else None,
            capped_reasons=order_send.capped_reasons(eng) if free else None)
        if not filled and rejected(eng, res):
            # loss attribution 2026-12-01 (bug 2): a definite reject placed nothing, so its row is void, never open; an
            # ambiguous answer keeps its row open for the look-up (engine/unconfirmed.py), which may adopt the trade
            rec = void_send(rec, f"{VOID_SEND}:{res.retcode}", sent)
            broker_rejected.append(int(res.retcode))
        return rec

    from goldbot.engine import exploration_pyramid as pyr

    def before_send() -> None:
        if family is not None:
            # rl-v1 card 7: the sender claims the candidate before its client id is persisted and the order sent; a
            # claim taken meanwhile, or one that cannot be written, stops the send (nothing goes out)
            try:
                exit_policy.claim(ex.db, family, arm.arm_id, pid)
            except exit_policy.CandidateClaimed:
                raise
            except Exception as exc:        # noqa: BLE001 - fail closed: no claim, no send
                raise exit_policy.ClaimUnwritable(type(exc).__name__) from exc
        if plan is not None:
            pyr.before_send(eng, plan, now)

    try:
        # a pyramid unit's own time barrier is a backstop one bar past its group's end (`exploration_pyramid.due`)
        hold = s.hold_bars + (1 if arm.adds > 0 else 0)
        pos = cost_probe._place(eng, ex.db, intent, _agent(eng, arm, hold, target_d / stop_d), repo=LEDGER,
                                pid=pid, close_ts=now, entry=price, target=price + side * target_d, max_loss=room,
                                headroom=room, applied=lambda: applied, refuse=refuse, action="exploration:",
                                journal={"agent": tag, "arm": arm.arm_id}, record=record,
                                over_cap=lambda at_stop: binding(at_stop) or "arm_cap",
                                max_lots=volume_max if growth else None, max_stop=d_cap,
                                before_send=before_send if family is not None or plan is not None else None)
    except pyr.StopMoveFailed:
        refuse("stop_move_failed")          # nothing sent: the group would hold more than one unit at its stops
        return "refused"
    except exit_policy.CandidateClaimed as taken:
        refuse(exit_policy.CLAIMED + taken.holder)          # nothing sent: another sender holds the candidate
        return "refused"
    except exit_policy.ClaimUnwritable as exc:
        log.warning("candidate claim of %s not written (%s): not sent", pid, exc)
        refuse(exit_policy.CLAIM_UNREADABLE)
        return "refused"
    if pos is None:
        if broker_rejected:
            # quant ruling on e20fadcf: a definite broker reject is a refusal, never a taken candidate; its candidate
            # is recorded `broker_rejected:<retcode>` with the propensity it was sent with (the journal row of the
            # send, `exploration:auto_rejected:<retcode>`, is already written)
            ps.why = BROKER_REJECTED + str(broker_rejected[0])
            ps.mu = ps.mu if ps.mu is not None else PI_RANDOM
        return "refused"
    ex.open_loss[pos] = at_gate[0] if at_gate else loss
    ps.note(arm, ex.open_loss[pos], slot=not add)
    if ex.cfg.daily is not None or in_cohort:
        from goldbot.engine import exploration_budget as budget
        budget.counted(ps.entries, arm, s.bar_ts, now, cohort=in_cohort)
        if ex.cfg.daily is not None:
            budget.cell_counted(eng, ex, arm)
    if plan is not None:
        pyr.heal(eng, ex, arm, plan.group, now, force=True)     # again from the add's fill and the stop it got
    open_twins(eng, ex, arm, s, pid, pos)
    return "sent"


def rejected(eng: Engine, res: OrderResult) -> bool:
    """Whether the broker's answer is a definite reject (nothing placed): the pending_orders `rejected` status
    (`unconfirmed.sent_status`: a DEFINITE_REJECT_RETCODES code or the bridge's own refusal), never an ambiguous one."""
    from goldbot.engine.runner import DEFINITE_REJECT_RETCODES
    from goldbot.engine.unconfirmed import sent_status
    return sent_status(res, paper=eng.cfg.mode == "paper", definite=DEFINITE_REJECT_RETCODES) == "rejected"


def growth_lots(rooms: Mapping[str, float], arm_cap: float, loss_per_lot: float, cost_per_lot: float,
                terms: Mapping[str, Any], side: int, net_open: float,
                max_lots: float | None = None) -> tuple[float, float, float] | None:
    """Growth sprint 2026-11-01 (`RiskLimits.growth_arms`): the largest lot, in the broker's steps, whose loss at the
    stop fits every room (`_send`'s budget, pot and arm day), whose loss plus round trip fits the arm's per-trade cap,
    whose net same-side lots stay within the book's `net_lot_cap` (ADR 0043 X3: 10 minimum lots, gold 0.10, as `_send`
    judges it) and at most the broker's volume_max and the bridge's MAX_ORDER_LOTS: (lots, loss,
    cost). The RiskGate then sizes at its own risk per trade, never above it. None when no lot above the minimum fits
    (the minimum-lot path judges it as before): no cap is loosened, only the lot is no longer fixed at the minimum.
    `max_lots`: a pyramid add is at most its first unit's lots ("add a unit")."""
    step, lo, hi = (float(terms.get(k) or 0.0) for k in ("volume_step", "volume_min", "volume_max"))
    if not (step > 0 and lo > 0 and loss_per_lot > 0 and cost_per_lot >= 0):
        return None
    from goldbot.execution.bridge import MAX_ORDER_LOTS  # the bridge refuses a larger order outright
    bounds = [hi, MAX_ORDER_LOTS, arm_cap / (loss_per_lot + cost_per_lot), net_lot_cap(lo) - side * net_open]
    if max_lots is not None:
        bounds.append(max_lots)
    bounds += [room / loss_per_lot for k, room in rooms.items() if k != "arm_cap"]
    lots = math.floor(min(bounds) / step + 1e-9) * step
    if lots <= lo + 1e-9:
        return None
    lots = round(lots, 8)
    return lots, loss_per_lot * lots, cost_per_lot * lots


def _intent(eng: Engine, arm: Arm, side: int, price: float, s: Pending, now: pd.Timestamp,
            terms: dict[str, Any], headroom: float, volume_max: float | None = None) -> Intent | None:
    """The minimum-lot Intent of purpose `exploration` (lane L1's fence), in the rule's R: the stop is 1 "ATR" of
    `stop_usd`, the target its R multiple. No p is invented: 0.5, the gate skips only the edge rules for this purpose.
    A growth arm's `volume_max` (`growth_lots`) lets the gate size it above the minimum lot. A 1d/1w arm's swap is
    every rollover of its whole hold (`long_bars.hold_end`; BACKLOG 144), unknown = NaN, which the gate refuses. None
    when the gate's Intent does not take it (fail closed)."""
    from goldbot.engine import books
    from goldbot.risk import Intent
    try:
        return Intent(agent_id=arm.tag, side=side, p=0.5, target_atr=s.target_usd / s.stop_usd, stop_atr=1.0,
                      atr_usd=s.stop_usd, cost_atr=eng._cost_atr(s.stop_usd, now, tf=arm.tf), multiplier=1.0, price=price,
                      timeframe=arm.tf, family=arm.family,
                      swap_usd_per_oz=eng._swap_usd_per_oz(side, now, long_bars.hold_end(arm.tf, now, s.hold_bars)),
                      commission_usd_per_oz=eng._commission_usd_per_oz(price), learning_probe=True, account_mode=eng.cfg.mode, phase_file=cost_probe._phase_file(eng),
                      purpose="exploration", arm_id=arm.arm_id,
                      terminal_trade_mode=cost_probe._terminal_trade_mode(eng),
                      hold_s=float(long_bars.hold_s(arm.tf, s.hold_bars, s.bar_ts, s.decision_utc, now)),
                      probe_headroom=headroom,
                      **{**terms, "volume_max": volume_max if volume_max is not None else terms.get("volume_min")},
                      **books.intent_extra(eng, terms))   # a non-gold book: its group, class, P&L currency (L2)
    except ValidationError as exc:
        log.warning("exploration intent refused by its schema (%s)", exc.error_count())
        return None


# ------------------------------------------------------------------------------------------------ exits and records
def exits(eng: Engine, now: pd.Timestamp) -> None:
    """Every pass, with a quote or without (`Engine._retry_closes`), whatever the entry state (halted, propose mode,
    exploration switched off): a 1m/5m arm's position held `hold_s` on the host clock (from its fill; after a restart
    the broker's open time) is closed (`HOLD_EXIT`); a 15m+ position of a rule under the Friday cut is closed at its
    wall-clock time exit (`_week_due`, `time_exit`), so is a clock-hold position (`_clock_due`, GD-1 A1's 07:00 UTC),
    a 1d/1w position at its history time exit from its decision
    close (`long_bars.time_exit_due`, BACKLOG 254); a position whose arm is not configured is closed at once
    (`ORPHAN_EXIT`). A refused close stays due and is retried like any close. Never raises."""
    from goldbot.engine import arm_registry, exploration_pyramid
    try:
        ex = eng.exploration
        at = eng.clock() if eng.cfg.live_clock else now
        for pid, tr in list(eng.open.items()):
            if not is_exploration(tr.agent_id) or pid in eng._close_due:
                continue
            arm = ex.arms.get(tr.agent_id.removeprefix(PREFIX)) if ex is not None else None
            if arm is None:
                if ex is not None and arm_registry.orphan_held(ex, tr.opened_utc or tr.entry_bar_ts, at):
                    # trading-safety 2026-11-18 (R5): it may be a hot-loaded arm's, unknown until a registry load
                    # succeeds; its own server stop and target stand. Held STALE_CADENCES minutes at most, never
                    # past its weekend backstop
                    continue
                eng._try_close(pid, ORPHAN_EXIT, now)
                continue
            since = tr.opened_utc or tr.entry_bar_ts
            if arm.adds > 0 and exploration_pyramid.due(eng, arm, tr, at):
                eng._try_close(pid, "time_exit", now)   # quant Q3: every unit of a group at the group's end
            elif arm.tf in SUB_15M and since is not None and (at - since).total_seconds() >= arm.hold_s:
                eng._try_close(pid, HOLD_EXIT, now)
            elif arm.tf in LONG_TFS and long_bars.time_exit_due(arm.tf, tr.client_order_id, tr.max_bars,
                                                                tf_seconds(eng.cfg.decision_tf), at):
                eng._try_close(pid, "time_exit", now)   # BACKLOG 254: the history run's exit from the decision close
            elif arm.tf not in SUB_15M and (_week_due(eng, arm, tr, at) or _clock_due(eng, arm, tr, at)):
                eng._try_close(pid, "time_exit", now)
    except Exception:
        log.exception("exploration exits failed; retried next pass")


def _week_due(eng: Engine, arm: Arm, tr: OpenTrade, at: pd.Timestamp) -> bool:
    """A position of a rule under the Friday cut (`arm_rules.follows_friday_cut`; arms-2026-10-25.md 8.14 (2), 8.15)
    at its wall-clock time exit: its signal close (from its order id) plus its hold (`max_bars` decision bars), the
    history run's close of bar i + hold. The bar count alone would run past the week's close: the daily break has no
    decision bars, so a hold counted in bars from a Tuesday ends after Friday's close. Only ever closes earlier."""
    from goldbot.research import arm_rules
    from goldbot.research.arm_rules_weekcut import time_exit_at
    if not arm_rules.follows_friday_cut(arm.spec):
        return False
    signal = signal_close(tr.client_order_id)
    end = time_exit_at(signal, tr.max_bars * tf_seconds(eng.cfg.decision_tf))
    if end is not None and at >= end:
        return True
    # trading-safety LOW (2026-10-26): whatever the hold (a position adopted after a restart with no order row reverts
    # to the uncapped hold), a rule under the cut is never held into the weekend: closed by Friday 16:45 New York of
    # the week it opened in, 15 min before the 17:00 New York weekly close, while a close can still fill
    since = signal if signal is not None else (tr.opened_utc or tr.entry_bar_ts)
    return since is not None and at >= weekend_backstop(pd.Timestamp(since))


def _clock_due(eng: Engine, arm: Arm, tr: OpenTrade, at: pd.Timestamp) -> bool:
    """A position of a clock-hold rule (`arm_rules_clock_hold.WALL_CLOCK_EXIT`; GD-1 A1, prereg-amendment-2026-11-20-
    gd1-asia-learning.md section 3: "time exit at 07:00 UTC") at its wall-clock time exit: its signal close (from its
    order id; after a restart that lost it, its open time) plus its hold (`max_bars` decision bars). The bar count alone
    runs past 07:00 when a decision bar is missing. Only ever closes earlier than the bar count."""
    from goldbot.research.arm_rules_clock_hold import WALL_CLOCK_EXIT
    if arm.spec.rule not in WALL_CLOCK_EXIT:
        return False
    since = signal_close(tr.client_order_id) or tr.opened_utc or tr.entry_bar_ts
    return since is not None and at >= pd.Timestamp(since) + pd.Timedelta(
        seconds=tr.max_bars * tf_seconds(eng.cfg.decision_tf))


WEEKEND_BACKSTOP_S = 15 * 60


def weekend_backstop(since: pd.Timestamp) -> pd.Timestamp:
    """The weekly close (Friday 17:00 America/New_York, DST-aware) of the trading week `since` falls in, less
    WEEKEND_BACKSTOP_S, in UTC. A time after that close (Friday evening to the Sunday reopen) counts as the next week."""
    t = since.tz_convert("America/New_York") if since.tzinfo is not None else since.tz_localize("UTC").tz_convert(
        "America/New_York")
    fri = t.date() + dt.timedelta(days=(4 - t.dayofweek) % 7)      # calendar days: a DST switch never shifts the day
    close = pd.Timestamp(year=fri.year, month=fri.month, day=fri.day, hour=17, tz="America/New_York")
    if t >= close:
        nxt = fri + dt.timedelta(days=7)
        close = pd.Timestamp(year=nxt.year, month=nxt.month, day=nxt.day, hour=17, tz="America/New_York")
    return (close - pd.Timedelta(seconds=WEEKEND_BACKSTOP_S)).tz_convert("UTC")


def _is_runner(arm: Arm) -> bool:
    from goldbot.research.arm_rules_clock_box import is_runner
    return is_runner(arm.spec)


def signal_close(client_order_id: str | None) -> pd.Timestamp | None:
    """The signal bar's close an exploration order id carries (`order_id`: ex<arm5>-<epoch10>-<h8>), None otherwise."""
    parts = str(client_order_id or "").split("-")
    if len(parts) != 3 or not parts[0].startswith(COMMENT) or not parts[1].isdigit():
        return None
    return pd.Timestamp(int(parts[1]), unit="s", tz="UTC")


def _runner_terms(eng: Engine, ex: Exploration, tr: OpenTrade) -> tuple[pd.Timestamp, float, float] | None:
    """(signal close, entry, R) of a BXR position, all persisted: the signal close from its order id (the MT5 comment
    after a restart that lost the order rows), the fill price, R = the rule's stop distance it was sent with (its
    pending_orders row's `atr_usd`, else the exploration ledger's). None when any is unknown (the stop stays)."""
    signal = signal_close(tr.client_order_id)
    if signal is None or tr.open_price is None:
        return None
    row = eng._orders.get(tr.client_order_id or "")
    risk = row.atr_usd if row is not None else None
    if risk is None:
        with ex.db.connection() as conn:
            rec = LEDGER.get(conn, tr.client_order_id)
        risk = rec.atr_usd if rec is not None and rec.atr_usd > 0 else None
    if risk is None or not math.isfinite(float(risk)) or float(risk) <= 0:
        return None          # trading-safety LOW: a 0 or non-finite R would arm the trail at once and close at market
    return signal, float(tr.open_price), float(risk)


def trail(eng: Engine, close_ts: pd.Timestamp) -> None:
    """At every base bar close (`Engine.on_bar_close`, beside the time exits and the exit policies; whatever the
    entry state: halted, paused, entries off), the H-80 runner (prereg-exits-adaptive-2026-10-26.md: "break-even at
    +1 R (stop to entry + side x $0.23), chandelier 2.5 ATR_tf behind the best exit-side price armed at +1 R, effective
    from the next bar close"):

    * each open BXR position whose arm's bar closes now (`long_bars.is_bar_close`): its stop is `arm_rules_clock_box.runner_stop_at` on the 1m
      bars through this close from its signal close, at its fill price and R: the history walk on the same bars
      (live == history). It goes out through the engine's own stop move (`Engine._tighten_stop`, the exit policies'
      path: `modify`, a close at market when the price is already through it) only once armed and only when tighter
      than the stop in force: a ratchet, never loosened, never removed. The stop in force persists with the trade
      (and at the broker), the rest is recomputed from the stored bars, so a restart resumes the same trail;
    * every open virtual twin (`TwinRecord`) whose timeframe closes now is scored (`score_twins`).

    Never raises: a failure is logged and the server stops stand; retried at the next close."""
    ex = eng.exploration
    if ex is None:
        return
    complete = eng.bars_1m[eng.bars_1m["visible_at"] <= close_ts] if not eng.bars_1m.empty else eng.bars_1m
    try:
        _trail_runners(eng, ex, complete, close_ts)
    except Exception:
        log.exception("exploration runner trail failed; the server stops stand, retried at the next close")
    geo_serve.trail(eng, ex, complete, close_ts)      # geo-v1's tighten-only mover (no model read); never raises
    try:
        score_twins(eng, ex, complete, close_ts)
    except Exception:
        log.exception("exploration twins not scored; retried at the next close")


def _trail_runners(eng: Engine, ex: Exploration, complete: pd.DataFrame, close_ts: pd.Timestamp) -> None:
    from goldbot.research import arm_rules_clock_box as K
    from goldbot.specialists.box_break_close import HOLD_BARS
    mine = []
    for pid, tr in eng.open.items():
        arm = ex.arms.get(tr.agent_id.removeprefix(PREFIX)) if is_exploration(tr.agent_id) else None
        # dp-v1 G3: one stop-mover per ticket (`exit_policy.stop_mover`): never the trail on a ticket another owns
        if arm is not None and _is_runner(arm) and exit_policy.may_move_stop(arm, exit_policy.H80_TRAIL) \
                and pid not in eng._close_due and is_bar_close(arm.tf, close_ts):
            mine.append((pid, tr, arm))
    if not mine or complete.empty:
        return
    positions = eng._read_positions("BXR trails run at the next bar close; the server stops stand")
    if positions is None:
        return
    live = {p.position_id: p for p in positions}
    for pid, tr, arm in mine:
        pos, terms = live.get(pid), _runner_terms(eng, ex, tr)
        if pos is None or terms is None:
            continue
        signal, entry, risk = terms
        cand = K.runner_stop_at(K.mid_path(complete, signal),
                                K.decision_closes(complete, arm.tf, signal, HOLD_BARS[arm.tf]), entry, tr.side, risk,
                                risk / K.BOX_STOP_ATR)
        if tr.side * (cand - (entry - tr.side * risk)) <= 1e-9:
            continue                                    # not armed (below +1 R): the entry stop stands
        new = round(cand, eng.cfg.price_digits)         # the instrument's digits, never the cent
        sl = new if tr.sl is None or tr.side * (new - tr.sl) > 1e-9 else tr.sl      # a ratchet: never looser
        eng._tighten_stop(pid, tr, pos, sl)
    eng._save_orders()


def open_twins(eng: Engine, ex: Exploration, arm: Arm, s: Pending, cid: str, pid: int) -> None:
    """A BXR fill's two virtual twins (`TwinRecord`), from its fill price: BXT at the signal's STRUCT target, BXF at
    2 R. Rows only, never an order; best effort (a failed write is logged, the fill stands)."""
    if not _is_runner(arm):
        return
    from goldbot.research import arm_rules_clock_box as K
    tr = eng.open.get(pid)
    if tr is None or tr.open_price is None:
        return
    targets = {"struct": s.struct_r if s.struct_r is not None else K.BOX_TARGET_R, "fixed": K.BOX_TARGET_R}
    try:
        with ex.db.write() as conn:
            for mode, twin in K.twin_ids(arm.arm_id).items():
                TWINS.insert_if_absent(conn, TwinRecord(
                    twin_id=f"{cid}:{mode}", client_order_id=cid, account_id=eng.cfg.account_id, broker=ex.broker,
                    arm_id=twin, of_arm_id=arm.arm_id, exit_mode=cast("Literal['struct', 'fixed']", mode), tf=arm.tf,
                    side=s.side, signal_utc=s.bar_ts, entry_price=float(tr.open_price), risk_usd=s.stop_usd,
                    target_r=float(targets[mode]), hold_bars=s.hold_bars))
    except Exception as exc:
        log.warning("exploration twins of %s not written (%s)", cid, type(exc).__name__)


def score_twins(eng: Engine, ex: Exploration, complete: pd.DataFrame, close_ts: pd.Timestamp) -> None:
    """Each open twin of this account whose timeframe closes now, on the engine's 1m bars from its signal close:
    `twin_outcome` (the history walk: stop 1 R first in a minute, its target, the hold's last close) once a barrier is
    reached, recorded with its gross R and charged like a real fill (`twin_charges`, at the account's swap rates).
    Independent of BXR's own position (a twin runs to its own barrier)."""
    from goldbot.ops.cost_imputation import account_swap
    from goldbot.research import arm_rules_clock_box as K
    if complete.empty:
        return
    swap = account_swap(eng._cost_table(), eng.cfg.swap_prior.model_copy(update={"server_tz": eng.cfg.server_tz}))
    with ex.db.connection() as conn:
        open_ = TWINS.select(conn, "account_id = ? AND closed = 0", (eng.cfg.account_id,))
    done = []
    for tw in open_:
        if not is_bar_close(tw.tf, close_ts):          # BACKLOG 144: a 1d/1w twin at its own close, never the epoch's
            continue
        w = K.twin_outcome(K.mid_path(complete, tw.signal_utc),
                           K.decision_closes(complete, tw.tf, tw.signal_utc, tw.hold_bars), tw.hold_bars,
                           entry=tw.entry_price, side=tw.side, risk=tw.risk_usd, target_r=tw.target_r)
        if w is not None:
            px, at = float(w["exit"]), pd.Timestamp(w["at"])
            spread, swap_usd = twin_charges(complete, tw.signal_utc, at, tw.side, swap)
            done.append(tw.model_copy(update={"exit_utc": at, "exit_price": px, "exit_reason": str(w["kind"]),
                                              "gross_r": tw.side * (px - tw.entry_price) / tw.risk_usd,
                                              "exit_spread_usd": spread, "swap_usd": swap_usd}))
    if done:
        with ex.db.write() as conn:
            for rec in done:
                TWINS.upsert(conn, rec)


def twin_charges(b1: pd.DataFrame, entry_utc: pd.Timestamp, exit_utc: pd.Timestamp, side: int,
                 swap: SwapSpec) -> tuple[float | None, float]:
    """What a real fill would have paid on a twin's exit (quant review C4: "charged the exit spread, commission and
    swap per rollover held, like a real fill"), USD per oz: half the bid-ask of the 1m bar closing at `exit_utc` (the
    twin walks the mid; a long sells at the bid, a short buys at the ask; None when that minute is not held), and the
    swap of every rollover from `entry_utc` to `exit_utc` (`rollover_nights`, the triple night counted three times;
    broker sign, a credit counts as in history). Commission is BXR's own, charged at the paired read (`twin_pairs`)."""
    from goldbot.labels.triple_barrier import rollover_nights
    row = b1.loc[np.asarray(pd.DatetimeIndex(b1["ts_utc"]) == exit_utc - pd.Timedelta(minutes=1))] if len(b1) else b1
    spread = float(row["ask_close"].iloc[-1] - row["bid_close"].iloc[-1]) / 2.0 if len(row) else None
    nights = int(rollover_nights(pd.DatetimeIndex([entry_utc]), pd.DatetimeIndex([exit_utc]), swap.server_tz,
                                 swap.triple_weekday)[0])
    return spread, nights * float(swap.usd_per_oz(np.array([side]))[0])


class TwinPair(FrozenRecord):
    """One row of H-80 R1's paired read (BXR - BXF, BXT - BXF on the same fills): a scored twin beside its BXR's
    closed, uncensored real fill, both in net R over the same 1 R (the twin's `risk_usd`, BXR's signal stop)."""
    twin_id: str
    client_order_id: str
    arm_id: str                             # BXT<tf> / BXF<tf>
    of_arm_id: str                          # BXR<tf>
    exit_mode: Literal["struct", "fixed"]
    twin_net_r: float                       # gross R less the exit half spread and BXR's commission, plus the swap
    bxr_net_r: float                        # BXR's broker-net P&L per oz over the same R


def twin_pairs(state_dir: str, account_id: str | None = None) -> list[TwinPair]:
    """The twins H-80 R1 compares (quant review C4): each scored, charged twin whose BXR closed by its own exit. A pair
    whose BXR closed censored (or is still open, or whose net P&L, commission or FX is unknown) is dropped: there is
    no real outcome to compare. The twin pays BXR's own commission per oz (same order, same lots)."""
    recs = {r.client_order_id: r for r in trades(state_dir, account_id)}
    out = []
    for tw in twins(state_dir, account_id):
        r = recs.get(tw.client_order_id)
        if (tw.gross_r is None or tw.exit_spread_usd is None or tw.swap_usd is None or r is None
                or r.exit_utc is None or r.censored is not False or r.pnl is None or r.commission is None
                or not r.fx_acct_per_usd or not r.lots):
            continue
        per_oz = r.fx_acct_per_usd * r.lots * contract_size(GOLD)         # account currency per USD-per-oz
        cost = tw.exit_spread_usd + r.commission / per_oz - tw.swap_usd
        out.append(TwinPair(twin_id=tw.twin_id, client_order_id=tw.client_order_id, arm_id=tw.arm_id,
                            of_arm_id=tw.of_arm_id, exit_mode=tw.exit_mode,
                            twin_net_r=tw.gross_r - cost / tw.risk_usd, bxr_net_r=r.pnl / per_oz / tw.risk_usd))
    return out


def twins(state_dir: str, account_id: str | None = None) -> list[TwinRecord]:
    """BXR's virtual twins (one account's when given), for the H-80 R1 read (BXR - BXF, BXT - BXF on the same fills)."""
    with ledger_db(state_dir).connection() as conn:
        if account_id is None:
            return TWINS.select(conn)
        return TWINS.select(conn, "account_id = ?", (account_id,))


def sweep(eng: Engine, live: set[int]) -> None:
    """At every reconciliation (`reconcile_every_s` of tick time, besides the bar close): an exploration position the
    broker no longer lists whose exit deal is seen (its stop or target at the broker) is forgotten and its record
    queued, so its arm, pot and host slots and its open risk are free for the next signal instead of at the next
    decision-bar close (a 1m arm signals every minute). One whose exit deal is not seen yet, or whose deals cannot be
    read, is left to `Engine._sweep_closed` and its confirmation count at the bar close, as every other trade. Then,
    on this successful read, a spec-retired arm found flat is de-registered (BACKLOG 187, `exploration_deregister`).
    Never raises."""
    from goldbot.engine import exploration_deregister
    try:
        for pid, tr in [(k, t) for k, t in eng.open.items() if k not in live and is_exploration(t.agent_id)]:
            try:
                summary, _ = eng._exit_deals(pid, tr)
            except Exception:                   # counted by _read_deals; the bar close's sweep asks again
                continue
            if summary is None:
                continue
            eng._unconfirmed.pop(pid, None)
            del eng.open[pid]
            eng._note_closed(pid, tr, "broker_close")
    except Exception:
        log.exception("exploration sweep failed; the bar close's sweep records the close")
    if eng.exploration is not None:
        exploration_deregister.refresh(eng, eng.exploration)


def record_close(eng: Engine, pid: int, tr: OpenTrade, reason: str, px: float | None, at: pd.Timestamp) -> bool:
    """An exploration close goes to the exploration ledger, never closed_trades.jsonl; False for any other trade. Exit,
    swap, commission and P&L from the broker's deals; `censored` unless the arm's own stop, target or hold closed it
    with its stop unmoved. Raises when the ledger cannot be written (the close stays queued and is retried)."""
    if not is_exploration(tr.agent_id):
        return False
    try:
        info, _ = eng._exit_deals(pid, tr)
    except Exception:
        log.exception("deal history unreadable for exploration position %s; recorded from the engine's fill", pid)
        info = None
    known = info or {}
    why = known.get("reason") or reason
    ex = eng.exploration
    arm_id = tr.agent_id.removeprefix(PREFIX)
    arm = ex.arms.get(arm_id) if ex is not None else None
    censored = _censored(arm, why, tr)
    db = ex.db if ex is not None else ledger_db(eng.cfg.state_dir)
    cid = tr.client_order_id or f"position-{pid}"
    with db.write() as conn:
        start = tr.opened_utc or tr.entry_bar_ts
        rec = LEDGER.get(conn, cid) or ExplorationRecord(
            client_order_id=cid, account_id=eng.cfg.account_id, arm_id=arm_id,
            family=arm.ledger_family if arm else "", tf=arm.tf if arm else "", side=tr.side,
            lots=float(tr.initial_lots or tr.lots), signal_utc=start, sent_utc=start, atr_usd=0.0,
            stop_usd=abs((tr.open_price or 0.0) - (tr.initial_sl or tr.open_price or 0.0)), target_usd=0.0,
            hold_s=arm.hold_s if arm else 0, fill_price=tr.open_price, position_id=pid)
        rec = rec.model_copy(update={
            "position_id": pid, "exit_utc": known.get("exit_utc", at), "exit_price": known.get("exit_price", px),
            "exit_reason": why, "swap": known.get("swap"), "commission": known.get("commission"),
            "pnl": known.get("pnl"), "censored": censored,
            "exit_bid": tr.exit_bid, "exit_ask": tr.exit_ask, "exit_quote_utc": tr.exit_quote_utc,
            # a close proves the order existed: a void row (`void_send`) is a trade again, its loss counted
            "void": None, "void_utc": None})
        rec = rec.model_copy(update=_excursion(eng, pid, tr, rec, start, exit_known=info is not None or px is not None))
        LEDGER.upsert(conn, rec)
    level = {"stop": tr.sl, "target": tr.tp}.get(known["reason"]) if known.get("reason") else None
    if level is not None:       # GAP-04, backlog 141: the broker's stop or target deal against its level (logging only)
        eng._log_exit_fill(pid, tr, known["reason"], known["last_lots"], known["last_price"], at=known["exit_utc"],
                           level=level)
    _observe(eng, db, rec, tr.opened_utc)
    if ex is not None:
        ex.open_loss.pop(pid, None)
    eng._recorded.add(pid)
    return True


def _excursion(eng: Engine, pid: int, tr: OpenTrade, rec: ExplorationRecord, start: pd.Timestamp | None, *,
               exit_known: bool) -> dict[str, Any]:
    """The closed row's MFE / MAE (ruling 2026-11-13 item 4): the closed-trade record's own path
    (`closed_record.closed_excursion`: the position's tick track from the fill, the exit fill folded, the stored 1m
    bars where ticks did not see it), in R of the initial stop and in USD per oz. Reporting only, read after the exit
    is decided: it never moves one. Empty when the path or the entry is unknown, or on any failure (logged): the row
    is always written (trading-safety review of R135)."""
    from goldbot.engine.closed_record import closed_excursion
    entry = tr.open_price if tr.open_price is not None else rec.fill_price
    if entry is None or start is None or rec.exit_utc is None:
        return {}
    try:
        ex = closed_excursion(eng, pid, tr, float(entry), start, rec.exit_utc, rec.exit_price, exit_known=exit_known)
        if not ex:
            return {}
        return {"mfe_r": ex["mfe_r"], "mae_r": ex["mae_r"], "mfe_usd": tr.side * (ex["mfe_price"] - float(entry)),
                "mae_usd": tr.side * (ex["mae_price"] - float(entry)), "excursion_approx": bool(ex["excursion_approx"])}
    except Exception:       # noqa: BLE001 - reporting only: the row is the trade's record and is written without it
        log.warning("exploration MFE/MAE not recorded for position %s; the close is recorded without it", pid,
                    exc_info=True)
        return {}


def _censored(arm: Arm | None, why: str, tr: OpenTrade) -> bool:
    """A close by anything but the arm's own barrier (NATURAL), or with its stop moved, censors the label. For a rule
    whose exit includes the Friday weekend cut (`arm_rules.follows_friday_cut`, WFRI amendment 1: the read is "the
    realised outcome under the cut") the cut's loser close (CUT_EXIT) and a stop tightened (the cut's winner rule)
    are its own exit. A loosened stop, the no-quote flatten or any other close still censors. H-80 BXR (quant review
    C4): its trailed stop is its own exit only when it moved tighter, side x (sl - initial_sl) > 0; a stop moved
    looser, or removed, censors. So for a pyramid unit (an arm with `adds`), whose stop its group's adds move up."""
    from goldbot.research import arm_rules
    follows = arm is not None and arm_rules.follows_friday_cut(arm.spec)
    if why not in NATURAL and not (follows and why == CUT_EXIT):
        return True
    if tr.initial_sl is None or tr.sl == tr.initial_sl:
        return False
    tighter = tr.sl is not None and tr.side * (tr.sl - tr.initial_sl) > 0
    # a pyramid unit's stop moved up by its group's adds (`exploration_pyramid`) is its own exit too
    return not ((follows or (arm is not None and (_is_runner(arm) or arm.adds > 0))) and tighter)


def _observe(eng: Engine, db: Database, r: ExplorationRecord, filled: pd.Timestamp | None) -> None:
    """Lane L3's fill row for a closed exploration trade (`exploration_data.record_fill`, keyed by the candidate id =
    this ledger's client order id; written once). `cost_per_oz`: commission and paid swap per oz in USD at the
    entry's rate (the spread is in the fill prices). The entry is the fill on the broker's clock, never after the
    exit. Best effort: a row L3 cannot take is logged, never raised (the exploration ledger is the trade's record)."""
    from goldbot.research.exploration_data import record_fill
    if r.fill_price is None or r.exit_price is None or r.exit_utc is None or not r.lots:
        return
    try:
        contract = eng._contract_size()
        if contract is None:                  # never a guessed 100 oz (multi-instrument plan): logged below
            raise ValueError("contract size unknown")
        oz = r.lots * contract
        paid = (r.commission or 0.0) + max(0.0, -(r.swap or 0.0))
        entry = filled or r.sent_utc
        record_fill(db, candidate_id=r.client_order_id, entry_utc=min(entry, r.exit_utc), exit_utc=r.exit_utc,
                    entry_price=r.fill_price, exit_price=r.exit_price,
                    cost_per_oz=paid / (oz * r.fx_acct_per_usd) if r.fx_acct_per_usd and oz > 0 else 0.0,
                    censored=bool(r.censored))
    except Exception as exc:
        log.warning("exploration fill %s not recorded (%s)", r.client_order_id, type(exc).__name__)


def trades(state_dir: str, account_id: str | None = None) -> list[ExplorationRecord]:
    """The exploration ledger (one account's when given), for research (lane L3) and reports."""
    db = ledger_db(state_dir)
    with db.connection() as conn:
        if account_id is None:
            return LEDGER.select(conn)
        return LEDGER.select(conn, "account_id = ?", (account_id,))
