"""Exploration arms on the historical 1m bars (E10, ARM-SPEC 2026-10-25): the arm loader with config hashes, the hard
holdout guard, the frozen cost model and the per-arm prior. Pure functions; `goldbot.research.arm_rules` generates each
rule's candidates, `scripts/run_arm_backtest.py` runs one arm on one block, the workflow `research-arms-matrix.yml` fans
arm x 2-year block out and `scripts/aggregate_arm_priors.py` builds the priors.

The hard holdout (nothing after 2025-09-30 is read) is independent of `research.holdout_from` on purpose: the loader
cuts the bars, and the guard asserts nothing at or after it survived, so a loosened setting cannot widen this run."""
from __future__ import annotations

import functools
import hashlib
import json
import logging
import re
import threading
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import time
from pathlib import Path
from time import monotonic as _monotonic
from time import sleep as _sleep
from typing import Any, Literal, NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd
import yaml
from pydantic import Field, ValidationError, model_validator

from goldbot.base import FrozenRecord, load_record
from goldbot.config import safe_load_cached
from goldbot.data.calendar import DEFAULT_SESSIONS, SessionWindow
from goldbot.data.timeutil import utc_index

log = logging.getLogger(__name__)

HOLDOUT_FROM = pd.Timestamp("2025-10-01", tz="UTC")     # first instant that is never read
LAST_DAY = pd.Timestamp("2025-09-30", tz="UTC")
OOS_FROM = pd.Timestamp("2019-01-01", tz="UTC")         # priors use 2019-2025 trades only
PRIOR_MEAN_FACTOR = 0.5
PRIOR_WEIGHT_CAP = 50.0
PRIOR_WEIGHT_PER_TRADE = 0.01                           # weight = min(50, n / 100)
# wave 2 lane W2d (goldbot.research.arm_rules_clock_box): WFRI, KA15/XC15, the H-80 box family
CLOCK_BOX_RULES = ("friday_long", "clock_anchor", "clock_anchor_control", "box_next")
# H-81 scalp-volume families Z1-Z10 and their controls (goldbot.research.arm_rules_scalp)
SCALP_RULES = ("tick_surge", "run_fade", "round_break", "round_reject", "extreme_break", "nr4_break",
               "halfhour_persist", "absorb_fade", "htf_reclaim", "three_horizon", "scalp_control")
SPEC_RULE = "spec_rule"
Timeframe = Literal["1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w"]   # 1d/1w: engine/long_bars.py (WS-4)
RULES = ("random_bracket", "session_vwap_fade", "opening_range_break", "sweep_absorb", "box_break_close",
         "ema_pullback", "tsmom", "specialist", *CLOCK_BOX_RULES, "blocked",
         # wave 2 (ARM-SPEC section 8)
         "squeeze_release", "donchian_break", "low30_touch", "low30_control", "pdc_break", "ob_retest",
         # G-1 (prereg-2026-10-26-time-structure.md section 3, G1A/G1C): frozen in the spec with status blocked until
         # its generator lands in arm_rules.RULE_FUNCS (engine lane E2); a blocked arm never runs
         "level_break",
         # wave 2 lane W2a (H-70 F1 / F-2)
         "hurst_band_break", "hurst_band_break_control", "htf_stretch_break", "htf_stretch_break_control",
         *SCALP_RULES,
         # ADR 0058 phase 4: a discovered StrategySpec run by the one reviewed interpreter (`arm_rules_spec`); its rows
         # live in config/spec_arms.yaml and load on demo accounts only (`load_arms(live_class=True)` refuses them)
         SPEC_RULE,
         # growth sprint 2026-11-01 (goldbot.research.arm_rules_growth): GS1 and its random-entry control GS1C
         "session_range_break", "session_range_control",
         # the red-box week (owner directive 2026-11-15, prereg-amendment-2026-11-15-redbox-week.md): RB* and their
         # replay-only controls RBC* (goldbot.research.arm_rules_redbox)
         "redbox_break", "redbox_control",
         # discovered arms on demo (prereg-amendment-2026-11-18-discovered-arms.md section 4): a learning spec_rule
         # arm's dedicated replay-only control (`arm_rules_spec.spec_control`), demo only like SPEC_RULE
         "spec_control",
         # GD-1 A1 on demo (prereg-amendment-2026-11-20-gd1-asia-learning.md): GD1D/GD1P and their replay-only
         # controls GD1CD/GD1CP (goldbot.research.arm_rules_clock_hold)
         "clock_hold", "clock_hold_control",
         # box-learn-v1 demo take-all (prereg-2026-12-15-box-learn-v1.md A4, ADR 0125 round DR): BXL* and their
         # replay-only random-ladder twins BXLC* (goldbot.research.arm_rules_box_level)
         "box_level_break", "box_level_control")
SPEC_RULES = (SPEC_RULE, "spec_control")    # the rules `load_arms(live_class=True)` refuses (ADR 0058)

# Research-director ruling 2026-11-13 (docs/research/ruling-2026-11-13-gold-only.md; live fills n 5,333: non-gold
# n 1,131 at -GBP 262, -0.21 R a trade; gold n 4,202 at +GBP 5, 93% of them on 1m/5m). Item 1, the `retired_rule` of
# every non-gold arm and control: "stop NEW entries on every non-gold demo arm and non-gold control"
GOLD_ONLY_RULE = ("research-director ruling 2026-11-13, gold-only demo (docs/research/ruling-2026-11-13-gold-only.md): "
                  "non-gold fills n 1,131 at -GBP 262, -0.21 R a trade")
# Item 2: "No NEW 1m gold arms ... existing running 1m arms keep running to their reads." The 1m rows of the spec on
# 2026-11-13 (retired rows included: a row is never removed, so it must keep loading). A new 1m arm loads only once a
# dated ruling adds its id here (`load_arms` refuses it otherwise), so a generator or a hand edit cannot add one
ONE_MINUTE_ALLOWED = frozenset((
    "S0 S0R S5A S5B Z1P Z2P Z8P Z4P Z4D VS0 VS5A VS5B WKS0 LCZ4D LCS5A LCS5B LCZ1P LCZ2P LCZ4P "
    "S0-XAGUSD S0-XPTUSD S0-XAUEUR S0-XAUAUD S0-US500 S0-USTEC S0-DE40 S0-UK100 S0-JP225 S0-EURUSD S0-USDJPY "
    "S0-GBPUSD S0-AUDUSD S0-USDCAD S0-USDCHF S0-NZDUSD S0-XTIUSD S0-XBRUSD S0-XNGUSD S0-UST10Y S0-BUND10Y S0-COPPER "
    "S0-WHEAT S0-SOYBEAN S0-SUGAR S0-COFFEE S0-GBPJPY S0-EURGBP S0-EURJPY S0-AUDJPY S0-EURAUD S0-GBPAUD S0-BTCUSD "
    "S0-XAUJPY S0-USINDEX S0-US30").split())
# Item 3: "The A2 'fewer than 1 fill a session day' readability retirement must not apply to arms with timeframe >= 1h
# (they are read on history + the 2018-25 confirm window)". A2 (prereg-amendment-2026-10-30-kill-rules.md) is applied
# by hand as a `retired_rule` naming A2 (A2_RULE: the token A2 anywhere, any case, not A25 or XA2); from the ruling's
# day such a row on 1h+ is refused (`ruling_1113_refusals`). The A2 retirements recorded before it stand ("a retired
# unit keeps its K, its registry row and its arm id")
A2_RULE = re.compile(r"(?<![A-Za-z0-9])A2(?![A-Za-z0-9])", re.IGNORECASE)
A2_SLOW_EXEMPT_FROM = "2026-11-13"
A2_SLOW_TIMEFRAMES = frozenset(("1h", "4h", "1d", "1w"))


# ---------------------------------------------------------------- holdout guard
def assert_block_allowed(start: pd.Timestamp, end: pd.Timestamp) -> None:
    if end >= HOLDOUT_FROM or start >= HOLDOUT_FROM:
        raise ValueError(f"block {start.date()}..{end.date()} reaches the holdout (from {HOLDOUT_FROM.date()})")
    if start > end:
        raise ValueError("block starts after it ends")


def cut_at_holdout(frame: pd.DataFrame, col: str = "ts_utc") -> pd.DataFrame:
    """Rows strictly before the holdout, unit-safe (pandas s/ms/us/ns)."""
    return frame.loc[np.asarray(utc_index(frame[col]) < HOLDOUT_FROM)].reset_index(drop=True)


def assert_no_holdout_rows(frame: pd.DataFrame, col: str = "ts_utc") -> None:
    if len(frame) and utc_index(frame[col]).max() >= HOLDOUT_FROM:
        raise AssertionError(f"holdout rows present in {col} (>= {HOLDOUT_FROM.date()})")


def blocks() -> list[tuple[str, str]]:
    """Two-year blocks 2015-01-01 .. 2025-09-30 (the last is the 9 months left before the holdout)."""
    out = []
    for y in range(2015, 2026, 2):
        end = min(pd.Timestamp(f"{y + 1}-12-31", tz="UTC"), LAST_DAY)
        out.append((f"{y}-01-01", str(end.date())))
    return out


def parse_block(text: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    try:
        a, b = text.split(":")
        start, end = pd.Timestamp(a, tz="UTC"), pd.Timestamp(b, tz="UTC")
    except ValueError as e:
        raise ValueError(f"block must be <start>:<end> (YYYY-MM-DD), got {text!r}") from e
    assert_block_allowed(start, end)
    return start, end


# ---------------------------------------------------------------- the frozen cost model
class ArmCosts(FrozenRecord):
    """cost-model-1m-2026-10-25.md, conservative case: p90 spread both legs + slippage upper CI + commission = $0.23 per
    oz round trip (the bars are priced at mid, so the spread is inside it, never charged twice). The stop-exit overshoot
    ($0.70 mean, n = 14, unverified: S0R measures it) is reported both ways."""
    round_trip_usd: float = Field(ge=0)
    overshoot_scenarios_usd: tuple[float, ...]
    # the spread part of `round_trip_usd` (the cost model's p90 spread, both legs; arm_costs.yaml: "p90 spread both legs
    # 0.12"): a read that charges a measured spread instead (KA15 stratum T, arms 8.13 condition 2) adds what the
    # measured spread exceeds it by, so it never charges less than the frozen round trip
    spread_both_legs_usd: float = Field(0.12, ge=0)
    # the measured cost of record by broker x session (config/cost_of_record.yaml); None = the frozen model only
    of_record: CostOfRecord | None = None
    # v3 (ADR 0084): the fill-to-research-bar cost by broker x session x exit (config/cost_of_record_v3.yaml), charged
    # only to a screen that pins its version; None = not loaded
    fill_to_bar: FillToBarTable | None = None

    def check_pin(self, version: str) -> None:
        """A screen's pinned cost version is loaded (v2 `of_record` or v3 `fill_to_bar`), else it stops before any bar
        is read."""
        have = [t.version for t in (self.of_record, self.fill_to_bar) if t is not None]
        if version not in have:
            raise ValueError(f"cost of record version {version!r} is not loaded (have {have})")

    def _is_v3(self, version: str) -> bool:
        return self.fill_to_bar is not None and self.fill_to_bar.version == version

    def fill_to_bar_charge_usd(self, broker: str, session: str, exit_kind: str, *, with_stress: bool = True) -> float:
        """v3: what one round trip ending in `exit_kind` (stop | target | time) costs a screen on `broker` in `session`:
        the cell's charged upper bound (a session or exit the table does not split reads the broker's pooled cell), plus
        the 0.70 stress on a stop exit while the broker's demo stops fill at the stop price (ADR 0043, 0064 point 3)."""
        t = self.fill_to_bar
        if t is None:
            raise ValueError("no fill-to-bar cost of record (v3) loaded")
        cells = t.cells.get(broker)
        if cells is None:              # ADR 0043 broker amendment: another broker's measurements are never used
            raise KeyError(f"no cost of record for broker {broker!r} (has {sorted(t.cells)})")
        if session != ALL_SESSIONS and session not in SESSION_NAMES:
            raise ValueError(f"unknown session {session!r}: one of {(*SESSION_NAMES, ALL_SESSIONS)}")
        if exit_kind not in FTB_EXIT_NAMES:
            raise ValueError(f"unknown exit {exit_kind!r}: one of {FTB_EXIT_NAMES}")
        cell = cells.get(session, {}).get(exit_kind) or cells[ALL_SESSIONS][exit_kind]
        stress = OVERSHOOT_STRESS_USD if with_stress and exit_kind == "stop" and not t.stops_trusted.get(broker, False) \
            else 0.0
        return cell.charged_usd + stress

    def stop_cost_r(self, broker: str, stop_usd: float) -> float:
        """v3: the dearest session's charged stop-exit round trip as a share of a `stop_usd` stop (R)."""
        return max(self.fill_to_bar_charge_usd(broker, s, "stop") for s in (*SESSION_NAMES, ALL_SESSIONS)) / stop_usd

    def cost_dominates(self, broker: str, timeframe: str, stop_usd: float) -> bool:
        """v3 geometry flag (ADR 0084 point 4): a decision timeframe of 15m or faster whose stop pays more than
        COST_DOMINATES_R of R per stop exit. A pre-registration that trips it must say why its gross covers the cost."""
        from goldbot.config import tf_seconds
        return tf_seconds(timeframe) <= SHORT_TF_SECONDS and self.stop_cost_r(broker, stop_usd) > COST_DOMINATES_R

    def _v3_charges(self, broker: str, labels: list[str], exits: np.ndarray | None,
                    with_stress: bool = True) -> tuple[np.ndarray, np.ndarray]:
        def charge(s: str, ex: str) -> float:
            if s == "":                # outside every session: the broker's dearest session for that exit
                return max(self.fill_to_bar_charge_usd(broker, x, ex, with_stress=with_stress) for x in SESSION_NAMES)
            return self.fill_to_bar_charge_usd(broker, s, ex, with_stress=with_stress)
        if exits is not None:
            kinds = [x if x in ("stop", "target") else "time" for x in (str(e) for e in np.asarray(exits))]
            rt = np.array([charge(s, k) for s, k in zip(labels, kinds, strict=True)], dtype=float)
            return rt, np.zeros(len(rt))
        non_stop = np.array([max(charge(s, "target"), charge(s, "time")) for s in labels], dtype=float)
        stop = np.array([charge(s, "stop") for s in labels], dtype=float)
        return non_stop, np.maximum(0.0, stop - non_stop)

    def _cell(self, broker: str, session: str) -> CostOfRecordCell | None:
        if self.of_record is None:
            return None
        cells = self.of_record.cells.get(broker)
        if cells is None:              # ADR 0043 broker amendment: another broker's measurements are never used
            raise KeyError(f"no cost of record for broker {broker!r} (has {sorted(self.of_record.cells)})")
        if session != ALL_SESSIONS and session not in SESSION_NAMES:   # quant review #238: never a silent pooled read
            raise ValueError(f"unknown session {session!r}: one of {(*SESSION_NAMES, ALL_SESSIONS)}")
        if session not in cells:       # quant ruling 1 (2026-12-02): never the pooled cell in place of a missing one
            raise ValueError(f"no cell {broker}/{session} on {self.of_record.version}: unpriceable, exclude the session")
        return cells[session]

    def _priceable_sessions(self, broker: str) -> list[str]:
        """The broker's session cells that exist and are not sparse: what "" (outside every session) is charged on."""
        if self.of_record is None:
            return []
        cells = self.of_record.cells.get(broker)
        if cells is None:
            raise KeyError(f"no cost of record for broker {broker!r} (has {sorted(self.of_record.cells)})")
        got = [s for s in SESSION_NAMES if s in cells and not cells[s].sparse]
        if not got:
            raise ValueError(f"no priceable session cell of {broker} on {self.of_record.version}: unpriceable")
        return got

    def require_version(self, version: str) -> CostOfRecord:
        """The cost of record a pre-registration pinned (ADR: cost-of-record version pinning): the loaded table must be
        exactly that version, else the screen stops before it prices anything."""
        if self._is_v3(version):
            raise ValueError(f"{version!r} is the fill-to-bar cost of record (v3): price it through screen_charges, "
                             f"never as a v2 cell table")
        if self.of_record is None:
            raise ValueError(f"no cost of record loaded; the pre-registration pins version {version!r}")
        if self.of_record.version != version:
            raise ValueError(f"cost of record version {self.of_record.version!r} is not the pinned {version!r}")
        return self.of_record

    def overshoot_charge_usd(self, broker: str, session: str) -> float:
        """The stop-exit overshoot a NEW pre-registration charges (quant ruling on #238, binding): a trusted cell's
        clustered upper 90% bound, floored at OVERSHOOT_FLOOR_USD; an untrusted cell (Vantage demo fills stops at the
        stop price) or no table charges the OVERSHOOT_STRESS_USD stress until its exit legs are recorded (ADR 0043)."""
        if session == "" and self.of_record is not None:     # outside every session: the dearest priceable one
            return max(self.overshoot_charge_usd(broker, s) for s in self._priceable_sessions(broker))
        cell = self._cell(broker, session)
        if cell is None or not cell.overshoot_trusted:
            return OVERSHOOT_STRESS_USD
        return max(OVERSHOOT_FLOOR_USD, cell.overshoot_ci90[1])

    def screen_charges(self, broker: str, sessions: np.ndarray, version: str,
                       exits: np.ndarray | None = None, *, with_stress: bool = True) -> tuple[np.ndarray, np.ndarray]:
        """Per trade (its entry's session label; "" = outside every session, charged the broker's dearest cell): the
        round trip and the stop-exit overshoot a new pre-registration's screen charges, after pinning `version`.
        A v3 pin charges by exit type: with `exits` (the research barrier per trade) the whole cost is in the round trip
        and the overshoot is 0; without, the dearer of target and time is the round trip and a stop exit is topped up to
        the stop cell. A v2 pin ignores `exits`."""
        if self._is_v3(version):
            return self._v3_charges(broker, [str(x) for x in np.asarray(sessions)], exits, with_stress)
        self.require_version(version)
        labels = [str(x) for x in np.asarray(sessions)]
        # priced per label present only (quant ruling 1): a missing or sparse session nobody trades in never stops it
        rt = {x: self.charged_round_trip_usd(broker, x) for x in dict.fromkeys(labels)}
        os_ = {x: self.overshoot_charge_usd(broker, x) for x in dict.fromkeys(labels)}
        return (np.array([rt[x] for x in labels], dtype=float), np.array([os_[x] for x in labels], dtype=float))

    def charged_round_trip_usd(self, broker: str, session: str) -> float:
        """The round trip a screen charges per oz on `broker` in `session` (a session the table does not split reads
        the broker's pooled cell): the measured round trip's upper 90% bound, never below the frozen `round_trip_usd`
        (the frozen model is itself the conservative case, so like is charged for like). The frozen figure alone
        without a table. Quant F2 (2026-12-02): a `sparse` cell is unpriceable and raises (exclude the session); ""
        (outside every session) charges the dearest non-sparse session cell."""
        if session == "":
            if self.of_record is None:
                return self.round_trip_usd
            return max(self.charged_round_trip_usd(broker, s) for s in self._priceable_sessions(broker))
        cell = self._cell(broker, session)
        if cell is None:
            return self.round_trip_usd
        if cell.sparse:
            version = self.of_record.version if self.of_record is not None else "?"
            raise ValueError(f"cell {broker}/{session} is sparse on {version}: unpriceable, exclude the session")
        return max(self.round_trip_usd, cell.round_trip_ci90[1])

    def overshoot_of_record_usd(self, broker: str, session: str) -> float | None:
        """The measured stop-exit overshoot's upper 90% bound, charged on stop exits only; None without a table or
        when the cell's overshoot is not trusted (Vantage demo fills stops at the stop price): the caller keeps the
        frozen `overshoot_scenarios_usd`."""
        cell = self._cell(broker, session)
        if cell is None or not cell.overshoot_trusted:
            return None
        return max(0.0, cell.overshoot_ci90[1])


ALL_SESSIONS = "all"
SESSION_NAMES: tuple[str, ...] = tuple(DEFAULT_SESSIONS.sessions_local)
OVERSHOOT_FLOOR_USD = 0.12        # quant ruling on #238: the least a new ICM pre-registration charges per stop exit
OVERSHOOT_STRESS_USD = 0.70       # the 10-25 scenario: a reported stress line, and Vantage's charge until exit legs exist
FTB_EXIT_NAMES: tuple[str, ...] = ("stop", "target", "time")
# ADR 0084 point 4: our own history gross at 1m-15m sits within about +/-0.03 R (why-strategies-fail-2026-11-15
# section 2), so a stop exit that pays more than 0.05 R is a geometry no measured edge here has covered
COST_DOMINATES_R = 0.05
SHORT_TF_SECONDS = 15 * 60
FILL_TO_BAR_FILE = "cost_of_record_v3.yaml"   # the v3 table, a sibling of the cost model (load_costs)


class ScreenPin(FrozenRecord):
    """What a new pre-registration fixes for its screen's costs: the broker it is priced for and the cost of record
    version it was written against (registry rows keep the frozen 0.23 and [0, 0.70])."""
    broker: str = Field(min_length=1)
    cost_version: str = Field(min_length=1)


def screen_net_r(move_usd: np.ndarray, risk_usd: np.ndarray, stop_exit: np.ndarray, costs: ArmCosts, *, broker: str,
                 sessions: np.ndarray, version: str, extra_usd: np.ndarray | float = 0.0,
                 overshoot_usd: float | None = None, exits: np.ndarray | None = None) -> np.ndarray:
    """Net R at the pinned cost of record: the move less the session's charged round trip, less the ruling's overshoot
    on a stop exit (`overshoot_usd` replaces it for the stress line; on a v1 pin never below the cell's own charge, quant
    M2 2026-12-27), less `extra_usd`, over the stop distance. `exits`
    (the research barrier per trade) prices a v3 pin by exit type."""
    # a v3 stress line is the cell WITHOUT its built-in stop stress + `overshoot_usd`: 0.70 is added once, never twice
    rt, os_ = costs.screen_charges(broker, sessions, version, exits, with_stress=overshoot_usd is None)
    if overshoot_usd is not None:
        stress = np.full(len(rt), float(overshoot_usd))
        # a v3 pin's `os_` is the stop's top-up over the other exits, not a charge to compare the stress with
        os_ = stress if costs._is_v3(version) else np.maximum(stress, os_)
    pnl = np.asarray(move_usd, dtype=float) - rt - os_ * np.asarray(stop_exit, dtype=float)
    return (pnl - np.asarray(extra_usd, dtype=float)) / np.asarray(risk_usd, dtype=float)
_ROUND_TRIP_TOL = 0.003           # the table's figures are rounded to 1e-3: four parts, each half a unit at most


class CostOfRecordCell(FrozenRecord):
    """One broker x session cell of the cost of record, USD per oz (= per 0.01 lot), adverse positive; ci90 = the
    5th-95th percentile of the bootstrapped mean. round_trip = spread + max(0, entry slip) + max(0, exit slip) +
    commission (pooled means, floored after pooling); overshoot = past the server stop on stop exits only."""
    n_fills: int = Field(gt=0)
    n_minutes: int = Field(0, ge=0)            # distinct send minutes: the bootstrap's clusters (0 = an i.i.d. table)
    spread_usd: float = Field(ge=0)
    spread_p90_usd: float = Field(ge=0)
    spread_ci90: tuple[float, float]
    entry_slip_usd: float
    entry_slip_ci90: tuple[float, float]
    n_exit_legs: int = Field(ge=0)
    exit_slip_usd: float
    exit_slip_ci90: tuple[float, float]
    exit_slip_source: Literal["strategy_exit_legs", "scheduled_probes", "none"]
    commission_usd: float = Field(ge=0)
    round_trip_usd: float = Field(ge=0)
    round_trip_ci90: tuple[float, float]
    n_stop_exits: int = Field(ge=0)
    n_moved_stop_exits: int = Field(0, ge=0)   # stop exits at a moved (break-even, trailed) stop: not in the overshoot
    overshoot_usd: float
    overshoot_ci90: tuple[float, float]
    overshoot_trusted: bool
    # quant F2 (2026-12-02): < 30 fills or < 5 opportunity days; unpriceable (ArmCosts raises). Older tables: False
    sparse: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> "CostOfRecordCell":
        for name in ("spread_ci90", "entry_slip_ci90", "exit_slip_ci90", "round_trip_ci90", "overshoot_ci90"):
            lo, hi = getattr(self, name)
            if lo > hi:
                raise ValueError(f"{name} is inverted: [{lo}, {hi}]")
        parts = self.spread_usd + max(0.0, self.entry_slip_usd) + max(0.0, self.exit_slip_usd) + self.commission_usd
        if abs(parts - self.round_trip_usd) > _ROUND_TRIP_TOL:
            raise ValueError(f"round_trip_usd {self.round_trip_usd} is not its parts ({parts:.4f})")
        return self


class CostOfRecord(FrozenRecord):
    """The measured cost table every research screen reads (docs/research/cost-of-record-2026-10-31.md): broker ->
    session (asia, london, newyork and the pooled `all`) -> cell, with the version a qualification cites."""
    version: str = Field(min_length=1)
    window_utc: tuple[str, str]
    source: str
    interval: str = "iid bootstrap"
    cells: dict[str, dict[str, CostOfRecordCell]]

    @model_validator(mode="after")
    def _pooled_cell(self) -> "CostOfRecord":
        for broker, cells in self.cells.items():
            if ALL_SESSIONS not in cells:
                raise ValueError(f"broker {broker!r} has no pooled {ALL_SESSIONS!r} cell")
        return self


class FillToBarCell(FrozenRecord):
    """One broker x session x exit cell of the v3 cost of record (ADR 0084), USD per oz, adverse positive: replay gross
    on the research bars less the broker's net (swap left to the screen), target favourable slippage floored at 0;
    every replayed fill in its research barrier's cell; ci95 = mean +/- t(G-1) x the wider of the CR1 / CR2
    day-clustered standard errors, over all those fills and (ci95_matched) over the ones whose broker exit agreed;
    charged = max(commission, both upper bounds): a favourable disagreement is never credited, an adverse one always
    charged (a sparse cell: at least the broker's pooled cell of the exit). For a v3 pin it replaces ADR 0064's 0.23
    and $0.12 floors (ADR 0084 point 2)."""
    n_fills: int = Field(gt=0)
    n_days: int = Field(ge=0)
    n_probes: int = Field(0, ge=0)
    n_unmatched: int = Field(0, ge=0)          # priced here; the broker exited by another barrier
    mean_usd: float
    raw_mean_usd: float                        # before the target-slippage floor
    ci95: tuple[float, float]
    mean_matched_usd: float | None = None
    ci95_matched: tuple[float, float] | None = None
    commission_usd: float = Field(ge=0)
    charged_usd: float = Field(ge=0)
    sparse: bool

    @model_validator(mode="after")
    def _consistent(self) -> "FillToBarCell":
        floor = self.commission_usd
        for name in ("ci95", "ci95_matched"):
            iv = getattr(self, name)
            if iv is None:
                continue
            if iv[0] > iv[1]:
                raise ValueError(f"{name} is inverted: [{iv[0]}, {iv[1]}]")
            floor = max(floor, iv[1])
        if self.charged_usd < floor - _ROUND_TRIP_TOL:
            raise ValueError(f"charged_usd {self.charged_usd} is below its upper bounds / commission ({floor:.4f})")
        return self


class ParityCheck(FrozenRecord):
    """The builder's reproduction of the parity table's random-control cell (matched barrier, swap included)."""
    n_fills: int = Field(gt=0)
    n_days: int = Field(ge=0)
    mean_usd: float
    ci95: tuple[float, float]


class FillToBarGeometry(FrozenRecord):
    atr14_median_usd: dict[str, float]         # the window's median ATR14 at 1m / 5m / 15m (mid bars)


class FillToBarTable(FrozenRecord):
    """The v3 cost of record (config/cost_of_record_v3.yaml, ADR 0084): broker -> session (asia, london, newyork, all)
    -> exit (stop, target, time, all) -> cell, with the version a pre-registration pins."""
    version: str = Field(min_length=1)
    basis: Literal["fill_to_research_bar"]
    window_utc: tuple[str, str]
    source: str
    research_bars: str = ""
    interval: str
    target_slippage: str = ""
    stops_trusted: dict[str, bool]
    checks: dict[str, ParityCheck] = Field(default_factory=dict)
    geometry: FillToBarGeometry
    cells: dict[str, dict[str, dict[str, FillToBarCell]]]

    @model_validator(mode="after")
    def _pooled_cells(self) -> "FillToBarTable":
        for broker, sessions in self.cells.items():
            pooled = sessions.get(ALL_SESSIONS, {})
            missing = [x for x in (*FTB_EXIT_NAMES, ALL_SESSIONS) if x not in pooled]
            if missing:
                raise ValueError(f"broker {broker!r} has no pooled {ALL_SESSIONS!r} cell for {missing}")
            if broker not in self.stops_trusted:
                raise ValueError(f"broker {broker!r} has no stops_trusted flag")
        return self


ArmCosts.model_rebuild()          # `of_record` / `fill_to_bar` name tables defined after it


def load_costs(path: Path, *, version: str | None = None) -> ArmCosts:
    """The cost model at `path` with the tables it names (v1 `cost_of_record`, v3 `fill_to_bar_cost` or the sibling
    FILL_TO_BAR_FILE). `version` (a pre-registration's pin; finding COST-OF-RECORD-STALE, backlog 294): the published
    table of that version in the cost model's folder (`cost_versions.published`) replaces the default of its basis,
    so a line pinned to an older version keeps it and a new one reads its own; an unpublished version raises before
    any bar is read. None: the defaults, unchanged."""
    costs = _load_costs(Path(path))
    if version is None or version in (getattr(costs.of_record, "version", None),
                                      getattr(costs.fill_to_bar, "version", None)):
        return costs
    from goldbot.research import cost_versions
    got = cost_versions.published(Path(path).parent).get(version)
    if got is None:
        raise ValueError(f"cost of record version {version!r} is not published in {Path(path).parent}")
    table = yaml.safe_load(got.path.read_text(encoding="utf-8"))
    if got.basis == "v3":
        swap: dict[str, Any] = {"fill_to_bar": load_record(FillToBarTable, table, source="cost_of_record_v3")}
    else:
        swap = {"of_record": load_record(CostOfRecord, table, source="cost_of_record")}
    return costs.model_copy(update=swap)


def _load_costs(path: Path) -> ArmCosts:
    raw = yaml.safe_load(Path(path).read_text())
    extra: dict[str, Any] = {"spread_both_legs_usd": float(raw["spread_both_legs_usd"])} \
        if "spread_both_legs_usd" in raw else {}
    if raw.get("cost_of_record"):     # a path relative to the cost model's own file
        table = yaml.safe_load((Path(path).parent / str(raw["cost_of_record"])).read_text())
        try:
            extra["of_record"] = load_record(CostOfRecord, table, source="cost_of_record")
        except ValidationError as e:
            raise ValueError(f"cost of record {raw['cost_of_record']}: {e}") from e
    # v3 (ADR 0084), beside the pinned v2 table: `fill_to_bar_cost` names it, else the sibling FILL_TO_BAR_FILE when the
    # cost model carries a v2 table. arm_costs.yaml itself is not edited: it is in the sprint3000 engine content hash,
    # and a change there would block windows of lines already running (no retro effect, ADR 0084 point 5)
    ftb = raw.get("fill_to_bar_cost") or (FILL_TO_BAR_FILE if raw.get("cost_of_record") else None)
    ftb_path = Path(path).parent / str(ftb) if ftb else None
    if ftb_path is not None and (raw.get("fill_to_bar_cost") or ftb_path.exists()):
        # a malformed v3 table never breaks a v2 screen: it is logged and left unloaded, so only a v3 pin stops
        # (check_pin refuses a version that is not loaded)
        try:
            extra["fill_to_bar"] = load_record(FillToBarTable, yaml.safe_load(ftb_path.read_text()),
                                               source="cost_of_record_v3")
        except (ValidationError, yaml.YAMLError, TypeError, ValueError, OSError) as e:
            log.warning("cost of record v3 %s not loaded (a v3 pin will be refused): %s", ftb, e)
    v2, v3 = extra.get("of_record"), extra.get("fill_to_bar")
    if v2 is not None and v3 is not None and v2.version == v3.version:   # a v2 pin is never priced on v3
        raise ValueError(f"cost of record v2 and v3 carry the same version {v2.version!r}")
    return ArmCosts(round_trip_usd=float(raw["round_trip_usd"]),
                    overshoot_scenarios_usd=tuple(float(x) for x in raw["overshoot_scenarios_usd"]), **extra)


def net_r(move_usd: np.ndarray, risk_usd: np.ndarray, stop_exit: np.ndarray, costs: ArmCosts,
          overshoot_usd: float, extra_usd: np.ndarray | float = 0.0) -> np.ndarray:
    """Net result in R: the signed move per oz (swap included) less the round trip, less `overshoot_usd` on a stop exit,
    less `extra_usd` (a measured spread above the frozen one), over the candidate's own stop distance."""
    pnl = np.asarray(move_usd, dtype=float) - costs.round_trip_usd - overshoot_usd * np.asarray(stop_exit, dtype=float)
    return (pnl - np.asarray(extra_usd, dtype=float)) / np.asarray(risk_usd, dtype=float)


# ---------------------------------------------------------------- qualification before demo
# Owner rule 2026-10-30 (ADR 0061): "every strategy should have been back tested and qualified before it is tested and
# learn from live trades that are taken on demo accounts". A strategy arm enters on demo only with a passing
# `qualification` on its own row; the random controls and the named cost arms are exempt by their explicit `role`.
_REFUSAL_LOGGED: set[tuple[str, str]] = set()      # (arm id, reason) already reported at INFO by this process
QUALIFY_RULE = "unqualified (owner rule 2026-10-30)"
COST_READ_DONE = "cost read complete, qualify first"
REPO_ROOT = Path(__file__).resolve().parents[2]           # a doc reference resolves inside this checkout only
# the trial registry (settings research.registry): a `registry:<config_hash>` reference must name one of its rows
REGISTRY_PATH = REPO_ROOT / "state" / "research_registry.jsonl"
EXEMPT_ROLES = ("control", "cost")
# ADR 0061 amendment 2026-11-01 (owner instruction 2026-11-01, growth sprint section 3: "`role: owner_experiment`, for
# GS1 only, with the expiry 2026-11-27 in code, journalled"): the (account, arm) pairs the owner exempts from the
# qualification rule, each with the last UTC day it may enter. Closed: the role on any other id is refused, the arm
# registered on any other account is refused at load (`ops.accounts.Account._owner_experiment_account`), and after the
# day the arm is refused like any unqualified strategy (re-read once a minute: `exploration.refresh_owner_experiments`)
OWNER_EXPERIMENTS: dict[tuple[str, str], str] = {("icm-demo", "GS1"): "2026-11-27"}
OWNER_EXPERIMENT_RULE = "owner experiment (owner instruction 2026-11-01, ADR 0061 amendment)"
# trading-safety M2 + quant ruling 2026-10-30: the cost role is closed to these arms, each naming its prereg cost read
# (prereg-2026-10-26-time-structure.md 2.2 / 3.2: "Signal-time cost read ... at >= 200 admissible F1A fills", ">= 100
# admissible G1A fills"); the exemption ends when that many admissible fills are counted (`engine.exploration`)
COST_ARMS: dict[str, tuple[str, int]] = {"F1A": ("O-11", 200), "G1A": ("O-12", 100)}
# each cost arm's paired control: no purpose once its arm stops ("F1C stops with F1A, G1C with G1A", prereg 2.2/3.2)
COST_CONTROLS: dict[str, str] = {"F1A": "F1C", "G1A": "G1C"}
# Amendment 2026-11-15: a control whose registered read counts stop exits (S0R, arms-2026-10-25.md section 4: "Read
# once at n = 100 stop exits"; "kept: S0R (overshoot read)", control-thinning amendment point 4). Exempt from control
# thinning (propensity 1) until the count is reached, then it stops itself (`engine.exploration.refresh_cost_reads`)
STOP_EXIT_READS: dict[str, tuple[str, int]] = {"S0R": ("arms-2026-10-25 section 4 resting-stop overshoot", 100)}
STOP_EXIT_READ_DONE = "stop-exit read complete (arms-2026-10-25.md section 4; amendment 2026-11-15)"
# a measured slippage cell rests on this many fills at least (prereg 2026-10-26 Costs: "per (session x exit type) cell
# with at least 30 fills")
MIN_COST_CELL_FILLS = 30
# ADR 0061 amendment 2026-11-02 (owner 2026-11-02: "fix the limits of our system to trade ... for the system to be not
# bound to test, learn and improve signals"; the owner answered YES to a demo "learning" class): `role: learning` enters
# on demo without a history qualification, inside its own block (`Learning`, `learning_refusal`): a K row of its own in
# the registry, a prereg doc, a matched random control, an end at most LEARNING_MAX_DAYS away and a loss cap. The engine
# retires it at LEARNING_READ_FILLS admissible fills, at its loss cap or past its end (`engine.exploration_learning`).
# Unqualified demo evidence: never a qualification, never in a family ranking
LEARNING_RULE = "learning class (owner 2026-11-02, ADR 0061 amendment)"
LEARNING_FAMILY = "learning_class"          # the registry family of a learning arm's K row
GEO_SPEC = "geo-v1"                         # config.spec of the geo-v1 K row (`geo_v1.SPEC_VERSION`)
LEARNING_MAX_DAYS = 45
LEARNING_READ_FILLS = 300
# a control row dedicated to learning arms names them: params.control "learning:<id>,<id>" (`dedicated_control_of`)
LEARNING_CONTROL_PREFIX = "learning:"
# what a matched control repeats exactly: the arm's fixed bracket (one stop form, the target in R, the hold in bars)
BRACKET_KEYS = ("stop_usd", "stop_atr", "target_r", "hold_bars")
# or, per candidate, the same bracket construction (`_per_trade_refusal`): its name and the params both must share
PER_TRADE_KEY = "per_trade_bracket"
PER_TRADE_SAME = ("hold_bars", "min_stop_usd", "max_stop_usd", "end_utc")
# box-learn-v1 A4: a bxl twin also copies the level-touch entry, the disaster multiple and the target construction.
# Matched on every per-trade pair (absent on both = equal), but kept out of PER_TRADE_SAME: that tuple is also the
# spec_rule learning params allow-list (`arm_rules_spec.LEARNING_KEYS`), which these keys must not widen
PER_TRADE_BXL_SAME = ("entry_mode", "entry_ttl_bars", "disaster_atr", "target")
REGISTRY_PREFIX = "registry:"
_REGISTRY_REF = re.compile(r"^registry:([A-Za-z0-9][A-Za-z0-9:_.#/-]{0,127})(?:@([0-9a-f]{40}))?$")
_WINDOW = re.compile(r"^(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$")
_PATH_MAX = 1024                                          # a longer doc reference is no repo path


class CostCell(FrozenRecord):
    """One slippage cell a qualification's costs rest on (`execution.costs.SlippageStat`, key `<session>:<order_type>`):
    its fill count, the measured mean, the prior and what the read charged, all USD per oz."""
    n: int = Field(ge=0)
    mean_usd: float
    prior_usd: float
    charged_usd: float
    from_prior: bool


class Qualification(FrozenRecord):
    """An arm's history qualification (ADR 0061): the screen read (2010-2017) and the confirm read (2018-2025-09), each
    a repo doc path (an `#anchor` allowed) or a trial-registry row (`registry:<config_hash>[@<evaluator commit>]`), the
    evaluator's verdict and the cost basis of the reads: the cost table version cited and every slippage cell used.
    Both reads are required: a screen alone is selection, not qualification."""
    screen: str = Field(min_length=1)
    screen_window: str
    confirm: str = Field(min_length=1)
    confirm_window: str
    verdict: str
    cost_basis: str
    cost_table: str = Field(min_length=1)
    cost_cells: dict[str, CostCell]


class Learning(FrozenRecord):
    """A learning arm's block (ADR 0061 amendment 2026-11-02), read leniently by `learning_refusal` (a malformed block
    refuses its arm, never the load): the prereg doc that lists it, its K row in the registry (`learning_k_id`), the
    matched control row it is read against, the most it may lose in all (account currency), its last UTC day and its
    registration day `since` (quant ruling 2026-11-02 (1): only fills sent on or after it count, in the 300 and the
    loss cap; an arm's earlier demo fills were taken under another rule)."""
    prereg: str = Field(min_length=1)
    k_id: str = Field(pattern=r"^[0-9a-f]{12}$")
    control: str = Field(min_length=1)
    loss_cap_gbp: float = Field(gt=0)
    until: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    since: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


def learning_arm_ids(path: Path | None = None) -> frozenset[str]:
    """The ids of the spec's `role: learning` rows (default config/exploration_arms.yaml), read from the rows alone (no
    registry, no stamp): what the reports keep in their own learning section, out of every family ranking."""
    raw = yaml.safe_load(Path(REPO_ROOT / "config" / "exploration_arms.yaml" if path is None else path).read_text())
    return frozenset(str(r["id"]) for r in (raw or {}).get("arms", []) if isinstance(r, dict)
                     and r.get("role") == "learning" and "id" in r)


def arm_instruments(path: Path | None = None) -> dict[str, str]:
    """Each spec row's instrument (`goldbot.instruments.arm_instrument`: its `params.instrument`, XAUUSD for a row
    without one), read from the rows alone like `learning_arm_ids`: what the exploration labeller replays a candidate
    on and what the learners read it as (never another instrument's bars, costs or evidence). Default: the ARM-SPEC
    (config/exploration_arms.yaml) and the discovered arms (config/spec_arms.yaml, when present); an ARM-SPEC row wins
    an id both name, as in the engine. An arm neither names is absent: the readers take it as NOT gold."""
    from goldbot.instruments import arm_instrument
    paths = [path] if path is not None else [REPO_ROOT / "config" / "spec_arms.yaml",
                                             REPO_ROOT / "config" / "exploration_arms.yaml"]
    out: dict[str, str] = {}
    for p in paths:
        if path is None and not Path(p).exists():
            continue
        raw = yaml.safe_load(Path(p).read_text())
        out |= {str(r["id"]): arm_instrument(r.get("params") or {}) for r in (raw or {}).get("arms", [])
                if isinstance(r, dict) and "id" in r}
    return out


def learning_k_config(arm_id: str, config_hash: str, prereg: str) -> dict[str, str]:
    """The config of a learning arm's (or its dedicated control's) K row: the arm, its frozen hash and its prereg."""
    return {"kind": LEARNING_FAMILY, "arm": arm_id, "arm_config_hash": config_hash, "prereg": prereg}


def learning_k_id(arm_id: str, config_hash: str, prereg: str) -> str:
    """The K row's registry config hash (`research.registry.config_hash` of `learning_k_config`): derived from the arm,
    so a `k_id` can only name this arm's own row (scripts/record_learning_k_rows.py writes it)."""
    from goldbot.research.registry import config_hash as registry_hash
    return registry_hash(learning_k_config(arm_id, config_hash, prereg))


def dedicated_control_of(arm: Arm) -> tuple[str, ...]:
    """The learning arms a control row is dedicated to (params.control "learning:<id>,<id>"), () for any other row."""
    named = arm.params.get("control") if arm.role == "control" else None
    if not isinstance(named, str) or not named.startswith(LEARNING_CONTROL_PREFIX):
        return ()
    return tuple(x.strip() for x in named.removeprefix(LEARNING_CONTROL_PREFIX).split(",") if x.strip())


def _bracket(arm: Arm) -> dict[str, float] | None:
    """The arm's fixed bracket from its params (exactly one stop form, target_r, hold_bars), None without one."""
    p = arm.params
    if ("stop_usd" in p) == ("stop_atr" in p) or "target_r" not in p or "hold_bars" not in p or "exit" in p:
        return None
    try:
        return {k: float(p[k]) for k in BRACKET_KEYS if k in p}
    except (TypeError, ValueError):
        return None


def control_match_refusal(arm: Arm, control: Arm) -> str | None:
    """Why `control` is not a matched control of `arm`, None when it is: a random control (`role` control) on the same
    timeframe with the same fixed bracket (stop, target, hold). An arm whose stop or target is not a fixed bracket on
    its row (a runner exit, a specialist's own stop, a VWAP target, a stop band) cannot be matched, except by the
    per-trade bracket rule (`_per_trade_refusal`)."""
    if PER_TRADE_KEY in arm.params or PER_TRADE_KEY in control.params:
        return _per_trade_refusal(arm, control)
    mine = _bracket(arm)
    if mine is None:
        return f"{arm.id} has no fixed bracket (stop_usd or stop_atr, target_r, hold_bars) to match a control on"
    if control.role != "control":
        return f"control {control.id} is not a control row (role {control.role})"
    if control.timeframe != arm.timeframe:
        return f"control {control.id} timeframe {control.timeframe} is not {arm.timeframe}"
    theirs = _bracket(control)
    if theirs is None:
        return f"control {control.id} has no fixed bracket"
    for key, what in (("stop_usd", "stop"), ("stop_atr", "stop"), ("target_r", "target"), ("hold_bars", "hold")):
        if (key in mine) != (key in theirs) or (key in mine and abs(theirs[key] - mine[key]) > 1e-9):
            return f"control {control.id} {what} ({key}) does not match {arm.id}'s"
    return None


def _per_trade_refusal(arm: Arm, control: Arm) -> str | None:
    """The per-trade bracket match (the KBL card's C10 ruling, adopted by prereg-amendment-2026-11-15-redbox-week.md
    rule 3): "the twin copies the arm's ... stop distance, target distance, hold" per candidate, so arm and control
    match when both name the same `per_trade_bracket` construction, the same timeframe and the same PER_TRADE_SAME
    params (hold, stop band, end) plus, on a bxl pair, PER_TRADE_BXL_SAME (entry, disaster multiple, target); the
    construction itself is one shared function (`arm_rules_redbox.events`)."""
    if control.role != "control":
        return f"control {control.id} is not a control row (role {control.role})"
    if control.timeframe != arm.timeframe:
        return f"control {control.id} timeframe {control.timeframe} is not {arm.timeframe}"
    for key in (PER_TRADE_KEY, *PER_TRADE_SAME, *PER_TRADE_BXL_SAME):
        if arm.params.get(key) != control.params.get(key):
            return f"control {control.id} {key} does not match {arm.id}'s per-trade bracket"
    return None


def learning_refusal(arm: Arm, root: Path | None = None, registry: Path | None = None,
                     now: pd.Timestamp | None = None) -> str | None:
    """Why a `role: learning` row may not enter, from the row alone (its control is judged against the control's row
    by `load_arms` and by the engine): a valid `learning` block and no qualification block; the prereg doc exists in
    the repo; the k_id is this arm's own K row (`learning_k_id`) and resolves in the registry (fail closed when the
    registry cannot be read); a `geo_policy` row also needs the card's geo-v1 K row in the registry (`_geo_unbooked`);
    `until` not past and at most LEARNING_MAX_DAYS away. Raises as `qualification_refusal` does."""
    root = REPO_ROOT if root is None else root
    registry = REGISTRY_PATH if registry is None else registry
    if arm.qualification is not None:
        return f"{LEARNING_RULE}: a learning row carries no qualification block"
    try:
        block = Learning.model_validate(arm.learning)
    except ValidationError as exc:
        return f"{LEARNING_RULE}: learning block invalid ({exc.error_count()} errors)"
    if block.prereg.startswith(REGISTRY_PREFIX) or not _ref_exists(block.prereg, root, None):
        return f"{LEARNING_RULE}: the prereg doc {block.prereg[:80]!r} does not exist"
    if block.k_id != learning_k_id(arm.id, arm_hash(arm), block.prereg):
        return f"{LEARNING_RULE}: k_id {block.k_id} is not {arm.id}'s own K row"
    hashes = _registry_hashes(registry)
    if hashes is None or block.k_id not in hashes:
        return f"{LEARNING_RULE}: k_id {block.k_id} does not resolve in the registry"
    if arm.geo_policy and _geo_unbooked(registry):
        # a GEO row's k_id names its 0-K NOT_TRIAL serving row (scripts/research/record_geo_rows.py); K is the card's
        # single geo-v1 trial row, so a serving row written before K is booked resolves nothing (RD review 2026-12-11)
        return f"{LEARNING_RULE}: no geo-v1 K row (a numbered trial with the card's spec_sha) in the registry"
    try:
        last, first = pd.Timestamp(block.until, tz="UTC"), pd.Timestamp(block.since, tz="UTC")
    except ValueError:
        return f"{LEARNING_RULE}: until {block.until!r} or since {block.since!r} invalid"
    today = (_now() if now is None else pd.Timestamp(now).tz_convert("UTC")).normalize()
    if today > last:
        return f"{LEARNING_RULE}: the learning run of {arm.id} ended after {block.until}"
    if last - today > pd.Timedelta(days=LEARNING_MAX_DAYS) or last - first > pd.Timedelta(days=LEARNING_MAX_DAYS):
        return f"{LEARNING_RULE}: until {block.until} is more than {LEARNING_MAX_DAYS} days away"
    if first > today or first > last:
        return f"{LEARNING_RULE}: the learning run of {arm.id} starts on {block.since}, not yet"
    return None


def _window(text: str) -> tuple[pd.Timestamp, pd.Timestamp] | None:
    m = _WINDOW.match(text)
    if m is None:
        return None
    try:
        start, end = pd.Timestamp(m.group(1), tz="UTC"), pd.Timestamp(m.group(2), tz="UTC")
    except ValueError:
        return None
    return (start, end) if start <= end else None


class RegistryTrial(NamedTuple):
    """One trial row of the registry: its number (not unique, a merge renumbers rows), its identity (ts, config_hash:
    `registry.row_ref`), whether it stands (no withdrawal takes it back, `_parse_registry_lines`) and what it records:
    its family, status, verdict ("absent" without one) and whether its results say it passed (`_records_pass`)."""
    number: int
    ts: str
    config_hash: str
    standing: bool
    family: str
    status: str
    passed: bool
    verdict: str


def _records_pass(results: Any) -> bool:
    """Whether a registry row's `results` record a pass: a `verdict`, when there is one, decides alone ("MEMBER-ONLY"
    is none, whatever `passed` says); without one `passed`, or the gates' `passed`, is True. Malformed is no pass."""
    if not isinstance(results, dict):
        return False
    if "verdict" in results:
        return str(results["verdict"]).strip().lower() == "pass"
    gates = results.get("gates")
    return results.get("passed") is True or (isinstance(gates, dict) and gates.get("passed") is True)


class _Facts(NamedTuple):
    """What one line of the registry records (`_line_facts`): whether it is damaged, the row it withdraws, its trial
    (standing until `_parse_registry_lines` says otherwise) and the pre-registration that ran it, its config hash,
    whether that is a learning K row's, and its geo-v1 spec_sha."""
    damaged: bool = False
    withdraws: tuple[str, str] | None = None
    trial: RegistryTrial | None = None
    link: tuple[str, str] | None = None
    config_hash: str | None = None
    learning: bool = False
    geo: str | None = None


_Parsed = tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[RegistryTrial], int | None]
TORN_REREADS, TORN_WAIT_S = 4, 0.05         # `_registry_rows`: re-reads of a last line still being appended
# (resolved path) -> ((st_ino, st_mtime_ns, st_size), parsed rows): one parse per file version
_Version = tuple[int, int, int]
_REGISTRY_CACHE: dict[str, tuple[_Version, _Parsed]] = {}
# (resolved path) -> what each line of the last parse records, by the line itself
_REGISTRY_FACTS: dict[str, dict[str, _Facts]] = {}
REREAD_AGAIN_S = 60.0       # a background read that failed is tried again on the same file version after this


class RegistryUnread(RuntimeError):
    """Inside `registry_from_memory`: the registry on disk is not the one last parsed, so nothing can be judged on it
    yet. A background read of it is running."""


class _Reread(NamedTuple):
    thread: threading.Thread
    version: _Version
    at: float


_REREADS: dict[str, _Reread] = {}
_REREAD_LOCK = threading.Lock()
_from_memory: ContextVar[bool] = ContextVar("registry_from_memory", default=False)


@contextmanager
def registry_from_memory() -> Iterator[None]:
    """The block (a trading pass; also a decorator) never parses or waits for the registry (trading-safety C-1,
    2026-12-24: 0.55 s a parse, 6.2 s for a torn file, on the tick thread). While the file is the version last parsed,
    every check here answers from memory; a file that changed raises RegistryUnread and is read by a background thread
    (`_reread`), so the next block has it. Never the last good parse of an older version: what changed may refuse. A
    file that is gone answers as ever (None: everything that needs it is refused). Holds for this thread only."""
    token = _from_memory.set(True)
    try:
        yield
    finally:
        _from_memory.reset(token)


def _reread(path: Path, key: str, version: _Version) -> None:
    """Read the registry on a background thread, one at a time per file; a version whose read failed again only after
    REREAD_AGAIN_S."""
    with _REREAD_LOCK:
        last = _REREADS.get(key)
        if last is not None and (last.thread.is_alive() or (last.version == version
                                                            and _monotonic() - last.at < REREAD_AGAIN_S)):
            return
        thread = threading.Thread(target=_registry_rows, args=(path,), name="registry-read", daemon=True)
        _REREADS[key] = _Reread(thread, version, _monotonic())
        thread.start()


def _registry_rows(path: Path) -> _Parsed | None:
    """(the config hashes of the registry's rows, those of its learning K rows, the spec_shas of its geo-v1 K rows,
    its trials, the number of its first line that is no row or None), None when the file is not there or cannot be read (a
    bad line is skipped: one row never hides the others; no evidence reference resolves over one, `_registry_damage`).

    `TrialRegistry._append` writes a row longer than its buffer in pieces, so a reader can meet a last line with no
    newline that is not whole yet: it is looked at again, TORN_REREADS times at most, and read again when the file
    moved; one that stays torn is a bad line. The file is parsed once, when that is settled.

    Parsed once per file version, keyed by (inode, mtime_ns, size): the health pass stamps ~1,100 arms and each read
    re-parsed the whole JSONL (~45 s of one core per pass, telegram CPU attribution 2026-11-10). An append, rewrite
    or atomic replace changes the key, so a changed registry is read again before it is answered from: here, or inside
    `registry_from_memory` by a background thread (RegistryUnread meanwhile).
    Only lines not read before are parsed (`_parse_registry_lines`): the background read shares the interpreter with
    the engine's tick, so an append takes a few hundredths of a second of it, not a whole parse."""
    try:
        if not path.is_file():
            return None
        key = str(path.resolve())
        version = _file_version(path)
        hit = _REGISTRY_CACHE.get(key)
        if hit is not None and hit[0] == version:
            return hit[1]
    except (OSError, ValueError):
        return None
    if _from_memory.get():
        _reread(path, key, version)
        raise RegistryUnread(f"{path.name} changed since it was last read; being read again")
    try:
        lines = path.read_text().split("\n")
        for _ in range(TORN_REREADS):
            if not _torn(lines[-1]):
                break
            _sleep(TORN_WAIT_S)
            if (moved := _file_version(path)) != version:
                version, lines = moved, path.read_text().split("\n")
        got, facts = _parse_registry_lines(lines, _REGISTRY_FACTS.get(key, {}))
    except (OSError, ValueError):
        return None
    _REGISTRY_FACTS[key] = facts
    _REGISTRY_CACHE[key] = (version, got)
    return got


def _file_version(path: Path) -> _Version:
    st = path.stat()
    return st.st_ino, st.st_mtime_ns, st.st_size


def _torn(last: str) -> bool:
    """Whether the file's last line, the one after its last newline (a whole file ends in an empty one), is no row."""
    if not last.strip():
        return False
    try:
        return not isinstance(json.loads(last), dict)
    except (ValueError, RecursionError):
        return True


def _row_ref(r: Any) -> tuple[str, str] | None:
    got = (r.get("ts"), r.get("config_hash")) if isinstance(r, dict) else (None, None)
    return (got[0], got[1]) if isinstance(got[0], str) and isinstance(got[1], str) else None


def _line_facts(line: str) -> _Facts:
    """What a non-blank line of the registry records."""
    from goldbot.research.registry import WITHDRAWN, is_trial
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        row = None
    if not isinstance(row, dict):
        return _Facts(damaged=True)
    withdraws = _row_ref(row.get("withdraws")) if row.get("status") == WITHDRAWN else None
    # a withdrawal that does not say which row: it withdraws something, and what is unknown: as an unreadable line
    damaged = row.get("status") == WITHDRAWN and withdraws is None
    numbered = is_trial(row) and isinstance(row.get("trial"), int) and not isinstance(row["trial"], bool)
    trial, link = None, None
    if numbered and (me := _row_ref(row)) is not None:
        results = row.get("results")
        verdict = str(results["verdict"])[:40] if isinstance(results, dict) and "verdict" in results else "absent"
        link = _row_ref(row.get("preregistration"))
        trial = RegistryTrial(number=row["trial"], ts=me[0], config_hash=me[1], standing=True,
                              family=str(row.get("family")), status=str(row.get("status")),
                              passed=_records_pass(results), verdict=verdict)
    if not isinstance(row.get("config_hash"), str):
        return _Facts(damaged, withdraws, trial, link)
    cfg = row.get("config")
    geo = (cfg["spec_sha"] if numbered and isinstance(cfg, dict) and cfg.get("spec") == GEO_SPEC
           and isinstance(cfg.get("spec_sha"), str) else None)
    return _Facts(damaged, withdraws, trial, link, row["config_hash"], row.get("family") == LEARNING_FAMILY, geo)


def _parse_registry_lines(lines: list[str], known: dict[str, _Facts]) -> tuple[_Parsed, dict[str, _Facts]]:
    """`_registry_rows` of the file's lines, and what each of them records: a line in `known` (the last parse's) is not
    parsed again. A trial does not stand when a withdrawal names it, or names the pre-registration it ran: `TrialRegistry.withdraw` only ever names a pre-registration, so its row alone never named
    a trial (trading-safety gap 2, 2026-12-15). A trial linked to no pre-registration does not stand either when a
    withdrawn pre-registration has its config: nothing shows it is another run (fail closed)."""
    facts: dict[str, _Facts] = {}
    rows: list[_Facts] = []
    damaged: int | None = None
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        f = facts[line] = known.get(line) or _line_facts(line)
        rows.append(f)
        if f.damaged:
            damaged = damaged or i
    withdrawn = {f.withdraws for f in rows if f.withdraws is not None}
    trials = [(f.trial, (f.trial.ts, f.trial.config_hash), f.link) for f in rows if f.trial is not None]
    hashes = {h for _, h in withdrawn - {me for _, me, _ in trials}}      # of withdrawn pre-registrations

    def judged(t: RegistryTrial, me: tuple[str, str], link: tuple[str, str] | None) -> RegistryTrial:
        stands = me not in withdrawn and (me[1] not in hashes if link is None else link not in withdrawn)
        return t if stands else t._replace(standing=False)
    return (frozenset(f.config_hash for f in rows if f.config_hash is not None),
            frozenset(f.config_hash for f in rows if f.config_hash is not None and f.learning),
            frozenset(f.geo for f in rows if f.geo is not None), frozenset(judged(*t) for t in trials), damaged), facts


def _registry_hashes(path: Path) -> frozenset[str] | None:
    """The config hashes of the registry's rows, None when the file is not there or cannot be read."""
    got = _registry_rows(path)
    return None if got is None else got[0]


def _registry_trials(path: Path) -> frozenset[RegistryTrial] | None:
    """The registry's trials (`registry.is_trial`: a look at the data), None when the file is not there or cannot be
    read."""
    got = _registry_rows(path)
    return None if got is None else got[3]


def _registry_damage(path: Path) -> int | None:
    """The number of the registry's first line that is no row, None when every line is one (or the file is unread)."""
    got = _registry_rows(path)
    return None if got is None else got[4]


# EVIDENCE-ONLY-ORDERS reference (quant C1 2026-12-15): what a pass is and where it is recorded. The first document
# in parentheses is the record (`evidence_reference`); text after it (a learning-class caveat) is allowed. No `..` in
# the path: the record stays under docs/research (security LOW 2026-12-15). The trial's `config_hash` is part of the
# reference (EVIDENCE-REF-BY-HASH): the number alone is not unique
EVIDENCE_REF = re.compile(r"^(history|confirm) pass: registry trial #(\d+), config_hash ([0-9a-f]{12}), .+? \((docs/research/(?:(?!\.\.)[^ )])+\.md)[^)]*\)")


# the status of a trial a pass may cite (quant ruling 2026-12-24): `evaluated` only. A `screened` row is the first stage
# of a search: its PASS is not corrected for the number of specs screened, and the cards that wrote them deploy nothing
# before a confirm (sprint3000 amendment W2; ADR 0061). An allow-list, so a learning, booked or discovery row, or a
# status added later, is no evidence until it is named here
EVIDENCE_STATUSES: dict[str, frozenset[str]] = {"history": frozenset({"evaluated"}),
                                                "confirm": frozenset({"evaluated"})}


def evidence_reference(text: str) -> tuple[str, int, str, str] | None:
    """(history|confirm, the registry trial number, its config_hash, the document recording the pass) of an
    `Arm.evidence` string, None when it is not a pass reference (a dated ruling is not one: quant C2 2026-12-15; nor is
    a trial number without its hash)."""
    m = EVIDENCE_REF.match(text.strip())
    return None if m is None else (m.group(1), int(m.group(2)), m.group(3), m.group(4))


def evidence_reference_refusal(text: str, root: Path | None = None, registry: Path | None = None) -> str | None:
    """Why an `Arm.evidence` string is no evidence of a pass, None when it is: a `evidence_reference`, its document in
    the repo at `root` and its trial a standing trial of the registry that records a pass (`_trial_refusal`; fail
    closed when the registry, or any line of it, cannot be read). `root` and `registry` default to
    this checkout and REGISTRY_PATH, read at the call. Never raises."""
    root = REPO_ROOT if root is None else root
    registry = REGISTRY_PATH if registry is None else registry
    ref = evidence_reference(text)
    if ref is None:
        return (f"evidence {text[:80]!r} is not a pass reference ('history|confirm pass: registry trial #N, "
                "config_hash <12 hex>, ... (docs/research/<doc>.md ...)'; a ruling is not a pass)")
    kind, trial, config_hash, doc = ref
    if not _ref_exists(doc, root, None):
        return f"evidence document {doc} is not in the repo"
    trials = _registry_trials(registry)
    if trials is None:
        return f"the registry cannot be read to resolve evidence trial #{trial} (fail closed)"
    if (line := _registry_damage(registry)) is not None:        # it may be the withdrawal of this trial
        return f"line {line} of the registry cannot be read: evidence trial #{trial} may be withdrawn there (fail closed)"
    return _trial_refusal(trials, kind, trial, config_hash)


def _trial_refusal(trials: Collection[RegistryTrial], kind: str, number: int, config_hash: str) -> str | None:
    """EVIDENCE-REF-BY-HASH: why (trial number, config_hash) names no standing trial that records a `kind` (history or
    confirm) pass, None when it does. "Trial numbers are not unique ...; registry identity is (ts, config_hash)": a
    trial of another config never answers for the number. The row with both is the one cited; when the number has
    drifted (a merge renumbers rows) the hash alone resolves it, if it names one trial only. Every row cited must record the pass (quant review 2026-12-24): not a
    learning K row, a status of EVIDENCE_STATUSES and results that say so."""
    of_hash = [t for t in trials if t.config_hash == config_hash]
    cited = [t for t in of_hash if t.number == number] or of_hash
    name = f"evidence trial #{number}, config_hash {config_hash},"
    if not cited:
        return f"{name} is no trial of the registry"
    if cited[0].number != number and len({t.ts for t in cited}) > 1:
        return f"{name} is ambiguous: no row has both and the hash is on {len({t.ts for t in cited})} trials (fail closed)"
    if not all(t.standing for t in cited):
        return f"{name} is withdrawn"
    for t in cited:
        if t.family == LEARNING_FAMILY or t.status not in EVIDENCE_STATUSES[kind] or not t.passed:
            return f"{name} is no recorded pass (family {t.family}, status {t.status}, verdict {t.verdict})"
    return None


# Research-director ruling 2026-12-16 (docs/research/ruling-2026-12-16-bxl-evidence.md, ADR 0125 section 7): the
# box-learn-v1 take-all data arms may send demo orders without a history or confirm pass, "for BXL15, BXL1H and BXL4H
# only, on icm-probe only. A booked K row is never written as a pass." Frozen id -> learning k_id: any change to a
# param moves the arm hash, then the k_id, and so voids the exemption. The BXLC* twins are not exempt (section 2.4).
# No real-money path reads this map (section 2.5): `data_arm_refusal` refuses every non-demo, non-probe account
EVIDENCE_EXEMPT_DATA_ARMS: dict[str, str] = {"BXL15": "df05891978ed", "BXL1H": "7173f6afb039", "BXL4H": "24847d07a488"}
EVIDENCE_EXEMPT_ACCOUNTS = frozenset({"icm-probe"})     # section 2.6; another account needs an amendment
DATA_ARM_PREREG = "docs/research/prereg-2026-12-15-box-learn-v1.md"
# section 3: the non-pass evidence form. EVIDENCE_REF never matches it; nothing reads it as qualification, ranking or
# promotion evidence
DATA_ARM_REF = re.compile(r"^data arm: learning K row ([0-9a-f]{12}), no history or confirm pass, never "
                          r"qualification \((docs/research/prereg-2026-12-15-box-learn-v1\.md)#a4;")
DATA_ARM_RULE = "data-arm exemption (ruling 2026-12-16)"
DataArmSource = Literal["spec", "discovered", "cohort", "hot_load"]


def data_arm_refusal(arm: Arm, *, account_id: str, demo: bool, probe_only: bool, live_class: bool,
                     max_loss: float | None, control: Arm | None, source: DataArmSource, root: Path | None = None,
                     registry: Path | None = None, now: pd.Timestamp | None = None) -> str | None:
    """Ruling 2026-12-16 section 2.3: None when the load may accept `arm` without a pass, else why not. "The load
    accepts a BXL row without a pass only when **every** one of the following holds. If any one fails, the row is
    demoted at load (entries refused, journalled, exits run)": the id in EVIDENCE_EXEMPT_DATA_ARMS with its frozen
    `learning.k_id`; `role: learning`, no `qualification`, not retired and `learning_refusal` None (the k_id a
    learning K row of the registry, fail closed; the date inside since..until); the evidence string of section 3 naming
    that k_id; `learning.control` configured on the same account (`control`) with `control_mode: replay_only` and
    `params.control == "learning:<arm id>"`; `learning.loss_cap_gbp` > 0 and the registration's `max_loss`; an
    EVIDENCE_EXEMPT_ACCOUNTS account that is `mode: demo` and `probe_only`, never a `live_class` load; loaded from config/exploration_arms.yaml (`source` "spec"),
    never through the arm registry hot-load, autodisc registration or the learning cohort. Never raises."""
    frozen = EVIDENCE_EXEMPT_DATA_ARMS.get(arm.id)
    if frozen is None:
        return f"{DATA_ARM_RULE}: {arm.id} is not an exempt data arm"
    if live_class or not demo or not probe_only:
        return f"{DATA_ARM_RULE}: {arm.id} is exempt on a demo probe_only account only (never real money)"
    if account_id not in EVIDENCE_EXEMPT_ACCOUNTS:
        return f"{DATA_ARM_RULE}: {arm.id} is exempt on {', '.join(sorted(EVIDENCE_EXEMPT_ACCOUNTS))} only, not {account_id}"
    if source != "spec":
        return f"{DATA_ARM_RULE}: {arm.id} loaded through {source}, not config/exploration_arms.yaml"
    if arm.role != "learning" or arm.qualification is not None or arm.retired:
        return f"{DATA_ARM_RULE}: {arm.id} must be a running learning row with no qualification block"
    try:
        block = Learning.model_validate(arm.learning)
    except ValidationError:
        return f"{DATA_ARM_RULE}: {arm.id}'s learning block is malformed"
    if block.k_id != frozen:
        return f"{DATA_ARM_RULE}: {arm.id}'s k_id {block.k_id} is not the frozen {frozen} (a param changed)"
    if (why := learning_refusal(arm, root, registry, now)) is not None:
        return f"{DATA_ARM_RULE}: {why}"
    if block.k_id not in _learning_hashes(REGISTRY_PATH if registry is None else registry):
        return f"{DATA_ARM_RULE}: k_id {block.k_id} is not a {LEARNING_FAMILY} K row of the registry (fail closed)"
    m = DATA_ARM_REF.match(arm.evidence.strip())
    if m is None or m.group(1) != block.k_id:
        return f"{DATA_ARM_RULE}: {arm.id}'s evidence is not the ruling's data-arm string for K row {block.k_id}"
    if (control is None or control.id != block.control or control.control_mode != "replay_only"
            or control.params.get("control") != f"{LEARNING_CONTROL_PREFIX}{arm.id}"):
        return (f"{DATA_ARM_RULE}: {arm.id}'s twin {block.control} is not configured on this account as its "
                "replay_only control")
    if not block.loss_cap_gbp > 0 or max_loss is None or not max_loss > 0:
        return f"{DATA_ARM_RULE}: {arm.id} needs its loss cap and the account's per-trade max_loss"
    return None


def _learning_hashes(path: Path) -> frozenset[str]:
    """The config hashes of the registry's learning K rows (family LEARNING_FAMILY); empty when unreadable."""
    got = _registry_rows(path)
    return frozenset() if got is None else got[1]


def _geo_k_shas(path: Path) -> frozenset[str]:
    """The spec_shas of the registry's geo-v1 K rows (numbered trials, config spec GEO_SPEC); empty when unreadable."""
    got = _registry_rows(path)
    return frozenset() if got is None else got[2]


def _geo_unbooked(registry: Path) -> bool:
    """No geo-v1 K row of the card's spec_sha in `registry` (fail closed: unreadable registry or code counts as none)."""
    try:
        return _geo_spec_sha() not in _geo_k_shas(registry)
    except RegistryUnread:
        raise
    except Exception:  # noqa: BLE001 - never raise into learning_refusal: an import or read failure refuses GEO rows only
        return True


@functools.cache
def _geo_spec_sha() -> str:
    """The card's spec_sha (`geo_v1.spec_sha(geo_v1.SPEC)`: the spec and the bytes of geo_v1.py and geo_labels.py),
    once per process: the code it hashes does not change under a running process."""
    from goldbot.research import geo_v1
    return geo_v1.spec_sha(geo_v1.SPEC)


def _ref_exists(ref: str, root: Path, registry: frozenset[str] | None) -> bool:
    """A doc reference: a file of the repo at `root` (the part before `#`), never a path that leaves it. A registry
    reference (trading-safety L3): a row of the registry file when it is there, else it must carry the evaluator's
    commit (`@<40 hex>`). Never raises: a NUL byte or an over-long path (ValueError, OSError) is a missing file."""
    try:
        m = _REGISTRY_REF.match(ref)
        if ref.startswith(REGISTRY_PREFIX):
            if m is None:
                return False
            return m.group(1) in registry if registry is not None else m.group(2) is not None
        rel = ref.split("#", 1)[0]
        if not rel or len(rel) > _PATH_MAX or "\x00" in rel or Path(rel).is_absolute():
            return False
        base = root.resolve()
        path = (base / rel).resolve()
        return path.is_relative_to(base) and path.is_file()
    except (OSError, ValueError):
        return False


def _cost_refusal(q: Qualification) -> str | None:
    """Quant ruling 2026-10-30: `cost_basis: measured` cites the cost table version, and every slippage cell it uses is
    measured (not at the prior) on at least MIN_COST_CELL_FILLS fills and priced at the worse of measured and prior.
    Until such cells exist no arm qualifies."""
    if q.cost_basis != "measured":
        return f"cost_basis {q.cost_basis!r} is not measured"
    if not q.cost_cells:
        return "no measured cost cell cited"
    for key, c in sorted(q.cost_cells.items()):
        if c.from_prior:
            return f"cost cell {key} is at the prior, not measured"
        if c.n < MIN_COST_CELL_FILLS:
            return f"cost cell {key} rests on {c.n} fills (< {MIN_COST_CELL_FILLS})"
        if c.charged_usd < max(c.mean_usd, c.prior_usd) - 1e-12:
            return f"cost cell {key} charged {c.charged_usd} below the worse of measured and prior"
    return None


def _now() -> pd.Timestamp:
    """The clock the owner-experiment expiry is read on (one seam, so a test can restart the engine after it)."""
    return pd.Timestamp.now(tz="UTC")


def owner_experiment_until(arm_id: str) -> str | None:
    """The last day of `arm_id`'s owner experiment (any account), None when it is none."""
    return next((day for (_, a), day in OWNER_EXPERIMENTS.items() if a == arm_id), None)


def owner_experiment_accounts(arm_id: str) -> frozenset[str]:
    """The accounts `arm_id` may run on as an owner experiment (empty: it is none)."""
    return frozenset(acc for acc, a in OWNER_EXPERIMENTS if a == arm_id)


def owner_experiment_refusal(arm: Arm, now: pd.Timestamp | None = None) -> str | None:
    """Why an `owner_experiment` arm may not enter at `now` (default: the clock), None while its exemption holds: the
    id must be one of OWNER_EXPERIMENTS and `now` on or before its last day (UTC)."""
    last = owner_experiment_until(arm.id)
    if last is None:
        return f"{QUALIFY_RULE}: the owner_experiment role is only for {sorted(a for _, a in OWNER_EXPERIMENTS)}"
    at = _now() if now is None else pd.Timestamp(now).tz_convert("UTC")
    if at.normalize() > pd.Timestamp(last, tz="UTC"):
        return f"{QUALIFY_RULE}: the owner experiment {arm.id} expired after {last}"
    return None


def qualification_refusal(arm: Arm, root: Path | None = None, registry: Path | None = None,
                          now: pd.Timestamp | None = None, *, live_class: bool = False) -> str | None:
    """Why `arm` may send no demo entry under the owner rule 2026-10-30, or None when it may. Exempt: `role` control
    (a random control: a random_bracket rule or a body naming its `control`), or `role` cost on a COST_ARMS id naming
    its own cost read (`cost_read`). Any other arm needs a `qualification` that validates, with verdict `pass`,
    measured costs (`_cost_refusal`), a screen window that ends before the confirm window starts, a confirm window that
    ends before the holdout (2025-10-01), and two distinct references that exist, neither a learning K row
    (unqualified demo evidence never qualifies). `role` learning: `learning_refusal` (ADR 0061 amendment
    2026-11-02). Never raises: a malformed record is a refusal (one bad row never stops the engine); only inside
    `registry_from_memory` (a trading pass) a registry not read yet is RegistryUnread, no verdict. `root` and
    `registry` default to this checkout and REGISTRY_PATH, read at the call."""
    root = REPO_ROOT if root is None else root
    registry = REGISTRY_PATH if registry is None else registry
    if arm.role == "control" and not (arm.rule == "random_bracket" or "control" in arm.params):
        return f"{QUALIFY_RULE}: role control on a body that is not a control (no random_bracket rule, no params.control)"
    named = arm.params.get("control") if arm.role == "control" else None
    if isinstance(named, str) and owner_experiment_until(named) is not None:
        # trading-safety review LOW 2: an owner experiment's control stops with it, at load too (a restart after the
        # expiry), never left trading alone
        stub = arm.model_copy(update={"id": named})
        if (why := owner_experiment_refusal(stub, now)) is not None:
            return f"{why}; its control {arm.id} stops with it"
    if arm.role == "cost":
        read = COST_ARMS.get(arm.id)
        if read is None:
            return f"{QUALIFY_RULE}: the cost role is only for {sorted(COST_ARMS)}"
        if arm.cost_read != read[0]:
            return f"{QUALIFY_RULE}: cost arm {arm.id} names cost read {arm.cost_read!r}, not {read[0]!r}"
        return None
    if arm.role in EXEMPT_ROLES:
        return None
    if arm.role == "owner_experiment":
        return owner_experiment_refusal(arm, now)
    if arm.role == "learning":
        return learning_refusal(arm, root, registry, now)
    if arm.learning is not None:
        return f"{QUALIFY_RULE}: a learning block on a {arm.role} row (only role learning carries one)"
    if arm.qualification is None:
        return f"{QUALIFY_RULE}: no qualification record (a screen and a confirm, both pass)"
    try:
        q = Qualification.model_validate(arm.qualification)
    except ValidationError as exc:
        return f"{QUALIFY_RULE}: qualification record invalid ({exc.error_count()} errors)"
    # trading-safety requirement 2026-11-18, item 4: forward demo evidence (`forward:`, ADR 0088's `adr0088:`) can
    # qualify an arm for demo at most. This refusal applies where an arm is loaded for a non-demo account
    # (`load_arms(live_class=True)`, research and CI). The engine never builds an exploration block for one: the real
    # barriers are `engine.exploration.Exploration.start` (demo probe_only only) and the RiskGate's exploration fence
    # (`exploration_not_demo`, `exploration_terminal_not_demo`), so no arm of any kind sends there
    from goldbot.research.registry import FORWARD_EVIDENCE_PREFIXES
    if live_class and (fwd := [r for r in (q.screen, q.confirm) if r.startswith(FORWARD_EVIDENCE_PREFIXES)]):
        return (f"{QUALIFY_RULE}: forward demo evidence ({fwd[0][:80]!r}) qualifies an arm on a demo account only, "
                "never on an account that is not demo")
    if q.verdict != "pass":
        return f"{QUALIFY_RULE}: verdict {q.verdict!r} is not pass"
    if (why := _cost_refusal(q)) is not None:
        return f"{QUALIFY_RULE}: {why}"
    screen, confirm = _window(q.screen_window), _window(q.confirm_window)
    if screen is None or confirm is None:
        return f"{QUALIFY_RULE}: a window is not YYYY-MM-DD..YYYY-MM-DD"
    if confirm[1] >= HOLDOUT_FROM:
        return f"{QUALIFY_RULE}: the confirm window reaches the holdout (from {HOLDOUT_FROM.date()})"
    if screen[1] >= confirm[0]:
        return f"{QUALIFY_RULE}: the screen window must end before the confirm window starts"
    if q.screen == q.confirm:
        return f"{QUALIFY_RULE}: screen and confirm are the same reference (two reads are required)"
    hashes = _registry_hashes(registry) if REGISTRY_PREFIX in q.screen + q.confirm else None
    for name, ref in (("screen", q.screen), ("confirm", q.confirm)):
        if not _ref_exists(ref, root, hashes):
            return f"{QUALIFY_RULE}: the {name} reference {ref[:80]!r} does not exist"
        if _ref_hash(ref) in _learning_hashes(registry):
            return f"{QUALIFY_RULE}: the {name} reference {ref[:80]!r} is a learning K row (never a qualification)"
    return None


def _ref_hash(ref: str) -> str | None:
    """The config hash a `registry:` reference names, None for a doc reference."""
    m = _REGISTRY_REF.match(ref)
    return m.group(1) if m is not None else None


def stamp_qualification(arm: Arm, root: Path | None = None, registry: Path | None = None, *,
                        live_class: bool = False, now: pd.Timestamp | None = None) -> Arm:
    """`arm` with `entry_refused` set from `qualification_refusal` (a value written on the row is overwritten)."""
    return arm.model_copy(update={"entry_refused": qualification_refusal(arm, root, registry, now,
                                                                         live_class=live_class) or ""})


# ---------------------------------------------------------------- arms
class Arm(FrozenRecord):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    rule: str
    timeframe: Timeframe
    params: dict[str, Any] = Field(default_factory=dict)
    max_open: int = Field(1, ge=1)
    status: Literal["run", "blocked"] = "run"
    note: str = ""
    # ADR 0043 broker amendment (2026-10-26): "an arm on a second broker is a new hypothesis: a distinct arm id". A
    # broker twin copies `twin_of`'s rule body (rule, timeframe, params, max_open; checked at load) under its own id
    # and hash, and has no history run of its own (`runnable_ids`): its broker starts from the flat prior
    twin_of: str | None = None
    # a forward-only arm has no history run (`runnable_ids`), only live fills from a flat prior: the time-structure
    # arms ("they are not run on history (no H-60 look; flat priors)", arms-2026-10-25.md 7a), KA "forward-only: no
    # confirmation credit" (8.8) and H-80's box family, whose 2018+ half is its evaluator's single confirmation read.
    # A run policy, like status: not in the hash
    forward_only: bool = False
    # A retirement from demo trading recorded on the arm's own row, as the daily review records a stop in aux.db
    # `exploration_arm_status` (day, rule): "A retired unit keeps its K, its registry row and its arm id (never
    # reused)" (prereg-amendment-2026-10-30-kill-rules.md A2). The engine sends no new entry of it on any account and
    # keeps it configured, so an open position keeps every exit (`goldbot.engine.exploration.spec_retired`). Run
    # policy, like status: not in the hash, so the frozen body and its id stay as they were
    retired_day: str | None = None
    retired_rule: str = ""
    # Owner rule 2026-10-30 (ADR 0061): `role` control (a random control) or cost (a cost arm) is exempt; a strategy
    # needs `qualification` (`Qualification`, read leniently by `qualification_refusal`: a malformed record refuses the
    # arm, never the load). `entry_refused` is the loader's verdict (`load_arms` stamps it, overwriting the row): an
    # arm with one stays configured, so an open position keeps every exit, and sends no new entry. Run policy, like
    # a retirement: not in the hash
    # `owner_experiment`: exempt until its day in OWNER_EXPERIMENTS (ADR 0061 amendment 2026-11-01), that list only
    # `learning`: the demo learning class (ADR 0061 amendment 2026-11-02), unqualified inside its `learning` block
    # (`Learning`, read leniently by `learning_refusal`): run policy, not in the hash
    role: Literal["strategy", "control", "cost", "owner_experiment", "learning"] = "strategy"
    qualification: Any = None
    learning: Any = None
    # a cost arm's prereg cost read (COST_ARMS: F1A O-11, G1A O-12). A row field, not `params`: params are hashed, and
    # naming the read is run policy on a frozen body (trading-safety M2 asked for params.cost_read; the hash forbids it)
    cost_read: str = ""
    # Amendment 2026-11-15 (docs/research/prereg-amendment-2026-11-15-replay-only-controls.md): "an unpaired gold
    # random control is replay_only": its candidates are recorded and labelled (exploration_obs + the r2 replay) and no
    # order is ever sent (`engine.exploration._send` refuses it before any check). Gold controls only. Run policy, like
    # a retirement: not in the hash. `broker` (the default) sends through the RiskGate as before.
    # Amendment 2026-11-24 (docs/research/prereg-amendment-2026-11-24-replay-only-retired-arms.md): "a retired or
    # no-evidence gold arm of any role may record replay_only": a retired row with it keeps its retirement (no entry
    # on any account) and its rule runs again, every candidate recorded taken 0 and blocked replay_only, never sent
    control_mode: Literal["broker", "replay_only"] = "broker"
    # dp-v1 (prereg-2026-11-29-deep-policy.md section 7, TS LOW-5, G7): an `<ARM>DP` row, the arm's frozen rule body
    # whose entries and size the deep policy decides (goldbot/engine/exit_policy.py), "with `role: learning`, and not a
    # cohort member", so the learning loss cap (realised loss + open risk + this trade) counts every fill. Refused at
    # load on any other role or an id without the DP suffix. Run policy, like the role: not in the hash. False on every
    # row until a DP arm is registered (none in this release)
    deep_policy: bool = False
    # rl-v1 card section 7 (trading-safety HIGH-1 on #554/#577): "`base_arm` is an explicit field on every <ARM>DP and
    # <ARM>RL row, never parsed from the id; the base row is <ARM> (gated by sr-v4) or <ARM>V4 where one exists". The
    # candidate's family (goldbot/engine/exit_policy.py `base_of`): one order per (account, base_arm, decision close,
    # side) among the base row and its lower senders. Required on a DP or RL row, refused on any other. Run policy,
    # like deep_policy: not in the hash
    base_arm: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    # rl-v1 (prereg-2026-11-30-rl-v1.md section 7, 7a R11): an `<ARM>RL` row, the base arm's frozen rule body whose
    # entries and size the account's rl-v1 variant decides (goldbot/engine/rl_serve.py). "Every `<ARM>RL` row carries
    # `rl_policy: true` and `base_arm: <ARM>`, `adds: 0`, `role: learning`, `learning.loss_cap_gbp: 130.0` per
    # (account, arm). It is never a cohort member, never in `growth_arms`, never gated by `shadow_scoring.gate`, and
    # has no runner trail. Load refuses any other configuration." The row-level half is here; adds, the cohort and
    # growth sizing are the account's (engine/exploration.py `config_for`, `Arm`, `ExplorationConfig`). Run policy,
    # like deep_policy: not in the hash
    rl_policy: bool = False
    # geo-v1 (architecture 2026-12-11 section 1, slice S3): an `<ARM>GEO` row, the base arm's frozen rule body whose
    # exit template, skip and size-down geo-v1 decides (goldbot/engine/geo_serve.py), the fourth sender of its family
    # after base, DP and RL. role: learning (the loss cap counts every fill), `base_arm` named, no runner trail (one
    # stop-mover per ticket: `geo-v1`), adds 0 (the engine's Arm). Run policy, like deep_policy: not in the hash
    geo_policy: bool = False
    # EVIDENCE-ONLY-ORDERS (owner 2026-11-22: "No broker fill from any arm without a history or confirm pass, nor from
    # any random control"), enforced at load by EVIDENCE-AT-LOAD (`engine.exploration.evidence_refusal`): a row that
    # may send and has no `qualification` names its history or confirm pass here, by registry trial and the document
    # recording it (EVIDENCE_REF, `evidence_reference_refusal`; quant C1-C2 2026-12-15). Not a pydantic validator: a
    # bad string hand-edited on a host demotes the row at load (exits run) rather than failing the row, which with no
    # last good row would stop the engine; CI holds the real rows to the pattern. Run policy: not in the hash
    evidence: str = ""
    entry_refused: str = ""
    config_hash: str | None = None

    @property
    def retired(self) -> bool:
        return self.retired_day is not None

    @property
    def policy_row(self) -> bool:
        """A DP, RL or GEO row: a lower sender deciding on its base arm's candidates, never model-gated by sr-v2."""
        return self.deep_policy or self.rl_policy or self.geo_policy

    @property
    def family(self) -> str:
        """The arm's family: its rule, or for a `specialist` arm the specialist it runs (box_break, session_open, ...),
        the name its exploration rows carry and every view reads it under."""
        return family_of(self.rule, self.params)

    @model_validator(mode="after")
    def _consistent(self) -> Arm:
        if self.rule not in RULES:
            raise ValueError(f"{self.id}: unknown rule {self.rule!r}; known: {RULES}")
        if self.retired_day is not None and not _DAY.match(self.retired_day):
            raise ValueError(f"{self.id}: retired_day {self.retired_day!r} is not YYYY-MM-DD")
        if (self.retired_day is None) != (not self.retired_rule):
            raise ValueError(f"{self.id}: a retirement names both its retired_day and its retired_rule (the rule that "
                             "retired it), or neither")
        if self.control_mode == "replay_only" and self.timeframe in ("1d", "1w"):
            # trading-safety L2 (amendment 2026-11-24): long_bars stamps a 1d/1w decision after its close
            raise ValueError(f"{self.id}: control_mode replay_only is refused on a 1d/1w arm")
        if self.control_mode == "replay_only" and self.params.get("instrument", "XAUUSD") != "XAUUSD":
            raise ValueError(f"{self.id}: control_mode replay_only is for gold controls only (the r2 replay is gold's)")
        if self.status == "blocked" and not self.note:
            raise ValueError(f"{self.id}: a blocked arm needs a note saying what unblocks it")
        if self.deep_policy + self.rl_policy + self.geo_policy > 1:
            raise ValueError(f"{self.id}: one row is a DP, an RL or a GEO row, never both (rl-v1 card 7: one sender "
                             "per rank)")
        if self.deep_policy and self.role != "learning":
            raise ValueError(f"{self.id}: a deep_policy arm is role: learning (dp-v1 G7), never {self.role}")
        if self.deep_policy and not self.id.endswith("DP"):
            raise ValueError(f"{self.id}: a deep_policy arm's id is <ARM>DP (dp-v1 section 7)")
        if self.deep_policy and not self.base_arm:
            raise ValueError(f"{self.id}: a deep_policy arm names its base_arm (the <ARM> or <ARM>V4 row it decides "
                             "after; rl-v1 card 7: never parsed from the id)")
        if self.rl_policy:
            self._rl_row()
        if self.geo_policy:
            self._geo_row()
        if self.base_arm is not None and (self.base_arm == self.id or not self.policy_row):
            raise ValueError(f"{self.id}: base_arm {self.base_arm!r} is a DP, RL or GEO row's base, another arm's id")
        if "window_utc" in self.params and "window_local" in self.params:
            raise ValueError(f"{self.id}: an arm has one decision window, window_utc or window_local, not both")
        try:
            local_window(self.params)
            if self.rule == "specialist":
                # arms expansion 2026-10-26: an unknown or blocked family, preset, timeframe or config is refused at load
                from goldbot.research.arm_rules_specialist import build_specialist
                build_specialist(self)
            if self.rule in ("squeeze_release", "donchian_break", "low30_touch", "low30_control"):
                # ARM-SPEC 8 (wave 2): a timeframe the spec does not declare or a hold other than the frozen one
                from goldbot.research.arm_rules_channels import check_arm
                check_arm(self)
            if self.rule in CLOCK_BOX_RULES:
                from goldbot.research.arm_rules_clock_box import check
                check(self)
            if self.rule in SCALP_RULES:
                from goldbot.research.arm_rules_scalp import check as check_scalp
                check_scalp(self)
            if self.rule in ("session_range_break", "session_range_control"):
                from goldbot.research.arm_rules_growth import check as check_growth
                check_growth(self)
            if self.rule in ("redbox_break", "redbox_control"):
                from goldbot.research.arm_rules_redbox import check as check_redbox
                check_redbox(self)
            if self.rule in ("clock_hold", "clock_hold_control"):
                from goldbot.research.arm_rules_clock_hold import check as check_clock_hold
                check_clock_hold(self)
            if self.rule in ("box_level_break", "box_level_control"):
                from goldbot.research.arm_rules_box_level import check as check_box_level
                check_box_level(self)
            if self.rule == SPEC_RULE:
                # ADR 0058 phase 4: a spec the engine cannot run exactly as its research read is refused at load
                from goldbot.research.arm_rules_spec import check as check_spec
                check_spec(self)
            if self.rule == "spec_control":
                from goldbot.research.arm_rules_spec import check_control
                check_control(self)
        except ValueError as exc:
            raise ValueError(f"{self.id}: {exc}") from exc
        return self


    def _rl_row(self) -> None:
        """rl-v1 card section 7 / 7a R11: the row-level RL_ROW refusals (module field comment)."""
        if not self.id.endswith("RL"):
            raise ValueError(f"{self.id}: an rl_policy arm's id is <ARM>RL (rl-v1 section 7)")
        if self.role != "learning":
            raise ValueError(f"{self.id}: an rl_policy arm is role: learning (rl-v1 7a R7), never {self.role}")
        if not self.base_arm:
            raise ValueError(f"{self.id}: an rl_policy arm names its base_arm (rl-v1 card 7: never parsed from the id)")
        cap = self.learning.get("loss_cap_gbp") if isinstance(self.learning, dict) else None
        if not isinstance(cap, (int, float)) or abs(float(cap) - RL_LOSS_CAP_GBP) > 1e-9:
            raise ValueError(f"{self.id}: an rl_policy arm's learning.loss_cap_gbp is {RL_LOSS_CAP_GBP} (rl-v1 RL_ROW)")
        from goldbot.research.arm_rules_clock_box import is_runner
        if is_runner(self):
            raise ValueError(f"{self.id}: an rl_policy arm has no runner trail (rl-v1 card 7: template 0 only)")

    def _geo_row(self) -> None:
        """geo-v1 (`geo_policy` field comment): the row-level refusals of an `<ARM>GEO` row."""
        if not self.id.endswith("GEO"):
            raise ValueError(f"{self.id}: a geo_policy arm's id is <ARM>GEO (geo-v1 section 1)")
        if self.role != "learning":
            raise ValueError(f"{self.id}: a geo_policy arm is role: learning (geo-v1 section 1), never {self.role}")
        if not self.base_arm:
            raise ValueError(f"{self.id}: a geo_policy arm names its base_arm (rl-v1 card 7: never parsed from the id)")
        from goldbot.research.arm_rules_clock_box import is_runner
        if is_runner(self):
            raise ValueError(f"{self.id}: a geo_policy arm has no runner trail (one stop-mover per ticket: geo-v1)")


RL_LOSS_CAP_GBP = 130.0          # rl-v1 card section 11 RL_ROW: learning.loss_cap_gbp per (account, arm)


def family_of(rule: str, params: dict[str, Any]) -> str:
    """An arm's family from its rule and params: the rule, or for a `specialist` arm the specialist it runs."""
    spec = params.get("specialist") if rule == "specialist" else None
    return spec if isinstance(spec, str) and spec else rule


_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def local_window(params: dict[str, Any]) -> SessionWindow | None:
    """The arm's `window_local` as a session window on city clocks, None without one. Spec form:
    `{"from": [zone, "HH:MM"], "to": [zone, "HH:MM"]}`, e.g. London open to the New York cash close
    `{"from": ["Europe/London", "08:00"], "to": ["America/New_York", "16:00"]}`. ARM-SPEC: "Clock times are UTC unless a
    local session clock is named"; a named clock is converted per date (`SessionWindow`, playbook D-1), so the window
    follows each city's own DST switch, the UK/US gap weeks included. A window that is not a positive span shorter
    than a day on every date of a year (both DST regimes) is refused at load."""
    spec = params.get("window_local")
    if spec is None:
        return None
    if not isinstance(spec, dict) or set(spec) != {"from", "to"}:
        raise ValueError(f"window_local needs exactly from and to, each [zone, HH:MM]; got {spec!r}")
    ends: list[tuple[str, time]] = []
    for key in ("from", "to"):
        end = spec[key]
        if not isinstance(end, list | tuple) or len(end) != 2:
            raise ValueError(f"window_local {key}: {end!r} is not [zone, HH:MM]")
        zone, hhmm = end
        try:
            ZoneInfo(str(zone))
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"window_local {key}: unknown time zone {zone!r}") from exc
        if not isinstance(hhmm, str) or not _HHMM.match(hhmm):
            raise ValueError(f"window_local {key}: {hhmm!r} is not HH:MM")
        ends.append((str(zone), time(int(hhmm[:2]), int(hhmm[3:]))))
    w = SessionWindow(open_tz=ends[0][0], open=ends[0][1], close_tz=ends[1][0], close=ends[1][1])
    w.bounds_ns(np.arange(20454, 20454 + 366, dtype=np.int64))      # every date of 2026 (both regimes, 4 switches)
    return w


def arm_hash(arm: Arm) -> str:
    """The arm's frozen configuration: sha256 over id, rule, timeframe, params, max_open (status, note,
    forward_only, a retirement, the role and the qualification are prose and run policy)."""
    body = {"id": arm.id, "rule": arm.rule, "timeframe": arm.timeframe, "params": arm.params, "max_open": arm.max_open}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:16]


def load_arms(path: Path, *, check_hash: bool = True, live_class: bool = False, root: Path | None = None,
              registry: Path | None = None, rejected: dict[str, str] | None = None,
              now: pd.Timestamp | None = None, row_errors: type[Exception] = ValueError) -> list[Arm]:
    """The arms of `path`, judged at `now` (default: the clock; a later day for `exploration_load.not_started`). With `check_hash` every arm must carry a `config_hash` equal to its own: an arm edited after
    it was frozen is refused (ARM-SPEC: an edit needs a written amendment and a new arm id; exception for the seven
    RBR* replay-only rows: docs/research/prereg-amendment-2026-12-01-rbr-end-utc-renewal.md renewed end_utc in place). With `live_class` (the
    arms are loaded for an account that is not demo) a `spec_rule` arm is refused: ADR 0058 "Demo arms are data rows
    run by one reviewed interpreter (`spec_rule`), loaded only on demo accounts".

    Owner rule 2026-10-30 (ADR 0061), first layer: every arm is stamped `entry_refused` from `qualification_refusal`
    (doc references resolved under `root`, registry references against `registry`) and each refusal is logged (INFO once per process, DEBUG after). The
    row is kept, never dropped: an arm no longer configured has its open positions closed at once, and the history
    matrix must still run an arm to qualify it.

    ADR 0061 amendment 2026-11-02, across rows (`learning_cross_refusals`): a learning arm whose control row is missing
    or not matched is refused; a control dedicated to learning arms is refused with them once none may enter; a
    qualification citing a learning arm's K row is refused.

    Research-director ruling 2026-11-13 (`ruling_1113_refusals`): a new 1m arm, or an A2 readability retirement of a
    1h+ arm dated from the ruling, fails the load with `check_hash` (research, CI, registration). Without it (the
    engine's path, `engine.exploration._hash_checked`) the row is stamped `entry_refused` and kept configured, as a
    hash mismatch is: one stray row never stops an engine or the exits of its open positions. A ruling-refused row is
    never a `rejected` (bad) row: it stays configured with entries refused, so it cannot refuse an engine start.

    With `rejected` (the engine, backlog 117: "a bad exploration arm row must not stop the engine"), a row that fails
    validation, shares its id with another row (neither runs) or names no original as its twin is left out, logged
    and named in `rejected` with the reason, instead of raising; every other row loads. Without it (research, CI) the
    first bad row raises as before. `row_errors` is what counts as a bad row: a ValueError, and for a running engine
    any Exception (a rule's check may raise a TypeError, which pydantic does not wrap; one row never stops the exits of
    the others). Elsewhere such an error is a defect of the code or the row and raises. The live-class `spec_rule` refusal and the hash check stay errors either way."""
    raw = safe_load_cached(path) or {}          # parsed once per file version (goldbot/config.py)
    rows = list(raw.get("arms") or [])
    if rejected is None:
        out = [stamp_qualification(Arm.model_validate(a), root, registry, live_class=live_class, now=now)
               for a in rows]
    else:
        out = []
        for i, row in enumerate(rows):
            try:
                arm = stamp_qualification(Arm.model_validate(row), root, registry, live_class=live_class, now=now)
                arm_hash(arm)                            # params no hash can be taken of are a bad row too
                out.append(arm)
            except row_errors as exc:                    # pydantic's ValidationError is a ValueError
                _reject(rejected, _row_name(row, i), path, exc)
        ids = [a.id for a in out]
        for dup_id in sorted({x for x in ids if ids.count(x) > 1}):
            _reject(rejected, dup_id, path, "another row has the same id (ambiguous: neither runs)")
        out = [a for a in out if a.id not in rejected]
        by_row = {a.id: a for a in out}
        for a in out:
            if why := _twin_problem(a, by_row):
                _reject(rejected, a.id, path, why)
        out = [a for a in out if a.id not in rejected]
    cross = learning_cross_refusals(out)
    out = [a.model_copy(update={"entry_refused": cross[a.id]}) if a.id in cross else a for a in out]
    if live_class and (spec := sorted(a.id for a in out if a.rule in SPEC_RULES)):
        raise ValueError(f"spec_rule arms {spec} load on demo accounts only (ADR 0058): refused for a live-class account")
    ids = [a.id for a in out]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise ValueError(f"duplicate arm ids: {dup}")
    by_id = {a.id: a for a in out}
    for a in out:
        if why := _twin_problem(a, by_id):
            raise ValueError(f"{a.id}: {why}")
    if refused := ruling_1113_refusals(out):
        if check_hash:
            raise ValueError("; ".join(refused.values()))
        out = [a.model_copy(update={"entry_refused": refused[a.id]}) if a.id in refused else a for a in out]
    if check_hash:
        for a in out:
            if a.config_hash != arm_hash(a):
                raise ValueError(f"{a.id}: config_hash {a.config_hash!r} does not match the arm (expected "
                                 f"{arm_hash(a)!r}); an arm is frozen, amend it under a new id")
    for a in out:
        if a.entry_refused and a.status == "run" and not a.retired:
            first = (a.id, a.entry_refused) not in _REFUSAL_LOGGED
            _REFUSAL_LOGGED.add((a.id, a.entry_refused))
            log.log(logging.INFO if first else logging.DEBUG, "arm %s refuses new demo entries: %s", a.id,
                    a.entry_refused)
    return out


def a2_readability_applies(arm: Arm) -> bool:
    """Whether A2 readability may retire `arm`: research-director ruling 2026-11-13, "must not apply to arms with
    timeframe >= 1h (they are read on history + the 2018-25 confirm window)"."""
    return arm.timeframe not in A2_SLOW_TIMEFRAMES


def ruling_1113_refusal(a: Arm) -> str | None:
    """Why the research-director ruling 2026-11-13 refuses row `a`, None when it does not: a 1m arm not on
    ONE_MINUTE_ALLOWED ("No NEW 1m gold arms"), or an A2 readability retirement dated on or after the ruling on a 1h+
    arm (`a2_readability_applies`)."""
    if a.timeframe == "1m" and a.id not in ONE_MINUTE_ALLOWED:
        return (f"{a.id}: no new 1m arm (research-director ruling 2026-11-13); a 1m arm loads only once a dated ruling "
                "adds its id to research.arms.ONE_MINUTE_ALLOWED")
    if A2_RULE.search(a.retired_rule) and str(a.retired_day) >= A2_SLOW_EXEMPT_FROM and not a2_readability_applies(a):
        return (f"{a.id}: A2 readability does not retire a {a.timeframe} arm from {A2_SLOW_EXEMPT_FROM} "
                "(research-director ruling 2026-11-13: 1h+ arms are read on history and the 2018-25 confirm window)")
    return None


def ruling_1113_refusals(rows: list[Arm]) -> dict[str, str]:
    """`ruling_1113_refusal` of every row it refuses, by id (`load_arms`: raised with the hash check, else stamped)."""
    return {a.id: why for a in rows if (why := ruling_1113_refusal(a)) is not None}


def _twin_problem(a: Arm, by_id: dict[str, Arm]) -> str | None:
    """Why `a`'s `twin_of` is refused, None when it has none or it holds: a twin copies an original of the same spec
    (itself no twin) and keeps its rule body."""
    if a.twin_of is None:
        return None
    twin = by_id.get(a.twin_of)
    if twin is None or twin.twin_of is not None:
        return f"twin_of {a.twin_of!r} names no arm of this spec (a twin copies an original)"
    if (a.rule, a.timeframe, a.params, a.max_open) != (twin.rule, twin.timeframe, twin.params, twin.max_open):
        return f"a broker twin keeps {twin.id}'s rule body (rule, timeframe, params, max_open)"
    return None


def _row_name(row: Any, i: int) -> str:
    """A spec row's id for a log line: its `id`, else its position (`row<i>`)."""
    return str(row["id"]) if isinstance(row, dict) and row.get("id") else f"row{i}"


def _reject(rejected: dict[str, str], name: str, path: Path, why: object) -> None:
    """Records a bad row of `path` as left out (`load_arms` with `rejected`), logged as an error."""
    log.error("arm row %s of %s left out: %s", name, path, why)
    rejected[name] = str(why)


def learning_cross_refusals(rows: list[Arm]) -> dict[str, str]:
    """The refusals that need more than one row (ADR 0061 amendment 2026-11-02), by arm id, for rows not refused yet:
    a learning arm whose `learning.control` names no matched control row (`control_match_refusal`, the control not
    blocked, and not retired unless it is an RL or GEO row's replay_only control: it records, never sends); a strategy whose
    qualification cites a learning arm's K row; and a dedicated control (`dedicated_control_of`) once every learning
    arm it serves is refused, retired or missing ("a control of a refused or killed learning arm is refused with it"; a
    shared pre-registered control keeps its own role)."""
    by_id = {a.id: a for a in rows}
    out: dict[str, str] = {}
    kids: set[str] = set()
    for a in rows:
        if a.role != "learning":
            continue
        try:
            block = Learning.model_validate(a.learning)
        except ValidationError:
            continue                                    # refused by its own row already
        kids.add(block.k_id)
        if a.entry_refused:
            continue
        ctl = by_id.get(block.control)
        if ctl is None:
            out[a.id] = f"{LEARNING_RULE}: control {block.control!r} names no row of the spec"
        elif (ctl.retired and not ((a.rl_policy or a.geo_policy) and ctl.role == "control"
                                   and ctl.control_mode == "replay_only")) or ctl.status != "run":
            # an RL or GEO row's replay-only control is retired for sending only: it records every candidate, the
            # matched null the row is read against (rl-v1 prereg amendment E4: RBRC15 "never reaches `_send`"; geo-v1
            # card section 7: LCZ9D, LCZ10D, LCZ5P, LCZ3D and RBRC15, research-director review 2026-12-11 item 1)
            out[a.id] = f"{LEARNING_RULE}: control {ctl.id} does not run (retired or blocked)"
        elif (why := control_match_refusal(a, ctl)) is not None:
            out[a.id] = f"{LEARNING_RULE}: {why}"
    for a in rows:
        if a.role != "strategy" or a.entry_refused or not isinstance(a.qualification, dict):
            continue
        for key in ("screen", "confirm"):
            ref = a.qualification.get(key)
            if isinstance(ref, str) and _ref_hash(ref) in kids:
                out[a.id] = f"{QUALIFY_RULE}: the {key} reference {ref[:80]!r} is a learning K row (never a qualification)"
    for a in rows:
        serves = dedicated_control_of(a)
        if not serves or a.entry_refused:
            continue
        live = [s for s in serves if s in by_id and by_id[s].role == "learning" and not by_id[s].retired
                and not by_id[s].entry_refused and s not in out]
        if not live:
            out[a.id] = f"{LEARNING_RULE}: the dedicated control of {', '.join(serves)} stops with them"
    return out


def runnable_ids(path: Path) -> list[str]:
    """The arms the historical matrix runs (H-60): every runnable arm but a broker twin, whose history is its
    original's (same rule body on the same bars) and whose broker takes no H-60 prior (ADR 0043 broker amendment),
    nor a forward-only arm (`Arm.forward_only`)."""
    return [a.id for a in load_arms(path) if a.status == "run" and a.twin_of is None and not a.forward_only]


# ---------------------------------------------------------------- send timing
SEND_DELAY_TFS = ("1m", "5m")
QUARTER_S = 900
SEND_DELAY_MIN_S, SEND_DELAY_STEP_S, SEND_DELAY_STEPS = 3.0, 0.5, 9      # 3.0, 3.5, ..., 7.0 s


def send_delay_s(arm_id: str, timeframe: str, close: pd.Timestamp) -> float:
    """Seconds after its decision close a 1m/5m arm's entry order is sent (ARM-SPEC section 0, dated note
    2026-10-27): on a quarter-hour close (:00/:15/:30/:45), which carries the 15m+ close work and sends, 3.0-7.0 s in
    0.5 s steps fixed by the arm id (a hash: no state, restart-safe, identical in history and live); otherwise and for
    15m+ arms 0. The decision stays on its bar; every delay is inside the 1m stale window (10 s) and the first minute
    after the close, so the history entry (the open of the minute holding close + delay) is still that minute's."""
    if timeframe not in SEND_DELAY_TFS or int(pd.Timestamp(close).timestamp()) % QUARTER_S:
        return 0.0
    h = int.from_bytes(hashlib.sha256(f"goldbot-send-delay|{arm_id}".encode()).digest()[:8], "big")
    return SEND_DELAY_MIN_S + SEND_DELAY_STEP_S * (h % SEND_DELAY_STEPS)


# ---------------------------------------------------------------- priors
def build_prior(trades: pd.DataFrame, column: str = "net_r") -> dict[str, float]:
    """Prior for one arm from its per-trade net R (`column`): OOS (2019-2025) trades only; mean x 0.5; weight
    min(50, n / 100) trades. `trades`: ts_utc (entry) and the R column."""
    ts = utc_index(trades["ts_utc"])
    oos = trades.loc[np.asarray(ts >= OOS_FROM), column].astype(float)
    n = int(len(oos))
    if n == 0:
        return {"n_oos": 0, "mean_r": 0.0, "weight": 0.0}
    return {"n_oos": n, "mean_r": float(PRIOR_MEAN_FACTOR * oos.mean()),
            "weight": float(min(PRIOR_WEIGHT_CAP, PRIOR_WEIGHT_PER_TRADE * n))}
