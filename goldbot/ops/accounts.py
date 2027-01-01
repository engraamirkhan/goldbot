"""Account registry + credential prompting.

* `config/accounts.yaml` holds everything except secrets and MT5 login numbers (the repo is public): a login lives in
  the keyring under `mt5-login-<account_id>`, next to the password `mt5-<account_id>`; a login left in the yaml is
  still read, but nothing writes one there. Two ENABLED accounts resolving to one (login, server) are refused at load
  (`shared_logins`; the login is compared in memory, never printed): one terminal would trade as two accounts.
* Secrets live in the OS keyring (macOS Keychain / Windows Credential Manager) via `keyring`, falling back
  to state/.secrets.json only when no keyring backend exists AND GOLDBOT_ALLOW_PLAINTEXT=1 (headless Linux CI; never
  on macOS/Windows). That file is plaintext, owner-only (0600, replaced atomically), not encrypted; an existing one is
  moved into the keyring on first read once a keyring works (`migrate` does it on demand).
* `get_credential()` asks the user when a secret is missing: on a terminal it prompts with getpass; when
  running headless it calls the registered `prompter` (the Telegram bot), which sends the request to the
  allow-listed owner and waits. The value is stored and never logged.
* Live accounts can only be enabled through `unlock_live()`, which requires the phase gate file to say
  the paper -> tiny-live gate has passed AND an explicit confirmation phrase.
* ADR 0063: an account of `kind: observe_only` is a real account the system only reads, through a terminal logged in
  with the MT5 INVESTOR (read-only) password. It is never enabled, never returned by `enabled_accounts`, never unlocked,
  and its MT5 server lives in the keyring (`mt5-server-<account_id>`) beside its login (`server: null` in the yaml).

CLI:
  python -m goldbot.ops.accounts list
  python -m goldbot.ops.accounts add icm-demo          # prompts for login + password, stores in keyring
  python -m goldbot.ops.accounts add vantage-live-obs  # observe_only: server, login and the INVESTOR password
  python -m goldbot.ops.accounts set smtp-password      # the SMTP (Gmail App) password for email sign-in links
  ... set <key> --stdin                                  # the value from a pipe (no prompt; never echoed)
  ... export <key> | ssh <host> goldbot accounts set <key> --stdin   # copy a secret; refuses a terminal stdout
  python -m goldbot.ops.accounts bridge-serve icm-demo # MT5 box: listen address + a new token (printed once)
  python -m goldbot.ops.accounts bridge-use icm-demo   # engine box: bridge URL + that token
  python -m goldbot.ops.accounts unlock-live icm-live  # refused unless the gate has passed
"""
from __future__ import annotations

import getpass
import hashlib
import json
import logging
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Iterator, Literal, Mapping

from pydantic import ConfigDict, Field, ValidationError, field_validator, model_validator

from goldbot.base import FrozenRecord, Record, write_private
from goldbot.config import ROOT, safe_load_cached
from goldbot.data.calendar import PauseWindow, WeekendWindow
from goldbot.data.timeutil import server_zone
from goldbot.risk.limits_profile import RiskOverrides
from goldbot.risk.pilot import PILOT_MAX_DAILY_LOSS, PilotRules

ACCOUNTS_FILE = ROOT / "config" / "accounts.yaml"
CANONICAL_SYMBOL = "XAUUSD"     # the weekday gold history's store symbol: an always-open account never uses it
ACCOUNT_ID_LOGIN = re.compile(r"\d{5,}")      # an account name with this could carry an MT5 login: refused at load
# BACKLOG 63: the account name starts every proposal id, which a Telegram Approve/Reject button carries with the card
# stamp in at most 64 bytes (goldbot.telegram.approvals.decision_callbacks); a longer name is refused at load
ACCOUNT_ID_MAX_BYTES = 24
PHASE_FILE = ROOT / "state" / "phase_state.json"
# ADR 0063: the password prompt of an observe_only account. It must name the investor password: the master password
# would let the terminal trade the owner's live account (the bridge then refuses to serve it, verify_terminal_account)
INVESTOR_PROMPT = "investor (read-only) password, not the master password"
# an engine file of an account accounts.yaml does not list is shown while written this recently (engines write at
# least every 15m bar close, and at every tick while trading): a newer engine than the brain's config is never hidden
UNLISTED_FRESH_S = 10 * 60
ENGINE_FILE_PREFIX = "engine_"                # state/engine_<account>.json (goldbot/engine/store.py writes it)
SERVICE = "goldbot"
log = logging.getLogger(__name__)

try:
    import keyring
except Exception:  # pragma: no cover
    keyring = None  # type: ignore[assignment]

_PLATFORM = sys.platform
# Opt-in for the plaintext fallback (state/.secrets.json): CI / headless Linux only, and only when no keyring backend
# exists. macOS and Windows never fall back (a missing keyring there is a broken install: fix it, do not write plaintext).
ALLOW_PLAINTEXT_ENV = "GOLDBOT_ALLOW_PLAINTEXT"


_HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


class ScheduledProbe(FrozenRecord):
    """The measured-cost protocol's M1 arm (docs/research/prereg-cost-measurement-2026-10.md, section 1): "0.01 lot at
    a fixed slot time; side = +1 on even slot index, -1 on odd ... market close after 30 s; server SL at $3 from fill
    (safety only)", one slot per 15m close (goldbot/engine/cost_probe.py `scheduled_step`). Off unless set; it needs the
    cost probe on (so a demo account), and it trades through the probes' RiskGate check like every probe."""
    enabled: bool = False
    # section 3: "a hold <= 60 s, closed by the engine": closed this many seconds after the fill on the host clock,
    # whether entries are halted or not (exits are never gated)
    hold_s: int = Field(30, ge=1, le=60)
    # section 3: "a stop of at most $3 from the fill", USD per oz; its loss at 0.01 lot stays within max_loss too
    stop_usd: float = Field(3.0, gt=0, le=3.0)
    # no slot in this window (HH:MM wall time in `blackout_tz`, start inclusive, end exclusive): the rollover, the
    # daily break (17:00-18:00 New York) and the reopen minute; nor after the Friday weekend cut (server time) or on
    # a UTC weekend day. In New York time so it moves with US DST (code review 2026-10-20: a fixed UTC window left
    # winter slots in the break and on the reopen)
    blackout: tuple[str, str] = ("16:45", "18:15")
    blackout_tz: str = "America/New_York"
    # prereg K10: scheduled probes' realised loss + open risk take at most this share of the day's probe budget
    budget_share: float = Field(0.5, gt=0, le=0.5)
    # one probe per this many minutes (cost of record 2026-10-31 section 6: "24 a day M1 (one per open hour)" on ICM):
    # 15 = every 15m close (the 2026-10-20 amendment); coarser picks one 15m close per window, rotating within it so
    # the prereg's side rule still alternates (cost_probe.scheduled_slot). Fewer probes only, never more
    every_min: Literal[15, 30, 60, 120] = 15

    @field_validator("blackout")
    @classmethod
    def _hhmm(cls, v: tuple[str, str]) -> tuple[str, str]:
        if not all(_HHMM.fullmatch(x) for x in v):
            raise ValueError("cost_probe.scheduled.blackout is two HH:MM times (in blackout_tz)")
        return v

    @field_validator("blackout_tz")
    @classmethod
    def _tz(cls, v: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"cost_probe.scheduled.blackout_tz is not an IANA time zone: {v!r}") from exc
        return v


class CostProbe(FrozenRecord):
    """ADR 0037 (the research director's ruling 2026-10-19): minimum-lot demo orders mirroring challengers' shadow
    entries, for measured costs (goldbot/engine/cost_probe.py). Off unless set; demo accounts only."""
    enabled: bool = False
    # trading-safety review: no new probe once today's realised probe loss reaches this share of the day's loss
    # allowance, nor while less than this share of the allowance remains (real trades keep the rest)
    budget_share: float = Field(0.2, gt=0, le=1)
    # ADR 0037 amendments (rulings 2026-10-19): at most this many probe positions open at once (amendment 3 allows 4)
    max_open: int = Field(2, ge=1, le=4)
    # the most one probe may lose at its strategy's own stop (the broker's loss_per_lot at 0.01 lot), in the account
    # currency (icm-demo: £4); a wider own stop skips the probe (never clamped, architect trace 2026-10-25), and a
    # probe whose loss cannot be computed is refused
    max_loss: float = Field(4.0, gt=0)
    # the measured-cost protocol's scheduled market probes (M1); off by default
    scheduled: ScheduledProbe = Field(default_factory=ScheduledProbe)
    # prereg-amendment-2026-11-07-kill-only.md section 4: "scheduled cost probes send only with a slot time in
    # [07:00, 21:00) UTC ... Mirror probes on icm-probe follow the same hours". HH:MM UTC, start inclusive, end
    # exclusive (cost_probe.outside_hours): a probe of either kind with its bar close outside is not sent. None (the
    # default): every hour, as before. Entries only: an open probe keeps every exit; fewer probes only, never more
    hours_utc: tuple[str, str] | None = None

    @field_validator("hours_utc")
    @classmethod
    def _hours(cls, v: tuple[str, str] | None) -> tuple[str, str] | None:
        if v is not None and not (all(_HHMM.fullmatch(x) for x in v) and v[0] < v[1]):
            raise ValueError("cost_probe.hours_utc is two HH:MM UTC times, start before end")
        return v

    @model_validator(mode="after")
    def _scheduled_needs_probes(self) -> CostProbe:
        if self.scheduled.enabled and not self.enabled:
            raise ValueError("cost_probe.scheduled needs cost_probe.enabled (demo accounts only, ADR 0037)")
        return self


class ExplorationArm(FrozenRecord):
    """One registered exploration arm (plan 2026-10-25): the RiskGate refuses an arm id that is not registered here."""
    # the most one entry of this arm may lose at the stop the RiskGate sets, at the minimum lot, account currency;
    # equal passes, above is refused (`exploration_arm_cap`). Never clamped: a wider stop is a refused entry
    max_loss: float = Field(gt=0)
    # ADR 0043 section 1: the sleeve (a key of `Exploration.pots`) the arm draws on, and a random control's fixed
    # share of it (controls are the null: never allocated by results); None = a strategy arm (research weights)
    style: str | None = None
    control_share: float | None = Field(None, gt=0, le=1)
    # growth sprint 2026-11-01 (docs/research/growth-sprint-2026-11-01.md section 3, "1% of equity per unit, the
    # RiskGate cap"): `growth` = the RiskGate sizes the entry by its own risk sizing (risk per trade, at most
    # max_risk_per_trade), never above `max_loss` at the stop; `min_lot` (default) = exactly the minimum lot. Refused
    # at load on an account that is not demo and probe_only (`Account._growth_demo_only`)
    sizing: Literal["min_lot", "growth"] = "min_lot"
    # growth sprint 2026-11-01 section 3 ("adds at +1 R ... while open risk stays <= 1 unit"): pyramid adds, one unit at
    # each +1 R from the first unit's entry, at most this many (`engine.exploration.pyramid`). Growth-sized arms only
    # (`_adds_need_growth`): an add is sized like its first unit, so a minimum-lot arm never pyramids
    adds: int = Field(0, ge=0, le=3)
    # quant ruling 2026-11-01 (Q2): the most lots a growth unit (the first and every add) may take, so four units of
    # each leg fit ADR 0043 X3's 0.10 net lots; None = the RiskGate's own sizing within `max_loss`. Growth arms only
    unit_lots: float | None = Field(None, gt=0)

    @model_validator(mode="after")
    def _adds_need_growth(self) -> ExplorationArm:
        if self.adds and self.sizing != "growth":
            raise ValueError("pyramid adds are allowed on a growth-sized arm only (sizing: growth)")
        if self.unit_lots is not None and self.sizing != "growth":
            raise ValueError("unit_lots is allowed on a growth-sized arm only (sizing: growth)")
        return self


class ExplorationPot(FrozenRecord):
    """ADR 0043 section 1: a style's sleeve, enforced by the engine (goldbot/engine/exploration.py): today's realised
    loss + open risk at the stops + the new trade's loss at its stop <= `gbp` (account currency), and at most
    `max_open` of its arms' positions open. `gbp` may be left out only on an account without pot budgets
    (`Exploration.pot_budgets` false, demo-limits ADR 2026-11-02): its slots still bind."""
    gbp: float | None = Field(None, gt=0)
    max_open: int = Field(ge=1)


class DailyEntries(FrozenRecord):
    """The account's daily exploration entry budget (owner decision 2026-10-30: 150-250 demo fills a day in total;
    measured 830-860 a day on 2026-11-04..06, 69% random controls). Entries only, counted as fills (an order the broker
    filled) by signal time from UTC midnight, every book of the account together; exits are never counted
    or gated. Each refusal is journalled and its candidate recorded blocked (`exploration_refused:<why>`), as every
    other cap (goldbot/engine/exploration_budget.py). Demo only by construction: exploration loads on demo probe_only
    accounts only (`Account._exploration_fenced`)."""
    # fills a day at most, every exploration arm of the account together (`daily_entries`); each session (asia, london,
    # newyork) has its share of it from the trailing 10 trading days' admissible edge signals (active arms, past the
    # static entry refusals), and a session's unspent share rolls forward to the next one that day (`session_entries`,
    # quant Q3; 2026-11-09 volume diagnosis cause 4)
    max_per_day: int = Field(ge=1)
    # fills in one clock hour at most (`hourly_entries`), so the day's budget is not spent in the first busy hour and
    # every session keeps its evidence; None: no hourly bound
    max_per_hour: int | None = Field(None, ge=1)
    # quant ruling 2026-11-06 Q1: a paired control is admitted per pair with p = min(1, controls_per_edge x its arms'
    # fills / its own signals) in the signal's (session, hour) cell over the trailing 10 trading days
    # (`control_thinned`; p is the candidate's propensity)
    controls_per_edge: float = Field(1.0, gt=0)
    # the unpaired per-instrument controls (a non-gold control that names no learning arm: S0-<key>, I0-<key>) take
    # at most this share of max_per_day a day (`thin_controls`; prereg-amendment-2026-11-06-control-thinning.md)
    thin_control_share: float = Field(0.25, ge=0, le=1)
    # PD+PO 2026-11-06 (the unpaired per-instrument controls cost about £58 a day; their only consumer is the
    # per-instrument cost cell, n >= 30): an unpaired per-instrument control sends no entry once its instrument's cost
    # cell (every arm's fills of it on the account, LB/LBC too) has this many (`thin_cell_complete`); None: no stop
    thin_control_fills: int | None = Field(30, ge=1)
    # PD ruling 5(d) (quant condition C2, 2026-11-09): at most this many fills a day from 1m and 5m arms (by the arm's
    # timeframe, every kind together; `scalp_day_cap`), so fast scalps never fill the day's budget; None: no bound
    scalp_day_cap: int | None = Field(30, ge=1)


COHORT_MAX_DAYS = 60         # a learning cohort's since..until at most this long: a cohort is a bounded run, never a mode


class LearningCohort(FrozenRecord):
    """A demo learning cohort (docs/research/prereg-amendment-2026-11-24-demo-learning-cohort.md, ADR 0095): retired
    gold arms that "send REAL DEMO ORDERS again on icm-probe only, 0.01 lot, as a capped learning cohort, while their
    controls stay replay_only". The arms stay retired for promotion and learning weights; only their order path opens,
    inside the caps here and every cap the account already has (`engine.exploration_cohort`). Entries only: exits are
    never gated. Validated against its account by `Account._cohort_fenced`."""
    prereg: str = Field(min_length=1)
    arms: tuple[str, ...] = Field(min_length=1)
    since: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")       # the first UTC day its fills count (and it may enter)
    until: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")       # the last UTC day it may enter
    # each arm's net loss since `since` (account currency) at which that arm stops for good
    arm_loss_cap_gbp: float = Field(gt=0)
    # the cohort's net loss over the ISO week (Monday 00:00 UTC on) at which every cohort arm is held to next Monday
    week_loss_cap_gbp: float = Field(gt=0)
    # positions of one cohort arm open at once (the frozen row's own max_open still binds when smaller)
    max_open_per_arm: int = Field(1, ge=1)
    # the cohort's own fills a UTC day and a clock hour, every member together, inside the account's daily budget
    # (trading-safety M2: the cohort never takes the account's whole hour from GD1P)
    max_per_day: int = Field(ge=1)
    max_per_hour: int = Field(ge=1)

    @model_validator(mode="after")
    def _bounded(self) -> LearningCohort:
        import datetime as dt
        first, last = dt.date.fromisoformat(self.since), dt.date.fromisoformat(self.until)
        if last < first or (last - first).days > COHORT_MAX_DAYS:
            raise ValueError(f"a learning cohort runs since <= until, at most {COHORT_MAX_DAYS} days")
        if len(set(self.arms)) != len(self.arms):
            raise ValueError("a learning cohort names each arm once")
        if self.arm_loss_cap_gbp > self.week_loss_cap_gbp:
            raise ValueError("a cohort arm's loss cap is at most the cohort's weekly loss cap")
        if self.max_per_hour > self.max_per_day:
            raise ValueError("a cohort's max_per_hour is at most its max_per_day")
        return self


class Exploration(FrozenRecord):
    """Exploration arms (plan 2026-10-25, lane L1): minimum-lot demo entries that trade to MEASURE an edge, so the
    RiskGate's purpose `exploration` skips only its expected-value rules, inside its fence (goldbot/risk/gate.py
    `_exploration_reasons`). Off unless set; refused at load unless the account is demo and probe_only."""
    enabled: bool = False
    # share of the day's loss allowance (daily_loss_limit_abs) the arms together may lose; with cost_probe.budget_share
    # at most 1, so exploration and the cost probes never claim more than the day
    budget_share: float = Field(0.1, gt=0, le=1)
    # at most this many exploration positions open at once, all arms together (the engine's count)
    max_open_total: int = Field(1, ge=1)
    # arm id -> its config; an arm not listed is refused by the gate (`exploration_arm_unregistered`)
    arms: dict[str, ExplorationArm] = Field(default_factory=dict)
    # ADR 0043: style -> its sleeve (scalp, intraday, swing); every enabled arm names one, and the sleeves together fit
    # inside budget_share x daily_loss_limit_abs
    pots: dict[str, ExplorationPot] = Field(default_factory=dict)
    # demo-limits ADR (owner 2026-11-02: "fix the limits of our system to trade ... for the system to be not bound to
    # test, learn and improve signals"): false = a pot without a `gbp` is slots only: its £ sleeve and its arms' days
    # do not bind (the engine drops those two rooms); a pot that still names its `gbp` keeps both (trading-safety M1:
    # the growth pot). The per-trade cap, the exploration budget, every slot, the daily and weekly limits and the
    # RiskGate always bind. Default true: the ADR 0043 sleeves, every pot with its `gbp`
    pot_budgets: bool = True
    # ADR 0061 amendment 2026-11-02: learning arms (`role: learning`) open at once on this account, all together
    # (`learning_slots`); 0 (the default): no learning arm enters
    learning_max_open: int = Field(0, ge=0)
    # the daily entry budget (`DailyEntries`); None: no count bound (the £ budgets and slots still bind)
    daily: DailyEntries | None = None
    # amendment 2026-11-24 (ADR 0095): retired arms that send capped minimum-lot demo orders again; None: no cohort
    cohort: LearningCohort | None = None


def growth_arm_ids(acc: Account) -> frozenset[str]:
    """`RiskLimits.growth_arms` for this account: the registered arms with `sizing: growth`; empty unless exploration
    is enabled on a demo probe_only account (as `exploration_arm_caps`)."""
    if not exploration_arm_caps(acc):
        return frozenset()
    return frozenset(arm for arm, a in acc.exploration.arms.items() if a.sizing == "growth")


def exploration_arm_caps(acc: Account) -> dict[str, float]:
    """`RiskLimits.exploration_arms` for this account: each registered arm's per-trade loss cap; empty (every
    exploration entry refused) unless exploration is enabled on a demo probe_only account."""
    ex = acc.exploration
    if not (ex.enabled and acc.mode == "demo" and acc.probe_only):
        return {}
    return {arm: a.max_loss for arm, a in ex.arms.items()}


# ADR 0097 (trading-safety M1): a demo account without limits needs the order lane, or an order timeout this short
UNLIMITED_ORDER_TIMEOUT_S = 15.0


# rl-v1 card section 4 (frozen): "Each account serves exactly one variant and no two accounts serve the same one:
# icm-probe A, icm-demo B, vantage-demo C" (trading-safety L1: any other pairing is refused at load)
RL_VARIANT_ACCOUNT: dict[str, str] = {"A": "icm-probe", "B": "icm-demo", "C": "vantage-demo"}
# prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md section 3 (trading-safety R3), frozen in code: the only ids
# one config may register on more than one exploration account outside the cohort pair below: the rl-v1 `<ARM>RL` row
# and its replay-only control, on variant accounts (demo, probe_only) only (`shared_arm_problems`). The spec side of the
# rule (`rl_policy: true`, or a replay_only control named in such a row's learning.control) is
# `engine.exploration.config_for`'s, at engine start
SHARED_RL_ARMS: frozenset[str] = frozenset({"RBR15RL", "RBRC15"})
# prereg-amendment-2026-12-01-vantage-learning-cohort.md section 5 (trading-safety V2, quant C3), frozen in code: the
# one pair of accounts whose cohorts may both name an id, and the ids they may share (rl-v1 card section 11's vantage
# arms, `rl_update.ARMS["vantage"]`); both accounts demo and probe_only, on two brokers (`cohort_shared`). A literal,
# not an import (trading-safety A2 on #588): loading accounts never depends on the rl research code importing
# cleanly; tests/test_accounts.py pins it equal to rl_update.ARMS["vantage"]
COHORT_VANTAGE_ARMS: frozenset[str] = frozenset({"RBR15", "Z3D", "Z5P", "Z9D", "Z10D", "S1A", "S1B"})
COHORT_SHARED: dict[frozenset[str], frozenset[str]] = {
    frozenset({"icm-probe", "vantage-demo"}): COHORT_VANTAGE_ARMS}
# learning lane 1 (2026-12-11; twin_report 12-06..12-11: six vantage cohort rows "control not recorded on broker", so
# no vantage twin and no vantage model): the dedicated learning controls of the cohort arms Z3D, Z5P, Z9D and Z10D,
# frozen in code, may be registered on this one pair of accounts (two brokers, both demo and probe_only). Each is a
# spec `role: control, control_mode: replay_only` row (recorded refused, never queued, never sent on any account);
# `engine.exploration.shared_control_problems` refuses at engine start a listed id whose row is anything else. S0
# (S1A/S1B's control) sends on icm-probe and is not listed
SHARED_REPLAY_CONTROLS: dict[frozenset[str], frozenset[str]] = {
    frozenset({"icm-probe", "vantage-demo"}): frozenset({"LCZ3D", "LCZ5P", "LCZ9D", "LCZ10D"})}


LOT_STEP = 0.01      # ADR 0125 4a: the lot setting's step (gold's broker step on every account)
LOT_MAX = 0.10       # the most an account's lot setting may say: a typo never becomes a size (security review 2026-12-16)
LOT_OFF_DEMO = 0.01  # ADR 0125 4a: an account that is not demo trades the default lot; raising it is the owner's decision


class RlPolicy(FrozenRecord):
    """An account's rl-v1 policy (prereg-2026-11-30-rl-v1.md section 4): the one variant it serves."""
    variant: Literal["A", "B", "C"]


class Account(Record):
    account_id: str
    broker: str
    mode: Literal["demo", "live"]
    server: str
    login: int | None
    terminal_path: str
    server_tz: str
    symbol: str
    magic_base: int
    enabled: bool
    # BACKLOG 29 / ADR 0004: the owner's absolute daily loss limit for THIS account, in its own deposit currency
    # (icm-demo: 50 = £50). None = off. Per account because one number read in different currencies is not one limit
    daily_loss_limit_abs: float | None = Field(None, gt=0)
    # the owner's declared deposit currency (ISO code); when set, a terminal reporting another one is refused
    # (`verify_terminal_account`), so a £ limit is never applied to a $ account. None = not declared (read only)
    currency: str | None = Field(None, pattern=r"^[A-Z]{3}$")
    # the owner's declared account type: the baseline until the classifier stores a measured class (it keeps running;
    # a measured class that disagrees makes the stricter one win and health warns: execution/classifier.effective_class)
    account_class: Literal["raw", "standard"] | None = None
    # ADR 0032: the owner's demo ceilings ("approve demo risk limits: daily cap £50, min-lot cap 1%, weekly 10%, demo
    # only", 2026-10-18). Accepted on a demo account only, and only next to daily_loss_limit_abs (which still binds)
    risk_overrides: RiskOverrides | None = None
    # ADR 0036, the owner 2026-10-18: "for the demo account, the trades will be opened and closed by the system, no
    # confirmation is needed, for real account with real money, stick to original plan of confirming from me".
    # auto on a demo account only (refused at load otherwise); the engine re-checks the terminal's own trade mode
    approval_mode: Literal["propose", "auto"] = "propose"
    # ADR 0037: the demo cost probe (min-lot mirror of challengers' shadow entries); refused at load unless mode: demo
    cost_probe: CostProbe = Field(default_factory=CostProbe)
    # ADR 0037 amendment 4: this account's engine runs the shadow book (state/shadow_book.json, shared by the state
    # dir, so a new host continues the books). At most one ENABLED account is the host (refused at load); the engine
    # hosts only on the canonical-cost broker (goldbot/ops/services/engine.is_shadow_host)
    shadow_host: bool = False
    # ADR 0037 amendment 4 ("probes must never consume the real trades' allowance"): a dedicated probe account. Its
    # engine has no live agents and refuses any entry that is not a cost probe or an exploration arm (fail closed,
    # Engine._execute). Amendment 6: a probe host runs cost probes with the shadow book, or exploration, or both
    probe_only: bool = False
    # ADR 0101 (owner 2026-11-25; shipped off): a gating model may refuse this DEMO account's exploration entries
    # before the RiskGate, a randomised 10 % of rejected ones still taken (ADR 0098 section 3). Refused at load on a
    # live account. Off on every account until the new pipeline's first trained model and its training report
    model_gate: bool = False
    # dp-v1 (prereg-2026-11-29-deep-policy.md section 9: "`deep_policy: true` is refused at load on any non-demo
    # account"; G4): this DEMO account's `<ARM>DP` arms may be served by the deep policy (goldbot/engine/exit_policy.py),
    # which checks demo again at every decision and the RiskGate at every order. Off on every account (no head served)
    deep_policy: bool = False
    # rl-v1 (prereg-2026-11-30-rl-v1.md section 4 and 7a R1): this DEMO account serves that variant's `<ARM>RL` rows.
    # Refused at load off demo, and unless the account names its server clock (`server_tz`, NY+7 or an IANA zone):
    # the reward's masks read it and never assume a default (quant G2). None on every account until Phase B
    rl_policy: RlPolicy | None = None
    # geo-v1 (architecture 2026-12-11 reading 6: "Serving accounts. icm only"; section 4 "not demo now" sends nothing):
    # this DEMO icm account may serve its `<ARM>GEO` rows (goldbot/engine/geo_serve.py). Refused at load off demo or on
    # another broker; `geo_serve.load` refuses again, and the engine checks demo at every decision and the RiskGate at
    # every order. Off on every account
    geo_policy: bool = False
    # PD decision 2026-10-26 (ADR 0043 host cap): the RiskGate's open-position cap for THIS account, replacing
    # risk.max_positions_per_account (2) here only. Accepted on a demo probe_only account only (refused at load
    # otherwise); None = the global value
    max_positions: int | None = Field(None, ge=1, le=24)
    # demo-limits ADR (owner 2026-11-02): `demo_weekend_flat` = the Friday cut closes every position, winners too
    # (censored), and exploration refuses an entry only in the last 15 minutes before it; `news_blackout_entries` false
    # = the RiskGate no longer refuses entries in a tier-1 news blackout (the blackout is still computed and recorded on
    # every entry). Off their defaults only on a demo probe_only account (refused at load otherwise)
    demo_weekend_flat: bool = False
    news_blackout_entries: bool = True
    # ADR 0097 (owner 2026-11-25: "there are no limits anymore for demo accounts", "allow absolutely anything"): every
    # RiskGate and exploration cap is lifted on this account (`RiskLimits.demo_unlimited`); the RiskGate path, a stop
    # on every order, exits, the exploration fence, evidence classes and the demo floor (settings.yaml
    # `risk.demo_floor`) stay. Demo probe_only accounts only (refused at load otherwise)
    demo_unlimited: bool = False
    # owner 2026-10-19 (docs/design/dynamic-limits-2026-10-19.md): "loss per trade, daily loss ... dynamic according to
    # strategy". On: per-strategy risk per trade from the nightly controller, tighten-only intraday factors and the
    # probes' loss and count from their own stops and the budget (cost_probe.probe_limits); the configured values stay
    # the ceilings and the fallback. Off (the default) is today's behaviour; on a live account it is owner-only
    dynamic_limits: bool = False
    # plan 2026-10-25 (exploration arms): minimum-lot demo entries that measure an edge; refused at load unless the
    # account is demo and probe_only, with its budget share and the cost probe's together at most the day
    exploration: Exploration = Field(default_factory=Exploration)
    # live issue 2026-10-27 (goldbot/engine/order_send.py): how long an entry order call through the bridge waits for
    # the terminal's reply, on its own worker thread (never the tick thread; closes and reads keep the bridge's 15 s
    # and 10 s). Vantage fills take up to 31 s. At most 60 s, below the look-up's AMBIGUOUS_SETTLE_S (120 s), so no
    # clean look calls an order unfilled while its call can still answer
    order_timeout_s: float = Field(15.0, gt=0, le=60)
    # the live pilot (goldbot/risk/pilot.py, ADR 0055): 0.01 lot, stops <= $4, £3.12 a trade, a halt for good at £25
    # realised or 30 filled entries, 15m only, one position. Accepted on a live account only, with owner-confirmed
    # entries and the absolute daily limit (refused at load otherwise). It enables nothing: the account still needs
    # `unlock_live` and the owner's typed phrase
    pilot: PilotRules = Field(default_factory=PilotRules)
    # BACKLOG 135 (ADR 0056, goldbot/execution/bridge_lane.py): the MT5 box's bridge sends this account's entries on a
    # terminal connection of its own, so ticks, closes and the kill switch keep flowing while the terminal sends one.
    # Read by the bridge only. Off until the drill on that box passed (RUNBOOK "Order lane"); off = entries share the
    # bridge's connection, at the back of its queue
    order_lane: bool = False
    # ADR 0062 (the XAUUSD247 weekend lane). store_symbol: the store symbol of this account's own data (release bars,
    # labels, costs); None = the canonical name of `brokers.<broker>.symbol_map` (services.engine.release_symbol).
    # contract_size: the declared ounces per lot, compared with the terminal's by `goldbot.ops.symbol_check`
    store_symbol: str | None = None
    contract_size: float | None = Field(None, gt=0)
    # sessions: `broker` = the weekday gold calendar and the Friday cut (every account before ADR 0062); `always_open` =
    # a 24/7 symbol, open but for the broker's own `pauses` (UTC), with no Friday cut. Demo only, own store symbol
    sessions: Literal["broker", "always_open"] = "broker"
    pauses: tuple[PauseWindow, ...] = ()
    # weekend_only: entries only inside `weekend_window` (default Fri 21:00 .. Sun 21:00 UTC), every position closed at
    # its end, so nothing carries into the main session. Needs `always_open`; its exploration arms are controls only
    weekend_only: bool = False
    weekend_window: WeekendWindow = Field(default_factory=WeekendWindow)
    # ADR 0068 (key levels, display only): `long` = the dashboard's zones are built on the broker's own M15, 800 days
    # deep, pulled through the bridge (paced, one pull per bridge at a time); `short` = on the engine's ~62 days of 1m
    # only, no pull (instruments that do not need weekly levels, or a box whose memory is tight)
    key_levels_history: Literal["long", "short"] = "long"
    # ADR 0063 (owner 2026-10-31: XAUUSD247 through the live account, "NO live trading"): `observe_only` = a real
    # account the system only READS, its terminal logged in with the MT5 investor (read-only) password so the broker
    # rejects every order by construction. Never enabled, never an engine, arm, allocator or probe account and never
    # live or tiny-live in any report; its bridge and broker client refuse every order call before the terminal.
    # `observe_symbols`: the store symbols the collector records (goldbot/ops/observe.py), each resolved on the terminal
    kind: Literal["trading", "observe_only"] = "trading"
    observe_symbols: tuple[str, ...] = ()
    # Multi-instrument demo (plan 2026-11-02, owner: "all listed instruments live on DEMO"): the instruments this
    # account trades beside its own gold `symbol`, as keys of config/instruments.yaml listed for its broker. "Real-
    # money/live and observe accounts refuse any non-XAUUSD instrument": refused at load there (`_gold_only_off_demo`).
    # An instrument's orders carry magics from `instrument_magic_index` (plan: "3_000_000 + account_idx*10_000 +
    # magic_block*100 + offset"); gold keeps `magic_base`. Adding an instrument is a YAML change: list it here
    instruments: tuple[str, ...] = ()
    instrument_magic_index: int | None = Field(None, ge=0, lt=100)
    # ADR 0125 section 4a (owner 2026-12-15): "The lot of every XAUUSD trade is one adjustable per-account setting,
    # default 0.01 ... models never size trades". The lot the engine asks the RiskGate for on the box-learn-v1 rows
    # (`engine/level_touch.lot`); the gate refuses what it would not send at it, never resized down. A whole number of
    # 0.01 steps, at most LOT_MAX, a plain number (never `true` or a quoted string). Raising it on a real-money account
    # is the owner's decision: any other lot there is refused at load (`_lot_off_demo`)
    lot: float = Field(0.01, gt=0, le=LOT_MAX, strict=True, allow_inf_nan=False)

    # backstop for records built outside load_accounts: validation errors never carry the input (names, logins)
    model_config = ConfigDict(hide_input_in_errors=True)      # merged with Record's config by pydantic

    @field_validator("lot")
    @classmethod
    def _lot_on_step(cls, v: float) -> float:
        """ADR 0125 4a: the lot setting is a whole number (at least one) of gold's 0.01 lot steps, kept as that step
        exactly, so float noise in the file never reaches an order's volume."""
        n = round(v / LOT_STEP)
        if n < 1 or abs(v / LOT_STEP - n) > 1e-6:
            raise ValueError(f"lot {v} is not a whole number of {LOT_STEP} lot steps (ADR 0125 section 4a)")
        return round(n * LOT_STEP, 2)

    @field_validator("account_id")
    @classmethod
    def _no_login_in_name(cls, v: str) -> str:
        """Backstop of load_accounts' own check (goldbot/telegram/entry_text.account_name is the display backstop)."""
        _check_account_name(v)
        return v

    @field_validator("broker")
    @classmethod
    def _broker_slug(cls, v: str) -> str:
        """The broker key names evidence, cost tables and model paths (state/models/h62/<broker>/): a lowercase slug."""
        if not re.fullmatch(r"[a-z0-9_-]+", v):
            raise ValueError("broker must be a lowercase slug (a-z, 0-9, _ and -)")
        return v

    @field_validator("server_tz")
    @classmethod
    def _known_server_tz(cls, v: str) -> str:
        """`NY+7` (US-switching UTC+2/+3) or an IANA name; a typo fails at load, never shifts timestamps silently."""
        try:
            server_zone(v)
        except Exception as exc:
            raise ValueError(f"server_tz {v!r} is neither NY+7 nor an IANA zone ({type(exc).__name__})") from exc
        return v

    @model_validator(mode="after")
    def _observe_only_fenced(self) -> Account:
        """ADR 0063: "a qualified family + owner unlock + phase gate is required before any order" on an observed
        account, so nothing that could place, size or approve one is accepted on it: refused at load, never ignored
        quietly (the first account rule, so the reason names the kind). Only an observe_only account may leave its
        server to the keyring (`server: null`)."""
        if self.kind != "observe_only":
            if self.observe_symbols:
                raise ValueError("observe_symbols are allowed on observe_only accounts only (ADR 0063)")
            if not self.server:
                raise ValueError("server is required (only an observe_only account keeps it in the keyring, ADR 0063)")
            return self
        trading = {"enabled": self.enabled, "approval_mode auto": self.approval_mode == "auto",
                   "cost_probe": self.cost_probe.enabled, "exploration": self.exploration.enabled,
                   "probe_only": self.probe_only, "shadow_host": self.shadow_host, "pilot": self.pilot.enabled,
                   "order_lane": self.order_lane, "risk_overrides": self.risk_overrides is not None,
                   "dynamic_limits": self.dynamic_limits, "max_positions": self.max_positions is not None,
                   "sessions always_open": self.sessions != "broker", "weekend_only": self.weekend_only}
        if on := [k for k, v in trading.items() if v]:
            raise ValueError(f"an observe_only account never trades: {', '.join(on)} refused (ADR 0063)")
        if not self.observe_symbols:
            raise ValueError("an observe_only account names its observe_symbols (ADR 0063)")
        return self

    @model_validator(mode="after")
    def _overrides_demo_only(self) -> Account:
        """ADR 0032: "demo only". risk_overrides on any other mode is refused at load, never ignored silently; and the
        5% ceiling is safe only under the account's absolute daily limit (ADR 0004: min of the two applies)."""
        if self.risk_overrides is not None:
            if self.mode != "demo":
                raise ValueError("risk_overrides are allowed on demo accounts only (ADR 0032)")
            if self.daily_loss_limit_abs is None:
                raise ValueError("risk_overrides need daily_loss_limit_abs on the same account (ADR 0004, ADR 0032)")
        return self

    @model_validator(mode="after")
    def _auto_demo_only(self) -> Account:
        """ADR 0036: "for real account with real money, stick to original plan of confirming from me". A live account
        configured auto fails at load, loudly; it is never run as propose quietly."""
        if self.approval_mode == "auto" and self.mode != "demo":
            raise ValueError("approval_mode auto is allowed on demo accounts only (ADR 0036): real money asks the owner")
        return self

    @model_validator(mode="after")
    def _probe_demo_only(self) -> Account:
        """ADR 0037: probes are demo orders. A live account with cost_probe enabled fails at load, loudly; it is never
        ignored quietly (the engine's start and every probe order check again)."""
        if self.cost_probe.enabled and self.mode != "demo":
            raise ValueError("cost_probe is allowed on demo accounts only (ADR 0037): a live account never probes")
        cap = self.daily_loss_limit_abs
        if self.cost_probe.enabled and cap is not None and self.cost_probe.max_loss > self.cost_probe.budget_share * cap:
            raise ValueError("cost_probe.max_loss must fit inside budget_share x daily_loss_limit_abs (ADR 0037)")
        return self

    @model_validator(mode="after")
    def _lot_off_demo(self) -> Account:
        """ADR 0125 4a: "Raising it on a real-money account is the owner's decision": one edit of the file never does."""
        if self.mode != "demo" and self.lot != LOT_OFF_DEMO:
            raise ValueError(f"lot {self.lot} on an account that is not demo: a real-money lot other than {LOT_OFF_DEMO} "
                             "is the owner's decision (ADR 0125 section 4a)")
        return self

    @model_validator(mode="after")
    def _model_gate_demo_only(self) -> Account:
        """ADR 0101: a model may gate exploration entries on a demo account only. A live account with model_gate set
        fails at load, loudly (the engine also checks `risk.gate.is_demo` at every gated signal)."""
        if self.model_gate and self.mode != "demo":
            raise ValueError("model_gate is allowed on demo accounts only (ADR 0101): real money is never model-gated")
        return self

    @model_validator(mode="after")
    def _rl_policy_demo_only(self) -> Account:
        """rl-v1 card 7a R1: "`rl_policy` is refused at load unless the account is `mode: demo` and `probe_only`"."""
        if self.rl_policy is not None and self.mode != "demo":
            raise ValueError("rl_policy is allowed on demo accounts only (rl-v1 section 7a R1): real money never serves it")
        if self.rl_policy is not None and not self.probe_only:
            raise ValueError("rl_policy is allowed on demo probe_only accounts only (rl-v1 section 7a R1)")
        if self.rl_policy is not None and RL_VARIANT_ACCOUNT[self.rl_policy.variant] != self.account_id:
            # trading-safety L1 (slice A review): the card's pairing is frozen (section 4: "icm-probe A, icm-demo B,
            # vantage-demo C"); any other pairing is refused at load
            raise ValueError(f"rl_policy variant {self.rl_policy.variant} serves on "
                             f"{RL_VARIANT_ACCOUNT[self.rl_policy.variant]} only (rl-v1 section 4)")
        return self

    @model_validator(mode="after")
    def _deep_policy_demo_only(self) -> Account:
        """dp-v1 G4: the first of three layers (load; the engine's flag, `services.engine.engine_deep_policy`; the demo
        predicate at every decision and in the RiskGate). A non-demo account with deep_policy fails at load, loudly."""
        if self.deep_policy and self.mode != "demo":
            raise ValueError("deep_policy is allowed on demo accounts only (dp-v1 section 9): real money never serves it")
        return self

    @model_validator(mode="after")
    def _geo_policy_demo_icm_only(self) -> Account:
        """geo-v1 reading 6 and section 4: `geo_policy` loads on a demo icm account only; real money never serves it."""
        if self.geo_policy and self.mode != "demo":
            raise ValueError("geo_policy is allowed on demo accounts only (geo-v1 section 4): real money never serves it")
        if self.geo_policy and self.broker != "icm":
            raise ValueError(f"geo_policy serves on icm accounts only (geo-v1 reading 6), not {self.broker}")
        return self

    @model_validator(mode="after")
    def _max_positions_on_the_probe_host_only(self) -> Account:
        """PD 2026-10-26: a per-account max_positions only on a demo probe_only account (where nothing real is at
        stake); every other account keeps the global risk.max_positions_per_account."""
        if self.max_positions is not None and (self.mode != "demo" or not self.probe_only):
            raise ValueError("max_positions is allowed on demo probe_only accounts only (PD 2026-10-26, ADR 0043)")
        return self

    @model_validator(mode="after")
    def _demo_limits_fenced(self) -> Account:
        """Demo-limits ADR (owner 2026-11-02, "for the system to be not bound to test, learn and improve signals"):
        the weekend-flat and news-blackout flags leave their defaults only on a demo probe_only account, where nothing
        real is at stake; anywhere else the config is refused at load, never ignored quietly."""
        off = [k for k, v in (("demo_weekend_flat", self.demo_weekend_flat),
                              ("news_blackout_entries", not self.news_blackout_entries),
                              ("demo_unlimited", self.demo_unlimited)) if v]
        if off and (self.mode != "demo" or not self.probe_only):
            raise ValueError(f"{', '.join(off)} off its default is allowed on demo probe_only accounts only "
                             "(demo-limits ADR 2026-11-02)")
        if self.demo_unlimited and not self.order_lane and self.order_timeout_s > UNLIMITED_ORDER_TIMEOUT_S:
            # ADR 0097 (trading-safety M1): without the order lane a slow fill holds the exits for its whole timeout
            raise ValueError(f"demo_unlimited needs the order lane or order_timeout_s <= {UNLIMITED_ORDER_TIMEOUT_S:g} "
                             "(ADR 0097: a slow fill would hold every exit behind it)")
        return self

    @model_validator(mode="after")
    def _probe_only_is_a_probe_host(self) -> Account:
        """ADR 0037 amendment 4: a probe_only account exists to mirror the shadow book's challengers at the minimum
        lot. Amendment 6 (PD 2026-10-26, ADR 0043 per-style hosts): "or to run exploration arms", so a second demo
        account can host other arms without the shadow book. Scheduled cost probes (prereg M1) need no shadow book, so
        they make a host too. With none it would trade nothing, so the config is refused at load; demo only always."""
        if not self.probe_only:
            return self
        if self.mode != "demo":
            raise ValueError("probe_only is allowed on demo accounts only (ADR 0037): a live account never probes")
        probes = self.cost_probe.enabled and (self.shadow_host or self.cost_probe.scheduled.enabled)
        if not (probes or self.exploration.enabled):
            raise ValueError("probe_only needs cost_probe.enabled with shadow_host or cost_probe.scheduled, or "
                             "exploration.enabled, on the same account (ADR 0037 amendments 4 and 6)")
        return self

    @model_validator(mode="after")
    def _exploration_fenced(self) -> Account:
        """Exploration arms trade without an expected-value judgement, so they live only where nothing real is at
        stake: a demo, probe_only account (refused at load otherwise, as cost_probe). Their budget and the cost
        probe's are shares of one day's allowance (sum <= 1), and no arm's per-trade cap exceeds the exploration
        budget. A disabled block is inert and not judged."""
        ex = self.exploration
        if not ex.enabled:
            return self
        if self.mode != "demo" or not self.probe_only:
            raise ValueError("exploration is allowed on demo probe_only accounts only (plan 2026-10-25)")
        if ex.budget_share + (self.cost_probe.budget_share if self.cost_probe.enabled else 0.0) > 1 + 1e-9:
            raise ValueError("exploration.budget_share + cost_probe.budget_share must be at most 1 (one day's allowance)")
        cap = self.daily_loss_limit_abs
        if cap is None:
            raise ValueError("exploration needs daily_loss_limit_abs on the same account (its budget is a share of it)")
        if any(a.max_loss > ex.budget_share * cap + 1e-9 for a in ex.arms.values()):
            raise ValueError("exploration arm max_loss must fit inside exploration.budget_share x daily_loss_limit_abs")
        if any(a.style is None or a.style not in ex.pots for a in ex.arms.values()):
            raise ValueError("every exploration arm names a style with a pot (exploration.pots, ADR 0043)")
        # without pot budgets a pot is slots only unless it still names its £, which then binds (demo-limits ADR
        # 2026-11-02, trading-safety M1); the pots that name one always fit inside the budget
        if ex.pot_budgets and (bare := sorted(k for k, pot in ex.pots.items() if pot.gbp is None)):
            raise ValueError(f"exploration pots {bare} need gbp while pot_budgets is on (ADR 0043)")
        if sum(pot.gbp or 0.0 for pot in ex.pots.values()) > ex.budget_share * cap + 1e-9:
            raise ValueError("exploration pots must fit inside exploration.budget_share x daily_loss_limit_abs")
        return self

    @model_validator(mode="after")
    def _pilot_rails(self) -> Account:
        """ADR 0055's account terms: a live account (a demo account has nothing to pilot), entries the owner confirms
        ("owner-confirmed ... `approval_mode: propose`"; auto is refused on live already), "Daily loss limit £6.25
        ... absolute" (`daily_loss_limit_abs` set, at most PILOT_MAX_DAILY_LOSS), and "Dynamic or adaptive limits
        off". A disabled block is inert and not judged."""
        p = self.pilot
        if not p.enabled:
            return self
        if self.mode != "live":
            raise ValueError("pilot is allowed on live accounts only (ADR 0055)")
        if self.daily_loss_limit_abs is None or self.daily_loss_limit_abs > PILOT_MAX_DAILY_LOSS + 1e-9:
            raise ValueError(f"pilot needs daily_loss_limit_abs on the same account, at most {PILOT_MAX_DAILY_LOSS:g}")
        if self.dynamic_limits or self.risk_overrides is not None:
            raise ValueError("pilot needs dynamic_limits off and no risk_overrides (ADR 0055)")
        return self

    @model_validator(mode="after")
    def _cohort_fenced(self) -> Account:
        """ADR 0095 (amendment 2026-11-24: "real demo orders ... on icm-probe only, 0.01 lot, as a capped learning
        cohort"): a cohort lives only inside an enabled exploration block (itself demo probe_only, `_exploration_fenced`),
        and each of its arms is registered here at the minimum lot (no growth sizing, adds or unit lots), is no control
        (no control_share) and loses at most the cohort's per-arm cap in one trade (max_loss <= arm_loss_cap_gbp). A
        cohort on an account whose broker is not icm refuses demo_unlimited (prereg-amendment-2026-12-01-vantage-
        learning-cohort.md rule 3: an unlimited account lifts the cohort's caps)."""
        co = self.exploration.cohort
        if co is None:
            return self
        if not (self.exploration.enabled and self.mode == "demo" and self.probe_only):
            raise ValueError(f"{self.account_id}: a learning cohort needs exploration enabled on a demo probe_only "
                             "account (ADR 0095)")
        if self.demo_unlimited and self.broker != "icm":
            # prereg-amendment-2026-12-01-vantage-learning-cohort.md rule 3: "demo_unlimited stays false on vantage-demo
            # while it names a cohort" (ADR 0097 lifts the cohort's caps on an unlimited account)
            raise ValueError(f"{self.account_id}: a learning cohort on a {self.broker} account needs demo_unlimited "
                             "false (its caps would be lifted; vantage-learning-cohort amendment rule 3)")
        for arm_id in co.arms:
            reg = self.exploration.arms.get(arm_id)
            if reg is None:
                raise ValueError(f"{self.account_id}: cohort arm {arm_id} is not registered in exploration.arms")
            if reg.sizing != "min_lot" or reg.adds or reg.unit_lots is not None:
                raise ValueError(f"{self.account_id}: cohort arm {arm_id} trades the minimum lot only (ADR 0095)")
            if reg.control_share is not None:
                raise ValueError(f"{self.account_id}: cohort arm {arm_id} is a control (control_share): controls "
                                 "stay replay_only (ADR 0095)")
            if reg.max_loss > co.arm_loss_cap_gbp + 1e-9:
                raise ValueError(f"{self.account_id}: cohort arm {arm_id} max_loss {reg.max_loss:g} is above the "
                                 f"cohort's per-arm loss cap {co.arm_loss_cap_gbp:g}")
        return self

    @model_validator(mode="after")
    def _growth_demo_only(self) -> Account:
        """Growth sprint 2026-11-01 ("Demo only. Live stays off"): an arm with `sizing: growth` loads only on a demo
        probe_only account with exploration enabled; anything else is refused at load, loudly."""
        growth = sorted(k for k, a in self.exploration.arms.items() if a.sizing == "growth")
        if growth and not (self.mode == "demo" and self.probe_only and self.exploration.enabled):
            raise ValueError(f"{self.account_id}: growth sizing {growth} is allowed on demo probe_only accounts with "
                             "exploration enabled only (growth sprint 2026-11-01)")
        return self

    @model_validator(mode="after")
    def _owner_experiment_account(self) -> Account:
        """ADR 0061 amendment 2026-11-01: an owner experiment (`research.arms.OWNER_EXPERIMENTS`, keyed by account and
        arm) is registered only on its own account; on any other it is refused at load."""
        from goldbot.research.arms import owner_experiment_accounts
        for arm in self.exploration.arms:
            allowed = owner_experiment_accounts(arm)
            if allowed and self.account_id not in allowed:
                raise ValueError(f"{self.account_id}: {arm} is an owner experiment of {sorted(allowed)} only "
                                 "(ADR 0061 amendment 2026-11-01)")
        return self

    @model_validator(mode="after")
    def _always_open_fenced(self) -> Account:
        """ADR 0062: "never pooled with XAUUSD history, labels, learner weights or qualification". An always-open
        account is demo (trading a 24/7 symbol with money is the owner's decision) and names its own store symbol,
        never the weekday history's; weekend_only and pauses need it; a weekend_only account runs random controls only
        (no strategy has a weekend history to qualify on)."""
        if self.sessions != "always_open":
            if self.weekend_only or self.pauses:
                raise ValueError("weekend_only and pauses need sessions: always_open (ADR 0062)")
            return self
        if self.mode != "demo":
            raise ValueError("sessions: always_open is allowed on demo accounts only (ADR 0062)")
        if not self.store_symbol or self.store_symbol == CANONICAL_SYMBOL:
            raise ValueError(f"sessions: always_open needs its own store_symbol, never {CANONICAL_SYMBOL} (ADR 0062)")
        if self.weekend_only and any(a.control_share is None for a in self.exploration.arms.values()):
            raise ValueError("a weekend_only account runs random controls only: every arm has a control_share "
                             "(ADR 0062)")
        return self

    @model_validator(mode="after")
    def _gold_only_off_demo(self) -> Account:
        """Plan 2026-11-02: "real-money/live and observe accounts refuse any non-XAUUSD instrument". On a live or
        observe_only account the own symbol and every observed symbol must be XAUUSD on its broker, and nothing else is
        listed; on a demo account every listed instrument is a registry key its broker lists, once, never gold (gold
        is the account's own `symbol`), and the account names its magic index. Refused at load, never skipped."""
        from goldbot.instruments import GOLD, registry
        reg = registry()
        if self.mode != "demo" or self.kind == "observe_only":
            names = (self.symbol, *self.observe_symbols)
            if self.instruments or self.instrument_magic_index is not None or any(
                    (s := reg.resolve(n, self.broker) or reg.resolve(n)) is None or s.key != GOLD for n in names):
                raise ValueError(f"a {'live' if self.mode != 'demo' else 'observe_only'} account trades and observes "
                                 f"XAUUSD only (multi-instrument plan 2026-11-02): no instruments, no magic index")
            return self
        if not self.instruments:
            return self
        if len(set(self.instruments)) != len(self.instruments):
            raise ValueError("an instrument is listed twice in instruments")
        for key in self.instruments:
            if key == GOLD:
                raise ValueError(f"{GOLD} is the account's own symbol, not one of its instruments")
            if key not in reg.instruments:
                raise ValueError(f"instrument {key!r} is not in config/instruments.yaml")
            if self.broker not in reg.get(key).broker_symbols:
                raise ValueError(f"instrument {key!r} is not listed for broker {self.broker} in config/instruments.yaml")
        if self.instrument_magic_index is None:
            raise ValueError("an account with instruments needs its instrument_magic_index (its magic range, plan "
                             "2026-11-02)")
        return self

    @property
    def is_live(self) -> bool:
        return self.mode == "live"

    @property
    def is_observe_only(self) -> bool:
        """ADR 0063: read only, never traded (see `kind`)."""
        return self.kind == "observe_only"


Prompter = Callable[[str, bool], str]  # (message, secret) -> value
_prompter: Prompter | None = None


def register_prompter(fn: Prompter | None) -> None:
    """The Telegram bot registers itself here so headless prompts reach the owner."""
    global _prompter
    _prompter = fn


def _prompt(message: str, secret: bool) -> str:
    if _prompter is not None:
        return _prompter(message, secret)
    if sys.stdin is not None and sys.stdin.isatty():
        return getpass.getpass(message + ": ") if secret else input(message + ": ")
    raise RuntimeError(f"credential needed ({message}) but no interactive prompter is available; "
                       "start the Telegram bot or run `python -m goldbot.ops.accounts add <account>`")


# ---------------------------------------------------------------------------- secret storage
def _fallback_file() -> Path:
    p = ROOT / "state" / ".secrets.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


@contextmanager
def _fallback_lock() -> Iterator[None]:
    """flock on state/.secrets.lock so a migration and a service's `set` never interleave their read-modify-write of the
    plaintext file. No-op where fcntl is missing (Windows never uses the file)."""
    try:
        import fcntl
    except ImportError:  # pragma: no cover
        yield
        return
    with open(_fallback_file().with_name(".secrets.lock"), "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _under_wine() -> bool:
    """True for Windows Python running under Wine on a Linux host (the MT5 boxes): ntdll exports `wine_get_version`,
    which a real Windows never has. Wine Python has no keyring backend, so it uses the Linux rule below."""
    if _PLATFORM != "win32":
        return False
    try:
        import ctypes
        return hasattr(ctypes.WinDLL("ntdll"), "wine_get_version")  # type: ignore[attr-defined]  # Windows-only API
    except Exception:                       # noqa: BLE001 - not provable: treat as real Windows (refused)
        return False


def _plaintext_allowed() -> bool:
    """Linux only (Wine on a Linux host counts as Linux: the MT5 boxes, `_under_wine`; found bringing up the icm-probe
    box 2026-10-19). The opt-in is GOLDBOT_ALLOW_PLAINTEXT=1, or the deliberate PYTHON_KEYRING_BACKEND=...fail.Keyring
    a server unit sets (so units installed before the opt-in existed keep working). macOS and real Windows: never."""
    if _PLATFORM == "darwin" or (_PLATFORM == "win32" and not _under_wine()):
        return False
    return (os.environ.get(ALLOW_PLAINTEXT_ENV) == "1"
            or os.environ.get("PYTHON_KEYRING_BACKEND") == "keyring.backends.fail.Keyring")


def _read_fallback() -> dict[str, str]:
    f = _fallback_file()
    return json.loads(f.read_text()) if f.exists() else {}


def migrate_fallback() -> int:
    """Move every key of state/.secrets.json into the OS keyring and delete the moved keys (the file when empty).
    A key the keyring refuses stays in the file. Values are never printed. Returns how many keys moved."""
    if secret_store() != "keyring":
        return 0
    with _fallback_lock():
        data = _read_fallback()
        moved = 0
        for k, v in list(data.items()):
            try:
                keyring.set_password(SERVICE, k, v)
            except Exception:
                continue
            del data[k]
            moved += 1
        f = _fallback_file()
        if moved and data:
            write_private(f, json.dumps(data))
        elif moved:
            f.unlink()
    return moved


def get_secret(key: str) -> str | None:
    if keyring is not None:
        try:
            v = keyring.get_password(SERVICE, key)
            if v:
                return v
        except Exception:
            pass
    if key not in _read_fallback():
        return None
    # automatic migration only for a person at a terminal: a service (fail backend, no TTY) just reads the file
    if sys.stdin is not None and sys.stdin.isatty() and migrate_fallback():
        return get_secret(key)
    return _read_fallback().get(key)


def fallback_note() -> None:
    """CLI only, once per process: say that secrets sit in the plaintext file and how to move them. Never called from
    get_secret (a service reads secrets all day; the journal must not fill with it)."""
    if _read_fallback() and secret_store() == "keyring":
        print(f"note: secrets are in the plaintext {_fallback_file()}; run `python -m goldbot.ops.accounts migrate` "
              "to move them into the OS keyring", file=sys.stderr)


def set_secret(key: str, value: str) -> str:
    """Store a secret; returns "keyring" or "file". The file is used only when no keyring backend works AND
    GOLDBOT_ALLOW_PLAINTEXT=1 on a non-macOS/Windows host; otherwise RuntimeError (nothing written). Storing an MT5
    password or login (`mt5-<account>`, `mt5-login-<account>`) clears that account's refused-password mark and login
    attempts (goldbot/ops/login_ledger.py): the new credentials may be tried."""
    where = _store_secret(key, value)
    from goldbot.ops.login_ledger import clear_for_secret
    clear_for_secret(key)
    return where


def _store_secret(key: str, value: str) -> str:
    if secret_store() == "keyring":
        try:
            keyring.set_password(SERVICE, key, value)
            return "keyring"
        except Exception:
            pass
    if not _plaintext_allowed():
        raise RuntimeError(f"no working OS keyring to store {key}: install/unlock it (`uv sync`; macOS Keychain, Windows "
                           f"Credential Manager). Plaintext fallback is refused on macOS/Windows and elsewhere needs "
                           f"{ALLOW_PLAINTEXT_ENV}=1 (CI only)")
    with _fallback_lock():
        data = _read_fallback()
        data[key] = value
        write_private(_fallback_file(), json.dumps(data))
    return "file"


def get_credential(key: str, message: str, *, secret: bool = True) -> str:
    """Return the stored secret or ask the owner for it now and store it."""
    v = get_secret(key)
    if v:
        return v
    v = _prompt(message, secret)
    if not v:
        raise RuntimeError(f"no value given for {key}")
    set_secret(key, v)
    return v


# ---------------------------------------------------------------------------- registry
def _accounts_path(path: Path | None) -> Path:
    return path or ACCOUNTS_FILE


def _edit_yaml_line(path: Path, account_id: str, key: str, value: str) -> None:
    """Edit one `key:` line inside one account block, preserving comments and layout."""
    lines = path.read_text().splitlines()
    in_block = False
    for i, line in enumerate(lines):
        if re.match(rf"^  {re.escape(account_id)}:\s*$", line):
            in_block = True
            continue
        if in_block and re.match(r"^  \S", line):
            break
        if in_block and re.match(rf"^    {key}:", line):
            comment = line.split("#", 1)[1] if "#" in line else None
            lines[i] = f"    {key}: {value}" + (f"  #{comment}" if comment else "")
            path.write_text("\n".join(lines) + "\n")
            return
    raise KeyError(f"{account_id}.{key} not found in {path}")


def _check_account_name(name: str) -> None:
    """A name with 5+ digits in a row could carry an MT5 login (the repo is public; names reach the dashboard,
    Telegram /status and the digest), and one over ACCOUNT_ID_MAX_BYTES would not fit the approval buttons (BACKLOG
    63). Plain ValueError giving only the length, never the name."""
    if ACCOUNT_ID_LOGIN.search(name):
        raise ValueError(f"an account name in config/accounts.yaml has 5 or more digits in a row (could be a login): "
                         f"rename it ({len(name)} characters)")
    if len(name.encode("utf-8")) > ACCOUNT_ID_MAX_BYTES:
        raise ValueError(f"an account name in config/accounts.yaml is too long for the Telegram approval buttons: "
                         f"{ACCOUNT_ID_MAX_BYTES} bytes at most, rename it ({len(name.encode('utf-8'))} bytes)")


def rl_variants_unique(accounts: Iterable[Account]) -> None:
    """rl-v1 card section 4 (quant rev 2 T2): "Each account serves exactly one variant and no two accounts serve the same
    one ... Load refuses two accounts with the same `rl_policy.variant`". Raises ValueError naming the variant only."""
    seen: dict[str, int] = {}
    for a in accounts:
        if a.rl_policy is not None:
            seen[a.rl_policy.variant] = seen.get(a.rl_policy.variant, 0) + 1
    if dup := sorted(v for v, n in seen.items() if n > 1):
        raise ValueError(f"config/accounts.yaml: rl_policy variant {', '.join(dup)} is served by more than one account "
                         "(rl-v1 section 4: one variant per account, no two accounts the same)")


def load_accounts(path: Path | None = None, *, logins: bool = True) -> dict[str, Account]:
    """config/accounts.yaml as Account records. `logins` False: a `login: null` stays None (no keyring read), for the
    readers that need only which accounts exist and are enabled (`enabled_account_ids`, polled by the dashboard)."""
    path = _accounts_path(path)
    raw = safe_load_cached(path)                 # parsed once per file version (goldbot/config.py)
    out = {}
    _refused_observe.clear()
    for aid, a in raw["accounts"].items():
        _check_account_name(str(aid))      # before the keyring lookup and the record: the error never echoes it
        if a.get("rl_policy") and not a.get("server_tz"):
            # quant G2: the rl-v1 reward reads this account's server clock and never assumes one
            raise ValueError(f"config/accounts.yaml: account {aid} has rl_policy but no explicit server_tz "
                             "(NY+7 or an IANA zone)")
        login = a.get("login")
        if login is None and logins:
            stored = get_secret(login_key(aid))
            login = int(stored) if stored and stored.strip().isdigit() else None
        server = a.get("server")
        if server is None and a.get("kind") == "observe_only":    # ADR 0063: kept in the keyring, "" when not read
            server = (get_secret(server_key(aid)) or "").strip() if logins else ""
        try:
            out[aid] = Account(account_id=aid, broker=a["broker"], mode=a["mode"], server=server or "", login=login, terminal_path=a["terminal_path"],
                               server_tz=a["server_tz"], symbol=a["symbol"], magic_base=a["magic_base"], enabled=bool(a.get("enabled", False)),
                               daily_loss_limit_abs=a.get("daily_loss_limit_abs"), currency=a.get("currency"),
                               account_class=a.get("account_class"),
                               risk_overrides=a.get("risk_overrides"), approval_mode=a.get("approval_mode", "propose"),
                               cost_probe=CostProbe(**(a.get("cost_probe") or {})),
                               shadow_host=bool(a.get("shadow_host", False)), probe_only=bool(a.get("probe_only", False)),
                               dynamic_limits=a.get("dynamic_limits", False),
                               exploration=Exploration(**(a.get("exploration") or {})),
                               max_positions=a.get("max_positions"), order_timeout_s=a.get("order_timeout_s", 15.0),
                               # demo-limits ADR 2026-11-02 (demo probe_only only; refused elsewhere at load)
                               demo_weekend_flat=a.get("demo_weekend_flat", False),
                               news_blackout_entries=a.get("news_blackout_entries", True),
                               demo_unlimited=bool(a.get("demo_unlimited", False)),     # ADR 0097
                               # ADR 0101/0111: read from the file (before 2026-11-29 it never was, so the flag could
                               # not be set); refused at load off demo (`_model_gate_demo_only`)
                               model_gate=bool(a.get("model_gate", False)),
                               deep_policy=bool(a.get("deep_policy", False)),   # dp-v1 G4: refused at load off demo
                               rl_policy=RlPolicy(**a["rl_policy"]) if a.get("rl_policy") else None,
                               geo_policy=bool(a.get("geo_policy", False)),     # geo-v1: refused at load off demo/icm
                               pilot=PilotRules(**(a.get("pilot") or {})),
                               order_lane=a.get("order_lane", False),    # BACKLOG 135: read by the bridge
                               store_symbol=a.get("store_symbol"), contract_size=a.get("contract_size"),
                               sessions=a.get("sessions", "broker"),
                               pauses=tuple(PauseWindow(**p) for p in a.get("pauses") or ()),
                               weekend_only=bool(a.get("weekend_only", False)),
                               weekend_window=WeekendWindow(**(a.get("weekend_window") or {})),
                               kind=a.get("kind", "trading"),
                               observe_symbols=tuple(a.get("observe_symbols") or ()),
                               instruments=tuple(a.get("instruments") or ()),
                               instrument_magic_index=a.get("instrument_magic_index"),
                               lot=a.get("lot", 0.01))     # ADR 0125 4a: the account's lot setting
        except ValidationError as exc:
            if a.get("kind") != "observe_only":
                raise
            # trading-safety review of PR 236: a broken observe_only block is dropped alone (ERROR, health warns), so
            # it never stops every service and is never returned as an account at all
            why = "; ".join(str(e.get("msg", "")) for e in exc.errors()) or "invalid"
            _refused_observe[aid] = why
            log.error("config/accounts.yaml: observe_only account %s refused at load and dropped: %s", aid, why)
    rl_variants_unique(out.values())
    if pooled := pooled_brokers(out.values()):
        raise ValueError("broker key " + ", ".join(pooled) + " is shared by an always-open account and a weekday "
                         "account in config/accounts.yaml: evidence, costs and weights are keyed by broker, so the "
                         "24/7 symbol would pool with weekday gold. Give the always-open account its own broker key "
                         "(ADR 0062)")
    if clash := magic_clashes(out.values()):
        raise ValueError(f"config/accounts.yaml: {clash}")
    if clash := cohort_clashes(out.values()):
        raise ValueError(f"config/accounts.yaml: {clash}")
    if shared := shared_arm_problems(out.values()):
        raise ValueError("config/accounts.yaml: " + "; ".join(shared))
    hosts =[a for a in out.values() if a.enabled and a.shadow_host]
    if len(hosts) > 1:      # ADR 0037 amendment 4: one shadow book, one host; two would trade it twice
        raise ValueError(f"{len(hosts)} enabled accounts are the shadow host in config/accounts.yaml: exactly one may "
                         f"be (move shadow_host and cost_probe off the other, ADR 0037 amendment 4)")
    if twins := shared_logins(out.values()):
        raise ValueError("enabled accounts " + "; ".join(" and ".join(t) for t in twins) + " resolve to the same MT5 "
                         "login and server in the keyring: one terminal would trade as two accounts under two sets of "
                         "limits. Store the right login (python -m goldbot.ops.accounts set mt5-login-<account>) or "
                         "disable one")
    return out


# ADR 0063: observe_only accounts the last load_accounts dropped (account id -> why), for health's `observe` line
_refused_observe: dict[str, str] = {}


def refused_observe_accounts() -> dict[str, str]:
    """The observe_only accounts the last `load_accounts` refused and dropped, with the reason (no secret in it)."""
    return dict(_refused_observe)


def observe_login_clash(acc: Account, accounts: Iterable[Account]) -> str | None:
    """Trading-safety review of PR 236: why a TRADING account must not be unlocked or served, when its known (login,
    server) equal an observe_only account's (the owner's live account read with the investor password must never also
    be traded under another name); None otherwise. Compared in memory; neither value is in the reason."""
    if acc.is_observe_only or acc.login is None or not acc.server:
        return None
    for o in accounts:
        if o.is_observe_only and o.login is not None and int(o.login) == int(acc.login) and o.server == acc.server:
            return (f"{acc.account_id} resolves to the same MT5 login and server as the observe_only account "
                    f"{o.account_id} (ADR 0063): it is read, never traded; store another login or leave it disabled")
    return None


def instrument_magic_base(acc: Account, instrument: str) -> int:
    """The first magic of `instrument` on `acc`: XAUUSD keeps `magic_base` (byte-identical), every other instrument
    `goldbot.instruments.instrument_magic_base` of the account's index. KeyError for an instrument it does not list."""
    from goldbot.instruments import GOLD, registry
    from goldbot.instruments import instrument_magic_base as base_of
    if instrument == GOLD:
        return acc.magic_base
    if instrument not in acc.instruments or acc.instrument_magic_index is None:
        raise KeyError(f"{acc.account_id} does not trade {instrument!r}")
    return base_of(acc.instrument_magic_index, registry().get(instrument))


def magic_clashes(accounts: Iterable[Account]) -> str | None:
    """Why two accounts' magics could collide, None when none can: two accounts with one `instrument_magic_index`
    (their instrument ranges would be one), or a gold `magic_base` range reaching the instrument ranges. Positions are
    reconciled by magic, so a shared number would adopt another account's position."""
    from goldbot.instruments import MAGIC_INSTRUMENT_BASE
    seen: dict[int, str] = {}
    for a in accounts:
        if a.magic_base + 99 >= MAGIC_INSTRUMENT_BASE:
            return f"{a.account_id}: magic_base {a.magic_base} reaches the instrument magics ({MAGIC_INSTRUMENT_BASE}+)"
        i = a.instrument_magic_index
        if i is not None and i in seen:
            return f"{seen[i]} and {a.account_id} share instrument_magic_index {i}: their magics would collide"
        if i is not None:
            seen[i] = a.account_id
    return None


def cohort_shared(a: Account, b: Account, arm_id: str) -> bool:
    """Whether `arm_id` may be named by both accounts' cohorts (prereg-amendment-2026-12-01-vantage-learning-cohort.md
    section 5, trading-safety V2): the pair is COHORT_SHARED's, on two brokers, the id is in its frozen set, both
    cohorts name it and both accounts are demo and probe_only. Each account's orders are then bound by its own
    cohort's caps."""
    allowed = COHORT_SHARED.get(frozenset({a.account_id, b.account_id}), frozenset())
    return (arm_id in allowed and a.broker != b.broker
            and all(x.exploration.cohort is not None and arm_id in x.exploration.cohort.arms
                    and x.mode == "demo" and x.probe_only for x in (a, b)))


def control_shared(a: Account, b: Account, arm_id: str) -> bool:
    """Whether `arm_id` may be registered on both accounts as a replay-only control (SHARED_REPLAY_CONTROLS): the pair is
    listed, on two brokers, the id is in its frozen set and both accounts are demo and probe_only. The spec side (a
    `role: control, control_mode: replay_only` row) is `engine.exploration.shared_control_problems`'s, at engine start."""
    allowed = SHARED_REPLAY_CONTROLS.get(frozenset({a.account_id, b.account_id}), frozenset())
    return (arm_id in allowed and a.broker != b.broker
            and all(x.mode == "demo" and x.probe_only for x in (a, b)))


def shared_control_problems(registered: Collection[str], specs: Mapping[str, Any]) -> dict[str, str]:
    """Learning lane 1 (2026-12-11): a SHARED_REPLAY_CONTROLS id registered on an account must be a spec `role: control,
    control_mode: replay_only` row (recorded refused, never queued or sent), so the pair rule can never let an order
    out on a second account. Arm id -> its problem; `engine.exploration.config_for` demotes those rows at engine start and
    raises them everywhere else (kept here beside the frozen set: exploration.py is line-capped). An id with no spec row is dropped by the load (it can send
    nothing) and is not judged here. `specs`: arm id -> spec row (`research.arms.SpecArm`, read by attribute)."""
    listed: set[str] = set().union(*SHARED_REPLAY_CONTROLS.values())
    out: dict[str, str] = {}
    for arm_id in sorted(set(registered) & listed):
        spec = specs.get(arm_id)
        if spec is not None and not (spec.role == "control" and spec.control_mode == "replay_only"):
            out[arm_id] = (f"shared replay-only control {arm_id} is not a replay_only control row in the spec "
                           "(ops.accounts.SHARED_REPLAY_CONTROLS)")
    return out


def cohort_clashes(accounts: Iterable[Account]) -> str | None:
    """ADR 0095 ("real demo orders again on icm-probe only"): why a learning cohort's orders could leave its account,
    None when they cannot: a cohort arm registered on any other account, or named by two accounts' cohorts, except an
    id `cohort_shared` allows (the frozen icm-probe / vantage-demo pair, each bound by its own cohort)."""
    accs = list(accounts)
    for a in accs:
        co = a.exploration.cohort
        if co is None:
            continue
        for b in accs:
            if b.account_id == a.account_id:
                continue
            if both := sorted(x for x in set(co.arms) & set(b.exploration.arms) if not cohort_shared(a, b, x)):
                return f"cohort arms {both} of {a.account_id} are also registered on {b.account_id} (ADR 0095)"
    return None


def shared_arm_problems(accounts: Iterable[Account]) -> list[str]:
    """prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md section 3 (trading-safety R3): "One arm id may be
    registered on more than one enabled exploration account only if" it is an rl-v1 row or its replay-only control
    (SHARED_RL_ARMS) and every account holding it is a variant account (`RL_VARIANT_ACCOUNT`), demo and probe_only; or
    every pair of its holders is one `cohort_shared` allows (two brokers, so at most one account per broker). Every
    account with exploration enabled is judged, switched on or not (switching an account on runs no other load check).
    One problem per refused id, sorted; `load_accounts` raises them, so a config edit fails in CI before a host reads
    it."""
    holders: dict[str, list[Account]] = {}
    for a in accounts:
        if a.exploration.enabled:
            for arm_id in a.exploration.arms:
                holders.setdefault(arm_id, []).append(a)
    out: list[str] = []
    variant_accounts = set(RL_VARIANT_ACCOUNT.values())
    for arm_id, held in sorted(holders.items()):
        if len(held) < 2:
            continue
        rl_ok = arm_id in SHARED_RL_ARMS and all(
            a.account_id in variant_accounts and a.mode == "demo" and a.probe_only for a in held)
        cohort_ok = all(cohort_shared(a, b, arm_id) for i, a in enumerate(held) for b in held[i + 1:])
        control_ok = all(control_shared(a, b, arm_id) for i, a in enumerate(held) for b in held[i + 1:])
        if not (rl_ok or cohort_ok or control_ok):
            out.append(f"arm {arm_id} is registered on {', '.join(sorted(a.account_id for a in held))}: one id runs on "
                       "one account unless it is an rl-v1 row or its replay-only control on variant accounts, a "
                       "cohort arm or a listed replay-only control of the frozen icm-probe / vantage-demo pair (ADR "
                       "0043 amendment 2026-10-26, prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md)")
    return out


def pooled_brokers(accounts: Iterable[Account]) -> list[str]:
    """Broker keys held by both an always-open account and a weekday account, listed or not (ADR 0062): the learner,
    the label replay and `jobs.broker_cost_table` key evidence and costs by broker, so a shared key would pool the
    24/7 symbol's weekend fills with weekday gold. Sorted."""
    kinds: dict[str, set[str]] = {}
    for a in accounts:
        kinds.setdefault(a.broker, set()).add(a.sessions)
    return sorted(b for b, k in kinds.items() if len(k) > 1)


def shared_logins(accounts: Iterable[Account]) -> list[tuple[str, ...]]:
    """Groups of ENABLED accounts with the same known (login, server), account ids sorted (data-engineer 2026-10-30:
    icm-probe's terminal ran on icm-demo's login for a week and every check passed, because each account was verified
    against its own keyring login and both held one number). Compared in memory only: the login is never returned,
    printed or logged. An account without a login (not resolved, or `logins=False`) is not compared."""
    by: dict[tuple[int, str], list[str]] = {}
    for a in accounts:
        if a.enabled and a.login is not None:
            by.setdefault((int(a.login), a.server), []).append(a.account_id)
    return sorted(tuple(sorted(ids)) for ids in by.values() if len(ids) > 1)


def login_key(account_id: str) -> str:
    return f"mt5-login-{account_id}"


def server_key(account_id: str) -> str:
    """ADR 0063: the MT5 server of an observe_only account (`server: null` in the public yaml)."""
    return f"mt5-server-{account_id}"


def save_login(account_id: str, login: int) -> None:
    """The login number goes to the keyring, never to config/accounts.yaml (tracked in a public repo)."""
    set_secret(login_key(account_id), str(int(login)))


def bridge_token_key(account_id: str) -> str:
    return f"mt5-bridge-token-{account_id}"


def bridge_endpoint(account_id: str) -> tuple[str, str] | None:
    """(url, token) of the MT5 bridge for this account (goldbot/execution/bridge.py), from the keyring; None when the
    terminal runs on this machine. Neither value is ever in the repository."""
    url = get_secret(f"mt5-bridge-url-{account_id}")
    token = get_secret(bridge_token_key(account_id))
    return (url, token) if url and token else None


def verify_terminal_account(acc: Account, info: Any) -> str | None:
    """Why the terminal's logged-in account must not be traded as `acc`, or None when it matches: the login (when
    known), the server, demo vs real, and a hedging margin mode. A terminal on its own saved login (the Wine bridge)
    could otherwise trade a live account under a demo account's limits, past the phase gate. The engine keys one
    position per order ticket (review MEDIUM-1 follow-up): on a netting or exchange account fills join one position per
    symbol, so anything but hedging is refused, and so is a mode the terminal does not report (an older bridge)."""
    if acc.login is None:
        return f"no login stored for {acc.account_id} (python -m goldbot.ops.accounts add {acc.account_id})"
    if int(info.login) != int(acc.login):
        return f"terminal is logged in to another account than {acc.account_id}"
    if str(info.server) != acc.server:
        # security review of PR 236: neither server name is shown (a live server is kept out of logs and alerts)
        return f"terminal server mismatch: the terminal is not on {acc.account_id}'s configured server"
    want = "demo" if acc.mode == "demo" else "real"
    if info.trade_mode != want:
        return f"terminal account is {info.trade_mode or 'unknown'}, {acc.account_id} is {acc.mode}"
    have = str(getattr(info, "currency", "") or "").strip().upper()
    if acc.currency is not None and have != acc.currency:
        return f"terminal account currency is {have or 'unknown'}, {acc.account_id} is {acc.currency}"
    if acc.is_observe_only:
        # ADR 0063: the investor (read-only) login reports trading disallowed. Allowed means the master password
        # was stored; unknown (an older bridge) is refused too. No margin rule: an observed account opens nothing
        allowed = getattr(info, "trade_allowed", None)
        if allowed is None:
            return (f"{acc.account_id} is observe_only and the terminal does not report whether trading is allowed: "
                    "an investor login cannot be confirmed (bridge older than protocol v9)")
        if allowed:
            return (f"{acc.account_id} is observe_only but the terminal may trade: it is logged in with the master "
                    f"password; store the investor password (accounts add {acc.account_id})")
        return None
    margin = getattr(info, "margin_mode", None)
    if margin is None:          # a v3 bridge does not report it (review LOW-A: say what to do)
        return ("terminal margin mode unknown (not reported; the engine needs a hedging account): bridge older than "
                "protocol v4: deploy the MT5 box first")
    if margin != "hedging":
        return f"terminal account margin mode is {margin}; the engine needs a hedging account"
    return None


def secret_store() -> str:
    """"keyring" when the OS keyring takes writes, "file" when secrets fall back to state/.secrets.json."""
    if keyring is None:
        return "file"
    try:
        keyring.get_password(SERVICE, "__probe__")
        return "file" if "fail" in type(keyring.get_keyring()).__module__ else "keyring"
    except Exception:
        return "file"


def password_prompt(acc: Account) -> str:
    """The MT5 password prompt; an observe_only account asks for its investor password (ADR 0063)."""
    if acc.is_observe_only:
        return f"MT5 {INVESTOR_PROMPT} for {acc.account_id} (login {acc.login}, {acc.server})"
    return f"MT5 password for {acc.account_id} (login {acc.login}, {acc.server})"


def account_password(acc: Account) -> str:
    return get_credential(f"mt5-{acc.account_id}", password_prompt(acc))


def stored_password(acc: Account) -> str | None:
    """The account's MT5 password from the keyring (`mt5-<account_id>`, as `add` stores it), or None; never prompts
    (the MT5 box login in goldbot/ops/login.py runs in services with no one to ask)."""
    return get_secret(f"mt5-{acc.account_id}")


def ensure_server(acc: Account) -> Account:
    """ADR 0063: an observe_only account's MT5 server is asked once and kept in the keyring, never in the yaml."""
    if acc.is_observe_only and not acc.server:
        v = _prompt(f"MT5 server name of {acc.account_id} (exactly as the terminal lists the live server)",
                    secret=False).strip()
        if not v:
            raise RuntimeError(f"no server given for {acc.account_id}")
        set_secret(server_key(acc.account_id), v)
        acc.server = v
    return acc


def ensure_login(acc: Account) -> Account:
    if acc.login is None:
        v = _prompt(f"MT5 login number for {acc.account_id} ({acc.server})", secret=False)
        save_login(acc.account_id, int(v))
        acc.login = int(v)
    return acc


# The four roadmap gates in order; passing gate i puts the system in phase i + 1 (0 foundation, 1 backtest,
# 2 paper on demo accounts, 3 tiny live, 4 full size).
GATES = ("foundation_to_backtest", "backtest_to_paper", "paper_to_tiny_live", "tiny_live_to_full_size")


def phase_state() -> dict:
    return json.loads(PHASE_FILE.read_text()) if PHASE_FILE.exists() else {"phase": 0, "gates_passed": []}


def gate_unmet(gate: str) -> list[str]:
    """Why `gate` is not met on the evidence of this install now (the required items `run.py gates` prints as not met);
    empty when it is met. Anything that stops the evaluation is itself a reason (fail closed)."""
    try:
        import pandas as pd

        from goldbot.config import load_settings
        from goldbot.ops.gates_phase import report_now
        rep = report_now(PHASE_FILE.parent, load_settings(), pd.Timestamp.now(tz="UTC"))
        status = next(g for g in rep.gates if g.gate == gate)
        if status.met:
            return []
        return [f"{i.name} ({i.evidence})" for i in status.items if i.required and not i.met] + rep.errors
    except Exception as exc:              # noqa: BLE001 - never record or unlock on a fault of the evaluation itself
        return [f"the gate cannot be evaluated ({type(exc).__name__})"]


def record_gate(gate: str, evidence: str, path: Path | None = None) -> dict:
    """Record a passed roadmap gate in phase_state.json (atomically): appended to `gates_passed`, with a timestamp and
    the evidence (a file path is recorded with its sha256) in `gate_log`. Refuses unknown names, a gate recorded twice
    and a gate whose predecessor has not passed, and a gate that `run.py gates` shows not met (`gate_unmet`; finding
    GATE-LOST-RECORD). Raises ValueError on refusal. It never enables a live account; that still needs `unlock_live`
    and the typed phrase."""
    path = path or PHASE_FILE
    if gate not in GATES:
        raise ValueError(f"unknown gate {gate!r}; known: {', '.join(GATES)}")
    if not evidence.strip():
        raise ValueError("evidence is required")
    st: dict[str, Any] = json.loads(path.read_text()) if path.exists() else {"phase": 0, "gates_passed": []}
    passed = list(st.get("gates_passed", []))
    if gate in passed:
        raise ValueError(f"gate {gate} is already recorded")
    i = GATES.index(gate)
    if i > 0 and GATES[i - 1] not in passed:
        raise ValueError(f"gate {GATES[i - 1]} must be recorded before {gate}")
    if unmet := gate_unmet(gate):
        raise ValueError(f"gate {gate} is not met on the evidence (run.py gates): " + "; ".join(unmet))
    ev: dict[str, str] = {"text": evidence}
    f = Path(evidence)
    if f.is_file():
        ev = {"path": str(f.resolve()), "sha256": hashlib.sha256(f.read_bytes()).hexdigest()}
    st["gates_passed"] = passed + [gate]
    st["phase"] = max(int(st.get("phase", 0)), i + 1)
    st.setdefault("gate_log", []).append({"gate": gate, "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                          "evidence": ev})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(st, indent=2))
    os.replace(tmp, path)
    return st


def tiny_live_risk(acc: Account) -> bool:
    """True when the account trades at the tiny-live risk per trade: a live account before the full-size gate, or
    whenever the phase file cannot be read (the smaller risk is the safe default). Demo accounts use the normal risk."""
    if not acc.is_live:
        return False
    try:
        return "tiny_live_to_full_size" not in phase_state().get("gates_passed", [])
    except (ValueError, OSError, AttributeError):
        return True


def _live_blockers() -> list[str]:
    """findings.live_blockers for this install; anything unreadable is itself a blocker (fail closed)."""
    try:
        import pandas as pd

        from goldbot.ops.findings import live_blockers
        # the reviewed file, not `settings.findings.path`: a local setting must not point the unlock at another register
        return live_blockers(ROOT / "config" / "findings.yaml", ROOT / "state", pd.Timestamp.now(tz="UTC"),
                             repo_root=ROOT)
    except Exception as exc:              # noqa: BLE001 - never unlock on a fault of the check itself
        return [f"the findings register cannot be read ({type(exc).__name__})"]


def unlock_live(account_id: str, confirmation: str, path: Path | None = None) -> bool:
    """Enable a live account only after the paper->tiny-live gate has passed and with a typed phrase. An observe_only
    account is never unlocked (ADR 0063): it trades only after a qualified family, a reviewed change of its kind,
    the owner's unlock and the phase gate. The gate is evaluated again here, so one recorded on evidence that is since
    lost, or before the evidence was checked, unlocks nothing. Refused too while a finding tagged `blocks_live` in config/findings.yaml is
    not closed, or when that cannot be read."""
    try:
        loaded = load_accounts(path)
    except (ValueError, OSError, KeyError) as exc:
        print(f"refused: config/accounts.yaml cannot be read ({type(exc).__name__})")
        return False
    acc = loaded.get(account_id)
    if account_id in _refused_observe or (acc is not None and acc.is_observe_only):
        print(f"refused: {account_id} is observe_only (ADR 0063): it is read, never traded")
        return False
    if acc is not None and (clash := observe_login_clash(acc, loaded.values())):
        print(f"refused: {clash}")
        return False
    st = phase_state()
    if "paper_to_tiny_live" not in st.get("gates_passed", []):
        print("refused: the paper -> tiny-live gate has not passed (state/phase_state.json)")
        return False
    if unmet := gate_unmet("paper_to_tiny_live"):
        print("refused: the paper -> tiny-live gate is recorded but not met on the evidence now (run.py gates): "
              + "; ".join(unmet))
        return False
    if blockers := _live_blockers():
        print("refused: open prerequisites of a live unlock (config/findings.yaml): " + "; ".join(blockers))
        return False
    if confirmation != f"ENABLE LIVE {account_id}":
        print("refused: confirmation phrase mismatch")
        return False
    _edit_yaml_line(_accounts_path(path), account_id, "enabled", "true")
    return True


def enabled_accounts(mode: str | None = None, *, logins: bool = True,
                     loaded: dict[str, Account] | None = None) -> list[Account]:
    """`loaded`: accounts already read by `load_accounts` (not read again)."""
    # ADR 0063: an observe_only account is never returned, whatever its flags say (it is read, never traded)
    accs = [a for a in (load_accounts(logins=logins) if loaded is None else loaded).values()
            if a.enabled and not a.is_observe_only]
    if mode:
        accs = [a for a in accs if a.mode == mode]
    # safety: live accounts are never returned unless the gate has passed, whatever the yaml says
    if "paper_to_tiny_live" not in phase_state().get("gates_passed", []):
        accs = [a for a in accs if not a.is_live]
    return accs


class AccountIds(FrozenRecord):
    """Which accounts config/accounts.yaml lists, and which of them `enabled_accounts` returns."""
    listed: frozenset[str]
    enabled: frozenset[str]


def observe_accounts(*, logins: bool = False, loaded: dict[str, Account] | None = None) -> list[Account]:
    """ADR 0063: the observe_only accounts (read by the collector and health; never by an engine)."""
    return [a for a in (load_accounts(logins=logins) if loaded is None else loaded).values() if a.is_observe_only]


def account_ids() -> AccountIds | None:
    """The listed and the enabled ids (as `enabled_accounts`: live ones only after the phase gate), without the
    keyring; None when config/accounts.yaml cannot be read (health's `accounts` check FAILs on that and names it)."""
    try:
        accs = load_accounts(logins=False)
        return AccountIds(listed=frozenset(accs), enabled=frozenset(a.account_id for a in enabled_accounts(loaded=accs)))
    except Exception as exc:               # noqa: BLE001 - any config fault: the callers fall back to every file
        log.warning("accounts.yaml unreadable (%s): engine state files are not filtered", type(exc).__name__)
        return None


def enabled_account_ids() -> frozenset[str] | None:
    """The ids `enabled_accounts` returns, without the keyring; None when config/accounts.yaml cannot be read."""
    ids = account_ids()
    return None if ids is None else ids.enabled


def engine_state_files(state_dir: str | Path, enabled: Collection[str] | None = None) -> list[Path]:
    """state/engine_<account>.json of the ENABLED accounts only, sorted: what the dashboard, Telegram (status,
    proposal budget, digest), deploy notes and health show. A disabled account's leftover file is ignored entirely,
    never shown, never blocking, never in a loss budget or tile (owner bug 2026-10-20: a stale engine_icm-probe.json
    from a brief run showed "Entries blocked: Engine not reporting (icm-probe)"). An enabled account whose file is
    missing or stale is not affected: it still shows "Engine not reporting".

    An account accounts.yaml does not list at all is shown while its file was written within UNLISTED_FRESH_S (an
    engine running ahead of the brain's config is never hidden), hidden once older (a retired account's leftover).
    `enabled` None: accounts.yaml's enabled accounts; health passes its own. When accounts.yaml cannot be read every
    file is returned (fail open: a config error must not hide a running engine from the risk view). Reporting only:
    the supervisor keeps reading every file (goldbot/risk/supervisor.py), where a leftover only tightens."""
    files = sorted(Path(state_dir).glob(f"{ENGINE_FILE_PREFIX}*.json"))
    ids = account_ids()
    if ids is None:
        return files
    on = ids.enabled if enabled is None else frozenset(enabled)
    now = time.time()

    def shown(f: Path) -> bool:
        acct = f.stem.removeprefix(ENGINE_FILE_PREFIX)
        if acct in on:
            return True
        if acct in ids.listed:
            return False
        try:
            return now - f.stat().st_mtime <= UNLISTED_FRESH_S
        except OSError:                    # removed meanwhile
            return False
    return [f for f in files if shown(f)]


# ---------------------------------------------------------------------------- CLI
MAX_PIPED_SECRET = 8192          # far beyond any cookie or token; a larger input is not one secret


def read_piped_secret(stream: Any) -> str:
    """One secret from a pipe (`set <key> --stdin`): the whole input with surrounding whitespace removed. Refused
    (ValueError, the value never in the message) when stdin is a terminal (use the hidden prompt), empty (the
    sending side failed: nothing is stored), more than one line, or oversized."""
    if stream is None or stream.isatty():
        raise ValueError("--stdin reads a pipe, not a terminal: drop --stdin to get the hidden prompt")
    raw = stream.read(MAX_PIPED_SECRET + 1)
    if len(raw) > MAX_PIPED_SECRET:
        raise ValueError(f"piped value longer than {MAX_PIPED_SECRET} characters: not stored")
    value = raw.strip()
    if not value:
        raise ValueError("nothing arrived on stdin (the sending side failed?): not stored")
    if "\n" in value or "\r" in value:
        raise ValueError("piped value has more than one line: not stored")
    return value


def _is_pipe(out: Any) -> bool:
    """True only when `out` is a pipe or a socket (os.fstat): a terminal, a regular file (`> file`) or an object
    without a file descriptor is not."""
    import stat
    try:
        mode = os.fstat(out.fileno()).st_mode
    except (AttributeError, OSError, ValueError):
        return False
    return stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)


def export_secret(key: str, out: Any) -> None:
    """Write one stored secret to `out` for a pipe (`export <key> | ssh ... set <key> --stdin`) and nowhere else: a
    terminal or a regular file is refused, so the value cannot land on screen, in scrollback or on disk. A pipe into a
    printing command (`| cat`) cannot be told apart: pipe it only into ssh (RUNBOOK 2.7d). Missing key: KeyError."""
    if not _is_pipe(out):
        raise ValueError("export writes to a pipe only (e.g. `| ssh <host> goldbot accounts set <key> --stdin`)")
    value = get_secret(key)
    if not value:
        raise KeyError(key)
    out.write(value)
    out.flush()


def main(argv: list[str]) -> int:
    fallback_note()
    if not argv or argv[0] == "list":
        for a in load_accounts().values():
            has_pw = "yes" if get_secret(f"mt5-{a.account_id}") else "no"
            print(f"{a.account_id:14} {a.broker:8} {a.mode:5} enabled={a.enabled!s:5} login={a.login} password_stored={has_pw}")
        return 0
    cmd = argv[0]
    if cmd == "add":
        acc = ensure_login(ensure_server(load_accounts()[argv[1]]))
        pw = _prompt(password_prompt(acc), secret=True)
        set_secret(f"mt5-{acc.account_id}", pw)
        print(f"stored credentials for {acc.account_id} in the OS keyring")
        return 0
    if cmd == "bridge-serve":
        import secrets
        aid = argv[1]
        ensure_login(load_accounts()[aid])          # the bridge serves only the account with this login
        set_secret(f"mt5-bridge-listen-{aid}", _prompt("bridge listen address host:port (127.0.0.1:8765; reached through the SSH tunnel)", secret=False))
        token = secrets.token_urlsafe(32)
        set_secret(bridge_token_key(aid), token)
        if secret_store() == "file":
            print(f"note: no OS keyring here; secrets are in {_fallback_file()} (owner-only file, not encrypted)")
        print(f"bridge token for {aid} (enter it on the engine machine with bridge-use; shown only now):\n{token}")
        return 0
    if cmd == "bridge-use":
        aid = argv[1]
        set_secret(f"mt5-bridge-url-{aid}", _prompt("bridge URL (http://127.0.0.1:8765, the tunnel's local end)", secret=False))
        set_secret(bridge_token_key(aid), _prompt("bridge token (from bridge-serve)", secret=True))
        ensure_login(load_accounts()[aid])          # the engine checks the terminal is logged in to this login
        if secret_store() == "file":
            print(f"note: no OS keyring here; secrets are in {_fallback_file()} (owner-only file, not encrypted)")
        print(f"engine for {aid} will use the bridge")
        return 0
    if cmd == "set":
        if "--stdin" in argv[2:]:
            try:
                value = read_piped_secret(sys.stdin)
            except ValueError as exc:
                print(f"refused: {exc}", file=sys.stderr)
                return 1
        else:
            value = _prompt(f"value for {argv[1]}", secret=True)
        where = set_secret(argv[1], value)
        print(f"stored {argv[1]} in the OS keyring" if where == "keyring"
              else f"stored {argv[1]} in {_fallback_file()} (plaintext, owner-only file)")
        return 0
    if cmd == "export":
        try:
            export_secret(argv[1], sys.stdout)
        except KeyError:
            print(f"refused: {argv[1]} is not stored here", file=sys.stderr)
            return 1
        except ValueError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 1
        return 0
    if cmd == "migrate":
        print(f"moved {migrate_fallback()} secret(s) from state/.secrets.json into the OS keyring")
        return 0
    if cmd == "unlock-live":
        phrase = _prompt(f"type exactly: ENABLE LIVE {argv[1]}", secret=False)
        return 0 if unlock_live(argv[1], phrase) else 1
    print(__doc__)
    return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
