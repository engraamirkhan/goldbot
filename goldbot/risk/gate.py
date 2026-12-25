"""RiskGate: hard limits no model output can override. Sits between the allocator and the broker.

Per-account limits (daily 2% / weekly 5% of own equity; staged drawdown 8% size-down, 12% stop), plus
the supervisor applies tighter limits on combined equity (1.5% / 4%) and writes a HALT flag.
On real money the owner's limits of ADR 0106 (goldbot/risk/real_money.py: 1% a trade with its round trip, a 2% day
latched to the risk-day roll, a 15% drawdown halt, 1% of the daily volume) apply after every other limit.
All state is explicit and serialisable so the engine can reconcile after a restart.
"""
from __future__ import annotations

import json
import logging
import math
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Literal

import pandas as pd
from pydantic import Field

from goldbot.base import Record
from goldbot.config import (
    DemoFloor,
    HeatSettings,
    HolidaySettings,
    ReopenSettings,
    RiskSettings,
    ThrottleSettings,
    Tier2Blackout,
    tf_seconds,
)
from goldbot.data.timeutil import floor_tf, risk_day
from goldbot.instruments import LEVERAGE_BY_CLASS, CorrelationGroup, InstrumentSpec, LeverageClass
from goldbot.risk import real_money as rm
from goldbot.risk import sizing
from goldbot.risk.pilot import PilotRules, PilotState
from goldbot.risk.throttle import AgentThrottle

log = logging.getLogger("goldbot.risk")

MarginFn = Callable[[int, float, float], "float | None"]   # (side, lots, price) -> broker margin, None if unknown
REARM_PHRASE = "REARM"   # what rearm() expects; the engine passes it only for an owner re-arm seen on the bus


class Stage(str, Enum):
    NORMAL = "normal"
    SIZE_DOWN = "size_down"      # 8% drawdown: multiplier ceiling 0.5, risk per trade halved
    HALTED = "halted"            # 12%: no entries until /rearm + 10 days positive shadow + 30 days propose


class RiskLimits(Record):
    risk_per_trade: float = 0.005
    max_risk_per_trade: float = 0.01
    multiplier_bounds: tuple[float, float] = (0.25, 1.5)
    daily_cap: float = 0.02
    weekly_cap: float = 0.05
    dd_stage1: float = 0.08
    dd_stage2: float = 0.12
    dd_stage1_clear: float = 0.05
    max_positions: int = 2
    max_spread_points: float = 45.0
    # demo non-gold fill audit 2026-11-03 (S0-SUGAR: stop 0.00055 == spread, 12/12 stopped; BUND10Y spread 0.52 of the
    # stop): an entry whose spread plus round-trip commission (P&L evidence 2026-11-04: FX controls at 0.6-0.8 of the
    # stop with a spread of 0.03-0.12) is more than this fraction of the stop it asks for is refused `spread_over_stop`,
    # on every purpose, in the instrument's own points. The absolute cap above cannot see a stop inside the spread
    max_spread_stop_frac: float = Field(0.3, gt=0, le=1)
    point: float = 0.01
    stale_tick_seconds: int = 20
    # a tick stamped more than this far ahead of the host clock: wrong server_tz, broker clock or host clock (entries
    # only; exits are never gated). Equal to the engine's clock_skew rule (runner.SKEW_BLOCK_S, a test keeps them
    # equal), so a broker clock a few seconds fast is the skew rule's case and never refuses every entry on its own.
    max_tick_ahead_s: float = 10.0
    min_target_over_cost: float = 2.5
    margin_level_floor: float = 3.0      # 300%
    leverage_cap: float = 20.0           # FCA retail gold
    # combined exposure across all accounts, treated as one position: at most this many lots, and open notional at
    # most this fraction of what the combined equity can carry at the leverage cap (30% x 20 = 6x combined equity).
    # Multi-instrument plan 2026-11-02 ("max_combined_lots ... -> notional per correlation group"): on a multi-symbol
    # state (`AccountState.group_notional` set) the notional cap is per correlation group, at the group's class
    # leverage, and the lots cap holds for the gold group only (every gold symbol is 100 oz a lot)
    max_combined_lots: float = 3.0
    max_combined_notional_frac: float = 0.30
    # account class (design: Account classifier): on Standard the 15m specialists except session-open are disabled
    # and the rest need an expected edge of at least this many round-trip costs; Unknown trades nothing (paper only)
    standard_edge_over_cost: float = 1.5
    # BACKLOG 25: below the minimum lot, exactly the minimum lot if its realised risk <= this (halved in size-down;
    # never above max_risk_per_trade); None = off (the 1.2x rule alone)
    min_lot_risk_cap: float | None = None
    # BACKLOG 29: absolute daily loss limit, account currency; entries refused when loss so far + this trade's stop
    # risk + its round-trip cost and swap (BACKLOG 36) > min(daily_cap x day-start equity, this). None = off
    daily_loss_limit_abs: float | None = None
    # BACKLOG 21 (playbook G-6): per-agent loss-streak and entry-rate throttle; off by default (owner: thresholds)
    throttle: ThrottleSettings = Field(default_factory=ThrottleSettings)
    # BACKLOG 19 (playbook G-4): open-risk heat cap and same-direction cap; off by default (owner: values)
    heat: HeatSettings = Field(default_factory=HeatSettings)
    # BACKLOG 35: the absolute daily projection also counts open positions' remaining stop risk; off by default
    project_open_risk: bool = False
    # BACKLOG 44 (ADR 0016): a 12% equity read trips the kill switch at once only when the balance plus the open P&L
    # agrees with it within this fraction of the high-water mark; otherwise the next account read must confirm it
    equity_check_tolerance: float = 0.02
    # ...and a pending 12% read clears only after every read stayed below dd_stage2 - tolerance this long (seconds)
    equity_recovery_s: float = 60.0
    # BACKLOG 54 (ADR 0018): a rise in balance_closed_hwm needs the deal history or a second balance read to agree with
    # it within this fraction of the mark (goldbot/risk/hwm.py)
    hwm_rise_tolerance: float = 0.001
    # BACKLOG 17/18 (playbook G-2, G-3): entry windows around tier-2 events, after reopens and on thin-liquidity days;
    # off by default (the owner adopts them). The engine raises the AccountState flags; check() refuses only when on
    tier2: Tier2Blackout = Field(default_factory=Tier2Blackout)
    reopen: ReopenSettings = Field(default_factory=ReopenSettings)
    holidays: HolidaySettings = Field(default_factory=HolidaySettings)
    # dynamic limits (docs/design/dynamic-limits-2026-10-19.md; set only by engine/limits_apply.py, behind the
    # account's `dynamic_limits` flag): the day's risk per trade by model version, before the multiplier (a version
    # not here, or a value that is not a finite number > 0, trades `risk_per_trade`), and the same-day tighten-only
    # scale k_vol x k_dd x k_day in (0, 1]. "Dynamic values are only ever <= the ceilings": a version's value is
    # clamped to `max_risk_per_trade` here whatever the engine sends. Empty and 1.0: today's fixed values
    strategy_risk: dict[str, float] = Field(default_factory=dict)
    risk_scale: float = Field(1.0, gt=0, le=1.0)
    # exploration arms (plan 2026-10-25, lane L1): the account's own facts, from config/accounts.yaml, never from an
    # intent. `probe_only` is the account's flag (ADR 0037 amendment 4); `exploration_arms` maps each registered arm id
    # to its per-trade loss cap at the stop, account currency (`accounts.exploration_arm_caps`: empty unless the
    # account's `exploration.enabled`). Defaults: no account explores, so the purpose `exploration` is always refused
    probe_only: bool = False
    exploration_arms: dict[str, float] = Field(default_factory=dict)
    # growth sprint 2026-11-01 (docs/research/growth-sprint-2026-11-01.md section 3: "1% of equity per unit, the
    # RiskGate cap ... No cap is loosened"): the registered arms this gate sizes by its own risk sizing instead of the
    # minimum lot (`accounts.growth_arm_ids`: `sizing: growth`, demo probe_only only). Every other check, the arm's
    # per-trade cap included, still applies; an arm not listed keeps the minimum-lot fence
    growth_arms: frozenset[str] = Field(default_factory=frozenset)
    # demo-limits ADR (owner 2026-11-02: "fix the limits of our system to trade ... for the system to be not bound to
    # test, learn and improve signals"): whether a tier-1 news blackout (`AccountState.in_blackout`) refuses entries;
    # a news shock (or a blackout of unknown kind) refuses whatever this says (trading-safety M2).
    # False only for a demo probe_only account whose accounts.yaml `news_blackout_entries` is false, against its real
    # terminal (`ops.services.engine.blackout_entries`); True (refused, as before) on every other account. True binds an
    # ADR 0097 unlimited account too (NEWS-WINDOW-DEMO-ENTRIES ruling 2026-12-11)
    blackout_entries: bool = True
    # the live pilot (goldbot/risk/pilot.py, ADR 0055): the account's `pilot:` block when enabled, set only by
    # ops.services.engine.engine_limits for that account's real terminal. None (every other account): no change
    pilot: PilotRules | None = None
    # multi-instrument plan 2026-11-02 ("one AccountState per account and a serial gate so per-account loss limits
    # cover all symbols"): the account trades more than one symbol (set by the engine from the account's instrument
    # list). The daily projection then always adds the open positions' remaining stop risk (unknown refuses) and runs
    # against the effective daily limit even when no absolute limit is set, so symbols deciding on the same bar cannot
    # together pass it; the engine books each allowed entry on the shared state (`RiskGate.book`). False: as before
    multi_symbol: bool = False
    # ADR 0097 (owner 2026-11-25: "there are no limits anymore for demo accounts", "allow absolutely anything"): every
    # cap is lifted on this account (`RiskGate.unlimited`): open positions, the daily, weekly and absolute daily loss
    # limits, the drawdown stages and kill switch, the news and entry windows, the absolute spread cap, the throttle,
    # the heat, combined-exposure and 300 % margin caps, the minimum-lot risk rule and an exploration arm's per-trade
    # cap; the engineering capacity ceiling (CAPACITY_CEILING) takes their place for K3. Only when the intent is demo by
    # the one predicate (`is_demo`). Set only by
    # ops.services.engine.engine_limits for a demo probe_only account with accounts.yaml `demo_unlimited: true`, against
    # its real terminal; False (every limit, as before) on every other account
    demo_unlimited: bool = False
    # ...and the one guard such an account keeps (settings.yaml `risk.demo_floor`): a wiped demo stops all learning
    demo_floor: DemoFloor = Field(default_factory=DemoFloor)
    # ADR 0106 decision 2 ("enforced in the RiskGate as plain code the models cannot override"): the owner's real-money
    # limits (goldbot/risk/real_money.py) apply to this account after every other limit. Set only by
    # ops.services.engine.engine_limits for a live account against its real terminal (never on paper or demo); an
    # intent that says it is not demo (`RiskGate.real_money`) applies them too. False: every decision as before
    real_money: bool = False
    # ...and the reference daily volumes the order-size rule reads, by instrument (config/data/adv_reference.yaml,
    # `real_money.load_adv_reference`); set by engine_limits on real money only. A symbol not here refuses
    # `rm_volume_unknown` on real money and is never read on demo
    adv_reference: dict[str, rm.AdvReference] = Field(default_factory=dict)

    @property
    def dynamic(self) -> bool:
        """Whether any dynamic term is in force (False: every decision is the fixed-limits one)."""
        return bool(self.strategy_risk) or self.risk_scale != 1.0

    def risk_source(self, version: str | None) -> str:
        """Where `risk_for(version)` comes from: `strategy:<version>` for a usable per-strategy value, else `base`."""
        v = self.strategy_risk.get(version) if version else None
        return f"strategy:{version}" if v is not None and math.isfinite(v) and v > 0 else "base"

    def risk_for(self, version: str | None) -> float:
        """The risk per trade (before the multiplier) an entry of model `version` is sized at: the version's dynamic
        value clamped to the per-trade maximum (design Hard limits: 1%), else `risk_per_trade`; then x `risk_scale`
        (only ever tightens). With no dynamic term it is exactly `risk_per_trade`."""
        if self.risk_source(version) == "base":
            r = self.risk_per_trade
        else:
            r = min(self.strategy_risk[version or ""], self.max_risk_per_trade)
        return r * self.risk_scale

    @classmethod
    def from_settings(cls, risk: RiskSettings, *, tiny_live: bool) -> RiskLimits:
        """The `risk:` section of settings.yaml; `tiny_live` selects the tiny-live phase's risk per trade. Tiny-live
        never takes the minimum-lot exception (trading-safety review MEDIUM-2: a 0.1% phase must not place a lot that
        risks up to 1%). The absolute daily loss limit is per account (accounts.yaml), set by ops.run.engine_limits."""
        return cls(risk_per_trade=risk.risk_per_trade_tiny_live if tiny_live else risk.risk_per_trade,
                   multiplier_bounds=risk.multiplier_bounds, daily_cap=risk.daily_cap, weekly_cap=risk.weekly_cap,
                   dd_stage1=risk.drawdown_stage1, dd_stage2=risk.drawdown_stage2,
                   dd_stage1_clear=risk.drawdown_stage1_clear, max_positions=risk.max_positions_per_account,
                   max_spread_points=risk.max_spread_points, max_spread_stop_frac=risk.max_spread_stop_frac,
                   stale_tick_seconds=risk.stale_tick_seconds,
                   min_target_over_cost=risk.min_target_over_cost,
                   min_lot_risk_cap=None if tiny_live else risk.min_lot_risk_cap, throttle=risk.throttle,
                   heat=risk.heat, project_open_risk=risk.project_open_risk,
                   equity_check_tolerance=risk.equity_check_tolerance, equity_recovery_s=risk.equity_recovery_s,
                   hwm_rise_tolerance=risk.hwm_rise_tolerance,
                   tier2=risk.blackout.tier2, reopen=risk.reopen, holidays=risk.holidays)


class AccountState(Record):
    equity: float
    balance_closed_hwm: float
    day_start_equity: float
    week_start_equity: float
    open_positions: int
    margin_used: float
    last_tick_age_s: float
    spread_points: float
    stage: Stage = Stage.NORMAL
    supervisor_halt: bool = False
    owner_halt: bool = False          # /halt from Telegram or the dashboard (state/control.json)
    # accounts.yaml `enabled: false` with this engine's positions still open: it only winds down (services.engine
    # disabled_wind_down); every entry is refused `account_disabled`, exits are never gated
    account_disabled: bool = False
    in_blackout: bool = False
    # demo-limits ADR 0072 (trading-safety M2): the blackout's kind, "tier1" (the calendar) or "news_shock"; None while
    # none is in force. Only a tier-1 window may be lifted (`RiskLimits.blackout_entries`): any other kind refuses
    blackout_kind: str | None = None
    dq_error: bool = False
    stale_bars: bool = False          # the last completed bar is more than one decision period old
    data_recovering: bool = False     # data was unhealthy within the last 60 s (design: reset after 60 s healthy)
    in_rollover: bool = False         # +-5 min of 00:00 broker server time
    weekend: bool = False             # from Friday 21:30 server until the week reopens
    open_lots: float = 0.0            # this account's open exposure
    open_notional: float = 0.0
    other_lots: float = 0.0           # the other accounts' exposure and equity, as the supervisor last published them
    other_notional: float = 0.0
    other_equity: float = 0.0
    combined_size_down: bool = False  # the supervisor's 8% combined drawdown stage
    account_class: str = "raw"        # raw | standard | unknown, from the classifier; a paper broker stays "raw"
    drift_halt: bool = False          # design: Drift and health -- system halt pending the owner's review
    tick_ahead_s: float = 0.0         # how far the last tick is stamped ahead of the host clock (0 when behind)
    clock_mismatch: bool = False      # the server-clock probe measured a > 5 min offset (goldbot/ops/server_clock.py)
    market_closed: bool = False       # the broker session table (D13) says the market is closed now
    tick_error: bool = False          # a tick raised in the engine; cleared after TICK_ERROR_CLEAR_TICKS clean ticks
    # BACKLOG 17/18 entry windows (goldbot/risk/windows.py), raised by the engine only for windows that are enabled
    tier2_blackout: bool = False      # inside -before/+after of a tier-2 USD event (risk.blackout.tier2)
    reopen_window: bool = False       # just after the daily reopen or the weekly open (risk.reopen)
    holiday_thin: bool = False        # a thin-liquidity server date of the holiday list (risk.holidays)
    calendar_unavailable: bool = False  # an enabled calendar window has no calendar to judge by (fail closed)
    # TIER1-CALENDAR-FAIL-CLOSED: no calendar can judge the tier-1 news window (engine/blackout.py `current`)
    tier1_calendar_unavailable: bool = False
    bridge_incompatible: bool = False  # the MT5 bridge lacks a method, protocol or zone this brain needs (BACKLOG 42)
    # trading-safety review 2026-11-09 R1: the terminal is no longer on this engine's account
    # (`accounts.verify_terminal_account` on an account read after start); entries are refused `terminal_account_changed`
    terminal_account_changed: bool = False
    # BACKLOG 72 (trading-safety condition 1, the refusal path): an order the broker neither filled nor refused is still
    # unresolved, so its exposure is unknown; entries are refused `unconfirmed_order_pending` until it is settled
    unconfirmed_order: bool = False
    # BACKLOG 19/35: what this account's open positions can still lose down to their stops, account currency
    # (goldbot/risk/open_risk.py); None = unknown (not read yet, a position without SL, or no usable conversion; review
    # LOW-2: unknown until the engine has read the positions), and the positions on each side, whoever opened them
    open_risk: float | None = None
    open_long: int = 0
    open_short: int = 0
    # BACKLOG 44 (ADR 0016): a 12% equity read is pending confirmation (the engine sets it until the next 12% read
    # confirms it or the reads stay below 12% minus the tolerance for equity_recovery_s). The stage machine does not
    # run and entries are refused `equity_unconfirmed`; exits are never gated
    equity_unconfirmed: bool = False
    # the pilot's record (goldbot/engine/pilot.py: realised loss, filled entries, sticky stop), read only while
    # `RiskLimits.pilot` is set; None = not read (entries refused)
    pilot: PilotState | None = None
    # the terminal's own account leverage (MT5 account_info().leverage), set by the engine on the pilot account only:
    # the margin and combined-notional figures use min(leverage_cap, it) (ADR 0055: "using the real leverage"; it can
    # only tighten). None = unknown: leverage_cap alone
    broker_leverage: float | None = None
    # multi-instrument plan 2026-11-02: open notional per correlation group, account currency (`open_risk.
    # group_exposure`: lots x contract x mid x the account currency per unit of the quote currency), this account's and
    # the other real accounts' (`supervisor.others_group_notional`). None: a single-instrument XAUUSD engine, whose
    # combined cap is the lots and USD notional above, exactly as before. With a dict the cap is per group
    # (`group_exposure_cap`) and `open_lots` / `other_lots` hold the gold group's lots. `exposure_unknown`: a position
    # the engine could not value (no quote or conversion); entries are refused `exposure_unknown`, exits never read it.
    # `other_group_notional` None = unknown (review M4): on a multi-symbol state that refuses `exposure_unknown` too;
    # the engine sets {} when the supervisor lists no other group exposure
    group_notional: dict[str, float] | None = None
    other_group_notional: dict[str, float] | None = None
    exposure_unknown: bool = False
    # ADR 0106 (real_money.RM_DAILY_STOP): the day's loss reached 2% of the day-start equity at some read on real money;
    # every entry is refused `rm_daily_stop` until `new_day` clears it at the risk-day roll, whatever the equity does
    # meanwhile. Set by `RiskGate.stage_step`, persisted in the engine's risk file (a restart keeps it)
    rm_daily_stop: bool = False
    # ...and how many account reads in a row have been at 2% or more (review M1: two agreeing reads latch, one never
    # does); in memory only, `RiskGate.rm_read`
    rm_day_reads: int = 0
    # review H1: what the terminal itself reports (MT5 account_info().trade_mode: demo | real | contest), set by the
    # engine's account refresh; None = the paper broker or not read. Anything but demo puts the real-money limits on
    terminal_trade_mode: str | None = None


class Intent(Record):
    agent_id: str
    side: int
    p: float
    target_atr: float
    stop_atr: float
    atr_usd: float            # ATR in price units ($/oz)
    cost_atr: float           # round-trip cost in ATR (spread, slippage, commission: the engine's `_cost_atr`)
    # BACKLOG 36: the paid swap per oz (USD) the position would be charged at a broker rollover before the risk day
    # ends (engine `_swap_usd_per_oz`, ADR 0017's rule); 0 = none. Only the daily projection reads it
    swap_usd_per_oz: float = 0.0
    # demo non-gold fill audit 2026-11-03 (FX min-lot scalps: £0.06 commission on £0.08-0.25 planned risk): the
    # round-trip commission per oz (per unit of contract) in price units, as `swap_usd_per_oz` (engine
    # `_commission_usd_per_oz`). It is part of the planned risk: one lot risks (stop + this) x contract x fx, so the
    # sizing, `risk_amount` and every cap on it count it. 0 = none (the gold grid decides exactly as before); a value
    # that is not a finite number >= 0 refuses `invalid:commission_usd_per_oz`
    commission_usd_per_oz: float = 0.0
    multiplier: float         # from allocator x bet sizing, before bounds
    price: float
    # contract terms: the engine passes the terminal's symbol_info (runner `_sizing_terms`); volume_max is also the
    # engine's per-order ceiling (the smaller of the broker's maximum and 2.0)
    contract_oz: float = 100.0
    volume_step: float = 0.01
    volume_min: float = 0.01
    volume_max: float = 2.0
    stops_level_points: float = 0.0
    # BACKLOG 28: the deposit currency and the broker's conversion of USD P&L into it (account currency per USD,
    # from loss_per_lot); a non-USD account without it refuses entries (fx_conversion_unavailable)
    account_currency: str = "USD"
    acct_per_usd: float | None = None
    timeframe: str = ""       # the agent's decision timeframe and family, for the account-class rules
    family: str = ""
    has_target: bool = True   # False: a time-exit label spec (BarrierSpec.has_target); the barrier EV does not apply
    # owner 2026-10-19 (the demo account is for learning and testing strategies; ADR 0037 amendment, research and
    # program directors' ruling): a demo cost probe is not judged on the edge AFTER costs. Set only by
    # goldbot/engine/cost_probe.py after its demo lock. The gate checks the lock again itself (`account_mode` demo and
    # no live gate in `phase_file`, as F1 for operational orders, else `learning_probe_not_demo`), requires the minimum
    # lot (`learning_probe_not_min_lot`) and a positive edge BEFORE costs (`negative_gross_edge`); it skips only
    # negative_ev, target_below_cost_floor and the standard-account edge rules. time_exit_ev_unsupported, every loss
    # limit, heat, margin, exposure, throttle and account check still apply
    learning_probe: bool = False
    account_mode: str | None = None   # the registry's (accounts.yaml); read only for a learning probe
    phase_file: Path | None = None    # state/phase_state.json; read only for a learning probe
    # ADR 0037 Amendment 5 (owner-approved 2026-10-20, "Allow, demo only"): a scheduled cost probe has no signal, so
    # the purpose `cost_measurement` skips ONLY the expected-value requirement (`time_exit_ev_unsupported`,
    # `negative_gross_edge`), and only inside its fence (`_cost_measurement_reasons`): a learning probe, the demo lock,
    # a terminal that itself reports demo, the minimum lot, a stop of at most COST_MEASUREMENT_MAX_STOP_USD, a planned
    # hold of at most COST_MEASUREMENT_MAX_HOLD_S and the loss at the stop within both probe budgets. Every account
    # limit, halt, window and sizing limit still applies. Set only by goldbot/engine/cost_probe.py (`_send_scheduled`)
    #
    # Exploration arms (plan 2026-10-25, lane L1): an arm trades to MEASURE an edge, so the purpose `exploration` skips
    # ONLY the expected-value and gross-edge rules (`time_exit_ev_unsupported`, `negative_ev`,
    # `target_below_cost_floor`, `standard_account_15m`, `standard_account_edge`), and only inside its fence
    # (`_exploration_reasons`, `_exploration_sized`): a probe_only account (`RiskLimits.probe_only`), the demo lock
    # (`account_mode` demo and no live gate in `phase_file`), a terminal that itself reports demo
    # (`terminal_trade_mode`), exactly the minimum lot, an `arm_id` registered in `RiskLimits.exploration_arms` and the
    # loss at the gate's stop within that arm's cap. Outside the fence every edge rule applies again. Halts, windows,
    # every loss cap, heat, margin, exposure, throttle and sizing limit still apply
    purpose: Literal["signal", "cost_measurement", "exploration"] = "signal"
    arm_id: str | None = None                # the exploration arm (registered in the account's config); exploration only
    terminal_trade_mode: str | None = None   # MT5 account_info().trade_mode at the order; cost_measurement, exploration
    hold_s: float | None = None              # the planned hold, seconds; cost_measurement only
    # account currency: what the probes may still lose today (the cost-probe budget) and the dynamic per-probe ceiling
    # (`probe_limits`); cost_measurement only, None refuses
    probe_headroom: float | None = None
    probe_max_loss: float | None = None
    # the live model version the intent comes from (runner `live_versions`): the key of `RiskLimits.strategy_risk`;
    # None (unknown) trades the base risk per trade
    model_version: str | None = None
    # multi-instrument plan 2026-11-02: the instrument's registry terms (goldbot/instruments.py InstrumentSpec,
    # `intent_terms`). The defaults are XAUUSD's, so a gold intent decides exactly as before (tests pin the grid).
    # `correlation_group` picks the group notional cap, `leverage_class` the leverage ("FX 30, gold/major idx 20, other
    # commodities 10, bonds 5"), `point` the stops-level and spread floor (None: `RiskLimits.point`). For a quote
    # currency other than USD (`currency_profit`) the price-unit amounts (`atr_usd`, the stop, `swap_usd_per_oz`) are
    # in that currency and `acct_per_profit` converts them (account currency per unit of it, from the broker's
    # loss_per_lot); without it the entry is refused `fx_conversion_unavailable`, never sized on a guess (`profit_fx`)
    # `symbol` is the registry key (XAUUSD for gold); any other symbol must set every registry term explicitly
    # (`REGISTRY_TERMS`), or the entry is refused `instrument_terms_missing` (review M3: gold's defaults never price
    # another market)
    symbol: str = "XAUUSD"
    correlation_group: CorrelationGroup = "gold"
    leverage_class: LeverageClass = "gold_index"
    currency_profit: str = "USD"
    acct_per_profit: float | None = None
    point: float | None = None
    # dp-v1 G1 (prereg-2026-11-29-deep-policy.md section 2.3, TS HIGH-2: "S1 travels as a separate `size_scale` field.
    # It is never `Intent.multiplier`, whose clamp allows 1.5x"): a size head's fraction, applied after
    # `sizing.effective_risk` as min(eff.target, eff.target x f), finite-checked (non-finite: f = 1, noted) and clamped
    # to [sizing.SIZE_SCALE_MIN, 1] (`sizing.clamp_size_scale`, `sizing.scale_lots`). Ignored unless, AT CHECK TIME,
    # the intent is demo by the one predicate and not real money (`RiskGate.demo_at_check`); a no-op at the minimum
    # lot. None: no scale (every caller before dp-v1)
    size_scale: float | None = None
    # dp-v1 G2/G4 (section 2.4 "Stop cap", section 9 "Real money is excluded in code"): a deep-policy order. Refused
    # `deep_policy_not_demo` unless demo at check time (`demo_at_check`), and `stop_above_cap` when the stop the gate
    # floors (stops level, spread) is wider than `max_stop_distance`: the minimum-lot arithmetic without the ADR 0097
    # demo exception, so a wider exit never risks more at the minimum lot. Set only by goldbot/engine/exit_policy.py
    deep_policy: bool = False


class GateDecision(Record):
    allowed: bool
    lots: float = 0.0
    reasons: list[str] = Field(default_factory=list)   # why refused; on an allowed decision, notes (min_lot_exception)
    risk_fraction: float = 0.0
    stop_distance: float = 0.0
    margin_needed: float = 0.0     # account currency: the margin the level check used, max(broker figure, 1:20 figure)
    risk_amount: float = 0.0       # account currency lost at the stop by the allowed lots
    cost_amount: float = 0.0       # account currency: the round trip (cost_atr) and swap of those lots (BACKLOG 36)
    margin_note: str = ""          # which figure won, or why the broker's could not be used (fallback to 1:20)
    # dynamic limits: the risk per trade (before the multiplier) the entry was sized at and where it came from
    # (`RiskLimits.risk_source`); None and "" while no dynamic term is in force (today's fixed values)
    risk_per_trade: float | None = None
    risk_source: str = ""
    # dp-v1 G1: the size fraction realised after the lot rounding (allowed lots / unscaled lots) when the intent carried
    # a `size_scale` the gate applied; None when it carried none or it was ignored. `size_scale_note` says why it is
    # not the asked value: fallback_non_finite (f = 1), min_lot_noop (the minimum lot), ignored_not_demo
    size_scale: float | None = None
    size_scale_note: str = ""


class OperationalIntent(Record):
    """ADR 0021: an operational order (the bridge smoke, goldbot/ops/smoke.py), checked by `check_operational`. No p,
    target, cost, multiplier or lots: the gate sizes it at the minimum lot and sets its stop itself (F2). The contract
    terms are the terminal's symbol_info, as for `Intent`. `account_mode` is the registry's (accounts.yaml) and
    `phase_file` the roadmap's phase state (state/phase_state.json), which the gate reads itself (F1)."""
    side: Literal[1, -1]
    price: float
    contract_oz: float = 100.0
    volume_step: float = 0.01
    volume_min: float = 0.01
    volume_max: float = 2.0
    stops_level_points: float = 0.0
    account_currency: str = "USD"
    acct_per_usd: float | None = None
    account_mode: str
    phase_file: Path


# ADR 0097 (trading-safety H2, 2026-11-25): the engineering capacity ceiling of a demo account without limits. Not a
# risk limit: the open-position count at which the exit SLO (exit wait p99 under 5 s) was measured to hold on the paper
# bridge with the bridge's modelled call times (tests/test_exit_first.py; quiet passes cost about 4.5 us of CPU per
# open position, and a pass's bridge calls do not grow with it). Above it the exit SLO is unmeasured, so an entry is
# refused `capacity_ceiling` until a position closes. Raised only on a new measurement recorded in the ADR
CAPACITY_CEILING = 300

# ADR 0021 (F2): an operational stop is never closer than this (USD per oz), nor than the stops level plus the spread.
# 0.01 lot x 100 oz x $1.00 = $1 at the stop: the smoke's whole risk
OPERATIONAL_MIN_STOP_USD = 1.0
# ADR 0021 F1 (trading-safety INFO-6): any of these recorded refuses an operational order, not only the first, so a
# phase file edited by hand cannot reopen it. The roadmap gates from paper_to_tiny_live on (goldbot/ops/accounts.py
# GATES; tests/test_risk_gate_split.py keeps the two equal)
LIVE_GATES = frozenset({"paper_to_tiny_live", "tiny_live_to_full_size"})


def _learning_probe_reasons(intent: Intent, *, gross_edge: bool = True) -> list[str]:
    """The learning probe's own fence (see `Intent.learning_probe`): demo by the registry and the phase file (F1's
    rule: an unreadable phase file or a missing one on a non-demo account refuses), the minimum lot only, and a
    positive gross edge (p x target above (1 - p) x stop, before costs) unless `gross_edge` is False (a
    cost-measurement probe, `_cost_measurement_reasons`)."""
    out: list[str] = []
    gates = phase_gates(intent.phase_file) if intent.account_mode == "demo" and intent.phase_file is not None else None
    if gates is None or LIVE_GATES & set(gates):
        out.append("learning_probe_not_demo")
    if intent.volume_max > intent.volume_min + 1e-9:
        out.append("learning_probe_not_min_lot")
    if gross_edge and intent.p * intent.target_atr - (1 - intent.p) * intent.stop_atr <= 0:
        out.append("negative_gross_edge")
    return out


# ADR 0037 Amendment 5 (prereg docs/research/prereg-cost-measurement-2026-10.md, section 3: "a stop of at most $3 from
# the fill", "a hold <= 60 s, closed by the engine"): the cost-measurement fence's bounds
COST_MEASUREMENT_MAX_STOP_USD = 3.0
COST_MEASUREMENT_MAX_HOLD_S = 60.0


def _pilot_account_reasons(p: PilotRules, st: AccountState) -> list[str]:
    """ADR 0055: "after £25 cumulative realised loss or 30 filled entries, whichever comes first: entries halt for good.
    Open positions keep their automatic exits". Sticky once the engine recorded the stop for this pilot_id; a record
    the engine could not read (none, another pilot's, a count not read) refuses too (fail closed)."""
    out: list[str] = []
    ps = st.pilot if st.pilot is not None and st.pilot.pilot_id == p.pilot_id else None
    if ps is not None and ps.stopped_utc is not None:
        out.append("pilot_stop")
    elif ps is None or not ps.known or not math.isfinite(ps.realised_loss or 0.0) or (ps.realised_loss or 0.0) < 0:
        out.append("pilot_record_unknown")
    elif (ps.realised_loss or 0.0) >= p.stop_loss_abs - 1e-9:
        out.append("pilot_stop")
    elif (ps.entries or 0) >= p.max_entries:
        out.append("pilot_trade_limit")
    return out


def _pilot_intent_reasons(p: PilotRules, intent: Intent) -> list[str]:
    """ADR 0055's scope: owner-confirmed signals only (no cost probe, learning probe or exploration arm), "15m families
    only", "0.01 exactly": the pilot's lot must be a size the broker takes (at least its minimum, at most its
    maximum, a whole number of its steps)."""
    out: list[str] = []
    if intent.purpose != "signal" or intent.learning_probe:
        out.append("pilot_signal_only")
    if intent.timeframe not in p.timeframes:
        out.append("pilot_timeframe")
    steps = p.lot / intent.volume_step if intent.volume_step > 0 else math.nan
    if intent.volume_min > p.lot + 1e-9 or p.lot > intent.volume_max + 1e-9 or not abs(steps - round(steps)) < 1e-6:
        out.append("pilot_lot_unavailable")
    return out


def _ok_amount(v: float | None) -> bool:
    return v is not None and math.isfinite(v) and v > 0


def _cost_measurement_reasons(intent: Intent) -> list[str]:
    """The cost-measurement purpose's fence before sizing (ADR 0037 Amendment 5, see `Intent.purpose`): only a learning
    probe may claim it (`cost_measurement_not_probe`); the learning probe's demo lock and minimum lot; a terminal that
    itself reports demo, never inferred from a label (`cost_measurement_terminal_not_demo`); the stop asked for within
    COST_MEASUREMENT_MAX_STOP_USD (`cost_measurement_stop_above_cap`; a missing stop is `invalid:stop_atr`); a planned
    hold in (0, COST_MEASUREMENT_MAX_HOLD_S] (`cost_measurement_hold`); both probe budgets known and positive
    (`cost_measurement_budget`). `check` repeats the stop and budget checks on the sized order."""
    out = [] if intent.learning_probe else ["cost_measurement_not_probe"]
    out += _learning_probe_reasons(intent, gross_edge=False)
    if intent.terminal_trade_mode != "demo":
        out.append("cost_measurement_terminal_not_demo")
    if intent.stop_atr * intent.atr_usd > COST_MEASUREMENT_MAX_STOP_USD + 1e-9:
        out.append("cost_measurement_stop_above_cap")
    if not _ok_amount(intent.hold_s) or (intent.hold_s or 0.0) > COST_MEASUREMENT_MAX_HOLD_S:
        out.append("cost_measurement_hold")
    if not (_ok_amount(intent.probe_headroom) and _ok_amount(intent.probe_max_loss)):
        out.append("cost_measurement_budget")
    return out


def _cost_measurement_sized(intent: Intent, d: GateDecision) -> list[str]:
    """The fence on the sized order: exactly the minimum lot, the stop the gate set (stops level and spread floored)
    within COST_MEASUREMENT_MAX_STOP_USD, and its loss at the stop within both probe budgets."""
    out: list[str] = []
    if abs(d.lots - intent.volume_min) > 1e-9:
        out.append("learning_probe_not_min_lot")
    if d.stop_distance > COST_MEASUREMENT_MAX_STOP_USD + 1e-9:
        out.append("cost_measurement_stop_above_cap")
    if d.risk_amount > min(intent.probe_headroom or 0.0, intent.probe_max_loss or 0.0) + 1e-9:
        out.append("cost_measurement_budget")
    return out


def is_demo(mode: str | None, gates: list[str] | None, terminal_trade_mode: str | None,
            probe_only: bool | None) -> bool:
    """The one demo predicate (trading-safety requirement 2026-11-18, 1: "An account is demo only when ALL of these
    hold: accounts.yaml `mode: demo`; no live gate in phase_file; the terminal reports trade_mode == "demo";
    probe_only. If any is missing or unreadable, it is not demo"). `gates`: `phase_gates(phase_file)` (None:
    unreadable). The demo-only model gates and policies read it at the signal (`cost_probe.demo_now`); the exploration
    fence (`_exploration_reasons`) refuses the same facts again at the order."""
    return (mode == "demo" and gates is not None and not (LIVE_GATES & set(gates))
            and terminal_trade_mode == "demo" and probe_only is True)


def on_step(lots: float, step: float) -> float:
    """Trading-safety L4 (2026-11-25): the sized lot on the instrument's own volume step. Sizing has floored it to the
    step already (`sizing.lots`), so this only clears float noise: for a 0.01 step it is exactly what `round(lots, 2)`
    gave, and a 0.001-step minimum lot (some crypto CFDs) stays 0.001 instead of becoming 0.0."""
    if not step > 0:
        return round(lots, 2)
    return round(round(lots / step) * step, 10)


def _exploration_reasons(intent: Intent, limits: RiskLimits) -> list[str]:
    """The exploration purpose's fence before sizing (see `Intent.purpose`): a probe_only account
    (`exploration_not_probe_only`); the demo lock by the registry and the phase file, F1's rule
    (`exploration_not_demo`); a terminal that itself reports demo, never inferred from a label
    (`exploration_terminal_not_demo`); the minimum lot only (`exploration_not_min_lot`), unless the arm is a growth
    arm (`RiskLimits.growth_arms`, growth sprint 2026-11-01), which the gate sizes; an arm id registered with a
    usable cap (`exploration_arm_unregistered`). `check` judges the arm's cap on the sized order."""
    out = [] if limits.probe_only else ["exploration_not_probe_only"]
    gates = phase_gates(intent.phase_file) if intent.account_mode == "demo" and intent.phase_file is not None else None
    if gates is None or LIVE_GATES & set(gates):
        out.append("exploration_not_demo")
    if intent.terminal_trade_mode != "demo":
        out.append("exploration_terminal_not_demo")
    if intent.volume_max > intent.volume_min + 1e-9 and intent.arm_id not in limits.growth_arms:
        out.append("exploration_not_min_lot")
    if not intent.arm_id or not _ok_amount(limits.exploration_arms.get(intent.arm_id)):
        out.append("exploration_arm_unregistered")
    return out


def _exploration_sized(intent: Intent, limits: RiskLimits, d: GateDecision, *, unlimited: bool = False) -> list[str]:
    """The fence on the sized order: exactly the minimum lot, and the loss at the stop the gate set (stops level and
    spread floored) within the arm's per-trade cap; equal is allowed (1e-9 absorbs float noise). A growth arm
    (`RiskLimits.growth_arms`) is sized by the gate between the minimum lot and the intent's `volume_max`. ADR 0097
    (`unlimited`): no per-trade cap for a minimum-lot arm; a growth arm keeps its cap, which is its sizing."""
    out: list[str] = []
    if intent.arm_id in limits.growth_arms:
        if d.lots < intent.volume_min - 1e-9 or d.lots > intent.volume_max + 1e-9:
            out.append("exploration_growth_lots")
    elif abs(d.lots - intent.volume_min) > 1e-9:
        out.append("exploration_not_min_lot")
    capped = not unlimited or intent.arm_id in limits.growth_arms
    if capped and d.risk_amount > limits.exploration_arms.get(intent.arm_id or "", 0.0) + 1e-9:
        out.append("exploration_arm_cap")
    return out


def phase_gates(path: Path) -> list[str] | None:
    """The roadmap gates recorded in the phase file (`gates_passed`); [] when the file does not exist (phase 0); None
    when it cannot be read or is not the shape `accounts.record_gate` writes (F1: an unreadable phase file refuses)."""
    if not path.exists():
        return []
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    gates = d.get("gates_passed", []) if isinstance(d, dict) else None
    if not isinstance(gates, list) or not all(isinstance(g, str) for g in gates):
        return None
    return gates


# every number the entry check and the sizing read (October safety batch, HIGH; trading-safety review MEDIUM-3): a limit
# written `if x > limit: refuse` lets NaN through, because every comparison with NaN is False, and a zero or negative
# price, ATR, stop, contract or volume makes the sizing meaningless. `acct_per_usd` may be None ("unknown": the
# explicit fx_conversion_unavailable refusal); `open_positions` is an int and cannot be NaN
_STATE_NUMBERS = ("equity", "balance_closed_hwm", "day_start_equity", "week_start_equity", "margin_used",
                  "last_tick_age_s", "spread_points", "open_lots", "open_notional", "other_lots", "other_notional",
                  "other_equity", "tick_ahead_s")
_INTENT_NUMBERS = ("p", "target_atr", "stop_atr", "atr_usd", "cost_atr", "multiplier", "price", "contract_oz",
                   "volume_step", "volume_min", "volume_max", "stops_level_points", "acct_per_usd", "swap_usd_per_oz",
                   "acct_per_profit", "point", "commission_usd_per_oz")
_NON_NEGATIVE_INTENT = ("commission_usd_per_oz",)    # a negative commission would shrink the planned risk
_POSITIVE_STATE = ("equity",)
_POSITIVE_INTENT = ("price", "atr_usd", "stop_atr", "contract_oz", "volume_step", "volume_min", "volume_max", "point")
_OPERATIONAL_NUMBERS = ("price", "contract_oz", "volume_step", "volume_min", "volume_max", "stops_level_points",
                        "acct_per_usd")
_POSITIVE_OPERATIONAL = ("price", "contract_oz", "volume_step", "volume_min", "volume_max")


# BACKLOG 43: the refusals check() can only reach once it has sized the trade (they need the intent's stop, price and
# conversion). The engine publishes the last one per agent (`entry_refusals` in engine_<account>.json); every other
# refusal is an account reason (`RiskGate.account_reasons`, published as `entry_blocks`) or the intent's own filtering
# (negative EV, cost floor, account class rules, same-direction cap), which is not published
PER_TRADE_REFUSALS = frozenset({"fx_conversion_unavailable", "min_lot_exceeds_risk", "margin_level_floor",
                                "combined_exposure_cap", "group_exposure_cap", "daily_loss_limit_abs",
                                "daily_limit_projected", "heat_cap",
                                "pilot_stop_above_cap", "pilot_trade_risk_above_cap", "pilot_stop_projected",
                                "demo_margin_floor",                 # ADR 0097: sized, like margin_level_floor
                                "rm_risk_per_trade", "rm_daily_projected", "rm_volume",
                                "rm_volume_unknown"})   # ADR 0106, on the sized order


def _bad(obj: Any, f: str, positive: tuple[str, ...]) -> bool:
    v = getattr(obj, f)
    return v is not None and (not math.isfinite(v) or (f in positive and not v > 0))


def _bad_amounts(d: dict[str, float] | None) -> bool:
    """A group notional map the gate cannot compare: a value that is not a finite number >= 0."""
    return d is not None and not all(isinstance(v, (int, float)) and math.isfinite(v) and v >= 0 for v in d.values())


def invalid_state_fields(st: AccountState) -> list[str]:
    """The account state fields the gate reads that it cannot compare (as `invalid_fields`)."""
    return [f for f in _STATE_NUMBERS if _bad(st, f, _POSITIVE_STATE)] + \
        [f for f in ("group_notional", "other_group_notional") if _bad_amounts(getattr(st, f))]


# the registry terms a non-XAUUSD intent must set itself (review M3 (c)): left at gold's defaults they would price
# another market with gold's group, leverage, quote currency and point
REGISTRY_TERMS = frozenset({"correlation_group", "leverage_class", "currency_profit", "point"})


def intent_terms(spec: InstrumentSpec) -> dict[str, Any]:
    """The `Intent` fields an instrument's registry entry sets (multi-instrument plan 2026-11-02); XAUUSD's are the
    Intent defaults' values. The engine adds them to every intent of that symbol; the contract terms (contract, volume
    limits, stops level) still come from the terminal's symbol_info."""
    return {"symbol": spec.key, "correlation_group": spec.correlation_group, "leverage_class": spec.leverage_class,
            "currency_profit": spec.currency_profit, "point": spec.point}


def profit_fx(intent: Intent) -> float | None:
    """Account currency per unit of the instrument's P&L currency, or None when it is not known (the gate refuses
    `fx_conversion_unavailable`; it never guesses). A USD quote is `sizing.account_fx` unchanged (XAUUSD's rule); a
    quote in the deposit currency is 1 by definition and a broker figure more than 1% away from it is refused (the
    terms are not what the sizing assumes); any other quote needs the broker's figure (`acct_per_profit`)."""
    quote = intent.currency_profit.strip().upper()
    if quote == "USD":
        return sizing.account_fx(intent.account_currency, intent.acct_per_usd)
    if not intent.account_currency.strip() or not quote:
        return None
    v = intent.acct_per_profit
    fx = float(v) if v is not None and math.isfinite(v) and v > 0 else None
    if quote == intent.account_currency.strip().upper():
        return None if fx is not None and abs(fx - 1.0) > sizing.USD_FX_TOLERANCE else 1.0
    return fx


def spread_over_stop(intent: Intent, st: AccountState, limits: RiskLimits) -> bool:
    """Demo non-gold fill audit 2026-11-03: "refuse any entry whose spread exceeds a configurable fraction of the stop
    distance" (`RiskLimits.max_spread_stop_frac`); P&L evidence 2026-11-04: the round trip counts, so the spread PLUS
    the round-trip commission (`Intent.commission_usd_per_oz`, the same price units) is held to that fraction. FX
    random controls with a spread of 3-12% of the stop kept entering at 60-83% once commission was in (cost over 0.3
    of the stop: 108 trades, -£77.64; mean R -0.54 at 0.3-0.5, -0.73 above 0.5). The spread is the active book's
    (`spread_points`, in the instrument's own `point`: SUGAR 0.00001, BUND10Y 0.01, gold 0.01), the stop the one the
    entry asks for (stop_atr x atr_usd), never the one the gate floors out to the stops level plus the spread: a rule's
    R and target are measured on its own stop, and the floored one is never shorter, so judging the asked one is the
    stricter. Equal to the fraction is allowed (a relative 1e-9 absorbs float noise). A commission that is not a finite
    number >= 0 is refused on its own (`invalid:commission_usd_per_oz`). Entries only; exits never call the gate."""
    point = limits.point if intent.point is None else intent.point
    cost = st.spread_points * point + intent.commission_usd_per_oz
    return cost > limits.max_spread_stop_frac * intent.stop_atr * intent.atr_usd * (1 + 1e-9)


def invalid_fields(intent: Intent, st: AccountState) -> list[str]:
    """The state and intent fields the gate reads that are NaN or infinite, or not > 0 where only a positive number
    means anything (`_POSITIVE_*`). None is left to the explicit handling."""
    return invalid_state_fields(st) + [f for f in _INTENT_NUMBERS if _bad(intent, f, _POSITIVE_INTENT)
                                       or (f in _NON_NEGATIVE_INTENT and getattr(intent, f) < 0)]


def _family_has_target(intent: Intent) -> bool:
    """False when the intent's family (its `family`, else the prefix of its agent id `<family>-g<n>-<hash>`) declares a
    label spec without a reachable target, so a caller that forgot `Intent.has_target` is still refused. Unknown
    families are not judged here (the other checks apply)."""
    from goldbot.specialists import SPECIALISTS  # lazy: specialists import labels/features, not the gate
    family = intent.family or intent.agent_id.rsplit("-", 2)[0]
    cls = SPECIALISTS.get(family)
    if cls is None:
        return True
    try:
        return bool(cls().label_spec.has_target)
    except Exception:                                # a family that cannot build its default spec: fail closed
        return False


def broker_margin(broker: Any, symbol: str) -> MarginFn | None:
    """The gate's margin source for a broker: `broker.margin_required(symbol, side, lots, price)`, or None for a
    broker without the method (the gate then uses the 1:20 figure and records the fallback)."""
    fn = getattr(broker, "margin_required", None)
    if not callable(fn):
        return None
    return lambda side, lots, price: fn(symbol, side, lots, price)


class RiskGate:
    def __init__(self, limits: RiskLimits | None = None):
        self.limits = limits or RiskLimits()

    # ---------------------------------------------------------------- drawdown stage machine
    def update_stage(self, st: AccountState) -> Stage:
        """The drawdown stage on this equity read: 8% size-down, 12% halted (only /rearm clears it). An unconfirmed
        read (ADR 0016: "one disagreeing read never trips the kill switch") moves no stage."""
        if st.equity_unconfirmed:
            return st.stage
        dd = 1 - st.equity / st.balance_closed_hwm if st.balance_closed_hwm > 0 else 0.0
        if st.stage == Stage.HALTED:
            return st.stage  # only /rearm clears it
        if dd >= self.limits.dd_stage2:
            st.stage = Stage.HALTED
        elif dd >= self.limits.dd_stage1:
            st.stage = Stage.SIZE_DOWN
        elif st.stage == Stage.SIZE_DOWN and dd < self.limits.dd_stage1_clear:
            st.stage = Stage.NORMAL
        return st.stage

    def halt_at(self, st: AccountState | None = None) -> float:
        """The drawdown from the high-water mark that halts the account: `dd_stage2`, and on real money (`real_money`,
        with the account state's terminal) never above ADR 0106's 15% (`real_money.RM_DD_HALT`), whatever a profile
        or the pilot block set it to. It is the smaller of the two: the 12% default still fires first. The engine's
        12% confirmation of an equity read uses the same figure."""
        d2 = self.limits.dd_stage2
        return min(d2, rm.RM_DD_HALT) if self.real_money(st=st) else d2

    def real_money(self, intent: Intent | None = None, st: AccountState | None = None) -> bool:
        """ADR 0106: whether the owner's real-money limits apply. The account's fact (`RiskLimits.real_money`, set by
        engine_limits for a live account's real terminal); the terminal's own report on the account refresh
        (`AccountState.terminal_trade_mode` not demo: review H1, a real login under a demo id); and an intent's own
        facts when it carries them (registry mode `live`, a terminal not demo). Any one puts them on; nothing lifts
        them. The paper broker reports no terminal (None): not real money."""
        if self.limits.real_money:
            return True
        if st is not None and st.terminal_trade_mode not in (None, "demo"):
            return True
        return intent is not None and (intent.account_mode == "live"
                                       or intent.terminal_trade_mode not in (None, "demo"))

    def rm_step(self, st: AccountState) -> None:
        """ADR 0106 on real money, run with the stage machine on a comparable state (`stage_step`): halt at
        `halt_at()` (15% at most, whatever `dd_stage2` says) on a confirmed read, as `update_stage` halts at 12%: one
        unconfirmed read moves nothing (ADR 0016). `update_stage` itself stays byte-identical (the re-arm path)."""
        if self.real_money(st=st) and not st.equity_unconfirmed and st.balance_closed_hwm > 0 \
                and 1 - st.equity / st.balance_closed_hwm >= self.halt_at(st):
            st.stage = Stage.HALTED

    def rm_read(self, st: AccountState) -> None:
        """ADR 0106 "2 % then stop for the day", latched on account reads only (the engine's refresh, never an entry
        check): review M1 and ADR 0016 ("one disagreeing read never trips"). A comparable read (equity a finite number
        > 0, every state number comparable, not an unconfirmed 12% read) at 2% or more of the day start counts; the
        second such read in a row latches `rm_daily_stop` (only `new_day` clears it); any other read resets the count.
        Entries are refused on the first read anyway (`account_reasons`)."""
        ok = self.real_money(st=st) and not st.equity_unconfirmed and not invalid_state_fields(st) \
            and math.isfinite(st.equity) and st.equity > 0
        if not (ok and rm.daily_stop_reached(st.equity, st.day_start_equity)):
            st.rm_day_reads = 0
            return
        st.rm_day_reads += 1
        if st.rm_day_reads >= 2:
            st.rm_daily_stop = True

    def rearm(self, st: AccountState, confirmation: str) -> bool:
        if confirmation != REARM_PHRASE:  # the owner's TOTP-verified re-arm (control.json rearm_seq) precedes this
            return False
        st.stage = Stage.NORMAL
        st.balance_closed_hwm = st.equity
        return True

    def stage_step(self, st: AccountState, phase_file: Path | None = None) -> Stage:
        """The stage machine as the engine and the entry checks run it: `update_stage`, except on a demo account without
        limits (ADR 0097), where the stage does not move (no size-down, no drawdown halt, no kill switch; the demo floor
        is the guard). `update_stage` itself stays byte-identical (the owner's re-arm path, tests/test_demo_roll.py).
        Trading-safety L1: once the flag is off, the next read takes the computed stage at once (fail closed).
        Code review C-L1: a phase file recording a live gate (paper_to_tiny_live on) moves the stage again. Trading-safety
        N1 (re-verify of #454): only a live gate does: no phase file (a runner strategy intent passes none) or an
        unreadable one must not move the stage, or a 15 % demo drawdown would read HALTED and the kill switch would
        flatten the whole account. A stage already HALTED stays HALTED: only the owner's /rearm clears it, flag or not
        (trading-safety L1)."""
        self.rm_step(st)
        gates = phase_gates(phase_file) if phase_file is not None else None
        live = gates is not None and bool(LIVE_GATES & set(gates))
        return st.stage if self.unlimited(st=st) and not live and st.stage != Stage.HALTED else self.update_stage(st)

    # ---------------------------------------------------------------- entry check + sizing
    def unlimited(self, intent: Intent | None = None, st: AccountState | None = None) -> bool:
        """ADR 0097 (owner 2026-11-25, "there are no limits anymore for demo accounts"): whether this account's caps are
        lifted. The account's facts (`RiskLimits.demo_unlimited` on a probe_only account); with an intent, also the
        one demo predicate on its own facts (`is_demo`: the registry, the phase file, the terminal), so any non-demo
        fact puts every cap back (fail closed). ADR 0106: never on real money (`real_money`, the terminal included)."""
        L = self.limits
        if not (L.demo_unlimited and L.probe_only) or self.real_money(intent, st):
            return False
        if intent is None:
            return True
        gates = phase_gates(intent.phase_file) if intent.account_mode == "demo" and intent.phase_file is not None \
            else None
        return is_demo(intent.account_mode, gates, intent.terminal_trade_mode, L.probe_only)

    def demo_at_check(self, intent: Intent, st: AccountState | None = None) -> bool:
        """dp-v1 (section 9: "At every decision, the dp path requires ... `is_demo(...)` true and `real_money()`
        false"; G1: "ignored unless, at check time, `is_demo(...)` holds and `real_money()` is false. Config load alone
        is not enough"): the one demo predicate on the intent's own facts (the registry, the phase file read now, the
        terminal) and this account's probe_only, and no real-money fact anywhere (`real_money`, the state's terminal
        included). Unlike `unlimited` it needs no demo_unlimited flag."""
        gates = phase_gates(intent.phase_file) if intent.account_mode == "demo" and intent.phase_file is not None \
            else None
        return is_demo(intent.account_mode, gates, intent.terminal_trade_mode, self.limits.probe_only) \
            and not self.real_money(intent, st)

    def max_stop_distance(self, intent: Intent, st: AccountState) -> float | None:
        """dp-v1 G2 (section 2.4, TS HIGH-1, xl-v1 HC1): the widest stop, in the intent's price units, at which ONE
        minimum lot stays inside the gate's minimum-lot arithmetic WITHOUT the ADR 0097 demo `free` exception: within
        min(1.2 x the target, the per-trade maximum), or the BACKLOG 25 exception's cap when that is larger; within an
        exploration arm's per-trade cap; within the pilot's stop cap. "At the minimum lot a wider stop risks more £": on
        an unlimited demo the min-lot branch sends the minimum lot at any stop, so every exit template and explore
        draw is filtered by this first (`exit_policy.feasible`) and a `deep_policy` intent is re-checked on the gate's
        floored stop (`check`). Read-only. None when it cannot be known (no conversion, an equity or contract that is
        not a positive number): nothing is feasible. The commission is part of one lot's risk, as in `size_lots`."""
        L = self.limits
        fx = profit_fx(intent)
        per = intent.volume_min * intent.contract_oz * (fx or 0.0)
        if fx is None or not (math.isfinite(st.equity) and st.equity > 0 and math.isfinite(per) and per > 0):
            return None
        size_down = st.stage == Stage.SIZE_DOWN or st.combined_size_down
        eff = sizing.effective_risk(L, size_down, intent.multiplier, risk_frac=L.risk_for(intent.model_version))
        frac = min(sizing.MIN_LOT_TOLERANCE * eff.target, eff.max_risk)
        cap = self.min_lot_cap(size_down)
        if cap is not None:
            frac = max(frac, cap)
        amounts = [frac * st.equity]
        if intent.purpose == "exploration":
            amounts.append(L.exploration_arms.get(intent.arm_id or "", 0.0))
        d = min(amounts) / per - max(0.0, intent.commission_usd_per_oz)
        if L.pilot is not None:
            d = min(d, L.pilot.max_stop_usd)
        return max(0.0, d) if math.isfinite(d) else None

    def daily_loss_limit(self, st: AccountState) -> float:
        """The effective daily loss limit in the account currency (ADR 0004 section 3): min(daily_cap x day-start
        equity, daily_loss_limit_abs); the absolute alone before the day start is known, the percentage alone when the
        absolute is off. Published in the engine state and health."""
        pct = self.limits.daily_cap * st.day_start_equity if st.day_start_equity > 0 else math.inf
        cap = self.limits.daily_loss_limit_abs
        return min(pct, cap if cap is not None else math.inf)

    def min_lot_cap(self, size_down: bool) -> float | None:
        """The minimum-lot exception's cap on realised risk (BACKLOG 25): `min_lot_risk_cap`, clamped to the per-trade
        maximum (design Hard limits: 1%), halved in the 8% size-down stage; None when the exception is off."""
        cap = self.limits.min_lot_risk_cap
        if cap is None or not cap > 0:
            return None
        cap = min(cap, self.limits.max_risk_per_trade)
        cap *= self.limits.risk_scale              # dynamic limits: the same-day cuts tighten the exception too (1.0: off)
        return cap * sizing.SIZE_DOWN_RISK if size_down else cap

    def throttle_cooldown(self, timeframe: str) -> pd.Timedelta | None:
        """`throttle.cooldown_bars` bars of `timeframe`; None for a timeframe the config does not know."""
        try:
            bar_s = tf_seconds(timeframe)
        except ValueError:
            return None
        return pd.Timedelta(seconds=self.limits.throttle.cooldown_bars * bar_s)

    def throttle_cooldown_until(self, t: AgentThrottle) -> pd.Timestamp | None:
        """When the loss-streak block lifts: the last full loss's exit plus `throttle.cooldown_bars` bars of the agent's
        timeframe; None when unknown (no loss, or a timeframe the config does not know)."""
        cooldown = self.throttle_cooldown(t.timeframe)
        if t.last_loss_utc is None or cooldown is None:
            return None
        return pd.Timestamp(t.last_loss_utc) + cooldown

    def throttle_reasons(self, t: AgentThrottle | None, now_utc: pd.Timestamp | None) -> list[str]:
        """BACKLOG 21 (playbook G-6: "an agent makes no entries until ... Never affects exits"): `throttle_loss_streak`
        while the agent's streak of full losses is at least `throttle.loss_streak` and its cooldown has not passed (a
        qualifying shadow win has already ended the streak in `t`); `throttle_entry_rate` once it has made
        `max_entries_per_day_per_agent` entries this risk day; `throttle_unknown` when the engine could not derive the
        facts. Nothing when the throttle is off or no facts are given. Fails closed: without a clock or a known
        cooldown a streak keeps refusing."""
        cfg = self.limits.throttle
        if not cfg.enabled or t is None:
            return []
        if t.unknown:
            return ["throttle_unknown"]
        out = []
        if t.loss_streak >= cfg.loss_streak:
            until = self.throttle_cooldown_until(t)
            if now_utc is None or until is None or now_utc < until:
                out.append("throttle_loss_streak")
        if t.entries_today >= cfg.max_entries_per_day_per_agent:
            out.append("throttle_entry_rate")
        return out

    def window_reasons(self, st: AccountState) -> list[str]:
        """BACKLOG 17 (playbook G-2: "no entries on those days. No entries for 15 min after each daily reopen and 30
        min after the weekly open ... Exits are untouched") and BACKLOG 18 (G-3: "a -5/+15 min entry blackout from
        config"): `tier2_blackout`, `reopen_window`, `holiday_thin`, and `calendar_unavailable` when an enabled
        calendar window (tier 2, holidays) has no calendar to judge by. A window that is off adds nothing whatever the
        flags say, so with all three off every decision is what it was before they existed."""
        L = self.limits
        out = []
        if L.tier2.enabled and st.tier2_blackout:
            out.append("tier2_blackout")
        if L.reopen.enabled and st.reopen_window:
            out.append("reopen_window")
        if L.holidays.enabled and st.holiday_thin:
            out.append("holiday_thin")
        if (L.tier2.enabled or L.holidays.enabled) and st.calendar_unavailable:
            out.append("calendar_unavailable")
        return out

    def leverage(self, st: AccountState | None = None, leverage_class: str = "gold_index",
                 correlation_group: str | None = None) -> float:
        """The leverage the margin and combined-notional figures use (multi-instrument plan 2026-11-02: "leverage per
        asset class (FX 30, gold/major idx 20, other commodities 10, bonds 5)", `LEVERAGE_BY_CLASS`). The gold group
        is `leverage_cap`, whatever class an intent names (review M3 (b)): XAUUSD exactly as before. Any other class is
        min(class, leverage_cap x class / gold_index), so a lowered cap tightens every class in proportion (review M2)
        and a raised one never lifts a class above its own figure. An unknown class takes the lowest class (fail
        closed). The terminal's own leverage, when known and lower, wins (ADR 0055; it only tightens)."""
        L = self.limits
        if correlation_group == "gold" or (correlation_group is None and leverage_class == "gold_index"):
            cap = L.leverage_cap
        else:
            cls = float(LEVERAGE_BY_CLASS.get(leverage_class, min(LEVERAGE_BY_CLASS.values())))
            cap = min(cls, L.leverage_cap * cls / LEVERAGE_BY_CLASS["gold_index"])
        lev = st.broker_leverage if st is not None else None
        return min(cap, lev) if lev is not None and math.isfinite(lev) and lev > 0 else cap

    def margin_for(self, intent: Intent | OperationalIntent, lots: float, notional: float,
                   margin_required: MarginFn | None, st: AccountState | None = None, *,
                   broker_only: bool = False) -> tuple[float, str]:
        """Design (Hard limits): margin is "checked with order_calc_margin and against the FCA retail cap of 1:20".
        `notional` is in the account currency (BACKLOG 28), as is the broker's figure. The larger of the broker's
        figure and notional / 20 is used; when the broker cannot answer (no source, None, a non-finite or negative figure, or an error) the 1:20 figure is used and the reason recorded. Never smaller
        than 1:20, so a broker fault can only make the check stricter-or-equal, never fail open.

        `broker_only` (ADR 0097, an unlimited demo account): the broker's own figure when it answers, which is what the
        broker holds; the 1:20 figure only when it cannot (fail closed)."""
        lev = self.leverage(st, getattr(intent, "leverage_class", "gold_index"),
                            getattr(intent, "correlation_group", "gold"))
        cap = notional / lev
        tag = f"1:{lev:g}"
        if margin_required is None:
            return cap, f"fallback {tag}: no broker margin source"
        raw: Any = None
        try:
            raw = margin_required(intent.side, lots, intent.price)
            broker = float(raw) if raw is not None else math.nan
        except Exception as exc:                      # bridge down, terminal error, junk: fall back, never fail open
            why = f"fallback {tag}: broker margin failed ({type(exc).__name__}: {exc})"
            log.warning("%s", why)
            return cap, why
        if not math.isfinite(broker) or broker < 0:
            why = f"fallback {tag}: broker margin unusable ({raw!r})"
            log.warning("%s", why)
            return cap, why
        if broker_only:
            return broker, f"broker {broker:.2f} (demo floor)"
        if broker > cap:
            return broker, f"broker {broker:.2f} > {tag} {cap:.2f}"
        return cap, f"{tag} {cap:.2f} >= broker {broker:.2f}"

    def account_reasons(self, st: AccountState, now_utc: pd.Timestamp | None = None,
                        throttle: AgentThrottle | None = None, *, unlimited: bool | None = None,
                        real_money: bool | None = None) -> list[str]:
        """BACKLOG 43 (ADR 0011: the engine publishes "the gate's account-level reasons at each refresh, including
        rollover and the weekend cut"): every reason `check()` refuses an entry for that does not depend on the intent,
        in the order `check()` gives them. `check()` starts from this list, so the two cannot drift; the engine
        publishes it as `entry_blocks`. `throttle` is one agent's facts (BACKLOG 21), judged at `now_utc`: the account's
        own list leaves it out (None), and the engine publishes the per-agent part under `throttle`.

        Reads only: the stage machine runs in `check()` and in the engine's account refresh, never here. A state number
        the gate cannot compare (`invalid_state_fields`) ends the list with `invalid_state` and `invalid:<field>`, and
        the loss caps, which read those numbers, are not judged on it. Entries only; exits never call the gate.

        ADR 0097: `unlimited` (default: the account's facts, `unlimited()`) leaves every cap out (the drawdown halt, the
        news and entry windows except the tier-1 calendar window when `blackout_entries`, the spread cap, max positions,
        the throttle, the daily and weekly caps and what the projections need) and adds the demo floor's
        `demo_equity_floor` instead; halts, rollover, the weekend and data and terminal integrity still refuse.
        NEWS-WINDOW-DEMO-ENTRIES ruling 2026-12-11 (amends ADR 0072 item 4 and ADR 0097): "Restore the tier-1
        no-new-entry window on every demo account, the unlimited one included. Exits are never gated." The window is the
        one this gate reads: `blackout_kind` tier1, any tier-1 `calendar_events` row at `risk.blackout` -15/+30 min
        (ADP and the FOMC press conference included, not only CPI, NFP, FOMC and PCE). A news shock (or
        a window of unknown kind) keeps its ADR 0097 behaviour: it refuses unless the account is unlimited. With no
        calendar to judge that window by (`tier1_calendar_unavailable`: missing, unreadable or stale), the same accounts
        are refused `calendar_unavailable` (TIER1-CALENDAR-FAIL-CLOSED).

        ADR 0106: on real money (`real_money`, default: the account's fact, `real_money()`) the owner's limits follow
        every other reason: `rm_daily_stop` (latched or reached now), `rm_day_start_unknown`, `rm_drawdown_halt`."""
        L = self.limits
        # trading-safety L1: a HALTED stage (from before the flag) keeps every cap, so `drawdown_halt` says why
        free = (self.unlimited(st=st) if unlimited is None else unlimited) and st.stage != Stage.HALTED
        reasons: list[str] = []
        if st.supervisor_halt:
            reasons.append("supervisor_halt")
        if st.owner_halt:
            reasons.append("owner_halt")
        if st.account_disabled:
            reasons.append("account_disabled")
        if st.stage == Stage.HALTED and not free:
            reasons.append("drawdown_halt")
        if st.equity_unconfirmed:
            reasons.append("equity_unconfirmed")
        if st.dq_error:
            reasons.append("data_quality_error")
        tier1 = st.blackout_kind == "tier1"
        # NEWS-WINDOW-DEMO-ENTRIES: the tier-1 window binds an unlimited account too; M2: a shock refuses, unless free
        if st.in_blackout and ((tier1 and L.blackout_entries) or (not tier1 and not free)):
            reasons.append("news_blackout")
        windows = [] if free else self.window_reasons(st)
        # TIER1-CALENDAR-FAIL-CLOSED: an unjudgeable tier-1 window refuses wherever the window itself would, free or not
        if st.tier1_calendar_unavailable and L.blackout_entries and "calendar_unavailable" not in windows:
            windows.append("calendar_unavailable")
        reasons += windows
        if st.in_rollover:
            reasons.append("rollover")
        if st.weekend:
            reasons.append("weekend")
        if st.drift_halt:
            reasons.append("drift_system_halt")
        if st.last_tick_age_s > L.stale_tick_seconds or st.stale_bars:
            reasons.append("stale_data")
        if st.tick_ahead_s > L.max_tick_ahead_s:
            reasons.append("tick_from_future")
        if st.clock_mismatch:
            reasons.append("server_clock_mismatch")
        if st.market_closed:
            reasons.append("market_closed")
        if st.tick_error:
            reasons.append("tick_error")
        if st.bridge_incompatible:
            reasons.append("bridge_incompatible")
        if st.terminal_account_changed:
            reasons.append("terminal_account_changed")
        if st.unconfirmed_order:
            reasons.append("unconfirmed_order_pending")
        if st.exposure_unknown or (st.group_notional is not None and st.other_group_notional is None):
            reasons.append("exposure_unknown")
        if st.data_recovering:
            reasons.append("data_recovering")
        if st.spread_points > L.max_spread_points and not free:
            reasons.append("spread_too_wide")
        if st.open_positions >= L.max_positions and not free:
            reasons.append("max_positions")
        if free and st.open_positions >= CAPACITY_CEILING:
            reasons.append("capacity_ceiling")       # ADR 0097: engineering (the exit SLO), not a risk limit
        if L.pilot is not None:
            reasons += _pilot_account_reasons(L.pilot, st)
        reasons += [] if free else self.throttle_reasons(throttle, now_utc)
        bad = invalid_state_fields(st)
        if free and not bad and L.demo_floor.enabled \
                and st.equity < L.demo_floor.min_equity_frac * st.balance_closed_hwm - 1e-9:
            reasons.append("demo_equity_floor")      # ADR 0097: a wiped demo stops all learning
        if not bad and not free:
            day_loss = 1 - st.equity / st.day_start_equity if st.day_start_equity else 0.0
            week_loss = 1 - st.equity / st.week_start_equity if st.week_start_equity else 0.0
            if day_loss >= L.daily_cap:
                reasons.append("daily_cap")
            if week_loss >= L.weekly_cap:
                reasons.append("weekly_cap")
        if self.real_money(st=st) if real_money is None else real_money:
            # ADR 0106 decision 2, after every other limit and whatever they say: the latched 2% day, a day start the
            # 2% cannot be judged against, and a read at 15% below the mark (refused before the stage machine runs)
            if st.rm_daily_stop or (not bad and rm.daily_stop_reached(st.equity, st.day_start_equity)):
                reasons.append("rm_daily_stop")
            if not bad and not st.day_start_equity > 0:
                reasons.append("rm_day_start_unknown")
            if not bad and rm.drawdown_halt_reached(st.equity, st.balance_closed_hwm):
                reasons.append("rm_drawdown_halt")
        if st.account_class == "unknown":
            reasons.append("account_class_unknown")
        # review M1: a multi-symbol account projects against the daily limit, which needs the day's start equity
        if L.multi_symbol and not st.day_start_equity > 0 and not free:
            reasons.append("day_start_unknown")
        # BACKLOG 19/35: the heat cap, or the projection with an absolute daily limit, needs the open risk; unknown, or not
        # a finite amount >= 0, refuses (fail closed). Nothing while both are off, so the fact is never read then
        money = self.real_money(st=st) if real_money is None else real_money
        needs = L.pilot is not None or money or (not free and (L.heat.enabled or L.multi_symbol
                                                      or (L.project_open_risk and L.daily_loss_limit_abs is not None)))
        if needs and (st.open_risk is None or not math.isfinite(st.open_risk) or st.open_risk < 0):
            reasons.append("open_risk_unknown")
        if bad:
            reasons.append("invalid_state")
            reasons += [f"invalid:{f}" for f in bad]
        return reasons

    def _account_gate(self, st: AccountState, bad: list[str], now_utc: pd.Timestamp | None,
                      throttle: AgentThrottle | None, *, unlimited: bool = False, phase_file: Path | None = None,
                      real_money: bool | None = None) -> tuple[list[str], GateDecision | None]:
        """The start both entry checks share (ADR 0021: one code path for every account check): the stage machine on a
        comparable state, then `account_reasons`. A number outside its domain (`bad`) ends it with the refusal
        (`invalid_state`, then `invalid:<field>`); the stage machine does not run on it."""
        if not bad:
            self.stage_step(st, phase_file)
        reasons = self.account_reasons(st, now_utc, throttle, unlimited=unlimited, real_money=real_money)
        if not bad:
            return reasons, None
        log.warning("entry refused: invalid state %s", bad)
        if "invalid_state" not in reasons:
            reasons.append("invalid_state")
        return reasons, GateDecision(allowed=False, reasons=[*reasons, *(f"invalid:{f}" for f in bad
                                                                         if f"invalid:{f}" not in reasons)])

    def _same_direction(self, st: AccountState, side: int, unlimited: bool = False) -> list[str]:
        """BACKLOG 19 (playbook G-4: "same-side positions of different agents count as one bet"); none when
        `unlimited` (ADR 0097)."""
        L = self.limits
        if L.heat.enabled and not unlimited and (st.open_long if side > 0 else st.open_short) >= L.heat.max_same_direction:
            return ["same_direction_cap"]
        return []

    def _sized_limits(self, intent: Intent | OperationalIntent, st: AccountState, *, lots: float, risk_per_lot: float,
                      fx: float, cost_per_oz: float, stop_distance: float, realised_risk: float, notes: list[str],
                      margin_required: MarginFn | None, unlimited: bool = False) -> GateDecision:
        """Every limit both entry checks apply once the trade is sized (ADR 0021: "Every sizing limit still applies"):
        the margin level floor, the combined exposure cap, the absolute daily loss limit and the heat cap, in that order.
        `cost_per_oz` is the round trip and swap per oz (USD) the daily projection adds; 0 for an operational order,
        which has no cost parameter.

        ADR 0097 (`unlimited`): only the demo floor's margin level (`demo_margin_floor`, on the broker's own figure,
        1:20 when it cannot answer; nothing when the floor is off); no exposure cap, daily projection or heat cap."""
        L = self.limits
        notional = lots * intent.contract_oz * intent.price * fx          # account currency
        # margin: the stricter of the broker's order_calc_margin and the FCA cap (1:20); level must stay >= 300%
        margin_needed, margin_note = self.margin_for(intent, lots, notional, margin_required, st, broker_only=unlimited)
        level_after = st.equity / max(st.margin_used + margin_needed, 1e-9)
        if unlimited:
            if L.demo_floor.enabled and level_after < L.demo_floor.min_margin_level - 1e-9:
                return GateDecision(allowed=False, reasons=["demo_margin_floor"], stop_distance=stop_distance,
                                    margin_needed=margin_needed, margin_note=margin_note)
            return GateDecision(allowed=True, lots=on_step(lots, intent.volume_step), reasons=notes, risk_fraction=realised_risk,
                                stop_distance=stop_distance, margin_needed=margin_needed, margin_note=margin_note,
                                risk_amount=lots * risk_per_lot, cost_amount=cost_per_oz * lots * intent.contract_oz * fx)
        if level_after < L.margin_level_floor:
            return GateDecision(allowed=False, reasons=["margin_level_floor"], stop_distance=stop_distance,
                                margin_needed=margin_needed, margin_note=margin_note)
        group: str = getattr(intent, "correlation_group", "gold")
        lev = self.leverage(st, getattr(intent, "leverage_class", "gold_index"), group)
        cap_notional = L.max_combined_notional_frac * lev * (st.equity + st.other_equity)
        if st.group_notional is None:
            # combined exposure cap: both accounts trade one instrument, so their positions are one position. Open
            # notional is published in USD (lots x contract x price); converted here so it meets equity in the account
            # currency (the supervisor halts accounts of mixed currencies, so other_equity is in this one)
            comb_lots = st.open_lots + st.other_lots + lots
            comb_notional = (st.open_notional + st.other_notional) * fx + notional
            over_lots, over_notional = comb_lots > L.max_combined_lots + 1e-9, comb_notional > cap_notional
        else:
            # multi-instrument plan 2026-11-02: "notional in account currency per correlation group (gold, metals,
            # equity, FX, energy, rates, ags)" at the group's class leverage, this account's and the other real
            # accounts' together; the lots cap stays for the gold group (one 100 oz lot is one lot on every gold symbol)
            held = st.group_notional.get(group, 0.0) + (st.other_group_notional or {}).get(group, 0.0)
            over_lots = group == "gold" and st.open_lots + st.other_lots + lots > L.max_combined_lots + 1e-9
            over_notional = held + notional > cap_notional
        if over_lots or over_notional:
            why = "group_exposure_cap" if st.group_notional is not None and not over_lots else "combined_exposure_cap"
            return GateDecision(allowed=False, reasons=[why], stop_distance=stop_distance,
                                margin_needed=margin_needed, margin_note=margin_note)
        # absolute daily loss limit (BACKLOG 29, ADR 0004): projected with this trade's full stop risk, entries only.
        # Strict boundary (review LOW-3): refused only when the projection EXCEEDS the limit; exactly equal is allowed
        # (1e-9 absorbs float noise). The supervisor, which sees no trade, halts when the loss so far REACHES it
        risk_amount = lots * risk_per_lot
        # BACKLOG 36 (review LOW-6): a full stop-out also pays the round trip (spread, slippage, commission: cost_atr x
        # ATR) and the paid swap of a rollover before the risk day ends, per oz, x lots x contract x fx. Never negative:
        # a credit or a negative cost does not shrink the projection below loss so far + stop risk. Conservative by
        # design: cost_atr includes the spread, but the stop risk is measured from the fill (ask in, bid out at the
        # stop), which already pays it, so the spread is counted twice (the acceptance asks for the full `_cost_atr`)
        cost_amount = cost_per_oz * lots * intent.contract_oz * fx
        # BACKLOG 35 (review MEDIUM-4): with project_open_risk the projection also adds what the open positions can
        # still lose down to their stops (unknown open risk was refused above), so two open trades cannot carry the day
        # past the limit. Off: as before. Multi-instrument plan 2026-11-02: a multi-symbol account always projects,
        # against the effective daily limit (the percentage alone when no absolute limit is set)
        held = (st.open_risk or 0.0) if L.project_open_risk or L.multi_symbol else 0.0
        if L.daily_loss_limit_abs is not None or L.multi_symbol:
            lost = max(0.0, st.day_start_equity - st.equity)
            if lost + held + risk_amount + cost_amount > self.daily_loss_limit(st) + 1e-9:
                # review M1: without an absolute limit the multi-symbol projection is against the percentage alone
                why = "daily_loss_limit_abs" if L.daily_loss_limit_abs is not None else "daily_limit_projected"
                return GateDecision(allowed=False, reasons=[why], stop_distance=stop_distance,
                                    margin_needed=margin_needed, margin_note=margin_note, risk_amount=risk_amount,
                                    cost_amount=cost_amount)
        # BACKLOG 19 (playbook G-4): open risk + this trade's full stop risk (a minimum-lot exception trade counts in
        # full) within max_open_risk x equity; exactly at the cap is allowed, as for the daily limit
        if L.heat.enabled and (st.open_risk or 0.0) + risk_amount > L.heat.max_open_risk * st.equity + 1e-9:
            return GateDecision(allowed=False, reasons=["heat_cap"], stop_distance=stop_distance,
                                margin_needed=margin_needed, margin_note=margin_note)
        return GateDecision(allowed=True, lots=on_step(lots, intent.volume_step), reasons=notes, risk_fraction=realised_risk,
                            stop_distance=stop_distance, margin_needed=margin_needed, margin_note=margin_note,
                            risk_amount=risk_amount, cost_amount=cost_amount)

    def check(self, intent: Intent, st: AccountState, now_utc: pd.Timestamp | None = None,
              margin_required: MarginFn | None = None, throttle: AgentThrottle | None = None) -> GateDecision:
        """The entry check (`_check`). dp-v1 G1: an intent's `size_scale` the gate did not apply because the intent is
        not demo at check time (`demo_at_check`) is noted `ignored_not_demo` on every decision and logged at WARN;
        nothing else about the decision changes (real money provably unaffected, tests/test_dp_serving_guarantees.py)."""
        d = self._check(intent, st, now_utc, margin_required, throttle)
        if intent.size_scale is not None and not self.demo_at_check(intent, st):
            log.warning("size_scale ignored on %s: the intent is not demo at check time (dp-v1 G1)", intent.agent_id)
            d = d.model_copy(update={"size_scale": None, "size_scale_note": "ignored_not_demo"})
        return d

    def _check(self, intent: Intent, st: AccountState, now_utc: pd.Timestamp | None = None,
               margin_required: MarginFn | None = None, throttle: AgentThrottle | None = None) -> GateDecision:
        """`margin_required(side, lots, price)` is the broker's margin figure (`broker_margin(broker, symbol)`);
        without it the margin check uses the 1:20 figure alone and says so in `margin_note`. `throttle` is the
        intent's agent's throttle facts (BACKLOG 21), judged at `now_utc` (`throttle_reasons`).

        A refusal is `account_reasons` (BACKLOG 43) followed by the intent's own reasons. A number outside its domain
        (NaN, infinite, or not > 0 where it must be: `invalid_fields`) refuses the entry (`invalid_state`, then
        `invalid:<field>` for each) after the account reasons and before any limit or the sizing reads it; the stage
        machine does not run on it (a zero equity read is not a 100% drawdown). The gate fails closed, never open, on
        state it cannot compare. Entries only; exits never call the gate.

        ADR 0021: the account checks (`_account_gate`), the same-direction cap and the limits after sizing
        (`_sized_limits`) are shared with `check_operational`; the model checks are this method's alone.
        tests/test_risk_gate_split.py pins the decisions on a state grid captured before the split (F5)."""
        L = self.limits
        free = self.unlimited(intent, st)    # ADR 0097: an unlimited demo account, by the one demo predicate
        money = self.real_money(intent, st)  # ADR 0106: the owner's real-money limits, after every other one
        reasons, refused = self._account_gate(st, invalid_fields(intent, st), now_utc, throttle, unlimited=free,
                                              phase_file=intent.phase_file, real_money=money)
        free = free and st.stage != Stage.HALTED      # trading-safety L1: a halt from before the flag keeps every cap
        if refused is not None:
            return refused
        # a time-exit rule has no reachable target: p x target would be fiction (quant review H1). Fail closed until the
        # EV uses the time-exit outcome (HANDOFF: what must change before live)
        edge_checked = True
        measuring = intent.purpose == "cost_measurement"
        exploring = intent.purpose == "exploration"
        ev_exempt = measuring              # skips time_exit_ev_unsupported
        if measuring:                        # ADR 0037 Amendment 5: no EV requirement, inside its own fence (see Intent)
            reasons += _cost_measurement_reasons(intent)
            edge_checked = not intent.learning_probe
        elif exploring:                      # plan 2026-10-25: no edge rule, but only inside its fence (see Intent)
            fence = _exploration_reasons(intent, L)
            reasons += fence
            ev_exempt = not fence            # a broken fence refuses AND keeps every edge rule's reason
            edge_checked = not ev_exempt
        elif intent.learning_probe:          # a demo learning probe: no edge judgement after costs (see Intent)
            reasons += _learning_probe_reasons(intent)
            edge_checked = False
        if not ev_exempt and (not intent.has_target or not _family_has_target(intent)):
            reasons.append("time_exit_ev_unsupported")
        # expected value and minimum target over cost
        ev = intent.p * intent.target_atr - (1 - intent.p) * intent.stop_atr - intent.cost_atr
        if edge_checked and ev <= 0:
            reasons.append("negative_ev")
        if edge_checked and intent.target_atr < L.min_target_over_cost * intent.cost_atr:
            reasons.append("target_below_cost_floor")
        if edge_checked and st.account_class == "standard":
            if intent.timeframe == "15m" and intent.family != "session_open":
                reasons.append("standard_account_15m")
            edge = intent.p * intent.target_atr - (1 - intent.p) * intent.stop_atr      # gross, before costs
            if edge <= L.standard_edge_over_cost * intent.cost_atr:            # design: must exceed 1.5x
                reasons.append("standard_account_edge")
        reasons += self._same_direction(st, intent.side, free)
        if spread_over_stop(intent, st, L):
            reasons.append("spread_over_stop")
        if intent.symbol != "XAUUSD" and REGISTRY_TERMS - intent.model_fields_set:
            reasons.append("instrument_terms_missing")
        if L.pilot is not None:
            reasons += _pilot_intent_reasons(L.pilot, intent)
        # dp-v1 G4 (section 9): a deep-policy order only on demo, read now; never on real money, whatever the engine did
        dp_demo = (intent.deep_policy or intent.size_scale is not None) and self.demo_at_check(intent, st)
        if intent.deep_policy and not dp_demo:
            reasons.append("deep_policy_not_demo")
        if reasons:
            return GateDecision(allowed=False, reasons=reasons)

        # sizing, in the account currency (design Sizing; BACKLOG 28): the stop is USD per oz, so one lot's risk is
        # stop x contract x fx, fx being the broker's account currency per USD. The arithmetic is goldbot/risk/sizing.py
        fx = profit_fx(intent)              # multi-instrument: per unit of the quote currency (USD: as before)
        if fx is None:                       # a non-USD account without a usable conversion: never sized on a guess
            return GateDecision(allowed=False, reasons=["fx_conversion_unavailable"])
        # per-trade risk is capped after the multiplier (design Hard limits: 1% max, clamped, not rejected)
        size_down = st.stage == Stage.SIZE_DOWN or st.combined_size_down
        risk_frac = L.risk_for(intent.model_version)     # dynamic limits: the strategy's risk per trade (base: fixed)
        eff = sizing.effective_risk(L, size_down, intent.multiplier, risk_frac=risk_frac)
        per_oz = max(0.0, intent.cost_atr * intent.atr_usd) + max(0.0, intent.swap_usd_per_oz)
        stop_distance = sizing.stop_distance(intent.stop_atr, intent.atr_usd, stops_level_points=intent.stops_level_points,
                                             spread_points=st.spread_points,
                                             point=L.point if intent.point is None else intent.point)
        sz = sizing.size_lots(equity=st.equity, risk=eff, stop_distance=stop_distance, contract_oz=intent.contract_oz,
                              volume_min=intent.volume_min, volume_step=intent.volume_step,
                              volume_max=intent.volume_max, acct_per_usd=fx,
                              commission_per_oz=intent.commission_usd_per_oz)
        if intent.deep_policy and not stop_distance <= (self.max_stop_distance(intent, st) or 0.0) + 1e-9:
            # dp-v1 G2 (TS HIGH-1): "The chosen stop is re-checked against the gate's floored `gd.stop_distance`. If
            # that is above d_cap, the trade uses template 0, or is not sent if template 0 also fails. It is never
            # sent wider." The refusal is the gate's half; exit_policy.recheck picks template 0
            return GateDecision(allowed=False, reasons=["stop_above_cap"], stop_distance=stop_distance)
        if money and eff.target > 0:
            # review L2: on real money the sizing target leaves room for the expected round trip, so the 1 % check
            # below (loss at the stop plus the round trip) binds as a ceiling, not as a refusal of every full-size entry
            per_lot = stop_distance + max(0.0, intent.commission_usd_per_oz)
            rm_target = rm.RM_MAX_RISK_PER_TRADE * per_lot / (per_lot + per_oz)
            if eff.target > rm_target:
                eff = eff.model_copy(update={"mult": rm_target / eff.risk_frac, "target": rm_target})
                sz = sizing.size_lots(equity=st.equity, risk=eff, stop_distance=stop_distance,
                                      contract_oz=intent.contract_oz, volume_min=intent.volume_min,
                                      volume_step=intent.volume_step, volume_max=intent.volume_max, acct_per_usd=fx,
                                      commission_per_oz=intent.commission_usd_per_oz)
        scale, scale_note = None, ""
        if dp_demo and intent.size_scale is not None:
            # dp-v1 G1: after effective_risk and the lot sizing, demo only (checked above, at check time; on real money
            # `dp_demo` is False, so nothing below changes there)
            f, fell_back = sizing.clamp_size_scale(intent.size_scale)
            scaled = sizing.scale_lots(sz, f, volume_min=intent.volume_min, volume_step=intent.volume_step,
                                       equity=st.equity)
            scale = scaled.lots / sz.lots if sz.lots > 0 and not sz.refused else 1.0
            scale_note = "fallback_non_finite" if fell_back else "min_lot_noop" if f < 1.0 and scale >= 1.0 else ""
            sz = scaled
        lots, realised_risk = sz.lots, sz.realised_risk
        notes: list[str] = []
        if L.pilot is not None:
            # ADR 0055: "0.01 exactly ... there is no sizing-up"; "Stop distance at most $4.00 from entry. A longer
            # stop is refused, never shrunk"; "Risk per trade at most £3.12 at the stop, including the round trip",
            # and within the account's per-trade maximum (`max_risk_frac`); both halved in a size-down stage. Every
            # check below still applies
            if stop_distance > L.pilot.max_stop_usd + 1e-9:
                return GateDecision(allowed=False, reasons=["pilot_stop_above_cap"], stop_distance=stop_distance)
            half = sizing.SIZE_DOWN_RISK if size_down else 1.0
            lots = L.pilot.lot                 # "0.01 exactly": the pilot's lot, a whole number of the broker's steps
            risk_amount = lots * sz.risk_per_lot
            trip = (max(0.0, intent.cost_atr * intent.atr_usd) + max(0.0, intent.swap_usd_per_oz)) * lots \
                * intent.contract_oz * fx
            realised_risk = risk_amount / st.equity
            if risk_amount + trip > L.pilot.max_risk_per_trade_abs * half + 1e-9 \
                    or realised_risk > L.max_risk_per_trade * half + 1e-12:
                return GateDecision(allowed=False, reasons=["pilot_trade_risk_above_cap"], stop_distance=stop_distance,
                                    risk_amount=risk_amount, cost_amount=trip)
            notes = ["pilot_min_lot"]
        elif sz.refused:
            # minimum-lot exception (BACKLOG 25, ADR 0004): exactly the minimum lot, only within the cap (half of it
            # in size-down), never above the per-trade maximum; every check below still applies to it. ADR 0097: on an
            # unlimited demo account the minimum lot whatever its risk against equity (the demo floor still binds)
            cap = math.inf if free else self.min_lot_cap(size_down)
            lots = intent.volume_min
            realised_risk = lots * sz.risk_per_lot / st.equity
            if cap is None or lots > intent.volume_max or realised_risk > cap:
                return GateDecision(allowed=False, reasons=["min_lot_exceeds_risk"], stop_distance=stop_distance)
            notes = ["min_lot_exception"]
        d = self._sized_limits(intent, st, lots=lots, risk_per_lot=sz.risk_per_lot, fx=fx, cost_per_oz=per_oz,
                               stop_distance=stop_distance, realised_risk=realised_risk, notes=notes,
                               margin_required=margin_required, unlimited=free)
        if d.allowed and measuring and (fence := _cost_measurement_sized(intent, d)):
            return GateDecision(allowed=False, reasons=fence, stop_distance=d.stop_distance,
                                margin_needed=d.margin_needed, margin_note=d.margin_note)
        if d.allowed and exploring and (fence := _exploration_sized(intent, L, d, unlimited=free)):
            return GateDecision(allowed=False, reasons=fence, stop_distance=d.stop_distance,
                                margin_needed=d.margin_needed, margin_note=d.margin_note, risk_amount=d.risk_amount)
        if d.allowed and L.pilot is not None and st.pilot is not None and st.pilot.realised_loss is not None \
                and st.pilot.realised_loss + (st.open_risk or 0.0) + d.risk_amount + d.cost_amount \
                > L.pilot.stop_loss_abs + 1e-9:
            # trading-safety condition (ADR 0055 review, HIGH): the £25 stop checked BEFORE each entry, as the daily
            # limit is: realised loss + open risk + this trade's full stop-out and round trip must stay within it
            return GateDecision(allowed=False, reasons=["pilot_stop_projected"], stop_distance=d.stop_distance,
                                margin_needed=d.margin_needed, margin_note=d.margin_note, risk_amount=d.risk_amount,
                                cost_amount=d.cost_amount)
        if d.allowed and money:
            # ADR 0106 decision 2 ("plain code the models cannot override"), after every profile, override, dynamic
            # term, minimum-lot exception and pilot rule above: the loss at the stop plus the round trip within 1% of
            # equity, never shrunk; the order within 1% of the instrument's reference daily volume, unknown refused
            if not rm.trade_risk_exceeded(d.risk_amount, d.cost_amount, st.equity):
                # "2 % then stop": the loss at the stop plus the round trip within what is left of the day's 2 % after
                # the loss so far and the open positions' risk to their stops; sized down in whole steps (the pilot's
                # lot is fixed), refused below the minimum lot
                left = rm.daily_headroom(st.equity, st.day_start_equity, st.open_risk or 0.0)
                per_lot = (d.risk_amount + max(0.0, d.cost_amount)) / d.lots if d.lots > 0 else math.inf
                if d.lots * per_lot > left * (1 + 1e-9):
                    steps = math.floor(max(0.0, left) / per_lot / intent.volume_step + 1e-9)
                    cut = on_step(steps * intent.volume_step, intent.volume_step)
                    if L.pilot is not None or cut < intent.volume_min - 1e-9:
                        return GateDecision(allowed=False, reasons=["rm_daily_projected"],
                                            stop_distance=d.stop_distance, margin_needed=d.margin_needed,
                                            margin_note=d.margin_note, risk_amount=d.risk_amount,
                                            cost_amount=d.cost_amount)
                    d = self._sized_limits(intent, st, lots=cut, risk_per_lot=sz.risk_per_lot, fx=fx,
                                           cost_per_oz=per_oz, stop_distance=stop_distance,
                                           realised_risk=cut * sz.risk_per_lot / st.equity,
                                           notes=[*notes, "rm_daily_sized_down"], margin_required=margin_required)
            ref = L.adv_reference.get(intent.symbol)
            code = None
            if not d.allowed:
                return d
            if rm.trade_risk_exceeded(d.risk_amount, d.cost_amount, st.equity):
                code = "rm_risk_per_trade"
            elif ref is None or not rm.volume_known(ref, intent.currency_profit,
                                                    (now_utc if now_utc is not None else pd.Timestamp.now("UTC")).date()):
                code = "rm_volume_unknown"
            elif rm.volume_exceeded(d.lots * intent.contract_oz * intent.price, ref):
                code = "rm_volume"
            if code is not None:
                return GateDecision(allowed=False, reasons=[code], stop_distance=d.stop_distance,
                                    margin_needed=d.margin_needed, margin_note=d.margin_note,
                                    risk_amount=d.risk_amount, cost_amount=d.cost_amount)
        if d.allowed and L.dynamic:          # the entry audit's why: the rate sized at and its source
            d = d.model_copy(update={"risk_per_trade": eff.risk_frac,
                                     "risk_source": L.risk_source(intent.model_version)})
        if d.allowed and scale is not None:  # dp-v1 G1: "The realised f after lot rounding is logged on every order"
            d = d.model_copy(update={"size_scale": scale, "size_scale_note": scale_note})
        return d

    def book(self, st: AccountState, intent: Intent, d: GateDecision) -> None:
        """Multi-instrument plan 2026-11-02 ("a serial gate so per-account loss limits cover all symbols"): reserve an
        allowed entry on the shared account state, so the next symbol's `check` on the same bar sees it before the
        next account refresh reads the broker's positions (which then replace these figures). Adds one position on its
        side, the margin the gate judged it by (`margin_needed`, the stricter of the broker's and the class figure:
        review H1) to `margin_used`, its full stop risk and round trip to the open risk (unknown stays unknown), its
        lots to `open_lots` when
        it is gold and its notional to its group (`group_notional`, account currency) or, on a single-instrument state,
        to the USD `open_notional`. Only ever adds exposure, so it can only make later checks stricter. A refusal
        books nothing. Entries only; exits never call it."""
        if not d.allowed or not d.lots > 0:
            return
        st.open_positions += 1
        st.margin_used += d.margin_needed
        if intent.side > 0:
            st.open_long += 1
        else:
            st.open_short += 1
        if st.open_risk is not None:
            st.open_risk += d.risk_amount + d.cost_amount
        if intent.correlation_group == "gold":
            st.open_lots += d.lots
        if st.group_notional is None:
            st.open_notional += d.lots * intent.contract_oz * intent.price         # USD, as the refresh publishes it
            return
        fx = profit_fx(intent)
        if fx is None:                       # cannot happen on an allowed decision; fail closed if it ever does
            st.exposure_unknown = True
            return
        g = intent.correlation_group
        st.group_notional = {**st.group_notional,
                             g: st.group_notional.get(g, 0.0) + d.lots * intent.contract_oz * intent.price * fx}

    def check_operational(self, intent: OperationalIntent, st: AccountState, now_utc: pd.Timestamp | None,
                          margin_required: MarginFn | None) -> GateDecision:
        """ADR 0021: "Operational orders pass the RiskGate's account limits, not its model checks." The bridge smoke's
        order (goldbot/ops/smoke.py, the only caller: tests/test_operational_fence.py) shares `check`'s account checks
        (`_account_gate`, so `account_class_unknown` refuses here too), the same-direction cap and every limit after
        sizing (`_sized_limits`: margin floor, combined exposure, absolute daily loss limit, heat). It skips only the
        model checks, by name: `time_exit_ev_unsupported`, `negative_ev`, `target_below_cost_floor`,
        `standard_account_edge`, `standard_account_15m` (S6). It takes no p, target, cost or lots.

        * F1: refused `operational_not_demo` unless `account_mode == "demo"` and no gate from `paper_to_tiny_live` on
          (LIVE_GATES) is in the phase file's `gates_passed`; a missing phase file is phase 0, an unreadable or malformed one refuses.
        * F2: the size is exactly `volume_min` rounded down to `volume_step` (`invalid_volume` when that is no lot or
          above `volume_max`); the per-trade cap (`max_risk_per_trade`, halved in size-down) refuses it
          `min_lot_exceeds_risk`. The stop is `sizing.stop_distance` floored at OPERATIONAL_MIN_STOP_USD: at or beyond
          the stops level plus the spread.
        * S10: the boundaries are `check`'s: the daily cap refuses at equality, the absolute projection allows it.
        * ADR 0097 (trading-safety M2): on a demo account without limits (`unlimited`), and only when F1 found it demo,
          no cap refuses it either (account caps, same direction, `min_lot_exceeds_risk`, the sized caps); the demo
          floor, halts and integrity still do.
        Entries only; exits never call it."""
        L = self.limits
        gates = phase_gates(intent.phase_file) if intent.account_mode == "demo" else None
        head = [] if gates is not None and not LIVE_GATES & set(gates) else ["operational_not_demo"]
        # ADR 0097 (trading-safety M2): unlimited too on a demo account by the registry and the phase file (F1)
        free = not head and self.unlimited(st=st)
        bad = invalid_state_fields(st) + [f for f in _OPERATIONAL_NUMBERS if _bad(intent, f, _POSITIVE_OPERATIONAL)]
        reasons, refused = self._account_gate(st, bad, now_utc, None, unlimited=free, phase_file=intent.phase_file)
        free = free and st.stage != Stage.HALTED
        if refused is not None:
            return refused.model_copy(update={"reasons": [*head, *refused.reasons]})
        reasons = [*head, *reasons, *self._same_direction(st, intent.side, free)]
        steps = math.floor(intent.volume_min / intent.volume_step + 1e-9)
        lots = steps * intent.volume_step
        if steps < 1 or lots > intent.volume_max + 1e-9:
            reasons.append("invalid_volume")
        if reasons:
            return GateDecision(allowed=False, reasons=reasons)
        fx = sizing.account_fx(intent.account_currency, intent.acct_per_usd)
        if fx is None:                       # a non-USD account without a usable conversion: never sized on a guess
            return GateDecision(allowed=False, reasons=["fx_conversion_unavailable"])
        stop_distance = sizing.stop_distance(1.0, OPERATIONAL_MIN_STOP_USD, stops_level_points=intent.stops_level_points,
                                             spread_points=st.spread_points, point=L.point)
        risk_per_lot = stop_distance * intent.contract_oz * fx
        realised_risk = lots * risk_per_lot / st.equity
        size_down = st.stage == Stage.SIZE_DOWN or st.combined_size_down
        if not free and realised_risk > L.max_risk_per_trade * (sizing.SIZE_DOWN_RISK if size_down else 1.0) + 1e-12:
            return GateDecision(allowed=False, reasons=["min_lot_exceeds_risk"], stop_distance=stop_distance)
        return self._sized_limits(intent, st, lots=lots, risk_per_lot=risk_per_lot, fx=fx, cost_per_oz=0.0,
                                  stop_distance=stop_distance, realised_risk=realised_risk, notes=[],
                                  margin_required=margin_required, unlimited=free)


def _risk_week(ts: pd.Timestamp) -> pd.Timestamp:
    return floor_tf(pd.DatetimeIndex([ts]), 7 * 86400)[0]      # weeks start Sunday 00:00 UTC (gold opens Sunday)


def new_day(st: AccountState, now_utc: pd.Timestamp, last_reset: pd.Timestamp | None) -> bool:
    """Reset the day-start equity at the risk-day boundary (00:00 UTC), and the week-start equity when the reset
    also crosses into a new risk week; the real-money daily stop (`AccountState.rm_daily_stop`) ends here. Returns
    True when a reset happened (the caller persists `now_utc`)."""
    if last_reset is None or risk_day(pd.DatetimeIndex([now_utc]))[0] != risk_day(pd.DatetimeIndex([last_reset]))[0]:
        st.day_start_equity = st.equity
        st.rm_daily_stop, st.rm_day_reads = False, 0    # ADR 0106: the 2% stop lasts "for the rest of the day"
        if last_reset is None or _risk_week(now_utc) != _risk_week(last_reset):
            st.week_start_equity = st.equity
        return True
    return False
