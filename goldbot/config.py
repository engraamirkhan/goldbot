from __future__ import annotations

import logging
import pickle
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

if TYPE_CHECKING:
    import pandas as pd

    from goldbot.instruments import InstrumentSpec

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SETTINGS = ROOT / "config" / "settings.yaml"

log = logging.getLogger(__name__)

# Settings of retired features (2026-11-02, owner: "focus on the main goal"): the TradingView chart path (direct pull,
# webhook, cross-feed job, chart-value timing), and the scheduled staff agents. Every section refuses an unknown key,
# so a server whose own settings.local.yaml still carries one would stop every service at the next deploy; these
# paths are dropped with a warning instead. Any other unknown key is still refused.
RETIRED_KEYS: tuple[tuple[str, ...], ...] = (
    ("tv_pull",), ("webhook",),
    ("scheduler", "agents_daily"), ("scheduler", "agents_weekly"), ("scheduler", "agents_presession"),
    ("scheduler", "tv_reconcile"), ("tv", "max_lag_s"), ("tv", "min_bar_match"),
    # ADR 0083 (BACKLOG 142, 2026-11-14): the scheduled research jobs with no live reader and no consumer
    ("scheduler", "gap_watch"), ("scheduler", "monthly_research"), ("scheduler", "cpcv_quarterly"),
    ("scheduler", "autodisc_nightly"), ("gaps",),
)

TF_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "2h": 7200,         # TF-2h (data item, 2026-11-26): research cell bar rule, UTC-clock floor like 1h/4h
    "4h": 14400,
    "1d": 86400,
    "1w": 7 * 86400,
}


Timeframe = Literal["1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w"]
# Timeframes an agent may decide on live: each needs a walk-forward window (the Saturday retrain) and the engine must
# hold enough 1m history for 120 of its bars. 1d is research-only: the engine keeps ~62 trading days of 1m bars
# (EngineConfig.max_bars_in_memory), so a daily agent would never get a frame.
DecisionTimeframe = Literal["15m", "1h", "4h"]


class _Section(BaseModel):
    """settings.yaml is validated strictly: an unknown or misspelt key fails at load, not at 3 a.m."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class DayAnchor(_Section):
    tz: str
    time: str = Field(pattern=r"^\d{2}:\d{2}$")


# The only values Settings accepts for each day anchor (BACKLOG 57): (tz, time, what the code does at that time).
_FIXED_DAY_ANCHORS: dict[str, tuple[str, str, str]] = {
    "risk_day_anchor": ("UTC", "00:00", "the loss caps reset at 00:00 UTC in code (timeutil.risk_day)"),
    "feature_day_anchor": ("America/New_York", "13:30",
                           "daily bars and features close at 13:30 New York in code (timeutil.feature_day)"),
}


class Timeframes(_Section):
    decision: list[DecisionTimeframe]
    context: list[Timeframe]


class BrokerSettings(_Section):
    server_tz: str
    symbol_map: dict[str, str]
    magic_base: int
    canonical_costs: bool = False


class FeatureSettings(_Section):
    max_live_features: int = Field(40, ge=1, le=40)   # design cap: never more than 40 live features
    version: str


class LabelSettings(_Section):
    embargo_days: dict[DecisionTimeframe, int]
    purge_days: dict[DecisionTimeframe, int]


class WalkForwardWindow(_Section):
    train_months: int = Field(gt=0)
    test_months: int = Field(gt=0)
    step_months: int = Field(gt=0)


class Tier2Blackout(_Section):
    """BACKLOG 18 (playbook G-3): "Tier-2 USD events (PPI, retail sales, ISM, GDP, JOLTS, claims, FOMC minutes, Fed
    chair) get a -5/+15 min entry blackout from config". From the live calendar (store table calendar_events, the
    archived Forex Factory feed, tiers from goldbot/data/econ_calendar.py). Entries only; with no calendar to judge by,
    entries are refused (`calendar_unavailable`). Off until the owner adopts it."""

    enabled: bool = False
    before_min: int = Field(5, ge=0)
    after_min: int = Field(15, ge=0)


class Blackout(_Section):
    before_min: int = Field(ge=0)
    after_min: int = Field(ge=0)
    events: list[str]
    tier2: Tier2Blackout = Field(default_factory=Tier2Blackout)


class ReopenSettings(_Section):
    """BACKLOG 17 (playbook G-2): "No entries for 15 min after each daily reopen and 30 min after the weekly open"
    (the minutes are the owner's to set). The reopen is read from the broker session table (D13; the static table
    otherwise), so it follows the server clock's DST. A reopen after a closure of 12 h or more (the weekend, a holiday
    closure) takes the weekly window. Entries only; off until the owner adopts it."""

    enabled: bool = False
    after_daily_reopen_min: int = Field(10, ge=0)
    after_monday_open_min: int = Field(30, ge=0)


class HolidaySettings(_Section):
    """BACKLOG 17 (playbook G-2): "Holiday calendar ...: no entries on those days". The days come from a versioned
    list in config (`file`, relative to the repo root), keyed by broker server date (midnight = 17:00 New York, the CME
    trading-day roll). A missing, unreadable or expired list refuses entries (`calendar_unavailable`). Entries only;
    off until the owner adopts it."""

    enabled: bool = False
    file: str = "config/holidays_cme_metals.yaml"


class ThrottleSettings(_Section):
    """BACKLOG 21 (playbook G-6), the system analogue of revenge trading and overtrading: per agent per account,
    after `loss_streak` consecutive full losses no entries until `cooldown_bars` bars of its timeframe pass or a real
    shadow win of its live model entered after the last loss (the count persists past the cooldown until such a win);
    at most `max_entries_per_day_per_agent` entries per risk day. Checked at every entry decision; never exits.
    Off until the owner sets the thresholds (risk-policy values: playbook section 7)."""

    enabled: bool = False
    loss_streak: int = Field(3, ge=1)
    cooldown_bars: int = Field(4, ge=1)
    max_entries_per_day_per_agent: int = Field(3, ge=1)


class HeatSettings(_Section):
    """BACKLOG 19 (playbook G-4: "sum of open risk ... <= the configured cap; same-side positions of different agents
    count as one bet"), per account: an entry is refused when the open positions' remaining stop risk plus its own
    exceeds `max_open_risk` x equity, or once `max_same_direction` positions on its side are open. Entries only; exits
    are never gated. Off until the owner sets the values (risk-policy values: playbook section 7)."""

    enabled: bool = False
    max_open_risk: float = Field(0.02, gt=0, lt=1)
    max_same_direction: int = Field(2, ge=1)


class DemoFloor(_Section):
    """ADR 0097 (owner 2026-11-25: "there are no limits anymore for demo accounts", "allow absolutely anything"): the
    one guard left on a `demo_unlimited` account, because a wiped demo balance stops all learning. New entries are
    refused `demo_equity_floor` while equity is below `min_equity_frac` x the closed-balance high-water mark, and
    `demo_margin_floor` when the margin level after the trade (equity / (margin used + its margin), the broker's own
    figure; 1:20 when the broker cannot answer) would fall below `min_margin_level`. Entries only; exits are never
    gated. `enabled: false` switches it off (the broker's own margin call and stop-out remain)."""

    enabled: bool = True
    min_equity_frac: float = Field(0.2, gt=0, lt=1)
    min_margin_level: float = Field(2.0, ge=1.0)


class RiskSettings(_Section):
    risk_per_trade: float = Field(gt=0, le=0.01)
    risk_per_trade_tiny_live: float = Field(gt=0, le=0.01)
    multiplier_bounds: tuple[float, float]
    daily_cap: float = Field(gt=0, lt=1)
    weekly_cap: float = Field(gt=0, lt=1)
    supervisor_daily_cap: float = Field(gt=0, lt=1)
    supervisor_weekly_cap: float = Field(gt=0, lt=1)
    drawdown_stage1: float = Field(gt=0, lt=1)
    drawdown_stage2: float = Field(gt=0, lt=1)
    drawdown_stage1_clear: float = Field(gt=0, lt=1)
    max_positions_per_account: int = Field(ge=1)
    max_spread_points: float = Field(gt=0)
    # demo non-gold fill audit 2026-11-03 / P&L evidence 2026-11-04: an entry whose spread plus round-trip commission
    # is more than this fraction of its stop distance is refused `spread_over_stop` on every entry path
    # (RiskLimits.max_spread_stop_frac); (0, 1], tightening only
    max_spread_stop_frac: float = Field(0.3, gt=0, le=1)
    stale_tick_seconds: int = Field(gt=0)
    blackout: Blackout
    min_target_over_cost: float = Field(gt=0)
    approval_window_seconds: int = Field(gt=0)
    # BACKLOG 25 (ADR 0004): when the sized lots fall below the broker's minimum lot, place exactly the minimum lot if
    # its realised risk (account currency, fraction of equity) is within this cap; half of it in the 8% size-down
    # stage. Never above the 1% per-trade maximum; never in tiny-live. null = off: the minimum lot only within 1.2x the
    # target (design). The absolute daily loss limit (BACKLOG 29) is per account: config/accounts.yaml
    min_lot_risk_cap: float | None = Field(None, gt=0, le=0.01)
    # ADR 0031: a demo account with the owner's ceilings (accounts.yaml `risk_overrides`, ADR 0032) trades the limits
    # the nightly limits_job learns, between these defaults and those ceilings (goldbot/ops/limits_job.py). false: the
    # ceilings themselves (ADR 0032 StaticController). Every other account trades the defaults either way
    adaptive_limits: bool = True
    # health: an engine whose broker reads (positions(), deal history) failed this many times in a row FAILs and the
    # owner is alerted on Telegram; fewer is a warning (entries are blocked from the first failure, exits keep trying)
    positions_unreadable_alert: int = Field(5, ge=1)
    # BACKLOG 21: per-agent loss-streak and entry-rate throttle (goldbot/risk/throttle.py); off by default
    throttle: ThrottleSettings = Field(default_factory=ThrottleSettings)
    # BACKLOG 19: open-risk heat cap and same-direction cap (goldbot/risk/open_risk.py); off by default
    heat: HeatSettings = Field(default_factory=HeatSettings)
    # BACKLOG 35: with an absolute daily loss limit (accounts.yaml), the projection also counts the open positions'
    # remaining stop risk; off by default
    project_open_risk: bool = False
    # BACKLOG 44 (ADR 0016): a 12% drawdown read trips the kill switch at once when |equity - (balance + open P&L)| is
    # within this fraction of the high-water mark, else only when the next account read is also at 12%
    equity_check_tolerance: float = Field(0.02, gt=0, lt=0.12)
    # ...and a pending 12% read clears only after every read stayed below 12% minus the tolerance for this long
    equity_recovery_s: float = Field(60.0, gt=0, le=3600)
    # BACKLOG 54 (ADR 0018): a balance read above the high-water mark raises it only when the deal history since the
    # mark explains it, or the next read agrees with it, within this fraction of the mark (rounding, not money)
    hwm_rise_tolerance: float = Field(0.001, gt=0, lt=0.02)
    # BACKLOG 17: entry windows after the daily reopen / weekly open and on thin-liquidity days; off by default
    reopen: ReopenSettings = Field(default_factory=ReopenSettings)
    holidays: HolidaySettings = Field(default_factory=HolidaySettings)
    # ADR 0097: the margin-safety floor of a demo account whose accounts.yaml says `demo_unlimited: true`
    demo_floor: DemoFloor = Field(default_factory=DemoFloor)


class CostSettings(_Section):
    slippage_prior_usd: float = Field(ge=0)
    commission_per_lot_side_usd: dict[str, float]
    # overnight financing per lot (100 oz) per night, broker sign (negative = paid): a prior until the canonical
    # broker's cost table reports its own (CostTable.swap_*); charged per server-day rollover, x3 on the triple day
    swap_long_usd_per_lot: float = -60.0
    swap_short_usd_per_lot: float = 0.0
    swap_triple_weekday: int = Field(2, ge=0, le=4)      # 0 = Monday; Wednesday for XAUUSD at most brokers
    # the gold price the swap prior above stands for (SwapSpec.research_shipped): ICM measured -52.2 USD/lot long on
    # 2026-11-02 at about 3,907, so -60 at 3,900 is a 5.6%-a-year rate, above the measured 4.9%
    swap_ref_price_usd: float = Field(3900.0, gt=0)
    # nightly_costs publishes the canonical broker's table (costs only) to release costs-v1 for research.yml;
    # needs the github-token in the keyring. Health warns when the published table is older than 8 days.
    publish_release: bool = False
    # recorded broker-tick days (tick_record) in the cost window before nightly_costs builds the spread profile by
    # hour and session (costs-binding-2026-10-18.md section 1.4 step 4); fewer: no profile, the note says why
    spread_profile_min_days: int = Field(10, ge=1)
    # BACKLOG 175 (goldbot/ops/swap_reconcile.py): a weekend hold of a seven-night (crypto) book whose broker swap
    # implies more than this many nights off the seven-night count warns (health `swap_reconcile`). In nights, never
    # relative (quant review 2026-11-14: 25 % let a Friday triple pass on a 9-night hold); under 1, so one night more
    # or less always fails. The interest swap is priced at the entry price, so price drift does not move it
    swap_reconcile_tolerance: float = Field(0.5, gt=0, lt=1)
    # finance audit 2026-11-20 P5 (ADR 0092): the versioned engine cost of record
    # (config/engine_costs/<version>.yaml, goldbot.research.realised_costs) the engine charges first, per account x
    # session x timeframe; null: the nightly legacy table only. A new version is a new file and a reviewed change here
    engine_record: str | None = None
    # ADR 0084 point 6 (job cost_refresh_check, goldbot/ops/cost_refresh.py): the research 1m bid/ask parquet the
    # v3 refresh trigger replays the trailing 10 session days on; null: research.discovery.bars_path. Bars that end
    # before the window's last fill closed skip the v3 half (health costs:refresh_due: can't check)
    refresh_bars_path: str | None = None


class ScheduleSettings(_Section):
    kind: Literal["daily", "weekly", "monthly"]
    at: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    weekdays: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])
    weekday: int | None = Field(None, ge=0, le=6)
    day: int | None = Field(None, ge=1, le=28)
    months: list[int] = Field(default_factory=lambda: list(range(1, 13)))   # e.g. [1, 4, 7, 10]: quarterly
    max_late_hours: float = Field(12.0, gt=0)
    run_if_never_run: bool = False         # run once for the latest slot however late if never started or skipped


class SchedulerSettings(_Section):
    nightly_costs: ScheduleSettings
    saturday_retrain: ScheduleSettings
    model_watch: ScheduleSettings
    tournament: ScheduleSettings
    research_director: ScheduleSettings
    calendar_archive: ScheduleSettings
    recalibrate: ScheduleSettings
    drift_watch: ScheduleSettings
    feed_reconcile: ScheduleSettings
    # encrypted off-host backup (goldbot/ops/backup.py) in the daily break, before the nightly jobs start (no CPU
    # contention with them on the 4-core brain), and its weekly restore drill on Sunday while the market is closed.
    # tick_record_winter (22:10) runs ahead of it on the single-threaded scheduler; its ticks.job_budget_s ends it well
    # before job:backup's overdue mark (outage 2026-11-13: unbounded, it ran to 22:47 and the backup failed as overdue)
    backup: ScheduleSettings = ScheduleSettings(kind="daily", at="22:15", max_late_hours=20)
    restore_drill: ScheduleSettings = ScheduleSettings(kind="weekly", at="10:00", weekday=6, max_late_hours=30)
    attribution: ScheduleSettings = ScheduleSettings(kind="daily", at="23:50", max_late_hours=20)
    # ADR 0105 (ii): the reference account's broker M1 (bars_1m_broker, filled by feed_reconcile at 23:20) copied into
    # raw/broker_m1/ daily, the previous and current month, sha256 per file and a gap log (goldbot/data/broker_capture.py)
    broker_m1_copy: ScheduleSettings = ScheduleSettings(kind="daily", at="23:55", weekdays=[0, 1, 2, 3, 4],
                                                        max_late_hours=20, run_if_never_run=True)
    # broker ledger (goldbot/ops/ledger.py, finance audit GAP-07/GAP-08): balance snapshot, deposits and withdrawals,
    # positions and balance reconciled with the broker. Every day: the deal history still changes on weekends
    broker_ledger: ScheduleSettings = ScheduleSettings(kind="daily", at="23:25", max_late_hours=20)
    # review M2 (BACKLOG 18): a second calendar fetch on Sunday afternoon, so the new Forex Factory week is archived
    # before the weekly open (an enabled tier-2 window refuses entries until the archive covers the next 24 h)
    calendar_archive_sunday: ScheduleSettings = ScheduleSettings(kind="weekly", at="18:00", weekday=6, max_late_hours=3)
    # BACKLOG 79: the broker's ticks of each closed server day -> state/ticks/<account>/ (goldbot/data/ticks.py). Only
    # while gold is closed (trading-safety review): the daily break 17:00-18:00 New York is 21:00 UTC in US summer time
    # and 22:00 UTC in winter, so one slot per regime; the other one skips (`ticks.market_quiet`). Never caught up late
    # into London/NY: max_late_hours stays at most 1
    tick_record: ScheduleSettings = ScheduleSettings(kind="daily", at="21:10", max_late_hours=0.5)
    tick_record_winter: ScheduleSettings = ScheduleSettings(kind="daily", at="22:10", max_late_hours=0.5)
    # ADR 0031: the adaptive limits decision for the next risk day, after the daily break and before the 00:00 UTC roll;
    # never caught up past the roll (the engine adopts a decision only at the roll, so a late one waits a day)
    limits_job: ScheduleSettings = ScheduleSettings(kind="daily", at="23:05", max_late_hours=0.9)
    # the daily learning-ops review (goldbot/research/daily_review.py): after the nightly learner (inside
    # nightly_costs) and before the 06:45 owner report, which carries its section; a late run still retires and refits
    daily_review: ScheduleSettings = ScheduleSettings(kind="daily", at="06:15", max_late_hours=12)
    # R140: the feedback-loop check (goldbot/ops/checks/loop.py) after the daily review; a failing loop opens or
    # comments on the `ci-loop` GitHub issue once a day (health alerts on the same check every pass)
    loop_check: ScheduleSettings = ScheduleSettings(kind="daily", at="07:05", max_late_hours=12, run_if_never_run=True)
    # incident 2026-11-18: read the trial-registry release (read-only) and clear state/registry_outbox/ once it holds
    # the outbox's rows (registry_sync.check_outbox), so feedback_loop turns ok the day the Mac publishes, not at the
    # next weekly sync. After the Mac's launchd publish (09:15 Mac local time, 08:15-09:15 UTC); no read while it is empty
    registry_outbox: ScheduleSettings = ScheduleSettings(kind="daily", at="10:20", max_late_hours=12,
                                                         run_if_never_run=True)
    # prereg-2026-10-28-tv-author-ideas.md section 6: the shadow score of the followed authors' live ideas
    # (goldbot/research/tv_ideas.py), after feed_reconcile has stored the broker's M1 and nightly_costs the cost table
    tva_scores: ScheduleSettings = ScheduleSettings(kind="daily", at="23:35", max_late_hours=20)
    # N-3 (prereg-2026-11-07-n3-har.md): the next trading day's HAR range forecast from bars visible at the 22:00 UTC
    # close (goldbot/research/har_abstention.py); before the winter reopen at 23:00. A missed night refuses learning
    # entries (har_unavailable), so it runs once late and on first sight
    har_days: ScheduleSettings = ScheduleSettings(kind="daily", at="22:05", max_late_hours=20, run_if_never_run=True)
    # the same job 30 min later: writes the row when 22:05 failed (a late bar, a busy store); INSERT OR IGNORE keeps a
    # row 22:05 already wrote
    har_days_retry: ScheduleSettings = ScheduleSettings(kind="daily", at="22:35", max_late_hours=20)
    # BACKLOG 170: the decisions journal's closed months, one part each (goldbot/data/compact.py), in the quiet Asian
    # hours after the nightly jobs (01:30 autodisc), clear of the 22:00-00:00 UTC cluster; first sight runs it once
    journal_compact: ScheduleSettings = ScheduleSettings(kind="daily", at="03:40", max_late_hours=20,
                                                         run_if_never_run=True)
    # BACKLOG 212: the news collector's coverage readout and outage dq_events (goldbot/data/news_coverage.py)
    news_coverage: ScheduleSettings = ScheduleSettings(kind="daily", at="06:05", max_late_hours=20,
                                                       run_if_never_run=True)
    # the weekly review (goldbot/research/weekly_review.py, architect plan 2026-11-13 item 2): Saturday after the
    # research director (12:30), so the director's next run consumes its action list; the Sunday digest counts it
    weekly_review: ScheduleSettings = ScheduleSettings(kind="weekly", at="13:00", weekday=5, max_late_hours=30)
    # owner directive 2026-11-18, build 2 (goldbot/research/arm_lifecycle.py): the kill-only read and decision per demo
    # arm after the 06:15 daily review (whose replay-parity step it reads); a late run still decides
    arm_lifecycle: ScheduleSettings = ScheduleSettings(kind="daily", at="06:25", max_late_hours=12)
    # autonomous cycle 2026-12-05 (goldbot/research/twin_report.py): the report-only arm-vs-random-twin table per demo
    # learning cohort arm, after arm_lifecycle (06:25) and monthly_review (06:30); first sight runs it once
    twin_report: ScheduleSettings = ScheduleSettings(kind="daily", at="06:40", max_late_hours=12,
                                                     run_if_never_run=True)
    # R142: the monthly review (goldbot/ops/monthly_review.py), daily after the 06:15 daily review: the 1st builds the
    # calendar month (UTC) before it, after its last day's 23:25 broker_ledger snapshot; a later tick builds it when the
    # 1st was missed (within monthly_review.catch_up_days) or failed, and retries every post that has not gone out. A
    # done month is a no-op (one review, one issue and one Telegram message a month)
    monthly_review: ScheduleSettings = ScheduleSettings(kind="daily", at="06:30", max_late_hours=20)
    # BACKLOG 175 (goldbot/ops/swap_reconcile.py): every day, so a weekend crypto hold is reconciled the night after it
    # closes; a run with no new weekend hold writes nothing. After broker_ledger (23:25)
    swap_reconcile: ScheduleSettings = ScheduleSettings(kind="daily", at="23:45", max_late_hours=20,
                                                        run_if_never_run=True)
    # BACKLOG 251 (goldbot/ops/long_history.py): the engine store's complete days appended to the 1d/1w long daily
    # history after the 21:00 UTC roll, so a live 1d/1w arm's warm-up keeps reaching the engine window. Every day (a
    # missed weekday is caught up the next evening; an up-to-date file is left untouched); first sight runs it once
    long_history_refresh: ScheduleSettings = ScheduleSettings(kind="daily", at="21:40", max_late_hours=20,
                                                              run_if_never_run=True)
    # ADR 0090: the brain's bounded discovery search (goldbot/research/autodisc/discovery.py) in a niced child process,
    # from 01:00, killed at budget_s + kill_grace_s (5,700 s: 03:35 on time, 04:05 UTC at worst after a 02:30 late
    # start, which overlaps the 03:40 journal_compact); never caught up into the London open
    discovery_nightly: ScheduleSettings = ScheduleSettings(kind="daily", at="01:00", max_late_hours=1.5)
    # owner 2026-11-20 ("feedback must close itself"; goldbot/ops/findings.py): every row of config/findings.yaml
    # re-measured on the brain's data after the morning reviews (daily_review 06:15, arm_lifecycle 06:25, monthly_review
    # 06:30, loop_check 07:05); a new, regressed, closed or past-due row is announced once a day on the status issue
    findings_check: ScheduleSettings = ScheduleSettings(kind="daily", at="07:15", max_late_hours=12,
                                                        run_if_never_run=True)
    # owner 2026-11-24 (goldbot/research/self_retrain.py): the weekly per-arm meta-label filter retrain on the
    # exploration replay labels, Sunday (the retired H-62 meta-labeller's day) after the 10:00 restore drill and before
    # the 18:00 calendar fetch and the 22:00 open; data cutoff Friday 21:00 UTC, activation at the Sunday open
    self_retrain: ScheduleSettings = ScheduleSettings(kind="weekly", at="15:00", weekday=6, max_late_hours=6,
                                                      run_if_never_run=True)
    # ADR 0106 decision 7 (goldbot/research/monthly_walkforward.py): the monthly walk-forward refit of record on the
    # 1st, window ending 00:00 UTC that day; after journal_compact (03:40) and before the 06:05-07:15 morning jobs, clear
    # of the 01:00-04:05 discovery window. Writes run manifests, never promotes. Late by up to 20 h still runs that day
    monthly_walkforward: ScheduleSettings = ScheduleSettings(kind="monthly", at="04:30", day=1, max_late_hours=20)
    # sr-v4 Phase B (goldbot/ops/sr_v4_cost_inputs.py): the next session day's slip rows + DTB3, written in the hour
    # before the 17:00 New York roll (21:00-22:00 UTC in winter, 20:00-21:00 in US summer; each slot writes only inside
    # its window). Sun-Thu (Friday's next session day is Monday, written Sunday); ahead of tick_record at 21:10
    sr_v4_cost_inputs: ScheduleSettings = ScheduleSettings(kind="daily", at="21:05", weekdays=[0, 1, 2, 3, 6],
                                                           max_late_hours=0.9)
    sr_v4_cost_inputs_summer: ScheduleSettings = ScheduleSettings(kind="daily", at="20:05", weekdays=[0, 1, 2, 3, 6],
                                                                  max_late_hours=0.9)
    # prereg-2026-11-29 sr-v4 rev 9 item (9) (goldbot/research/sr_v4_harm.py): the H-v0 harm watch after the 23:10 r2
    # labelling, clear of the 01:00-04:05 discovery window
    sr_v4_harm: ScheduleSettings = ScheduleSettings(kind="daily", at="00:20", max_late_hours=20)
    # geo-v1 feedback loop (card docs/research/prereg-2026-12-11-geo-v1.md section 10; goldbot/ops/geo_jobs.py): the
    # all-template labels, kill rule and auto-revert after the 23:10 nightly_costs labeller and feature snapshot, the
    # nightly fine-tune after them (lane 1: the fine-tune trains on the same night's snapshots), the weekly refit after
    # self_retrain's Sunday 15:00 slot. Learning jobs under goldbot/ops/learning_contract.py
    geo_label: ScheduleSettings = ScheduleSettings(kind="daily", at="23:35", max_late_hours=8)
    geo_finetune: ScheduleSettings = ScheduleSettings(kind="daily", at="23:50", max_late_hours=8)
    geo_refit: ScheduleSettings = ScheduleSettings(kind="weekly", at="15:30", weekday=6, max_late_hours=6)
    # rl_shadow, rl_targets and rl_update (rl-v1, H-112) have no slot: rl-v1 closed by dependency 2026-12-05
    # (docs/research/prereg-2026-11-30-rl-v1.md) and its jobs left the scheduler 2026-12-11 (goldbot/ops/learning_contract.py)
    # ADR 0084 point 6 (quant MED-2 2026-12-02, goldbot/ops/cost_refresh.py): refresh_due over the trailing 10
    # session days after each weekday nightly_costs (23:10 Mon-Fri, so 00:05 Tue-Sat); read-only, result in the
    # job record only. Never caught up into the 01:00-04:05 discovery window
    cost_refresh_check: ScheduleSettings = ScheduleSettings(kind="daily", at="00:05", weekdays=[1, 2, 3, 4, 5],
                                                            max_late_hours=0.75)


class BackupSettings(_Section):
    """restic to Oracle Object Storage (goldbot/ops/backup.py; credentials only in the secret store)."""
    host: str = "goldbot-brain"                   # restic --host: stable across a rebuilt VM, so retention keeps working
    work_dir: str = "~/.cache/goldbot/backup"     # staging and drill scratch, same filesystem as data_root
    # proposal section 7: --keep-daily 14 --keep-weekly 8 --keep-monthly 12, applied from the owner's Mac by
    # scripts/backup_retention.sh (never by the brain; tests keep the script's defaults equal to these)
    keep_daily: int = Field(14, ge=1)
    keep_weekly: int = Field(8, ge=0)
    keep_monthly: int = Field(12, ge=0)
    data_exclude_sources: list[str] = Field(default_factory=lambda: ["dukascopy", "fred"])   # on releases
    data_exclude_tables: list[str] = Field(default_factory=lambda: ["features", "labels"])   # derived
    check_subset: str = Field("5%", pattern=r"^\d{1,2}(\.\d+)?%$")   # restore drill: restic check --read-data-subset
    timeout_s: int = Field(3600, ge=60)
    # Object Storage size, previous versions included (health: object_storage; the free tier is 20 GB, BACKLOG 67)
    storage_warn_gb: float = Field(15.0, gt=0)
    storage_fail_gb: float = Field(19.0, gt=0)
    storage_max_age_h: float = Field(48.0, gt=0)      # an older reading counts as unknown (warn)


COMPACTABLE_TABLES = ("decisions", "fills", "dq_events", "observe_ticks", "ticks")   # append-only, dedupe=False


class CompactSettings(_Section):
    """The nightly `journal_compact` job (goldbot/data/compact.py; BACKLOG 170 decisions, BACKLOG 179 the others).
    `ticks` (~10^7 rows a month a broker) joins the list only after the brain measurement (backlog follow-up)."""
    tables: list[str] = Field(default_factory=lambda: ["decisions", "fills", "dq_events", "observe_ticks"])
    min_parts: int = Field(2, ge=2)                  # a closed month is rewritten from this many parts
    time_box_s: float = Field(1800.0, gt=0)          # no partition is started later; the rest wait for the next night
    pause_s: float = Field(1.0, ge=0)                # after each compacted partition: the engines keep the disk
    memory_limit: str = Field("1GB", pattern=r"^\d+(\.\d+)?\s*(KB|MB|GB|KiB|MiB|GiB)$")   # DuckDB's verifying read
    threads: int = Field(2, ge=1, le=4)              # the brain has 2 cores (BACKLOG 239)
    row_group_rows: int = Field(262_144, ge=1024)    # rows held at once by the streamed build
    # BACKLOG 260: tables whose open month is compacted too, the parts of closed UTC days only (the tick logs: the
    # engines append only today's ticks and never rewrite a part)
    closed_days_tables: list[str] = Field(default_factory=lambda: ["ticks", "observe_ticks"])

    @field_validator("tables", "closed_days_tables")
    @classmethod
    def _append_only(cls, v: list[str]) -> list[str]:
        bad = sorted(set(v) - set(COMPACTABLE_TABLES))
        if bad:
            raise ValueError(f"compact.tables: {bad} are not append-only store tables {list(COMPACTABLE_TABLES)}")
        return v


class AttributionSettings(_Section):
    """Daily performance attribution (goldbot/research/attribution.py, BACKLOG item 12). Reporting only: it changes
    no trading, setting or model; the staff agents read it and file hypotheses through the bounded path."""
    window_days: int = Field(180, ge=7, le=3650)          # closed shadow trades exited in this window
    min_trades: int = Field(30, ge=2)                     # a cell with fewer trades is reported as noise
    calibration_bins: int = Field(10, ge=2, le=50)        # equal-width bins of p
    calibration_min_bin: int = Field(10, ge=1)            # a calibration bin with fewer candidates is noise
    trade_rows: int = Field(300, ge=0, le=5000)           # most recent per-trade cost rows kept in the JSON


class LedgerSettings(_Section):
    """Broker ledger (goldbot/ops/ledger.py; finance audit GAP-07, GAP-08, checks RC-8 and RC-9). Read-only: it never
    places, changes or closes an order. RC-9: "Opening balance + net closed P&L + deposits - withdrawals = closing
    balance"; a daily difference beyond `balance_tolerance` + `balance_tolerance_per_deal` x deals FAILs the health
    check reconcile:<account>, a trade that differs from the broker's deals WARNs."""
    balance_tolerance: float = Field(0.05, ge=0)          # account currency, per day: rounding, not money
    balance_tolerance_per_deal: float = Field(0.01, ge=0) # plus this per deal in the day (audit RC-9: 0.01 per trade)
    price_tolerance: float = Field(0.01, ge=0)            # $/oz (one XAUUSD point): record vs broker entry/exit price
    pnl_tolerance: float = Field(0.01, ge=0)              # account currency per trade (audit RC-9: 0.01 per trade)
    close_grace_minutes: int = Field(15, ge=0, le=1440)   # a broker close this recent may not be recorded yet
    max_age_hours: float = Field(48.0, gt=0)              # health warns when the last ledger report is older


class TickRecordSettings(_Section):
    """The broker tick record (goldbot/data/ticks.py, BACKLOG 79; the H-A holiday diagnostic). Research data only: no
    trading decision reads it."""
    # H-A reads 2026-10-18 .. 2027-04-30 with controls 14 days either side, after the window closes: the first THIN day
    # (2026-11-26) must still be on disk in mid-May 2027. 240 days of under 1 MB a day is under 200 MB an account
    retain_days: int = Field(240, ge=2, le=3650)
    min_london_ny_ticks: int = Field(1000, ge=0)          # health WARN below this (the account classifier's bar)
    backfill_days: int = Field(7, ge=0, le=30)            # closed server days before the latest that a run re-checks
    # bridge load (trading-safety review): the bridge serves one request at a time and refuses an engine order older
    # than ORDER_MAX_AGE_S (10 s), so a page must stay short and the run bounded
    # oldest missing day first, bounded by the run budget: at 1 a run (one weekday slot) a single failed run left the
    # record behind for good and the backfill window then dropped days (2026-10-14..16 never recorded)
    max_days_per_run: int = Field(3, ge=1, le=31)
    page_ticks: int = Field(2000, ge=100, le=10_000)       # rows per copy_ticks call (~120 KB of JSON)
    pause_s: float = Field(0.2, ge=0, le=5)                # between pages: the engine's quote reads get the bridge
    # a slower page stops the run; the day is pulled next run. The first page of an old day waits for the terminal to
    # load its history: 2.1-4.7 s on the brain (2026-10-18..24) deferred every pull at 2 s. Gold is closed while the
    # job runs (market_quiet), and 5 s stays under the bridge's ORDER_MAX_AGE_S (10 s)
    page_limit_s: float = Field(5.0, gt=0, le=8)
    # per account per run; an unfinished day is not written. A full day is ~500 pages (~3 min at 0.35 s a page);
    # three accounts x 600 s fit the 45-minute quiet window of the daily break
    run_budget_s: float = Field(600.0, gt=0, le=1800)
    # the whole job (every account and instrument) stops here, so it cannot hold the single-threaded scheduler
    # (outage 2026-11-13: tick_record_winter ran 22:10-22:47 on copy_ticks timeouts; the backup failed as overdue)
    job_budget_s: float = Field(600.0, gt=0, le=2700)
    # an account whose last this-many pulls in a row each ended on a page timeout (or a slow page) has its remaining
    # instruments skipped for the run; another account is still pulled
    max_page_timeouts: int = Field(3, ge=1, le=20)

    @model_validator(mode="after")
    def _retention_outlives_the_backfill(self) -> TickRecordSettings:
        """A day pruned while still inside the backfill would be pulled again every run and deleted again."""
        if self.retain_days <= self.backfill_days + 1:
            raise ValueError(f"ticks.retain_days ({self.retain_days}) must exceed backfill_days + 1 "
                             f"({self.backfill_days + 1})")
        return self


class RetiredFamily(_Section):
    """A specialist family the strategy researcher retired (docs/research/hypotheses.md section B mirrors this list;
    tests/test_director.py checks they agree). Governance lives here, not in the markdown: editing the doc never
    changes the research director's allocation by itself."""
    family: str                           # specialist family name (goldbot/specialists)
    hypothesis_id: str                    # its row in hypotheses.md section B, e.g. "R-01"
    retired: date                         # reinstatement reads only out-of-sample trades entered on or after this day
    reason: str
    trials: list[int] = Field(default_factory=list)       # registry trial numbers that retired it


class AutodiscSettings(_Section):
    """Autonomous discovery's nightly search (ADR 0058 phase 2, goldbot/research/autodisc/nightly.py): a bounded G2
    search on the explore window (2010-2017) only, judged by the honesty set, a survivors report under state/. It
    creates no arm and touches no engine (phase 4). "The brain runs only the interpreter and the forward read": the
    search is on the owner's Mac, so it is off by default and stays off on the brain."""
    nightly_enabled: bool = False
    raw_dir: str | None = None                      # 1m bars dir; None: GOLDBOT_RAW_BARS or the repo's raw/
    timeframe: DecisionTimeframe = "1h"
    population: int = Field(32, ge=4, le=1000)
    generations: int = Field(8, ge=1, le=200)
    null_reps: int = Field(20, ge=1, le=200)        # G0 reruns of the whole search: the bar is their 95th percentile
    max_candidates: int = Field(20, ge=1, le=500)   # candidates (best first) whose neighbours and shift null are run
    seed: int = 0                                   # base seed; each night adds its day number
    cost_table: str | None = None                   # measured cost table JSON; None: the settings priors


DiscoveryTimeframe = Literal["1h", "4h", "1d"]
DISCOVERY_FOCUS: tuple[DiscoveryTimeframe, ...] = ("1h", "4h", "1d")


class DiscoverySettings(_Section):
    """The brain's nightly discovery search (ADR 0090, goldbot/research/autodisc/discovery.py, job `discovery_nightly`).
    ADR 0083 retired `autodisc_nightly` from the brain because it only ever skipped there and nothing read it; this job
    has a reader (the registration hand-off) and is bounded for the 2-vCPU ARM brain (one core for the child, one for
    the engines): one child
    process at `nice`, under `memory_mb`, stopped between timeframes at `budget_s` and killed at budget_s +
    kill_grace_s. Focus 1h/4h/1d ("the why-fail audit found no gross edge in single rules at 1m-15m"). Every spec gets
    the ADR 0085 power-first verdict before it is ledgered; the night's registry rows must fit the quarter's trial
    budget and its planned K the quarter's discovery K cap (`k_cap_quarter`). Explore window only: the 1m bars come
    through `cost_of_record.load_research_bars`, which refuses the holdout."""
    enabled: bool = False                           # on per host in settings.local.yaml, with bars_path (RUNBOOK)
    # plan 2026-11-25 S6 (D4, "what stops now"): stopped wins over a host's `enabled`, which the repo cannot edit
    stopped: bool = True
    bars_path: str | None = None                    # the research 1m bid/ask parquet; enabled without it fails the job
    # quant GO 2026-11-18 condition (b): while true an enabled night books its K (ledger, registry) and writes its run
    # record and report, but hands nothing off (no candidate_arms rows); a quant reviewer flips it after reading that
    # first report
    first_night_dry: bool = True
    timeframes: list[DiscoveryTimeframe] = Field(default_factory=lambda: list(DISCOVERY_FOCUS), min_length=1)
    population: int = Field(32, ge=4, le=200)
    generations: int = Field(8, ge=1, le=50)
    null_reps: int = Field(20, ge=1, le=100)        # G0 reruns of the whole search (admission and priors included)
    max_candidates: int = Field(20, ge=1, le=100)
    seed: int = 0                                   # base seed; each night adds its day number
    # the brain's bounds (ADR 0083's reasons): wall clock, CPU priority, memory
    budget_s: float = Field(5400.0, ge=60, le=7200)         # no new timeframe starts once spent
    kill_grace_s: float = Field(300.0, ge=30, le=600)       # the child is killed at budget_s + this
    nice: int = Field(15, ge=10, le=19)                     # only gentler than the engines, never level with them
    # RLIMIT_DATA of the child (Linux) + oom_score_adj 500: the bound, no per-child cgroup MemoryMax (ADR 0090); 1.2 GB
    # peak in the brain dry run, the job's health warns past 2 GB (jobs.DISCOVERY_RSS_WARN_MB)
    memory_mb: int = Field(4096, ge=1024, le=8192)
    # the ADR 0085 power card of a G2 spec: XAUUSD alone, learn = the explore window, one fresh gate: the TEST-OLD
    # confirm at Holm rank 1 of confirm_configs_per_batch configs at the ledger year's alpha_j (batch_alpha)
    confirm_configs_per_batch: int = Field(3, ge=1, le=50)
    test_old_years: float = Field(3.92, gt=0, le=3.92)       # TEST-OLD 2006-02..2009
    # quarter -> discovery K cap: the quarter's summed registry k_contrib (the prior-search seed excluded) plus the
    # night's planned K must stay within it; a quarter not listed, or 0, refuses every night. The research director's
    # decision, docs/research/discovery-k-cap-2026-11-18.md: 2026Q4 15,000; 2027Q1 0, moved to 30,000 only on a
    # written Q4 read citing that doc's continuation rule
    k_cap_quarter: dict[str, int] = Field(default_factory=lambda: {"2026Q4": 15_000, "2027Q1": 0})
    # costs: the cost of record v3 (ADR 0084) per (session, exit) cell in bps of `cost_price_usd`, the gold price where
    # it was measured. A table with a spread split: bid/ask labels + each cell's non-spread part; v3 has none: mid
    # labels + each full cell, so the spread is charged once
    cost_of_record: str = "config/cost_of_record_v3.yaml"
    cost_broker: str = "icm"
    # below the 4068.7 Dukascopy median of 2026-10-12..11-06 (catalogue_costs.yaml pin_price_usd): never fewer bps
    cost_price_usd: float = Field(4000.0, ge=1000, le=4100)
    cards_dir: str = "config/research/candidates"           # catalogue cards: power-triaged, never run by this job
    # grammar-node priors from demo labels and discovered arms' forward results: weight = exp(gain x shrunk mean R),
    # shrunk = sum R / (n + prior_n0), clipped to [prior_min, prior_max] (inside gen_gp.PRIOR_BOUNDS)
    prior_n0: float = Field(50.0, ge=1)
    prior_gain: float = Field(2.0, ge=0, le=10)
    prior_min: float = Field(0.5, ge=0.25, le=1)
    prior_max: float = Field(2.0, ge=1, le=4)

    @field_validator("k_cap_quarter")
    @classmethod
    def _k_caps(cls, v: dict[str, int]) -> dict[str, int]:
        import re
        bad = {q: k for q, k in v.items() if not re.fullmatch(r"\d{4}Q[1-4]", q) or not 0 <= k <= 1_000_000}
        if bad:
            raise ValueError(f"k_cap_quarter maps a quarter like 2026Q4 to 0..1,000,000 discovery K, got {bad}")
        return v

    def k_cap_for(self, quarter: str) -> int:
        """The quarter's discovery K cap; a quarter not listed has none (0: every night refused)."""
        return int(self.k_cap_quarter.get(quarter, 0))


class HarAbstentionSettings(_Section):
    """N-3 HAR low-range-day abstention (docs/research/prereg-2026-11-07-n3-har.md, goldbot/research/har_abstention.py):
    the nightly `har_days` job's frozen fit and threshold. "Learning and control entries refused on HAR bottom-quintile
    days (trailing 250-day quintiles, computed at 22:00 UTC from closed daily bars)". The fit reads only rows whose
    target day closed in [fit_from, fit_to); fit_to never passes research.holdout_from (checked in ResearchSettings).
    `enabled: false` makes the job write an `off` row: from it the engine refuses nothing (the kill path)."""
    enabled: bool = False                             # quant R7: on after the K row and the overlap check
    broker: str = "icm"                               # the canonical gold feed after the release (bars_1m_live source)
    fit_from: date = date(2015, 1, 1)
    fit_to: date = date(2025, 10, 1)                  # exclusive; at most the holdout start
    quantile: float = Field(0.2, gt=0, lt=1)          # bottom quintile: hat <= this quantile of the trailing forecasts
    trailing_days: int = Field(250, ge=20)
    min_fit_rows: int = Field(500, ge=50)
    max_gap_days: int = Field(4, ge=3)                # a longer gap between input days in the window: no row


class PositionSettings(_Section):
    """The daily position engine (goldbot/research/position/, amendment W3). W3.6: "Program-wide defaults, fixed and
    never a free parameter: target 10%/yr per instrument ...; EWMA volatility with a 60-day span, lagged one day; cap
    2x." Changing any value here is a W3 amendment, not a tuning step: a spec never varies them."""
    day_close_utc: Literal["21:00"] = "21:00"        # W3.2 clock: the 1d mid bar closes at 21:00 UTC
    target_vol: float = Field(0.10, gt=0, le=1)      # W3.6, per instrument, annual
    vol_span_days: int = Field(60, ge=2)
    max_leverage: float = Field(2.0, gt=0, le=10)
    band: float = Field(0.10, ge=0, lt=1)            # W3.2: a spec stating no band trades only beyond 10% of its target
    stop_atr: float = Field(3.0, gt=0)               # W3.2 disaster stop: 3 x ATR(20, 1d) from the last rebalance price
    atr_days: int = Field(20, ge=2)
    warmup_days: int = Field(260, ge=0)              # POS-1: a market enters on its first day with data + 260 days
    null_draws: int = Field(1000, ge=10)             # W3.2 random-side null
    null_seed: int = 20261102
    boot_resamples: int = Field(4000, ge=100)        # W3.2 stationary day-block bootstrap
    boot_block_days: float = Field(20.0, gt=1)
    cost_broker: str = "icm"                         # C1 point costs from config/cost_of_record.yaml: this broker's
    cost_session: str = "asia"                       #   cell of the 21:00 UTC fill (W3 addendum), bps at the reference
    cost_reference_price: float = Field(4000.0, gt=0)
    round_trip_bps_by_symbol: dict[str, float] = Field(default_factory=dict)   # other markets' point RT; none: refused
    overshoot_bps_by_symbol: dict[str, float] = Field(default_factory=dict)
    short_rate_path: str = "raw/daily/fred_DTB3.parquet"   # data lane: value_date, value, available_utc
    currency_rate_paths: dict[str, str] = Field(default_factory=dict)   # ISO -> FRED OECD 3-month file (FX, indices)
    short_rate_constant_pct: float = 4.02            # DTB3 at the swap measurement (W3.3); a fallback, never a gate
    markup_pct_by_symbol: dict[str, tuple[float, float]] = Field(default_factory=dict)   # (long, short) % a year
    default_markup_pct: float = Field(2.5, ge=0)     # W3.3: a symbol without measured terms, each side
    triple_weekday_by_symbol: dict[str, int] = Field(default_factory=lambda: {"XAUUSD": 2})   # 0 = Monday; refused
    read_registry: str = "state/position_reads.jsonl"   # read-once markers (spec, TEST-OLD/CONFIRM): a second read refused
    etc_fee_pct: float = Field(0.12, ge=0)           # venue B (UK gold ETC): annual fee, no financing
    etc_extra_rt_bps: float = Field(5.0, ge=0)       #   round trip = C1 point RT + 5 bp
    cme_fee_usd_per_side: float = Field(2.0, ge=0)   # venue C (CME 1OZ): per oz a side, at the reference price


class ExplorationLearnSettings(_Section):
    """The nightly exploration learner (research/exploration_data.py `learn`) and the candidates' feature snapshots
    (research/feature_snapshots.py). ML review 2026-11-13 (docs/research/ml-review-2026-11-13.md): "Replace it [the
    Thompson bandit] with equal shares within the existing floor and cap" and "Retire the meta-labeller"."""
    # demo arm shares within a style: `equal` (every enterable arm alike, floor 5 % / cap 30 % / its own ceiling), or
    # `thompson` (H-61, kept selectable: weighted next-day R +0.085 against equal +0.086, rank correlation 0.003)
    allocator: Literal["equal", "thompson"] = "equal"
    # H-62 online meta-labeller's Sunday retrain (retired 2026-11-13: 0 model rows, 0 of 19,990 candidates trainable)
    meta_labeller: bool = False
    # point-in-time default-feature vector of every gold exploration candidate (improvement B), after the learner
    feature_snapshots: bool = True
    snapshot_max_decisions: int = Field(600, ge=1, le=20_000)   # decision bars snapshotted a night, newest first


class SelfRetrainSettings(_Section):
    """The weekly self-retrain of the per-arm meta-label filter (goldbot/research/self_retrain.py; owner 2026-11-24,
    docs/research/prereg-2026-11-24-self-retrain.md). The spec, gate and thresholds are the module's pre-registered
    constants, never settings: this only switches the job and whether a passing model may become ACTIVE."""
    # the Sunday job trains, gates and records (off: a `disabled` run row, every active model demoted, health WARNs)
    enabled: bool = True
    # a model passing the gate becomes ACTIVE (a demo-only entry filter, once the engine serves it); off: every model
    # stays shadow and any active one is demoted
    serve: bool = True
    # lifecycle W1 (ADR 0101, goldbot/engine/shadow_scoring.py): every active or shadow model with verified provenance
    # scores each gold exploration candidate of its arm off the tick, logged on the candidate; never gates (no
    # decision reads a score). Off: nothing is scored and health model_influence WARNs at 0 % scored
    shadow_score: bool = True
    # ADR 0116 decision 2 (failure isolation): brokers retired by a decision record; none today (vantage-demo is the
    # third learner). Their rows stay in aux.db, but neither the weekly run nor the nightly learner reads them; their
    # active models are demoted "broker retired: no enabled account". A broker that drops out of the run (no enabled
    # account with exploration on) WITHOUT being listed here is demoted too, but the job and health self_retrain
    # WARN, so learning is never switched off silently (quant C1 on 023727d2)
    retired_brokers: list[str] = Field(default_factory=list)


SR_V4_CARD = "docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md"
# the sr-v4 card's section 10 values that DEFINE the model: "a change is a new SPEC_VERSION and new K". Any other value
# fails at load (no tightening exists for them: fewer columns or another embargo is another hypothesis)
SR_V4_FROZEN: dict[str, Any] = {
    # Z1P dropped at 0 K (quant ruling (1) on #542, comment 7256401145: vol-match rel diff 0.257 > 0.25): K 8
    "capacity": {"Z2P": 7, "Z9D": 6, "Z10D": 6, "Z5P": 6, "Z3D": 5, "S1B": 5, "S1A": 3, "RBR15": 2},
    "embargo_days": {"Z5P": 1, "S1A": 2, "Z9D": 3, "Z10D": 3, "Z3D": 3, "Z2P": 4, "S1B": 4, "RBR15": 5},
    "oof_years": (2014, 2015, 2016, 2017),
    "lambda_rows": 540.0,
    "riley_per_param": 430.0,
    "rho_u_day": {"1m": 0.25, "5m": 0.25, "15m": 0.447},
    "clip_r": 10.0,
    "live_upweight_half_life_weeks": 13.0,
    # rev 4 (quant H1/M1 on #542): VOL_MATCH k(t) = median ATR14 of the arm's decision bars over the prior 60 sessions
    # / L_REF[tf], ATR-stop arms k = 1; HARMFUL_COSTS at history costs and at the arm's live median cost(x)
    "vol_match_sessions": 60,
    "vol_match_atr_period": 14,
    # ruling (2) on #542: k is computed for every arm; a structural (box/ATR) stop is not multiplied, every dollar
    # quantity is (costs, stop bands, clip edges)
    "vol_match_structural_stop_arms": ("RBR15",),
    "harmful_costs": ("history", "live_median"),
}


# sr-v4 Phase B: the (account, arm) pairs the sr-v4 gate binds (prereg rev 7 (1): "sr-v4 gates only (icm-probe, RBR15)
# via SR_V4_GATED"; option A: RBR15 itself, K stays 8, no RBR15V4 row). Static, in code: rollback is removing the pair
# (and its account from research.self_retrain_v4.gated_accounts, which must name exactly these accounts) and restarting
# the engine, manual and recorded. Here rather than in the engine so the settings validator reads it on the MT5 bridge
# too; engine/shadow_scoring re-exports it
SR_V4_GATED: frozenset[tuple[str, str]] = frozenset({("icm-probe", "RBR15")})


class SelfRetrainV4Settings(_Section):
    """sr-v4, per-arm entry filters trained on history replay and served on demo (goldbot/research/sr_v4.py; card
    docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md rev 3, section 10 "Frozen constants (a change is a
    new SPEC_VERSION and new K)"; card section 1: "new settings block `research.self_retrain_v4` holding the constants
    in section 10, with tighten-only validators"). The model-defining values (SR_V4_FROZEN) fail at load unless they are
    the card's; the serving, harm and promotion thresholds may only tighten (less explore, earlier rollback, a
    stricter promotion). There is no keep threshold and no calibration map to set (card Q4: "none may be added")."""
    spec_version: Literal["sr-v4"] = "sr-v4"
    capacity: dict[str, int] = Field(default_factory=lambda: dict(SR_V4_FROZEN["capacity"]))   # c per arm (R3)
    embargo_days: dict[str, int] = Field(default_factory=lambda: dict(SR_V4_FROZEN["embargo_days"]))
    oof_years: tuple[int, ...] = SR_V4_FROZEN["oof_years"]
    lambda_rows: float = SR_V4_FROZEN["lambda_rows"]             # ridge prior, effective rows (sr-v3 ruling 2)
    riley_per_param: float = SR_V4_FROZEN["riley_per_param"]     # house Riley rule (reported, c is frozen)
    rho_u_day: dict[str, float] = Field(default_factory=lambda: dict(SR_V4_FROZEN["rho_u_day"]))   # D-12-xt (R3)
    clip_r: float = SR_V4_FROZEN["clip_r"]
    live_upweight_half_life_weeks: float = SR_V4_FROZEN["live_upweight_half_life_weeks"]
    vol_match_sessions: int = SR_V4_FROZEN["vol_match_sessions"]               # rev 4 VOL_MATCH
    vol_match_atr_period: int = SR_V4_FROZEN["vol_match_atr_period"]
    vol_match_structural_stop_arms: tuple[str, ...] = SR_V4_FROZEN["vol_match_structural_stop_arms"]
    harmful_costs: tuple[str, ...] = SR_V4_FROZEN["harmful_costs"]            # rev 4 HARMFUL_COSTS
    sensitivity_selected: Literal[False] = False      # rev 4 SENSITIVITY: the literal-$ rows are never selected
    explore_p: float = Field(0.10, ge=0, le=0.10)                # tighten: a smaller explore share
    alpha_harm: float = Field(0.05, ge=0.05, lt=1)               # tighten: an earlier rollback on demo money
    q_ebh: float = Field(0.10, gt=0, le=0.10)                    # tighten: a stricter promotion
    min_edge_r: float = Field(0.05, ge=0.05)
    min_fwd_days: int = Field(30, ge=30)
    min_fwd_candidates: int = Field(200, ge=200)
    min_fwd_kept: int = Field(100, ge=100)
    min_fwd_kept_days: int = Field(10, ge=10)
    min_fwd_control: int = Field(50, ge=50)
    boot: int = Field(10_000, ge=10_000)
    mean_block_days: Literal[5] = 5
    seed: Literal[20261129] = 20261129
    futility_date: date = Field(date(2027, 6, 30), le=date(2027, 6, 30))
    # Phase B (signed design 2026-11-30): the accounts whose sr-v4 gate is live; the cost-input writer and health
    # cost_feed_stale cover the brokers of the ENABLED ones only (goldbot/ops/sr_v4_cost_inputs.py). Must name exactly
    # the accounts of SR_V4_GATED (above the class), else load fails (code review L3)
    gated_accounts: tuple[str, ...] = ("icm-probe",)
    # Described, never gated (data 2026-12-01): the cost-input writer also writes the slip rows of these accounts'
    # brokers (enabled ones; a broker already gated is not repeated), so rl-v1 variant C and any sr-v4 cost read on
    # vantage price on vantage's own cells (prereg-2026-11-30-rl-v1.md section 4, ADR 0116). cost_feed_stale only
    # WARNs on a missing described row: no gate rests on it
    slip_accounts: tuple[str, ...] = ("vantage-demo",)

    @model_validator(mode="after")
    def _card_frozen(self) -> SelfRetrainV4Settings:
        bad = [k for k, v in SR_V4_FROZEN.items() if getattr(self, k) != v]
        if bad:
            raise ValueError(f"research.self_retrain_v4 {bad}: frozen by {SR_V4_CARD} section 10 (a change is a new "
                             "SPEC_VERSION and new K, never a setting)")
        return self

    @model_validator(mode="after")
    def _gated_accounts_are_the_bound_pairs(self) -> SelfRetrainV4Settings:
        """gated_accounts == {account for account, _ in SR_V4_GATED}: the cost inputs cover exactly the gate's pairs."""
        want = {a for a, _ in SR_V4_GATED}
        if set(self.gated_accounts) != want or len(set(self.gated_accounts)) != len(self.gated_accounts):
            raise ValueError(f"research.self_retrain_v4.gated_accounts {list(self.gated_accounts)} must be the accounts "
                             f"of the engine's SR_V4_GATED {sorted(want)} (goldbot/config.py)")
        return self


class ArmLifecycleSettings(_Section):
    """Owner directive 2026-11-18, build 2 (goldbot/research/arm_lifecycle.py; docs/research/arm-lifecycle-2026-11-18.md):
    the nightly kill-only read and decision per demo arm (RETIRE or HOLD). The thresholds are the note's pre-registered module constants,
    never settings; this only switches the job (off: nothing read, nothing retired)."""
    enabled: bool = True


class TwinReportSettings(_Section):
    """Autonomous cycle 2026-12-05 (goldbot/research/twin_report.py): the nightly arm-vs-random-twin table per demo
    learning cohort arm, "REPORT ONLY, K 0: it never decides, retires, freezes or sizes anything". The bootstrap draws
    and seed are module constants; this only switches the job (off: nothing read, nothing written)."""
    enabled: bool = True


RHO_DAY_PRIOR = 0.25
RHO_SCHEMA = "rho_day_measurement/v"
RHO_LEARN_END = "2018-01-01"
# the judged arms a rho measurement may never be taken from (ADR 0085 Q1 "never from the card's own arms"): sr-v3's
# rev-1 signals (self_retrain.PRENAMED) and H-102's units (prereg-2026-11-25-multi-tf-learning.md)
RHO_EXCLUDED_FAMILIES = frozenset({"sr-v3", "sr_v3", "H-102", "mtf-v1", "self_retrain", "model_zoo"})
RHO_EXCLUDED_ARMS = frozenset({"RBR15", "Z3D", "Z1P", "Z9D", "Z10D", "S1A", "S1B", "F1A", "Z2P", "Z5P",
                               "F1A30", "G1A", "PDC1", "MB1H", "ML2H", "MP2H", "DON4", "PDC4", "KSQ4", "BXF4H"})


RHO_LEARN_START = "2010-01-01"
RHO_CLASSES = ("gold", "metals", "fx10", "pooled", "gold+fx10")
RHO_FLOOR_LE_60M = 0.05


def _sha256(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _ts_date(raw: object, what: str) -> date:
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).date()
    except ValueError:
        raise ValueError(f"rho_day_measurement window has no readable {what}") from None


def _cells_le_60m_bound(cells: Path) -> dict[str, float]:
    """Per class, max(RHO_FLOOR_LE_60M, the largest within-day upper 95 % bound over the <= 60 min outcome cells): the
    binding recomputed from the cells file (every source and variant, both_gross excluded)."""
    import csv
    import gzip
    import math
    best: dict[str, float] = {}
    with gzip.open(cells, "rt", newline="") as fh:
        for r in csv.DictReader(fh):
            if r.get("kind") == "feat" or r.get("band") != "le60m" or r.get("outcome") == "both_gross":
                continue
            try:
                hi = float(r.get("within_day.hi95") or "nan")
            except ValueError:
                continue
            if math.isfinite(hi):
                c = str(r.get("class"))
                best[c] = max(best.get(c, -math.inf), hi)
    return {c: max(RHO_FLOOR_LE_60M, v) for c, v in best.items()}


def _with_binds_with(d: dict[str, object], recomputed: dict[str, float]) -> dict[str, float]:
    """D-12-xt (quant ruling on #514; F4 of the quant review of #525): a re-measurement (schema v3 or later, or any
    file recording `exit_freeze_sha`) MUST name the measurement it binds with (`binds_with`: a repo-relative path and
    its sha256), and binds rho_u,day at max(that file's recorded `rho_day_le_60m`, its own cells) per class. The named
    file must exist with that sha256 and carry a finite bound for every class of RHO_CLASSES (ValueError otherwise).
    A pre-xt file (schema v2, no `exit_freeze_sha`) without `binds_with` gets the cells bound unchanged."""
    import json
    import math

    bw = d.get("binds_with")
    schema = str(d.get("schema", ""))
    try:
        version = int(schema.removeprefix(RHO_SCHEMA)) if schema.startswith(RHO_SCHEMA) else 0
    except ValueError:
        version = 0
    if not bw:
        if version >= 3 or d.get("exit_freeze_sha") is not None:
            raise ValueError("rho_day_measurement: a re-measurement (schema v3+ or exit_freeze_sha) must name "
                             "binds_with (the D-12 file it binds at max with, D-12-xt)")
        return recomputed
    if not isinstance(bw, dict) or not bw.get("path") or not bw.get("sha256"):
        raise ValueError(f"rho_day_measurement binds_with {bw!r} must name a path and its sha256")
    rel = Path(str(bw["path"]))
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"rho_day_measurement binds_with {bw['path']!r}: a repo-relative path only")
    prior = ROOT / rel
    if not prior.is_file() or _sha256(prior) != bw["sha256"]:
        raise ValueError(f"rho_day_measurement binds_with {bw.get('path')!r} is missing or differs from its sha256")
    rec = json.loads(prior.read_text()).get("rho_day_le_60m") or {}
    out = dict(recomputed)
    for c in RHO_CLASSES:
        try:
            x = float(rec[c])
        except (KeyError, TypeError, ValueError):
            x = math.nan
        if not math.isfinite(x):
            raise ValueError(f"rho_day_measurement binds_with {bw['path']!r}: class {c!r} has no finite bound")
        out[c] = max(out.get(c, -math.inf), x)
    return out


@lru_cache(maxsize=4)
def _rho_xt_classes(path: str, sha256: str) -> dict[str, tuple[str, ...]]:
    import json

    f = ROOT / path
    if not f.is_file() or _sha256(f) != sha256:
        raise ValueError(f"rho_xt_measurement {path!r} is missing or differs from rho_xt_measurement_sha256")
    classes = json.loads(f.read_text()).get("classes") or {}
    return {str(c): tuple(str(m).split("@")[0].upper() for m in ms) for c, ms in classes.items()}


@lru_cache(maxsize=4)
def _rho_day_by_tf(path: str, sha256: str) -> dict[str, float | None]:
    """`binding_by_tf.rho_u_day` maxima (`<class>|<tf>` -> value, None for H >= 1 d) of a pinned D-12-xt file, and
    `h:<tf>` -> its hold seconds; checked against its pinned sha256."""
    import json

    f = ROOT / path
    if not f.is_file() or _sha256(f) != sha256:
        raise ValueError(f"rho_xt_measurement {path!r} is missing or differs from rho_xt_measurement_sha256")
    d = json.loads(f.read_text())
    bt = (d.get("binding_by_tf") or {}).get("rho_u_day")
    if not bt or not d.get("exit_freeze_sha"):
        raise ValueError(f"rho_xt_measurement {path!r} has no binding_by_tf / exit_freeze_sha (D-12-xt file needed)")
    out: dict[str, float | None] = {k: (None if v.get("max") is None else float(v["max"])) for k, v in bt.items()}
    for tf, h in ((d.get("geometry") or {}).get("h_by_tf_s") or {}).items():
        out[f"h:{tf}"] = float(h)
    return out


def xt_v1_rho_refusal(d: dict[str, object], path: object, freeze_sha: str) -> str | None:
    """Why a rho measurement (its parsed JSON `d`) is not a Stage 0, gate or power read: it does not record the xt-v1
    exit freeze (`exit_freeze_sha` != `freeze_sha`, which callers pass as `dense_labels.EXIT_FREEZE_SHA256`; quant
    ruling on PR #514, D-12-xt). None when it does. Callers go through `data_sufficiency.require_power_read_rho`, the
    one entry point. The sha is passed in, not imported: config is a bridge file and must not import research code."""
    EXIT_FREEZE_SHA256 = freeze_sha
    if d.get("exit_freeze_sha") == EXIT_FREEZE_SHA256:
        return None
    return (f"rho measurement {path!s} has exit_freeze_sha {d.get('exit_freeze_sha')!r}, not the xt-v1 freeze "
            f"{EXIT_FREEZE_SHA256[:12]}: its rho bindings are fit-only, not a Stage 0, gate or power read, until "
            "D-12-xt re-runs them at xt-v1 geometry (quant ruling on #514)")


def check_rho_measurement(path: str | None, value: float, pinned_sha256: str | None, *,
                          gate_read: bool = False, freeze_sha: str | None = None) -> None:
    """ValueError unless `path` names the pinned D-12 measurement that carries `value` (ADR 0085 amendment 2026-11-25,
    quant ruling (c) and the code review of #466). Checked at settings load, without hashing any live script (a CI
    test ties the pinned JSON's `script.sha256` to the committed script):
    - the file exists and its sha256 equals `pinned_sha256` (research.power_first.rho_day_measurement_sha256);
    - schema rho_day_measurement/v2 or later;
    - window learn, from >= 2010-01-01 and to_exclusive <= 2018-01-01;
    - `candidates` name at least two replayed families that are neither sr-v3 nor H-102;
    - `cells_file` exists with its recorded sha256;
    - `rho_day_le_60m` has every class of RHO_CLASSES, each finite, each equal to the bound recomputed from the cells
      (for a D-12-xt file naming `binds_with`, max(cells, the named file's recorded bound), sha256-checked);
    - `value` is at least every class's binding;
    - with `gate_read` (any gate or power read, quant ruling on PR #514, D-12-xt): the file's `exit_freeze_sha` equals
      the xt-v1 freeze `freeze_sha` (the caller passes `dense_labels.EXIT_FREEZE_SHA256`; required with `gate_read`). The D-12 file measured under h_ref = 1 bar has none, so it
      stays admitted at settings load (learn-window fit-only reads) and is refused for a gate read."""
    import json
    import math

    if not path:
        raise ValueError(f"rho_day_le_60m {value} < {RHO_DAY_PRIOR} needs rho_day_measurement naming the committed "
                         "D-12 file (ADR 0085 Q1)")
    f = Path(path) if Path(path).is_absolute() else ROOT / path
    if not f.is_file():
        raise ValueError(f"rho_day_measurement {path!r} does not exist")
    if not pinned_sha256 or _sha256(f) != pinned_sha256:
        raise ValueError(f"rho_day_measurement {path!r} does not match rho_day_measurement_sha256 (pin the file's "
                         "sha256 next to the setting)")
    d = json.loads(f.read_text())
    schema = str(d.get("schema", ""))
    try:
        version = int(schema.removeprefix(RHO_SCHEMA)) if schema.startswith(RHO_SCHEMA) else 0
    except ValueError:
        version = 0
    if version < 2:
        raise ValueError(f"rho_day_measurement schema {schema!r}: rho_day_measurement/v2 or later is required")
    w = d.get("window") or {}
    start, end = _ts_date(w.get("from"), "from"), _ts_date(w.get("to_exclusive"), "to_exclusive")
    if w.get("name") != "learn" or start < date.fromisoformat(RHO_LEARN_START) or end > date.fromisoformat(RHO_LEARN_END):
        raise ValueError(f"rho_day_measurement window must be learn within {RHO_LEARN_START}..{RHO_LEARN_END}, got {w}")
    fams = [c for c in d.get("candidates") or [] if isinstance(c, dict) and c.get("kind") == "family"
            and str(c.get("name")) not in RHO_EXCLUDED_FAMILIES
            and not (set(map(str, c.get("arms") or [])) & RHO_EXCLUDED_ARMS)]
    if len(fams) < 2:
        raise ValueError("rho_day_measurement needs >= 2 replayed families that are neither sr-v3 nor H-102 "
                         f"(found {len(fams)}); a control-grid-only file does not qualify")
    bound = d.get("rho_day_le_60m") or {}
    vals: dict[str, float] = {}
    for c in RHO_CLASSES:
        v = bound.get(c)
        try:
            x = float(v) if v is not None else math.nan
        except (TypeError, ValueError):
            x = math.nan
        if not math.isfinite(x):
            raise ValueError(f"rho_day_measurement binding for class {c!r} is missing or not finite ({v!r})")
        vals[c] = x
    cf = d.get("cells_file") or {}
    cells = ROOT / str(cf.get("path", ""))
    if not cf.get("path") or not cells.is_file() or _sha256(cells) != cf.get("sha256"):
        raise ValueError(f"rho_day_measurement cells file {cf.get('path')!r} is missing or differs from its sha256")
    recomputed = _with_binds_with(d, _cells_le_60m_bound(cells))
    off = {c: (vals[c], recomputed.get(c)) for c in RHO_CLASSES
           if recomputed.get(c) is None or abs(vals[c] - float(recomputed[c])) > 1e-4}
    if off:
        raise ValueError(f"rho_day_measurement bindings differ from the cells file (file, recomputed): {off}")
    if value < max(vals.values()) - 1e-12:
        raise ValueError(f"rho_day_le_60m {value} is below the measured binding {max(vals.values())} ({path})")
    if gate_read:
        if not freeze_sha:
            raise ValueError("check_rho_measurement(gate_read=True) needs freeze_sha (dense_labels.EXIT_FREEZE_SHA256)")
        if (why := xt_v1_rho_refusal(d, path, freeze_sha)) is not None:
            raise ValueError(why)


class PowerFirstSettings(_Section):
    """ADR 0085 power-first rule (goldbot/research/power_first.py), research and demo promotion only, as re-ruled by the
    quant-reviewer on 2026-11-15: "Start only if every power_g >= 0.5, simulated joint power >= 0.25, and n_eff >=
    n_eff_floor (200) at each fresh-data gate"; "delta = 0.10 R net per trade, fixed, NO max() with the goal edge".
    Every value here may only tighten: the bounds below are the ruling's values (the code review of 734940c3). The sd and
    correlations are pre-set, never taken from the card's own outcomes."""
    min_gate_power: float = Field(0.5, ge=0.5, lt=1)          # power at EVERY gate the card must pass
    min_joint_power: float = Field(0.25, ge=0.25, lt=1)       # the chain's joint power, simulated with shared data
    delta_r: float = Field(0.10, ge=0.10)                     # the edge every gate is powered for, net R a trade
    n_eff_floor: float = Field(200.0, ge=200)                 # clustered n_eff at every fresh-data gate
    # goal_edge_R (information only, never gates): trades a day = learn signals a year / this
    trading_days_per_year: float = Field(252.0, ge=250, le=262)
    # sd_tf = max(sd_r_floor, the demo-measured sd of that timeframe); null = not measured yet (the floor applies)
    sd_r_floor: float = Field(1.2, ge=1.2)
    sd_r_measured_by_tf: dict[str, float | None] = Field(
        default_factory=lambda: dict.fromkeys(("5m", "15m", "1h", "4h", "1d"), None))
    # n_eff = sum(u_i) / (1 + (m_w - 1) rho_day) / (1 + (k - 1) rho_inst) (quant Q3; for a count-only card
    # n / (1 + (m_day - 1) rho_day) / max(1, c), c from its signal days and hold_days, never a setting). The rhos are
    # PRIORS until a pooled estimate from other families' learn outcomes replaces them; rho_inst is the metals value
    # when >= half the pool is XAU/XAG/XPT/XPD. Quant Q1: labels of <= 60 min take rho_day_le_60m = max(0.05, the upper
    # 95 % CI of the day-clustered ICC), floor 0.05; longer labels keep rho_day, floor 0.25
    rho_day: float = Field(0.25, ge=0.25, le=1)
    rho_day_le_60m: float = Field(0.25, ge=0.05, le=1)
    # ADR 0085 Q1 / D-12 ruling (c): rho_day_le_60m below 0.25 stands only on a committed measurement file
    # (`check_rho_measurement`): repo-relative path, e.g. docs/research/rho-measurement-2026-11.json
    rho_day_measurement: str | None = None
    # the sha256 of that file, pinned here: the file cannot change under the setting (code review of #466)
    rho_day_measurement_sha256: str | None = None
    # D-12-xt (quant F2 on #525): the committed xt-v1 rho file (repo-relative) and its sha256; rho_day_for(hold, class)
    # reads its per-tf rho_u,day binding (never below rho_day). Both null = the prior alone
    rho_xt_measurement: str | None = None
    rho_xt_measurement_sha256: str | None = None
    rho_instrument: float = Field(0.5, ge=0.5, le=1)
    rho_instrument_metals: float = Field(0.7, ge=0.7, le=1)
    sims: int = Field(20_000, ge=2_000)                        # joint-power Monte Carlo draws
    seed: int = 20261115

    @field_validator("sd_r_measured_by_tf")
    @classmethod
    def _measured_positive(cls, v: dict[str, float | None]) -> dict[str, float | None]:
        bad = {tf: x for tf, x in v.items() if x is not None and not x > 0}
        if bad:
            raise ValueError(f"a measured sd is > 0, got {bad}")
        return v

    @model_validator(mode="after")
    def _rho_day_le_60m_needs_its_measurement(self) -> PowerFirstSettings:
        if self.rho_day_le_60m < RHO_DAY_PRIOR:
            check_rho_measurement(self.rho_day_measurement, self.rho_day_le_60m, self.rho_day_measurement_sha256)
        return self

    @model_validator(mode="after")
    def _rho_xt_pinned(self) -> PowerFirstSettings:
        """Format only, NO file read (code review HIGH on #525: the deploy check and every service, the MT5 bridge
        included, validate Settings without docs/research): repo-relative path, sha256 as 64 hex. The file and its
        sha are checked lazily on first use (`rho_day_for`, `rho_classes`)."""
        if (self.rho_xt_measurement is None) != (self.rho_xt_measurement_sha256 is None):
            raise ValueError("rho_xt_measurement and rho_xt_measurement_sha256 are set together or not at all")
        if self.rho_xt_measurement is not None:
            rel = Path(self.rho_xt_measurement)
            if rel.is_absolute() or ".." in rel.parts or "\\" in self.rho_xt_measurement:
                raise ValueError(f"rho_xt_measurement {self.rho_xt_measurement!r}: a repo-relative path only")
        if self.rho_xt_measurement_sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}",
                                                                           self.rho_xt_measurement_sha256):
            raise ValueError("rho_xt_measurement_sha256 must be 64 lower-case hex characters")
        return self

    def rho_classes(self) -> dict[str, tuple[str, ...]]:
        """The measured rho classes of the pinned D-12-xt file (`classes`: class -> member symbols, a
        `<symbol>@<source>` id as its symbol); {} when no file is pinned (quant R1b on #525: never a copy that drifts)."""
        if self.rho_xt_measurement is None or self.rho_xt_measurement_sha256 is None:
            return {}
        return _rho_xt_classes(self.rho_xt_measurement, self.rho_xt_measurement_sha256)

    def rho_day_for(self, hold_days: float, rho_class: str | None = None) -> float:
        """Quant Q1: rho_day for a label horizon of `hold_days` (a day = 1,440 min): <= 60 min the short-horizon value.
        With `rho_class` (gold, metals, fx10, pooled, gold+fx10) and the pinned D-12-xt file (quant F2 on #525):
        max(the prior rule above, the largest binding rho_u,day of the class over the tfs with H <= the hold), so it is
        monotone in the hold; a hold >= 1 d keeps the prior (design effect 1). The file is read on first use (cached;
        a failure is not cached). Unknown class: ValueError."""
        base = self.rho_day_le_60m if hold_days * 1440.0 <= 60.0 + 1e-9 else self.rho_day
        if rho_class is None or self.rho_xt_measurement is None or self.rho_xt_measurement_sha256 is None:
            return base
        if rho_class not in RHO_CLASSES:
            raise ValueError(f"rho_day_for: unknown rho class {rho_class!r} (one of {RHO_CLASSES})")
        if hold_days >= 1.0 - 1e-12:            # H >= 1 d: one label a day, design effect 1 (ruling 1 on #525)
            return base
        by = _rho_day_by_tf(self.rho_xt_measurement, self.rho_xt_measurement_sha256)
        hold_s = hold_days * 86_400.0
        tfs = [k[2:] for k, h in by.items() if k.startswith("h:") and h is not None and float(h) <= hold_s + 1.0]
        vals = [v for tf in tfs if (v := by.get(f"{rho_class}|{tf}")) is not None]
        return max([base, *vals])

    def sd_r(self, timeframe: str) -> float:
        """sd_tf = max(sd_r_floor, the demo-measured sd); a timeframe not in the table is refused."""
        if timeframe not in self.sd_r_measured_by_tf:
            raise ValueError(f"no pre-set sd for timeframe {timeframe!r} in research.power_first.sd_r_measured_by_tf "
                             "(ADR 0085: the sd is never taken from the card's own outcomes)")
        measured = self.sd_r_measured_by_tf[timeframe]
        return max(self.sd_r_floor, float(measured)) if measured is not None else self.sd_r_floor


class ResearchSettings(_Section):
    trial_budget_per_month: int = Field(12, ge=1, le=200)
    label_grid_paused: bool = True        # the monthly label-grid loop runs only when this is false (proposal P2)
    trial_budget_quarter: int = Field(20, ge=1, le=500)   # pre-registered trials per calendar quarter, all families
    # raises the budget of ONE quarter ({"2026Q4": 53}); a quarter not listed keeps trial_budget_quarter, a value must
    # be >= it. Every trial is still recorded and the deflated Sharpe still counts the full K (an owner decision)
    trial_budget_overrides: dict[str, int] = Field(default_factory=dict)
    # an override above OVERRIDE_CAP (500) trials stands only on a recorded owner decision: quarter -> the ADR path
    # (repo-relative), whose text states that quarter and that trial count; never above OWNER_OVERRIDE_CEILING (5,000)
    trial_budget_owner_decisions: dict[str, str] = Field(default_factory=dict)
    # continuous research loop (owner, 2026-10-18; docs/plans/continuous-research-loop.md): trials one scheduled batch may
    # run, SEPARATE from the quarterly budget above (which is not changed). Every loop trial is still a registry row, so
    # the deflated Sharpe counts the full running K. 0 turns the loop off. Owner-recorded in
    # docs/decisions/0029-continuous-research-loop-budget.md; a loop trial cites rule_ref=loop (registry.LOOP_RULE_REF)
    loop_trials_per_run: int = Field(16, ge=0, le=256)
    # trials held for the pre-registered queue (director.reserved_trials), PER QUARTER ({"2027Q1": 9}; a quarter not
    # listed holds none): the research director, the label grid and the analyst spend only budget - used - reserved
    reserved_trials_quarter: dict[str, int] = Field(default_factory=dict)
    # quarters under the E-5 cap: the analyst spends the open budget only on an ad-hoc pre-registration naming a
    # pre-registered rule (`rule_ref`), plus the retired families' one shared exploration trial; the label grid none
    open_budget_preregistered_only: list[str] = Field(default_factory=list)
    retired_families: list[RetiredFamily] = Field(default_factory=list)
    holdout_from: date | None = date(2025, 10, 1)          # research never sees this window unless scoring it
    holdout_to: date | None = date(2026, 9, 30)            # inclusive
    # primary-signal screen event floor (research.screen, P4); changing it is an owner decision, set before the run
    screen_min_events: int = Field(1000, ge=1)
    # rules whose signal is on daily bars: retire floor override (a pass still needs screen_min_events); None since
    # ADR 0077 withdrew Ruling A: daily units use screen_retire_floor with the futility rule like every unit
    screen_min_events_daily: int | None = Field(None, ge=1)
    # ADR 0077 futility retire (research.screen.futility_retire), all units: between screen_retire_floor and
    # screen_min_events a screen retires only if the pre-registered one-sided 90 % UB < screen_retire_ub_r AND the
    # session-day-clustered SE <= screen_retire_max_se_r; below the floor "insufficient". Gate thresholds: settings
    # may only tighten them (quant M7); loosening needs an owner decision and a signed amendment
    screen_retire_floor: int = Field(300, ge=300)
    screen_retire_ub_r: float = Field(0.03, le=0.03)
    screen_retire_max_se_r: float = Field(0.055, gt=0, le=0.055)
    director_floor: int = Field(2, ge=0, le=200)        # research director: exploration trials per family per month
    label_grid_step: float = Field(0.25, gt=0, lt=1)
    cost_window_days: int = Field(30, ge=1)
    # backlog 97: the Research summary's question "are we getting closer to £50 a day?" (ADR 0004 north-star, GBP
    # a day on opportunity days); shown, never a gate or a trading input
    north_star_daily_gbp: float = Field(50.0, gt=0)
    fills_window_days: int = Field(180, ge=1)
    min_fills_for_slippage: int = Field(50, ge=1)
    # weekly bounded recalibration (proposal P9): only the probability map, on counterfactual shadow outcomes
    recal_min_samples: int = Field(50, ge=1)          # fewer recent outcomes: no update
    recal_prior_trades: float = Field(200.0, gt=0)    # the current calibration counts as this many trades
    recal_max_shift: float = Field(0.05, gt=0, le=0.2)   # most a probability may move in one run
    recal_window_days: int = Field(182, ge=7)         # outcomes exited within this many days
    # the specialists' Saturday LightGBM retrain (new challengers). Retired 2026-11-13 (ML review: shadow AUC 0.44 on
    # 145 trades, Brier worse than the base rate, 0 live agents); challengers in shadow are still judged, and the
    # recalibration, drift and decay watchers still run
    specialist_retrain: bool = False
    exploration: ExplorationLearnSettings = Field(default_factory=ExplorationLearnSettings)
    self_retrain: SelfRetrainSettings = Field(default_factory=SelfRetrainSettings)
    self_retrain_v4: SelfRetrainV4Settings = Field(default_factory=SelfRetrainV4Settings)   # sr-v4 card section 10
    # H-27 lot-fit overlay (research/lot_fit.py, opt-in): the account the research sizes trades for
    lot_fit_equity: float = Field(1000.0, gt=0)          # account currency
    lot_fit_acct_per_usd: float = Field(0.75, gt=0)      # account currency per USD (GBP at GBPUSD ~1.33)
    lot_fit_spread_points: float = Field(20.0, ge=0)     # the gate's stop floor: spread prior, points (0.01 USD each)
    lot_fit_stops_level_points: float = Field(0.0, ge=0)  # ...and the broker's stops level (IC Markets: 0)
    # multi-instrument plan 2026-11-02: another instrument's spread prior in ITS points (`Settings.lot_fit_spread_
    # points_for`); an instrument not listed has none (gold's 20 points would be another size in its units)
    lot_fit_spread_points_by_symbol: dict[str, float] = Field(default_factory=dict)
    registry: str = "state/research_registry.jsonl"
    models_dir: str = "models"
    autodisc: AutodiscSettings = Field(default_factory=AutodiscSettings)
    discovery: DiscoverySettings = Field(default_factory=DiscoverySettings)
    har_abstention: HarAbstentionSettings = Field(default_factory=HarAbstentionSettings)
    position: PositionSettings = Field(default_factory=PositionSettings)
    power_first: PowerFirstSettings = Field(default_factory=PowerFirstSettings)
    arm_lifecycle: ArmLifecycleSettings = Field(default_factory=ArmLifecycleSettings)
    twin_report: TwinReportSettings = Field(default_factory=TwinReportSettings)

    @field_validator("reserved_trials_quarter")
    @classmethod
    def _quarter_keys(cls, v: dict[str, int]) -> dict[str, int]:
        import re
        for q, n in v.items():
            if not re.fullmatch(r"\d{4}Q[1-4]", q) or not 0 <= n <= 500:
                raise ValueError(f"reserved_trials_quarter maps a quarter like 2027Q1 to 0..500 trials, got {q!r}: {n!r}")
        return v

    OVERRIDE_CAP: ClassVar[int] = 500                 # most trials a quarter override may name without an owner ADR
    OWNER_OVERRIDE_CEILING: ClassVar[int] = 5000      # hard ceiling, even with one (owner, 2026-11-02)

    @model_validator(mode="after")
    def _budget_overrides(self) -> ResearchSettings:
        """"Raising it is an owner decision": an override up to 500 trials is a dated settings entry; above 500 it must
        cite `trial_budget_owner_decisions[quarter]`, an ADR that exists and states the same quarter and trial count
        (owner, 2026-11-02: "the validator lifts the 500 cap only for 2026Q4 = 3,500, with a 5,000 hard ceiling").
        Every trial still counts in K whatever the budget."""
        import re
        for q, n in self.trial_budget_overrides.items():
            if not re.fullmatch(r"\d{4}Q[1-4]", q) or not self.trial_budget_quarter <= n <= self.OWNER_OVERRIDE_CEILING:
                raise ValueError(f"trial_budget_overrides maps a quarter like 2026Q4 to trial_budget_quarter "
                                 f"({self.trial_budget_quarter})..{self.OWNER_OVERRIDE_CEILING} trials, got {q!r}: {n!r}")
            if n > self.OVERRIDE_CAP:
                self._check_owner_decision(q, n)
        orphan = sorted(set(self.trial_budget_owner_decisions) - set(self.trial_budget_overrides))
        if orphan:
            raise ValueError(f"trial_budget_owner_decisions names quarters without a trial_budget_overrides entry: {orphan}")
        return self

    def _check_owner_decision(self, quarter: str, trials: int) -> None:
        import re
        cited = self.trial_budget_owner_decisions.get(quarter)
        if not cited:
            raise ValueError(f"trial_budget_overrides {quarter}: {trials} is above {self.OVERRIDE_CAP} trials: it needs an "
                             f"owner decision, research.trial_budget_owner_decisions[{quarter!r}] = the ADR path")
        path = Path(cited) if Path(cited).is_absolute() else ROOT / cited
        if not path.is_file():
            raise ValueError(f"trial_budget_owner_decisions {quarter}: {cited} does not exist")
        text = path.read_text(encoding="utf-8")
        count = rf"(?<![\d,])(?:{trials}|{trials:,})(?![\d,]*\d)"   # 3500 or 3,500, not part of 35000 or 13,500
        if not re.search(rf"\b{quarter}\b", text) or not re.search(count, text):
            raise ValueError(f"trial_budget_owner_decisions {quarter}: {cited} must state the quarter {quarter} and the "
                             f"trial count {trials}")

    def budget_for(self, quarter: str) -> int:
        """The quarter's pre-registered trial budget: its override when it has one, else trial_budget_quarter."""
        return int(self.trial_budget_overrides.get(quarter, self.trial_budget_quarter))

    @field_validator("open_budget_preregistered_only")
    @classmethod
    def _quarters(cls, v: list[str]) -> list[str]:
        import re
        bad = [q for q in v if not re.fullmatch(r"\d{4}Q[1-4]", q)]
        if bad:
            raise ValueError(f"open_budget_preregistered_only lists quarters like 2027Q1, got {bad}")
        return v

    @model_validator(mode="after")
    def _holdout_window_complete(self) -> ResearchSettings:
        """Quant review 2026-10-16 N2: a holdout bound without the other, or a start after the end, is no holdout window,
        so research would read the held-out year as ordinary history ("research never sees this window unless scoring
        it"). Refused at load time rather than first inside a discovery run (research/discovery.py fails closed too)."""
        if (self.holdout_from is None) != (self.holdout_to is None):
            raise ValueError("research.holdout_from and research.holdout_to are set together or not at all")
        if self.holdout_from is not None and self.holdout_to is not None and self.holdout_from > self.holdout_to:
            raise ValueError("research.holdout_from is after research.holdout_to")
        if self.holdout_from is not None and self.har_abstention.fit_to > self.holdout_from:
            raise ValueError("research.har_abstention.fit_to is after research.holdout_from: the HAR fit would read the "
                             "holdout")
        return self

    def reserved_for(self, quarter: str) -> int:
        """Trials of `quarter` held for its pre-registered queue (0 for a quarter not listed)."""
        return int(self.reserved_trials_quarter.get(quarter, 0))

    def open_budget_capped(self, quarter: str) -> bool:
        """`quarter` is under the E-5 cap (open_budget_preregistered_only)."""
        return quarter in self.open_budget_preregistered_only

    def holdout_window(self) -> tuple[pd.Timestamp, pd.Timestamp] | None:
        """[start, end) in UTC, or None when no holdout is configured."""
        import pandas as pd
        if self.holdout_from is None or self.holdout_to is None:
            return None
        return (pd.Timestamp(self.holdout_from, tz="UTC"), pd.Timestamp(self.holdout_to, tz="UTC") + pd.Timedelta(days=1))


class AgentSettings(_Section):
    monthly_cap_usd: float = Field(40.0, ge=0)
    model: str = "claude-opus-5-5"


class NewsSettings(_Section):
    feeds: dict[str, str] = Field(default_factory=dict)       # name -> RSS/Atom URL
    poll_seconds: int = Field(300, ge=60)
    model: str = "claude-opus-5-5"
    daily_cap_usd: float = Field(0.50, ge=0)                  # scoring spend per UTC day (inside the agents' monthly cap)
    shock_blackout_min: int = Field(30, ge=0)
    shock_min_relevance: float = Field(0.7, ge=0, le=1)
    # R144 free fallback scorer (goldbot/data/news_rules.py): a rules-v1 shock is flagged (and can black out entries)
    # only at this shock confidence; a feed's weight scales its rule relevance and shock confidence (1 = official)
    rule_shock_min_confidence: float = Field(0.8, ge=0.5, le=1)
    # safety review 2026-11-13: a later report of an event already reported this many hours before (any feed) is not
    # a new shock; rule shocks black out at most this many minutes per UTC day (LLM shocks uncapped); health warns at it
    rule_shock_dedupe_hours: float = Field(6, ge=0, le=48)
    rule_shock_cap_min_per_day: int = Field(120, ge=0, le=1440)
    source_weights: dict[str, Annotated[float, Field(ge=0, le=1)]] = Field(default_factory=dict)


class TelegramSettings(_Section):
    allowed_user_ids: list[int] = Field(default_factory=list)
    # design (Operating mode, row A10): /mode auto is offered only after this many decided proposals since the last
    # mode change, no RiskGate breach, and no distinguishable approved-vs-rejected outcome difference (Welch at alpha)
    auto_min_proposals: int = Field(100, ge=100)
    auto_alpha: float = Field(0.10, gt=0, le=0.5)
    auto_min_outcomes_per_side: int = Field(10, ge=2)   # fewer matched outcomes on a side: no evidence (fail closed)
    # the morning learning report (goldbot/telegram/digest.py; Sundays the weekly digest): once a day at this UTC time
    digest_at: str = Field("06:45", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    # the owner's time zone for Telegram /status times (UTC is shown beside each); an unknown zone shows UTC only
    owner_tz: str = "Europe/London"
    # outside dead man's switch (goldbot/ops/deadman.py, ADR 0014): healthy pings at most this often; the check's
    # period on Healthchecks.io must match (grace 3 min), so a dead brain is reported within ~6 min
    deadman_every_min: int = Field(2, ge=1, le=60)
    # health alert hysteresis (owner complaint 2026-11-04, "up and down"; goldbot/ops/health.py step_alerts): a check
    # is told failing, and told recovered, only once the change held on this many consecutive health passes AND for
    # this many minutes; the immediate list (health.IMMEDIATE_NAMES / IMMEDIATE_REASONS) alerts at once. The dead man's
    # switch pings /fail for a confirmed failure only
    alert_confirm_polls: int = Field(3, ge=1, le=60)
    alert_confirm_min: float = Field(5, ge=0, le=60)
    # a check that failed and cleared inside the window this many times in an hour gets one "flapping" line (at most
    # once an hour per check); 0 turns the note off
    alert_flap_note: int = Field(3, ge=0, le=60)


class DailyReviewSettings(_Section):
    """The daily learning-ops review (goldbot/research/daily_review.py; research-director spec 2026-10-26). Reporting
    and housekeeping only: it never changes an arm, a threshold, a prior, a cap or the bandit."""
    # exploration candidates a day per broker and style (aux.db exploration_obs), the high-volume plan's arm rows
    # (prereg-2026-10-25-high-volume.md / high-volume-learning-2026-10-25.md section 1, ~290 a day with the probes);
    # Vantage runs the intraday and swing twins only
    volume_plan: dict[str, dict[str, int]] = Field(default_factory=lambda: {
        "icm": {"scalp": 160, "intraday": 35, "swing": 5}, "vantage": {"scalp": 0, "intraday": 35, "swing": 5}})
    # cost probes a day per broker (aux.db cost_probes), from the ADR 0043 probe sleeves: ICM P0 60-90 + mirrors ~8,
    # Vantage scheduled M1 probes only (half ICM's scheduled share, no shadow book to mirror); demo trim 2026-11-01
    # (cost of record 2026-10-31 section 6): ICM 90 -> 24, one scheduled probe per open hour; CFO/finance 2026-11-06:
    # ICM -> 15 (icm-probe scheduled every_min 120), Vantage 40 until its sessions reach PROBE_MIN_FILLS; SRE 2026-11-09:
    # the 11-07 probe hours [07:00, 21:00) cap the scheduled probes at ICM 7 (6-8), Vantage 14
    probe_plan: dict[str, int] = Field(default_factory=lambda: {"icm": 7, "vantage": 14})
    volume_alert_below: float = Field(0.5, gt=0, le=1)     # a trading day under this fraction of the plan is low ...
    volume_alert_days: int = Field(2, ge=1)                #   ... and this many low trading days running open an issue
    refit_min_fills: int = Field(200, ge=50)               # a (broker, session) cost cell is refit after this many fills
    overshoot_scenario_usd: float = Field(0.70, gt=0)      # the stop-exit overshoot scenario (cost-model-1m-2026-10-25)
    max_gap_minutes: int = Field(30, ge=0)                 # missing open-market minutes of a host's 1m bars in a day
    issue_label: str = "learning-ops"                      # the label of the incident / low-volume issue
    status_issue: int = Field(34, ge=1)                    # the program's status issue: one comment a day
    repo: str = Field("engraamirkhan/goldbot", pattern=r"^[\w.-]+/[\w.-]+$")
    weekly_proposals: int = Field(4, ge=0, le=4)           # Monday roll-up: variant proposals for the research director



class WeeklyReviewSettings(_Section):
    """The weekly review (goldbot/research/weekly_review.py; architect plan 2026-11-13 item 2). "The only automatic
    actions are stops already registered in config/arm_stops.yaml (tighten only)": nothing here changes a stop, a
    threshold, a budget or a gate; these settings shape the advice only."""
    max_actions: int = Field(20, ge=1, le=100)              # advisory actions kept a week (every registered stop is kept)
    issue_label: str = "review"                             # backlog suggestions: the open issue with this label
    attribution_max_age_days: float = Field(14.0, gt=0)     # an older attribution report gives no loss driver
    min_cost_fills: int = Field(30, ge=1)                   # a (broker, session) week under this: no cost drift read
    exit_mfe_r: float = Field(1.0, gt=0)                    # a stop exit that had reached this MFE (R) first ...
    exit_share: float = Field(0.3, gt=0, le=1)              #   ... on this share of a family's stop exits: exit action
    exit_min_trades: int = Field(30, ge=1)                  # closed trades carrying MFE/MAE before a family is read


class MonthlyReviewSettings(_Section):
    """The monthly review (goldbot/ops/monthly_review.py, R142), with the finance audit's RC-9 "Opening balance + net
    closed P&L + deposits - withdrawals = closing balance" over the calendar month. Reporting only: it reads aux.db, the
    closed-trade record and the trial registry, and never touches an order, a halt, a limit or a setting. An unreconciled
    difference above the tolerance FLAGS the review; it never passes."""
    # a month never built is built on any daily tick up to this many days after it ends (downtime on the 1st); a month
    # whose build failed is rebuilt on every tick until it succeeds, however late
    catch_up_days: int = Field(10, ge=1, le=28)
    # account currency over the month: rounding, not money (the daily ledger allows 0.05 a day + 0.01 a deal)
    balance_tolerance: float = Field(0.50, ge=0)
    # plus this x sqrt(closed records and learning closes in the window): per-row rounding spreads as sqrt(n)
    balance_tolerance_per_trade: float = Field(0.01, ge=0)
    gbp_per_usd: float = Field(0.75, gt=0)                   # agent spend (USD) into the month's GBP total
    # known hosting, GBP a month (docs/finance/budget-2026-10.md; docs/deploy/icm-depth-host.md: the vantage E5.Flex box
    # costs £4.52 against the approved £3.57). Labels only, never a host name or address
    hosting_gbp_month: dict[str, float] = Field(default_factory=lambda: {
        "oracle_always_free_brain_and_bridge": 0.0, "oracle_e5flex_vantage_mt5": 4.52})
    issue_label: str = Field("review-monthly", pattern=r"^[\w.-]+$")   # the program-director clears these each session


class ModelQualitySettings(_Section):
    """ADR 0106 model-quality studies (goldbot/research/model_quality.py) and the monthly walk-forward trainers
    (goldbot/research/monthly_walkforward.py). The trainers pass these to `param_shift` and `beats_baseline`; the
    serving rule itself (>= 5 seeds, A/B/D must beat C, a manifest per fitted model) is code, not a setting. A value
    here may tighten a study, never loosen it."""
    param_shifts: list[float] = Field(default_factory=lambda: [0.1, 0.2])   # +- each fraction of every parameter
    baseline_alpha: float = Field(0.05, gt=0, le=0.05)       # beats_baseline: bootstrap p must be <= this
    baseline_boot: int = Field(10_000, ge=10_000)             # stationary day-block bootstrap draws (card minimum)
    # "package.module:function" trainers the monthly job calls with (window_end, manifests_root). Refused while non-empty
    # until the job runs each one in a niced, budgeted, killable child (trading-safety M1 on #494)
    monthly_trainers: list[str] = Field(default_factory=list)

    @field_validator("param_shifts")
    @classmethod
    def _covers_ten_and_twenty(cls, v: list[float]) -> list[float]:
        if not {0.1, 0.2} <= {round(abs(x), 6) for x in v}:
            raise ValueError("model_quality.param_shifts must include 0.1 and 0.2 (ADR 0106: +-10 % and +-20 %)")
        return v

    @field_validator("monthly_trainers")
    @classmethod
    def _dotted(cls, v: list[str]) -> list[str]:
        """Trading-safety M1 on #494: the scheduler is single-threaded, so no trainer is listed until the job runs
        each one in a niced child process with a time budget and a kill, as discovery_nightly does."""
        if v:
            raise ValueError("model_quality.monthly_trainers must stay empty until the monthly_walkforward job runs "
                             "each trainer in a niced child process with budget_s and a kill (trading-safety M1)")
        return v


class FindingsSettings(_Section):
    """The findings register (goldbot/ops/findings.py; owner 2026-11-20: "feedback must close itself"). Every audit
    finding and owner directive is a row of `register` with an owner, a due date and a measurable check; the daily
    `findings_check` job re-measures each row and announces what changed. Reporting only: it never changes an order,
    an arm, a limit or a setting."""
    path: str = "config/findings.yaml"                      # the register, relative to the checkout (versioned, public-safe)
    status_issue: int = Field(34, ge=1)                     # the program's status issue: at most one comment a day
    remind_days: int = Field(7, ge=1, le=60)                # an overdue row is announced again after this many days
    telegram: bool = True                                   # also one Telegram line a day for critical/high events


class DeployCheckSettings(_Section):
    """The post-deploy rule-4 check (goldbot/ops/deploy_check.py, ADR 0119 item 4). "decisions journalled" proves a
    live engine only at a 15m close where it has something to journal; a gold-only engine journals nothing from about
    an hour before the daily break until after the reopen (2026-12-07, no deploy: icm-demo and vantage-demo wrote no
    decision part 21:00-23:30 UTC, the break being 21:59-23:02 UTC). So a close within `pre_close_quiet_min` before a
    close of the account's published session table, or within `reopen_quiet_min` after a reopen, is not evidence: a
    gap there is PENDING with the next expected close, never PASS. Measured margins, not derivable from the engine
    (no code path stops journalling at a fixed time); widen rather than narrow them, a wider one only waits longer.
    SRE evidence 12-01..12-08: the first part after a weekday reopen came at 23:30, 23:45 or 00:15:01 (zero slack at
    60 min), hence 90. Open-market closes are not all journalled either (icm-demo 427/480, runs of 4 missed closes),
    so a FAIL needs `missed_closes` expected closes in a row without a part: 5, one more than the longest healthy run
    measured on icm-demo (3 would FAIL that run at its third close). Reporting only."""
    pre_close_quiet_min: int = Field(60, ge=0, le=240)      # a close this close before the market closes is quiet
    reopen_quiet_min: int = Field(90, ge=0, le=240)         # a close this soon after a reopen is quiet
    missed_closes: int = Field(5, ge=1, le=96)              # FAIL only after this many expected closes with no part


class TradesViewSettings(_Section):
    """The trades screens' plan figures (docs/design/trades-ux-2026-10-27.md §2.4, item 131; goldbot/api/today_ledger.py).
    Reporting only: nothing here sizes, gates or limits a trade."""
    # fills a day for a demo account without its own target; a live account has no target
    fills_target: int = Field(200, ge=0)
    # account id -> its own target (ADR 0049 D1/D1a: icm-probe about 323, icm-demo about 120, vantage-demo about 90;
    # PD 2026-11-06: the accounts' exploration.daily budgets plus their probe plans, 250 a day in total)
    fills_target_by_account: dict[str, int] = Field(default_factory=dict)
    # ADR 0004 north-star: GBP 50 a day on the GBP 1,000 basis = 5% of the day's starting equity, scaled per account
    daily_target_share: float = Field(0.05, gt=0, le=1)
    daily_target_by_account: dict[str, float] = Field(default_factory=dict)  # account id -> a fixed target, account currency
    strip_days: int = Field(14, ge=1, le=60)                                 # trading days in the daily net strip

_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class MailSettings(_Section):
    """Outgoing mail for the owner's email sign-in link (goldbot/api/mailer.py): plain SMTP with STARTTLS (Gmail:
    smtp.gmail.com:587 and a Google App Password). Off unless enabled, with every address set only in the server's
    git-ignored config/settings.local.yaml (the repo is public). The SMTP password is never a setting: it lives in the
    OS keyring as `smtp-password` (`python -m goldbot.ops.accounts set smtp-password`)."""
    enabled: bool = False
    host: str | None = None
    port: int = Field(587, ge=1, le=65535)                  # STARTTLS submission port
    from_address: str | None = None
    username: str | None = None                             # the SMTP login; unset means from_address
    dashboard_origin: str | None = None                     # https://dash.example.com: the link the email carries
    timeout_s: float = Field(10.0, gt=0, le=60)             # connect + each SMTP command

    @field_validator("dashboard_origin")
    @classmethod
    def _origin(cls, v: str | None) -> str | None:
        """An origin only (the link carries a sign-in token): https with a host and no user info, path, query or
        fragment; http only for exactly localhost, 127.0.0.1 or ::1 (local dev). No whitespace, control character,
        backslash or semicolon anywhere (urlsplit strips or tolerates some of them, browsers others). One trailing
        slash is dropped; the result is the normalised lower-case `scheme://netloc`."""
        if v is None:
            return None
        bad = ValueError("auth.mail.dashboard_origin must be an origin like https://dash.example.com (no path, "
                         "query, fragment, user info, spaces or control characters; http only for localhost)")
        if any(c.isspace() or not c.isprintable() or c in "\\;" for c in v):
            raise bad
        v = v[:-1] if v.endswith("/") and not v.endswith("//") else v
        try:
            u = urlsplit(v)
            u.port                                          # noqa: B018 - raises on a malformed port
        except ValueError:
            raise bad from None
        if not u.netloc or not u.hostname or u.username is not None or u.password is not None or u.path \
                or u.query or u.fragment or "#" in v or "?" in v:
            raise bad
        scheme = u.scheme.lower()
        if scheme == "https" or (scheme == "http" and u.hostname in _LOCAL_HOSTS):
            return f"{scheme}://{u.netloc.lower()}"
        raise bad

    @model_validator(mode="after")
    def _complete_when_enabled(self) -> MailSettings:
        if self.enabled:
            missing = [k for k in ("host", "from_address", "dashboard_origin") if not getattr(self, k)]
            if missing:
                raise ValueError(f"auth.mail is enabled but {', '.join(missing)} is not set")
        return self


class AuthSettings(_Section):
    """Dashboard owner. The repo is public: set owner_email only in the server's git-ignored
    config/settings.local.yaml. Unset, the owner account cannot be created (bootstrap refuses)."""
    owner_email: str | None = None
    mail: MailSettings = Field(default_factory=MailSettings)
    # where the owner's one-time sign-in code goes (ADR 0028 as amended 2026-10-17, goldbot/api/code_delivery.py):
    # `telegram` sends it to the owner's private chat with the bot (keyring `telegram-owner-chat-id`, which must be in
    # telegram.allowed_user_ids); `mail` uses the SMTP path of `mail` above
    code_channel: Literal["telegram", "mail"] = "telegram"


class DriftSettings(_Section):
    """Design: Drift and health (goldbot/research/drift.py)."""
    psi_warn: float = Field(0.1, gt=0)               # PSI on a top feature that warns
    psi_size_down: float = Field(0.25, gt=0)         # PSI on a top feature that sizes the agent down
    top_features: int = Field(10, ge=1, le=40)       # by gain importance (TreeSHAP rank once stored)
    ece_size_down: float = Field(0.08, gt=0)         # calibration error on the trailing trades that sizes down
    calib_trades: int = Field(100, ge=10)            # trailing taken trades for ECE / Brier
    min_calib_trades: int = Field(30, ge=10)         # fewer: calibration not judged
    size_down_factor: float = Field(0.5, gt=0, le=1)
    window_days: int = Field(30, ge=7)               # recent candidates for PSI
    min_rows: int = Field(50, ge=10)                 # fewer recent candidates: PSI not computed
    cusum_k: float = Field(0.5, ge=0)                # CUSUM allowance in sd (row M25: h is tuned for this k)
    cusum_false_alarm: float = Field(0.05, gt=0, lt=1)   # design: alarm probability per quarter on in-control trades
    cusum_h: float = Field(4.0, gt=0)                # fallback h when the backtest has no trade rate
    dd_mult: float = Field(1.5, gt=1)                # 30-day drawdown above this x backtest halts the system
    dd_window_days: int = Field(30, ge=7)


class GateSettings(_Section):
    """Design: Roadmap gates and the stop rule (goldbot/ops/gates_phase.py). Values without a comment are the design's
    own numbers; the rest are proposals the owner must sign off before the first paper trade."""
    shuffle_auc_tolerance: float = Field(0.02, gt=0, lt=0.5)      # PROPOSED: owner sign-off required ("at chance")
    feed_max_mismatch_share: float = Field(0.01, ge=0, le=1)      # PROPOSED: owner sign-off required ("bars agree")
    backtest_min_dsr: float = Field(0.95, gt=0, le=1)             # PROPOSED: owner sign-off required (roadmap 1.0 vs 0.95)
    backtest_min_trades: int = Field(500, ge=1)
    paper_min_trades: int = Field(150, ge=1)
    # ADR 0106: "2-3 months of paper trading" is met by the stricter 182 days, which stays (never below it)
    paper_min_days: int = Field(182, ge=182)                      # PROPOSED: owner sign-off required (roadmap "6 months")
    paper_expectancy_within: float = Field(0.5, gt=0, le=1)
    paper_fills_within: float = Field(0.3, gt=0)
    # ADR 0106 goals of record on the paper record (stricter only: the bounds refuse a looser value at load)
    paper_min_sharpe: float = Field(1.0, ge=1.0)                  # "Live Sharpe ratio above 1.0": as-if daily Sharpe
    paper_max_cost_share: float = Field(1 / 3, gt=0, le=1 / 3)    # "Trading costs under one third of gross profit"
    # ADR 0106 decision 2: the paper record re-sized as one real-money account of this equity (research/as_if_sizing.py)
    # a simulation parameter of promotion reads, not live sizing (PD + CFO 2026-11-26: 1,250 USD, ~GBP 1,000)
    as_if_equity_usd: float = Field(1250.0, gt=0, le=10_000)      # bounded (trading-safety F3): more equity sizes more
    live_min_trades: int = Field(300, ge=1)
    live_min_days: int = Field(365, ge=0)                         # PROPOSED: owner sign-off required (roadmap "12 months")
    live_expectancy_within: float = Field(0.4, gt=0, le=1)
    live_dd_mult: float = Field(1.5, gt=0)
    brokers_within: float = Field(0.15, gt=0, le=1)
    broker_min_trades: int = Field(50, ge=1)                      # PROPOSED: owner sign-off required
    stop_after_months: float = Field(18, gt=0)
    stop_min_pooled_trades: int = Field(500, ge=1)
    stop_confidence: float = Field(0.90, gt=0.5, lt=1)
    # OWNER DECISION (recommended 0.05): the most of the paper / live trades whose return is not net (commission or swap
    # unknown, charged an imputed cost: ops/cost_imputation.py) before the paper and live gates are not met. None = off:
    # the share is shown for context only
    max_gross_share: float | None = Field(None, gt=0, le=1)
    # The PROPOSED thresholds above the owner has signed off (field names); every other one is shown as proposed on
    # the dashboard's Progress tab. Signing off is the owner's decision: this list only records it and changes no value
    signed_off: list[str] = Field(default_factory=list)

    # the thresholds marked "PROPOSED: owner sign-off required" (the design does not commit their numbers)
    PROPOSED: ClassVar[tuple[str, ...]] = ("shuffle_auc_tolerance", "feed_max_mismatch_share", "backtest_min_dsr",
                                           "paper_min_days", "live_min_days", "broker_min_trades")

    @field_validator("signed_off")
    @classmethod
    def _only_proposed(cls, v: list[str]) -> list[str]:
        """Only a proposed threshold can be signed off: a misspelt or design-committed name fails at load."""
        bad = sorted(set(v) - set(cls.PROPOSED))
        if bad:
            raise ValueError(f"not a proposed gate threshold: {', '.join(bad)} (known: {', '.join(cls.PROPOSED)})")
        return v

    def pending_sign_off(self) -> list[str]:
        """The proposed thresholds not yet signed off, in settings order."""
        return [n for n in self.PROPOSED if n not in self.signed_off]


class ObserveSettings(_Section):
    """The observe lane (ADR 0063, goldbot/ops/observe.py; owner 2026-10-31: XAUUSD247 through the live account, "NO
    live trading"): the collector reads an observe_only account's symbols through its bridge, read-only, into the
    local store (tables observe_bars_1m and observe_ticks, source = the account) and state/observe/<account>/ (the
    symbol terms). Never published (data-local-only). Weekend focus: faster tick samples inside the window, the same
    bars and terms all week."""
    tick_every_s: float = Field(default=15, ge=1)            # a quote (bid, ask, spread) per symbol this often ...
    weekend_tick_every_s: float = Field(default=5, ge=1)     # ... and this often inside the weekend window
    bars_every_s: float = Field(default=60, ge=10)           # closed M1 bars fetched since the last one stored
    spec_every_s: float = Field(default=3600, ge=60)         # symbol terms read; a line only when they changed
    backfill_hours: float = Field(default=72, gt=0, le=720)  # the first fetch of a symbol with nothing stored
    flush_every_s: float = Field(default=600, ge=0)          # buffered bars and quotes written to the store this often
    # the weekend window (UTC; 0 = Monday): Friday 21:00 .. Sunday 21:00, ADR 0062's default
    weekend_open_day: int = Field(default=4, ge=0, le=6)
    weekend_open: str = Field(default="21:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    weekend_flat_day: int = Field(default=6, ge=0, le=6)
    weekend_flat: str = Field(default="21:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    status_stale_s: float = Field(default=300, gt=0)         # health `observe` WARNs on a collector silent this long
    bar_stale_s: float = Field(default=900, gt=0)            # ... or on a 24/7 symbol without a new bar this long

    @property
    def weekend_window(self) -> Any:
        """The window as goldbot.data.calendar.WeekendWindow (imported here: config stays free of the data layer)."""
        from datetime import time as dtime

        from goldbot.data.calendar import WeekendWindow

        def hm(v: str) -> dtime:
            return dtime(int(v[:2]), int(v[3:]))
        return WeekendWindow(open_day=self.weekend_open_day, open=hm(self.weekend_open),
                             flat_day=self.weekend_flat_day, flat=hm(self.weekend_flat))


class TvIdeasSettings(_Section):
    """TradingView author ideas (goldbot/data/tv_ideas.py; owner directive 2026-10-28, ADR 0030's read-only rules): the
    published chart ideas of the authors the owner follows, read from TradingView's public ideas listing without any
    cookie. Handles only (public); the idea text and images are third-party content and stay in state/tv_ideas.db
    (brain) and the gitignored raw/ (Mac), never in the repo."""
    enabled: bool = True
    authors: list[str] = Field(default_factory=lambda: ["KnightsofGold", "Goldviewfx", "ArmanShabanTrading"])
    poll_interval_s: float = Field(default=720, ge=300)           # a poll every 12 min ...
    poll_jitter_s: float = Field(default=180, ge=0)               #   ... plus up to 3 min, so 12-15 min apart
    live_page_size: int = Field(default=20, gt=0, le=100)         # newest-activity page per author and poll
    min_interval_s: float = Field(default=3.0, ge=1.0)            # between two requests (goldbot/data/tv_http.py Pacer)
    backfill_min_interval_s: float = Field(default=2.0, ge=1.0)   # the one-time back catalogue read
    max_requests_per_day: int = Field(default=2000, gt=0)         # live, rolling 24 h; a poll is skipped beyond it
    backfill_max_requests: int = Field(default=12000, gt=0)       # per backfill run (listing slices + details)
    backfill_latency_s: float = Field(default=900, ge=0)          # back catalogue: available = published + this
    backoff_base_s: float = Field(default=300, gt=0)
    backoff_max_s: float = Field(default=21600, gt=0)
    timeout_s: float = Field(default=30, gt=0)
    stale_hours: float = Field(default=2.0, gt=0)                 # health tv_ideas WARNs past this on a weekday
    # prereg-2026-11-23-kog-weekly-redbox.md 7.1: the KoG weekly red-box forward shadow (research/kog_weekly_shadow.py,
    # run by tva_scores) scores the weekly reports available from this day (UTC) on; descriptive only, never an order
    kog_weekly_shadow_from: date = date(2026, 11, 22)

    @model_validator(mode="after")
    def _backoff_ordered(self) -> TvIdeasSettings:
        if self.backoff_max_s < self.backoff_base_s:
            raise ValueError("tv_ideas.backoff_max_s must be at least backoff_base_s")
        return self


class TvSettings(_Section):
    """The live replica of the owner's indicators, computed from our own broker bars (engine/replica_context.py). The
    TradingView chart values this section also timed (max_lag_s, min_bar_match) retired on 2026-11-02 with the chart
    path; the name stays so a server's settings.local.yaml keeps loading."""
    # the live replica's pinned series start (engine/replica_context.py StoreHistory): the store's first bar year; the
    # carried state bootstraps from here (research keeps B4a's 2010 pin, features/smc_live.SERIES_START)
    replica_series_start: str = "2016-01-01"


class ShadowSettings(_Section):
    """Shadow book (goldbot/engine/shadow.py; research director ruling 2026-10-19, "the system needs to learn, so more
    trades need to be opened and closed"): every signal is its own shadow trade, up to `max_open_per_agent` open at once
    per agent and version; a signal beyond the cap is counted as "skipped: cap", never traded. Promotion counts
    independent clusters (one per agent per session day), not raw trades (research/promotion.py)."""
    max_open_per_agent: int = Field(default=3, ge=1, le=10)


INTRADAY_LIVE: tuple[Timeframe, ...] = ("1m", "5m", "15m", "30m", "1h", "4h")
# BACKLOG 144: blockers 1-3, 5 and 6 are closed (engine/long_bars.py, ADR 0081: quant-reviewer APPROVE 2026-11-14,
# research's 1d/1w filter enforced in arm_rules, BACKLOG 252/254); 4 by the long-history refresh, preflight and alert
# (ops/long_history.py, BACKLOG 251). This one stays open
GO_LIVE_BLOCKERS_1D_1W = (
    "a CONFIRM pass and trading-safety sign-off on the settings diff",
)


class EngineSettings(_Section):
    """1d and 1w exploration arms (WS-4, consolidated plan 2026-11-07: "ships dark unless two conditions hold": the
    7-day replay gives an identical decision set for every existing arm AND a CONFIRM passer passes lot-fit). An arm
    whose timeframe is not in `timeframes_live` is held as retired from the start (no entry, exits managed). A 1d/1w
    arm warms up from the long daily history under `long_history_dir` (`bars/<symbol>_1d.parquet`, else
    `long/<symbol>_daily_long.parquet`; engine/long_bars.py), read point in time; a missing file or a history that
    does not reach the engine's window keeps the arm quiet (`history_gap:<tf>`), never a crash."""
    timeframes_live: list[Timeframe] = Field(default_factory=lambda: list(INTRADAY_LIVE))
    # quant review 2026-11-14: engine-only (ops/long_history.py appends live minutes to it); never raw/daily, the
    # research file, which the refresh must not touch
    long_history_dir: str = "raw/engine_daily"
    # backlog 155 (engine/history.py): a warm start loading fewer 1m bars from the store refuses every entry
    # (history_short) until the window holds them. 28 800 = 120 bars (engine/frames.py MIN_BARS) of 4h, the longest
    # decision timeframe. Weekday gold only: the other books warm up in book_backfill, a weekend lane has no release.
    # At most the 90 000 bars the engine keeps (EngineConfig.max_bars_in_memory): more would refuse entries for ever
    warm_start_min_bars: int = Field(120 * 240, ge=0, le=90_000)

    @field_validator("timeframes_live")
    @classmethod
    def _dark_until_go_live(cls, v: list[Timeframe]) -> list[Timeframe]:
        """Go-live guard (WS-4 reviews 2026-11-07): 1d/1w stay dark until every blocker of BACKLOG item
        `engine-1d-1w-golive` is closed; lifting this guard is that item's last step, with trading-safety sign-off."""
        if bad := sorted(set(v) & {"1d", "1w"}):
            raise ValueError(f"engine.timeframes_live may not list {bad} yet: open go-live blockers "
                             f"(docs/backlog.d engine-1d-1w-golive): {'; '.join(GO_LIVE_BLOCKERS_1D_1W)}")
        return v

    def history_root(self, data_root: str) -> str:
        """`long_history_dir` under `data_root` (never the working directory); an absolute path is kept."""
        p = Path(self.long_history_dir).expanduser()
        return str(p if p.is_absolute() else Path(data_root).expanduser() / p)


class Mt5LoginSettings(_Section):
    """MT5 terminal login from the keyring (goldbot/ops/login.py; owner directive 2026-10-20: "MT5 terminal logins on
    the boxes must happen without the owner (no VNC step)"). Used by `goldbot-mt5 login <account>`, by the bridge when
    its attach fails, and by the bridge's background self-heal when the terminal has no account. Always the configured
    login only. What was sent is kept across restarts (goldbot/ops/login_ledger.py): a refused password is never sent
    again until it is stored again (a broker locks an account after repeated bad passwords), and the backoff and the
    hourly cap survive the bridge's restarts."""
    attempts: int = Field(3, ge=1, le=5)                 # tries per login (command, bridge start), timeouts only
    backoff_s: float = Field(20.0, gt=0)                 # wait after a failed login, doubling for each one in a row
    backoff_max_s: float = Field(600.0, gt=0)            # longest wait between logins
    max_attempts_per_hour: int = Field(6, ge=1, le=30)   # logins sent per account per hour, across restarts
    # the bridge's mt5.login on its open session: under the watchdog's 20 s /health probe timeout
    heal_timeout_ms: int = Field(15_000, ge=1_000, le=19_000)
    heal_interval_s: float = Field(30.0, ge=5, le=600)   # how often the self-heal thread looks at the terminal
    # Escape to the terminal's foreground window before an initialize, for the "Select a company to open an account
    # with" wizard a terminal without a saved login opens. Best effort, unverified on the box: off by default
    dismiss_wizard: bool = False

    @model_validator(mode="after")
    def _ceiling_above_base(self) -> Mt5LoginSettings:
        if self.backoff_max_s < self.backoff_s:
            raise ValueError("mt5_login.backoff_max_s must be at least backoff_s")
        return self


class Settings(_Section):
    symbol: str
    data_root: str
    feature_day_anchor: DayAnchor
    risk_day_anchor: DayAnchor
    timeframes: Timeframes
    brokers: dict[str, BrokerSettings]
    features: FeatureSettings
    labels: LabelSettings
    walkforward: dict[DecisionTimeframe, WalkForwardWindow]
    risk: RiskSettings
    costs: CostSettings
    telegram: TelegramSettings = Field(default_factory=TelegramSettings)
    scheduler: SchedulerSettings
    research: ResearchSettings = Field(default_factory=ResearchSettings)
    agents: AgentSettings = Field(default_factory=AgentSettings)
    news: NewsSettings = Field(default_factory=NewsSettings)
    drift: DriftSettings = Field(default_factory=DriftSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    gates: GateSettings = Field(default_factory=GateSettings)
    backup: BackupSettings = Field(default_factory=BackupSettings)
    compact: CompactSettings = Field(default_factory=CompactSettings)
    attribution: AttributionSettings = Field(default_factory=AttributionSettings)
    ledger: LedgerSettings = Field(default_factory=LedgerSettings)
    ticks: TickRecordSettings = Field(default_factory=TickRecordSettings)
    tv_ideas: TvIdeasSettings = Field(default_factory=TvIdeasSettings)
    observe: ObserveSettings = Field(default_factory=ObserveSettings)
    tv: TvSettings = Field(default_factory=TvSettings)
    shadow: ShadowSettings = Field(default_factory=ShadowSettings)
    engine: EngineSettings = Field(default_factory=EngineSettings)
    mt5_login: Mt5LoginSettings = Field(default_factory=Mt5LoginSettings)
    daily_review: DailyReviewSettings = Field(default_factory=DailyReviewSettings)
    weekly_review: WeeklyReviewSettings = Field(default_factory=WeeklyReviewSettings)
    monthly_review: MonthlyReviewSettings = Field(default_factory=MonthlyReviewSettings)
    findings: FindingsSettings = Field(default_factory=FindingsSettings)
    deploy_check: DeployCheckSettings = Field(default_factory=DeployCheckSettings)
    model_quality: ModelQualitySettings = Field(default_factory=ModelQualitySettings)
    trades_view: TradesViewSettings = Field(default_factory=TradesViewSettings)

    @field_validator("feature_day_anchor", "risk_day_anchor")
    @classmethod
    def _day_anchor_is_the_fixed_day(cls, v: DayAnchor, info: ValidationInfo) -> DayAnchor:
        """Pinned, not wired (BACKLOG 57): no code reads these two settings. The loss caps reset at 00:00 UTC
        (`timeutil.risk_day`: gate `new_day`, throttle, the runner, entry_status, the supervisor) and daily bars and
        features close at 13:30 New York (`timeutil.feature_day`, `resample`'s defaults), whatever the yaml says. Any
        other value is refused at load, so an owner never believes the caps' reset or the daily bar has moved. Moving
        either day is a separate owner decision that needs one shared day function and a trading-safety review."""
        tz, time, what = _FIXED_DAY_ANCHORS[info.field_name or ""]
        if (v.tz, v.time) != (tz, time):
            raise ValueError(f"{info.field_name} is fixed at {tz} {time} (got {v.tz} {v.time}): {what} and this "
                             f"setting cannot move that. Delete {info.field_name} from config/settings.local.yaml.")
        return v

    @model_validator(mode="after")
    def _walkforward_has_purge_and_embargo(self) -> Settings:
        """Every walk-forward timeframe the retrain trains on has its purge and embargo (design: purged, embargoed
        walk-forward), so a window added without them fails at load."""
        for key in ("purge_days", "embargo_days"):
            missing = sorted(set(self.walkforward) - set(getattr(self.labels, key)))
            if missing:
                raise ValueError(f"labels.{key} has no value for walk-forward timeframe(s) {', '.join(missing)}")
        return self

    # Multi-instrument demo (plan 2026-11-02: "point 0.01 ... config.py, triple-swap weekday per symbol (config.py)"):
    # the per-symbol reading of the settings that are XAUUSD numbers. `symbol` is an instrument key, store symbol or
    # broker symbol (config/instruments.yaml, `Instruments.resolve`); XAUUSD in any form reads the configured value,
    # unchanged; another instrument its own terms; an unknown symbol is KeyError, never gold's number

    def _spec(self, symbol: str) -> InstrumentSpec:
        from goldbot.instruments import spec_of
        return spec_of(symbol)

    def point_for(self, symbol: str) -> float:
        """The price unit `spread_points` and `stops_level_points` count in (XAUUSD 0.01, EURUSD 0.00001)."""
        return float(self._spec(symbol).point)

    def price_tolerance_for(self, symbol: str) -> float:
        """The ledger's record-vs-broker price tolerance: `ledger.price_tolerance` for gold, one point otherwise."""
        spec = self._spec(symbol)
        from goldbot.instruments import GOLD
        return self.ledger.price_tolerance if spec.key == GOLD else float(spec.point)

    def swap_triple_weekday_for(self, symbol: str) -> int:
        """The triple-swap weekday (0 = Monday): `costs.swap_triple_weekday` for gold, the instrument's own (MT5
        SYMBOL_SWAP_ROLLOVER3DAYS in instruments.yaml) otherwise; indices and energies are Friday at most brokers."""
        from goldbot.instruments import GOLD, triple_weekday
        spec = self._spec(symbol)
        return self.costs.swap_triple_weekday if spec.key == GOLD else triple_weekday(spec)

    def lot_fit_spread_points_for(self, symbol: str) -> float | None:
        """The H-27 lot-fit spread prior in the instrument's points: `research.lot_fit_spread_points` for gold,
        `research.lot_fit_spread_points_by_symbol[key]` otherwise, None when not configured (no prior, no guess)."""
        from goldbot.instruments import GOLD
        spec = self._spec(symbol)
        if spec.key == GOLD:
            return self.research.lot_fit_spread_points
        return self.research.lot_fit_spread_points_by_symbol.get(spec.key)


class _UniqueKeyLoader(yaml.SafeLoader):
    """safe_load that rejects duplicate keys (plain YAML silently keeps the last one)."""


def _no_duplicates(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise yaml.constructor.ConstructorError(None, None, f"duplicate key {key!r}", key_node.start_mark)
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_duplicates)


def load_yaml(path: str | Path) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.load(fh, Loader=_UniqueKeyLoader)   # a SafeLoader subclass: no arbitrary objects


# (resolved path) -> ((st_ino, st_mtime_ns, st_size), the parse pickled): one parse per file version
_YAML_CACHE: dict[str, tuple[tuple[int, int, int], bytes]] = {}


def safe_load_cached(path: str | Path) -> Any:
    """`yaml.safe_load` of the file, parsed once per file version, keyed by (inode, mtime_ns, size) like
    research/arms.py `_registry_rows`: the Telegram health pass (every 60 s on the 2-vCPU brain) re-parsed the 166 KB
    arm spec once per exploring account and the 67 KB accounts file about eight times a pass (health pass cost,
    2026-11-10). An edit, append or atomic replace changes the key, so a changed file is parsed again before it is
    answered from. Every call returns its own copy (unpickled from the stored parse; our own bytes, never read from
    disk), so no caller can change what the next one reads. A missing file or a YAML error raises as a plain parse
    did, and nothing is remembered for it."""
    p = Path(path)
    st = p.stat()
    key, version = str(p.resolve()), (st.st_ino, st.st_mtime_ns, st.st_size)
    hit = _YAML_CACHE.get(key)
    if hit is None or hit[0] != version:
        hit = (version, pickle.dumps(yaml.safe_load(p.read_text()), protocol=pickle.HIGHEST_PROTOCOL))
        _YAML_CACHE[key] = hit
    return pickle.loads(hit[1])


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def settings_dict(path: str | Path = DEFAULT_SETTINGS) -> dict:
    """settings.yaml with the machine's own overrides merged on top: `settings.local.yaml` next to it (git-ignored),
    for values that belong to one server and never to the public repo (Telegram user ids), so automatic deploys
    (`git` fast-forward) never conflict with a local edit."""
    raw = load_yaml(path)
    local = Path(path).with_name("settings.local.yaml")
    return _drop_retired(_deep_merge(raw, load_yaml(local) or {}) if local.exists() else raw)


def _drop_retired(d: dict) -> dict:
    """`d` without the RETIRED_KEYS paths, and one warning naming those it held (delete them from settings.local.yaml)."""
    out = dict(d)
    found: list[str] = []
    for path in RETIRED_KEYS:
        head, *rest = path
        if not rest:
            if head in out:
                del out[head]
                found.append(head)
        elif isinstance(out.get(head), dict) and rest[0] in out[head]:
            out[head] = {k: v for k, v in out[head].items() if k != rest[0]}
            found.append(".".join(path))
    if found:
        log.warning("retired settings ignored (delete them from config/settings.local.yaml): %s", ", ".join(found))
    return out


@lru_cache(maxsize=4)
def load_settings(path: str | Path = DEFAULT_SETTINGS) -> Settings:
    return Settings.model_validate(settings_dict(path))


def tf_seconds(tf: str) -> int:
    try:
        return TF_SECONDS[tf]
    except KeyError as exc:
        raise ValueError(f"unknown timeframe {tf!r}; known: {sorted(TF_SECONDS)}") from exc
