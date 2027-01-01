"""Deterministic health checks over the state directory and settings (design: Deployment / observability).

Every check reads files the services already write and returns ok / warn / fail with a one-line reason; nothing here
talks to the network, a broker or Telegram, so the whole module is unit-tested with temporary state dirs.

  python -m goldbot.ops.run health                 # table, exit code 1 on any fail
  python -m goldbot.ops.run health --json          # machine-readable report
  python -m goldbot.ops.run health --static        # only checks that need no running service (used mid-update)
  python -m goldbot.ops.run health --out f.json    # also write the JSON report to a file (UTF-8)
  python -m goldbot.ops.run health --baseline f.json   # exit 1 only for fails that were not failing in f.json

Secrets are checked for PRESENCE only: the report names missing keys and never contains a value. The network
probes, the MT5 bridge's /health through the tunnel and the broker's latest tick for the server-clock check
(`goldbot/ops/server_clock.py`) and the bridge's reported protocol, methods, zone and commit
(`goldbot/ops/bridge_compat.py`), are injected (`HealthContext.bridge_probe`, `tick_reader`, `bridge_info`); tests
leave them unset.

Operational alerts (design S5, R11, X6) are checks too: a service heartbeat silent for 5 minutes fails, and a tripped
daily or weekly loss cap and an order that failed after the retries warn with `NOTIFY_ON_WARN`, so the Telegram alert
path tells the owner once per incident. Alerts only add information: nothing here changes orders, sizing or halts.
The design's stop rule (P6) is a check too: a breach fails `stop_rule`, which alerts; it recommends stopping and halts
nothing by itself. `phase_gates` shows whether the next roadmap gate is met (P7); it records nothing.

`HealthWatch` is the alert half: fed a report, it returns the Telegram text for checks that turned fail (and the ones
that recovered) since the last report, and persists the last statuses in state/health_last.json so a restart of the
Telegram service neither repeats nor drops an alert.

The checks themselves live in goldbot/ops/checks/, one module per area, each registered with `register_check`;
`run_checks` runs the registry in its fixed order (goldbot/ops/checks/registry.py). This module keeps the context,
the report, heartbeats, alerts and the CLI, and re-exports every check, threshold and helper it always exposed.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import threading
import time
from functools import partial
from pathlib import Path
from typing import Any, Callable, Literal

import pandas as pd
from pydantic import Field

from goldbot.base import (
    FrozenRecord,
    Record,
    UtcTimestamp,
    load_record_json,
    schema_skew_summary,
    write_atomic,
)
from goldbot.config import DEFAULT_SETTINGS, ROOT, Settings, TelegramSettings, settings_dict
from goldbot.data.calendar import DEFAULT_SESSIONS, SessionTable
from goldbot.data.crossfeed import check_reconciliation
from goldbot.data.ticks import check_tick_record
from goldbot.ops.checks._base import (
    _RANK,
    BACKUP_FAIL_H,
    BACKUP_REPO_WARN_BYTES,
    BACKUP_SLOW_WARN_S,
    BACKUP_WARN_H,
    BRIDGE_TIMEOUT_S,
    COSTS_FAIL_DAYS,
    COSTS_PUBLISHED_WARN_DAYS,
    COSTS_WARN_DAYS,
    DISK_FAIL_FREE_GB,
    DISK_FAIL_FREE_PCT,
    DISK_WARN_FREE_GB,
    DISK_WARN_FREE_PCT,
    DQ_WINDOW_HOURS,
    DRILL_WARN_DAYS,
    ENGINE_FAIL_S,
    ENGINE_WARN_S,
    FAILED_ORDER_WINDOW_H,
    HEARTBEAT_EVERY_S,
    HEARTBEAT_SERVICES,
    HEARTBEAT_SILENT_S,
    HWM_PENDING_WARN_S,
    JOB_OVERDUE_GRACE_S,
    JOB_RUNNING_FAIL_H,
    LOOP_FAIL_S,
    LOOP_STARTING_FAIL_S,
    LOOP_WARN_S,
    NEWS_STALE_POLLS,
    OPTIONAL_SECRETS,
    PRUNE_WARN_DAYS,
    QUOTE_INVALID_FAIL_S,
    REARM_APPLY_S,
    REQUIRED_SECRETS,
    SCHEDULER_HEARTBEAT_FAIL_S,
    SPEND_WARN_FRACTION,
    STUCK_APPROVAL_GRACE_S,
    SUPERVISOR_FAIL_S,
    SUPERVISOR_WARN_S,
    WATCH_FILE,
    WATCH_STALE_S,
    AccountRef,
    AlertStreak,
    Check,
    ObserveLaneRef,
    Status,
    WatchState,
    WeekendLaneRef,
    _age,
    _epoch,
    _market_open_throughout,
    _read_json,
    _skipped,
    _worst,
    heartbeat_path,
    log,
)
from goldbot.ops.checks.auth import check_email_link, check_secrets
from goldbot.ops.checks.aux_growth import check_aux_growth  # BACKLOG 288: aux.db growth (registers it)
from goldbot.ops.checks.bridge import (
    BRIDGE_DOWN_FAIL_S,
    BRIDGE_DOWN_FILE,
    BRIDGE_UP_CLOSE_S,
    TERMINAL_NOT_CONNECTED_FAIL_S,
    _age_s,
    _engine_bridge_unconfirmed,
    _engine_sessions,
    check_bridge,
    check_bridge_compat,
    check_pilot_server_clock,
    check_server_clock,
    check_terminal,
)
from goldbot.ops.checks.capture import (  # ADR 0105 (ii) capture guard (registers them)
    check_broker_m1_capture,
    check_broker_m1_copy,
)
from goldbot.ops.checks.checkout_drift import (  # incident 2026-12-01 (registers them)
    check_checkout_drift,
    check_checkout_drift_mt5,
)
from goldbot.ops.checks.compaction import check_compaction
from goldbot.ops.checks.cpcv import check_cpcv_evidence
from goldbot.ops.checks.dashboard_tunnel import check_dashboard_tunnel, enabled_here  # SEC-7 (registers it)
from goldbot.ops.checks.deploy_slot import check_deploy_slot  # DEPLOY-SLOT-MISSED (registers it)
from goldbot.ops.checks.discovery import check_discovery_last_run  # ADR 0090 SRE GO (registers it)
from goldbot.ops.checks.dp_serving import (
    check_dp_serving,  # dp-v1 serving R2: DP on/off with its reason (registers it)
)
from goldbot.ops.checks.engine import (
    HISTORY_GAP_MIN_CLOSES,
    HISTORY_GAP_WINDOW_H,
    TICK_ERROR_RECENT_S,
    _failed_order_retcodes,
    check_duplicate_engine,
    check_engine,
    check_engine_loop,
    check_entry_status,
    check_failed_orders,
    check_history_gap,
    check_quote_age,
    check_real_money_mismatch,
    check_stop_coverage,
    check_symbols,
    check_tick_errors,
    check_weekend_247,
)
from goldbot.ops.checks.entries import (
    check_arm_load,
    check_entry_silence,
    check_level_window,
    check_twin_recording,
)
from goldbot.ops.checks.family_claims import (
    check_family_claims,  # one candidate, one order: lower senders refused undecided (registers it)
)
from goldbot.ops.checks.feature_parity import check_feature_parity  # G7 F7 train/serve parity (registers it)
from goldbot.ops.checks.feeds import (
    PNL_BASIS_GROSS_WARN_PCT,
    PNL_BASIS_WINDOW_DAYS,
    check_bars_dukascopy,
    check_cost_of_record,
    check_cost_refresh_due,
    check_costs,
    check_costs_published,
    check_data_quality,
    check_discovered_arm_reads,
    check_drift,
    check_exploration_learning,
    check_feature_versions,
    check_growth_test,
    check_model_serving,
    check_news,
    check_news_blackout_cap,
    check_pnl_basis,
    check_qualification,
)
from goldbot.ops.checks.findings import check_findings  # owner 2026-11-20 findings register (registers it)
from goldbot.ops.checks.host import PROC_STAT, StealSampler, check_cpu_steal, check_needrestart
from goldbot.ops.checks.host_idle import (  # BRAIN-IDLE-RECLAIM (registers it)
    UsageSample,
    check_host_idle,
    on_provider,
    read_usage,
)
from goldbot.ops.checks.learning import check_learning_liveness, check_model_influence  # S5 (registers them)
from goldbot.ops.checks.long_history import check_long_history  # BACKLOG 251 (registers it)
from goldbot.ops.checks.loop import check_feedback_loop, check_learning_jobs
from goldbot.ops.checks.mt5_terminal import check_mt5_terminal  # incident 2026-12-06 (registers it)
from goldbot.ops.checks.operations import (
    check_accounts,
    check_agent_spend,
    check_backup_age,
    check_backup_prune,
    check_deploy,
    check_disk,
    check_monthly_review,
    check_object_storage,
    check_restore_drill,
    check_settings,
)
from goldbot.ops.checks.pit_stamp_epoch import check_pit_stamp_epoch  # BACKLOG 289 ruling (c) (registers it)
from goldbot.ops.checks.reclaim import (  # P9-RECLAIM-EXPECTED (registers it)
    check_reclaimed,
    reclaimed_accounts,
)
from goldbot.ops.checks.registry import blocks as check_blocks
from goldbot.ops.checks.registry import resolve
from goldbot.ops.checks.risk import (
    WINDOWS_FETCH_WARN,
    WINDOWS_HOLIDAY_WARN_DAYS,
    WINDOWS_UNAVAILABLE_FAIL,
    _control,
    check_capped_reasons,
    check_demo_floor,
    check_entry_windows,
    check_exit_latency,
    check_halt,
    check_kill_switch,
    check_loss_caps,
    check_open_risk,
    check_phase,
    check_phase_gates,
    check_risk_state,
    check_stop_rule,
    check_supervisor,
    check_throttle,
)
from goldbot.ops.checks.rl_chain import check_rl_chain  # rl-v1 daily chain marks (registers it)
from goldbot.ops.checks.rl_gap import check_rl_gap  # rl-v1 fill-gap watch, R201 Phase B (registers it)
from goldbot.ops.checks.services import (
    SKEW_CLICK_SOURCE,
    SKEW_REASON_CHARS,
    SKEW_REASON_SOURCES,
    SKEW_REFUSED_FAIL_S,
    SKEW_SERVICES,
    _running,
    _skew_sources,
    check_alert_loop,
    check_approvals,
    check_deadman,
    check_deploy_approval,
    check_deploy_read,
    check_heartbeat,
    check_scheduler,
    check_schema_skew,
    check_service_schema_skew,
)
from goldbot.ops.checks.tunnel import TunnelUnit, check_tunnel, has_tunnels, read_tunnels  # registers it
from goldbot.ops.checks.unit_drift import brain_root, check_unit_drift  # ROOT-UNIT-DRIFT (registers it)
from goldbot.ops.checks.vantage_cohort import (
    check_vantage_cohort_end_due,  # vantage cohort rule 7, counts only (registers it)
)
from goldbot.ops.checks.work_cycle import check_work_cycle  # CYCLE-SIGNIN-EXPIRY (registers it)
from goldbot.ops.dashboard_address import read_address
from goldbot.ops.limits_job import check_limits_controller, check_limits_coverage
from goldbot.ops.observe import check_observe
from goldbot.ops.swap_reconcile import check_swap_reconcile

# the public surface: every name this module exposed before the checks moved to goldbot/ops/checks/ (callers and
# tests import and patch them here)
__all__ = [
    "AccountRef",
    "BACKUP_FAIL_H",
    "BACKUP_REPO_WARN_BYTES",
    "BACKUP_SLOW_WARN_S",
    "BACKUP_WARN_H",
    "BRIDGE_TIMEOUT_S",
    "TERMINAL_NOT_CONNECTED_FAIL_S",
    "BRIDGE_DOWN_FAIL_S",
    "BRIDGE_DOWN_FILE",
    "BRIDGE_UP_CLOSE_S",
    "COSTS_FAIL_DAYS",
    "COSTS_PUBLISHED_WARN_DAYS",
    "COSTS_WARN_DAYS",
    "Check",
    "DISK_FAIL_FREE_GB",
    "DISK_FAIL_FREE_PCT",
    "DISK_WARN_FREE_GB",
    "DISK_WARN_FREE_PCT",
    "DQ_WINDOW_HOURS",
    "DRILL_WARN_DAYS",
    "ENGINE_FAIL_S",
    "ENGINE_WARN_S",
    "FAILED_ORDER_WINDOW_H",
    "HEARTBEAT_EVERY_S",
    "HEARTBEAT_SERVICES",
    "HEARTBEAT_SILENT_S",
    "HISTORY_GAP_MIN_CLOSES",
    "HISTORY_GAP_WINDOW_H",
    "HealthContext",
    "HealthReport",
    "HealthWatch",
    "AlertPolicy",
    "AlertStep",
    "AlertStreak",
    "FLAP_WINDOW",
    "IMMEDIATE_NAMES",
    "IMMEDIATE_REASONS",
    "Heartbeat",
    "JOB_OVERDUE_GRACE_S",
    "JOB_RUNNING_FAIL_H",
    "LOOP_FAIL_S",
    "LOOP_STARTING_FAIL_S",
    "LOOP_WARN_S",
    "MAX_ALERT",
    "NEWS_STALE_POLLS",
    "NOTIFY_ON_WARN",
    "OPTIONAL_SECRETS",
    "PNL_BASIS_GROSS_WARN_PCT",
    "PNL_BASIS_WINDOW_DAYS",
    "PRUNE_WARN_DAYS",
    "QUOTE_INVALID_FAIL_S",
    "HWM_PENDING_WARN_S",
    "REARM_APPLY_S",
    "REQUIRED_SECRETS",
    "SCHEDULER_HEARTBEAT_FAIL_S",
    "SKEW_CLICK_SOURCE",
    "SKEW_REASON_CHARS",
    "SKEW_REASON_SOURCES",
    "SKEW_REFUSED_FAIL_S",
    "SKEW_SERVICES",
    "SPEND_WARN_FRACTION",
    "STUCK_APPROVAL_GRACE_S",
    "SUPERVISOR_FAIL_S",
    "SUPERVISOR_WARN_S",
    "Status",
    "TICK_ERROR_RECENT_S",
    "WATCH_FILE",
    "WATCH_STALE_S",
    "WINDOWS_FETCH_WARN",
    "WINDOWS_HOLIDAY_WARN_DAYS",
    "WINDOWS_UNAVAILABLE_FAIL",
    "WatchState",
    "ObserveLaneRef",
    "WeekendLaneRef",
    "_RANK",
    "_age",
    "_age_s",
    "_alerting",
    "_control",
    "_engine_bridge_unconfirmed",
    "_engine_sessions",
    "_epoch",
    "_failed_order_retcodes",
    "_guarded",
    "_last_run",
    "_load_report",
    "_market_open_throughout",
    "_note_skew_build_failure",
    "_read_json",
    "_running",
    "_skew_build_failures",
    "_skew_sources",
    "_skipped",
    "_worst",
    "alert_text",
    "alerts_at_once",
    "step_alerts",
    "bridge_tick_reader",
    "check_accounts",
    "check_agent_spend",
    "check_alert_loop",
    "check_approvals",
    "check_backup_age",
    "check_backup_prune",
    "check_object_storage",
    "check_bridge",
    "check_bridge_compat",
    "check_broker_m1_capture",
    "check_broker_m1_copy",
    "check_compaction",
    "check_costs",
    "check_bars_dukascopy",
    "check_cost_of_record",
    "check_cost_refresh_due",
    "check_cpcv_evidence",
    "check_costs_published",
    "check_data_quality",
    "check_deadman",
    "check_cpu_steal",
    "check_feedback_loop",
    "check_learning_jobs",
    "check_findings",
    "check_discovery_last_run",
    "check_deploy_approval",
    "check_deploy_read",
    "check_deploy",
    "check_disk",
    "check_drift",
    "check_discovered_arm_reads",
    "check_exploration_learning",
    "check_qualification",
    "check_growth_test",
    "check_weekend_247",
    "check_email_link",
    "check_engine",
    "check_engine_loop",
    "check_entry_silence",
    "check_arm_load",
    "check_level_window",
    "check_twin_recording",
    "check_entry_status",
    "check_symbols",
    "check_quote_age",
    "check_real_money_mismatch",
    "check_duplicate_engine",
    "check_entry_windows",
    "check_failed_orders",
    "check_feature_versions",
    "check_halt",
    "check_needrestart",
    "check_heartbeat",
    "check_history_gap",
    "check_kill_switch",
    "check_limits_controller",
    "check_limits_coverage",
    "check_long_history",
    "check_pit_stamp_epoch",
    "check_rl_chain",
    "check_reclaimed",
    "check_checkout_drift",
    "check_checkout_drift_mt5",
    "check_mt5_terminal",
    "check_family_claims",
    "check_rl_gap",
    "check_vantage_cohort_end_due",
    "check_dp_serving",
    "check_aux_growth",
    "check_learning_liveness",
    "check_model_influence",
    "check_feature_parity",
    "check_work_cycle",
    "check_host_idle",
    "check_deploy_slot",
    "check_tunnel",
    "check_dashboard_tunnel",
    "check_unit_drift",
    "check_stop_coverage",
    "check_capped_reasons",
    "check_demo_floor",
    "check_exit_latency",
    "check_loss_caps",
    "check_model_serving",
    "check_monthly_review",
    "check_news",
    "check_news_blackout_cap",
    "check_open_risk",
    "check_phase",
    "check_phase_gates",
    "check_pnl_basis",
    "check_reconciliation",
    "check_restore_drill",
    "check_risk_state",
    "check_scheduler",
    "check_schema_skew",
    "check_secrets",
    "check_server_clock",
    "check_pilot_server_clock",
    "check_terminal",
    "check_service_schema_skew",
    "check_settings",
    "check_stop_rule",
    "check_supervisor",
    "check_swap_reconcile",
    "check_throttle",
    "check_tick_errors",
    "check_tick_record",
    "check_observe",
    "exit_code",
    "heartbeat_path",
    "log",
    "main",
    "render",
    "run_checks",
    "start_heartbeat",
    "worsened",
]


class HealthReport(FrozenRecord):
    ts: UtcTimestamp
    status: Status
    checks: list[Check]

    def failing(self) -> set[str]:
        return {c.name for c in self.checks if c.status == "fail"}

    def counts(self) -> dict[str, int]:
        return {s: sum(c.status == s for c in self.checks) for s in ("ok", "warn", "fail")}


class HealthContext(Record):
    state_dir: Path
    now: UtcTimestamp
    settings: Settings | None = None
    settings_error: str | None = None
    accounts: list[AccountRef] = Field(default_factory=list)
    # every real-money account accounts.yaml lists, enabled or not (`accounts` holds the enabled ones)
    live_accounts: frozenset[str] = frozenset()
    # real-money pilot accounts configured but not enabled yet: their server clock is measured before the unlock
    pilot_accounts: list[AccountRef] = Field(default_factory=list)
    accounts_error: str | None = None
    get_secret: Callable[[str], str | None]
    disk_usage: Callable[[str], Any] = shutil.disk_usage     # -> (total, used, free) in bytes
    sessions: SessionTable = DEFAULT_SESSIONS
    bridge_probe: Callable[[str], str | None] | None = None   # url -> None when /health answers, else why not
    tick_reader: Callable[[str, str], Any] | None = None      # (account_id, symbol) -> broker Tick (read-only); None: no bridge
    bridge_info: Callable[[str], Any] | None = None           # url -> bridge_compat.BridgeInfo from /health; None: not probed
    terminal_probe: Callable[[str], Any] | None = None        # url -> (terminal token, seconds in it); None: not probed
    commit: str | None = None                                 # this checkout's commit, compared with the bridge's
    # ADR 0094: (bridge commit, this commit) -> True when they differ only outside the bridge's files
    # (goldbot/ops/bridge_files.py), False when a bridge file differs, None when git cannot tell; None: not compared
    bridge_diff: Callable[[str, str], bool | None] | None = None
    clock: Callable[[], pd.Timestamp] | None = None           # host UTC read after a network probe; None: use `now`
    last_run: UtcTimestamp | None = None                      # the previous health run (health_last.json), if any
    memo: dict[str, Any] = Field(default_factory=dict)        # per-run reads shared by the per-account checks
    # ADR 0061: () -> {account: (arms that may enter, arms refused as unqualified)}; None skips check_qualification
    qualification: Callable[[], dict[str, tuple[list[str], list[str]]]] | None = None
    # ADR 0062: the weekend_only accounts accounts.yaml lists (enabled or not); empty skips check_weekend_247
    weekend_lanes: list[WeekendLaneRef] = Field(default_factory=list)
    # ADR 0063: the observe_only accounts accounts.yaml lists (never in `accounts`); empty skips check_observe
    observe_lanes: list[ObserveLaneRef] = Field(default_factory=list)
    # incident 2026-11-09: () -> {account: entry_silence.AccountSupply} of the exploring demo accounts; None skips
    # check_entry_silence
    entry_supply: Callable[[], dict[str, Any]] | None = None
    # outage 2026-11-14: the host's /etc, for check_needrestart (from_runtime sets it on Linux); None omits the check
    etc_dir: Path | None = None
    # BRAIN-IDLE-RECLAIM: now -> the host's sysstat samples of the last 7 days (from_runtime sets it on the provider's
    # instances); None omits check_host_idle
    usage_reader: Callable[[pd.Timestamp], list[UsageSample]] | None = None
    # () -> this host's bridge tunnel units (from_runtime sets it on the brain); None omits check_tunnel
    tunnel_reader: Callable[[], list[TunnelUnit]] | None = None
    # SEC-7: () -> the dashboard's public address while its tunnel is connected, else None (from_runtime sets it where the
    # tunnel's unit is enabled); None omits check_dashboard_tunnel
    address_reader: Callable[[], str | None] | None = None
    # ROOT-UNIT-DRIFT: the root of the file system the systemd units are read from (from_runtime: / on the brain); None
    # omits check_unit_drift
    units_root: Path | None = None
    # when this host's settings last changed (settings.local.yaml's mtime, else settings.yaml's): the latest moment a
    # flag such as research.discovery.enabled can have been turned on (check_discovery_last_run); None: unknown
    settings_changed: UtcTimestamp | None = None
    # the learning hosts (enabled accounts with exploration on, account -> broker), as daily_review reads them: the
    # fill gate of learning:cost_cells counts their fills (goldbot/ops/checks/learning.py); empty: wall clock only
    learning_hosts: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def from_runtime(cls, state_dir: str | Path = "state", settings_path: str | Path = DEFAULT_SETTINGS,
                     now: pd.Timestamp | None = None) -> "HealthContext":
        """Context for the VPS: settings re-read from disk (not the cached copy, so a bad edit shows up), enabled
        accounts (live ones only after the phase gate) and the keyring."""
        from goldbot.ops import accounts
        settings, s_err, accs, a_err, pilots, lanes, observed = None, None, [], None, [], [], []
        learn: dict[str, str] = {}
        real: frozenset[str] = frozenset()
        try:
            settings = Settings.model_validate(settings_dict(settings_path))
        except Exception as exc:
            s_err = f"{type(exc).__name__}: {exc}"
        try:
            from goldbot.ops.limits_job import adaptive_enabled
            accs = [AccountRef(account_id=a.account_id, server_tz=a.server_tz, symbol=a.symbol,
                               adaptive=settings is not None and adaptive_enabled(settings, a), live=a.mode != "demo",
                               probe_only=a.probe_only)
                    for a in accounts.enabled_accounts()]
            learn = {a.account_id: a.broker for a in accounts.enabled_accounts(logins=False) if a.exploration.enabled}
            on = {a.account_id for a in accs}
            listed = accounts.load_accounts(logins=False).values()
            real = frozenset(a.account_id for a in listed if a.mode != "demo")
            pilots = [AccountRef(account_id=a.account_id, server_tz=a.server_tz, symbol=a.symbol)
                      for a in listed if a.pilot.enabled and a.account_id not in on]
            lanes = [WeekendLaneRef(account_id=a.account_id, enabled=a.account_id in on, window=a.weekend_window)
                     for a in listed if a.weekend_only]                      # ADR 0062
            observed = [ObserveLaneRef(account_id=a.account_id, symbol=a.symbol,      # ADR 0063: read, never traded
                                       installed=bool(accounts.get_secret(f"mt5-bridge-url-{a.account_id}")))
                        for a in accounts.observe_accounts(loaded={x.account_id: x for x in listed})]
            observed += [ObserveLaneRef(account_id=aid, symbol="", installed=False, refused=why)
                         for aid, why in accounts.refused_observe_accounts().items()]
        except Exception as exc:
            a_err = f"{type(exc).__name__}: {exc}"
        from goldbot.execution.bridge import probe_health, probe_terminal
        from goldbot.ops.bridge_compat import read_bridge_info, repo_commit
        from goldbot.ops.bridge_files import differs_outside_bridge
        return cls(state_dir=Path(state_dir), now=now if now is not None else pd.Timestamp.now("UTC"),
                   settings=settings, settings_error=s_err, accounts=accs, accounts_error=a_err, pilot_accounts=pilots,
                   live_accounts=real,
                   get_secret=accounts.get_secret, bridge_probe=lambda url: probe_health(url, BRIDGE_TIMEOUT_S),
                   clock=lambda: pd.Timestamp.now("UTC"), last_run=_last_run(Path(state_dir)),
                   tick_reader=bridge_tick_reader, bridge_info=lambda url: read_bridge_info(url, BRIDGE_TIMEOUT_S),
                   terminal_probe=lambda url: probe_terminal(url, BRIDGE_TIMEOUT_S),
                   commit=repo_commit(), bridge_diff=partial(differs_outside_bridge, ROOT),
                   qualification=_qualification_view, weekend_lanes=lanes, learning_hosts=learn,
                   observe_lanes=observed, etc_dir=Path("/etc") if sys.platform.startswith("linux") else None,
                   usage_reader=read_usage if on_provider() else None,
                   tunnel_reader=read_tunnels if has_tunnels() else None,
                   address_reader=read_address if enabled_here() else None, units_root=brain_root(),
                   entry_supply=partial(_entry_supply_view, settings) if settings is not None else None,
                   settings_changed=_settings_changed(Path(settings_path)))


def _settings_changed(settings_path: Path) -> pd.Timestamp | None:
    """The mtime of the host's settings.local.yaml (else settings.yaml), UTC; None when neither can be read."""
    local = settings_path.with_name("settings.local.yaml")
    try:
        return pd.Timestamp((local if local.exists() else settings_path).stat().st_mtime, unit="s", tz="UTC")
    except OSError:
        return None


def _qualification_view() -> dict[str, tuple[list[str], list[str]]]:
    """The enabled accounts' arms that may enter and the arms refused as unqualified (ADR 0061), as the engine selects."""
    from goldbot.engine.exploration import qualification_by_account
    from goldbot.ops import accounts
    return qualification_by_account(accounts.enabled_accounts())


def _entry_supply_view(settings: Settings) -> dict[str, Any]:
    """The enabled demo accounts' exploration arms as the engine selects them (goldbot/ops/entry_silence.py)."""
    from goldbot.ops import accounts
    from goldbot.ops.entry_silence import cached_supply
    return cached_supply(accounts.enabled_accounts("demo", logins=False), settings.engine.timeframes_live)


def bridge_tick_reader(account_id: str, symbol: str) -> Any:
    """The account's latest tick through its MT5 bridge (read-only `last_tick` RPC), or None without a bridge."""
    from goldbot.execution.bridge import RemoteBroker
    from goldbot.ops import accounts
    ep = accounts.bridge_endpoint(account_id)
    if ep is None:
        return None
    return RemoteBroker(ep[0], ep[1], name=f"health-clock-{account_id}", timeout_s=BRIDGE_TIMEOUT_S).last_tick(symbol)


def _last_run(state_dir: Path) -> pd.Timestamp | None:
    """When the previous health report was recorded (state/health_last.json), or None."""
    try:
        return load_record_json(WatchState, (state_dir / WATCH_FILE).read_text(encoding="utf-8"), source=WATCH_FILE).ts
    except (ValueError, OSError):
        return None


_skew_build_failures = 0           # schema_skew summary builds that raised in this process (SRE review)


def _note_skew_build_failure(service: str) -> None:
    """Called inside the except block: the traceback once per process, then only a count at debug level, so a
    persistent bug does not fill the log every minute (health already WARNs on the error block)."""
    global _skew_build_failures
    _skew_build_failures += 1
    if _skew_build_failures == 1:
        log.exception("heartbeat %s: schema_skew summary failed (published as an error block; later failures are "
                      "counted at debug level)", service)
    else:
        log.debug("heartbeat %s: schema_skew summary failures %d", service, _skew_build_failures)


class Heartbeat:
    """state/heartbeat_<service>.json, written at most every `every_s` (call `beat()` from a loop of any period).
    A write error is logged, never raised: a full disk must not stop the supervisor's loop. It carries this process's
    bounded `schema_skew` block (ADR 0010), which health checks for every service (`schema_skew:svc:<service>`);
    building the block never costs the beat: on an error the beat carries {"error": <type>} instead, which health
    WARNs as unreadable. With `proc_stat` (`start_heartbeat` passes /proc/stat) each beat also samples the host's CPU
    steal and carries the last 10 minutes as `cpu_steal` (goldbot/ops/checks/host.py; outage 2026-11-12..14), which
    health WARNs on when sustained; a host without the file carries no block."""

    def __init__(self, state_dir: str | Path, service: str, every_s: float = HEARTBEAT_EVERY_S,
                 clock: Callable[[], float] = time.time, proc_stat: Path | None = None):
        self.path = heartbeat_path(state_dir, service)
        self.service, self.every_s, self.clock = service, every_s, clock
        self._last: float | None = None
        self._steal = StealSampler(proc_stat) if proc_stat is not None else None

    def beat(self) -> bool:
        now = self.clock()
        if self._last is not None and now - self._last < self.every_s:
            return False
        doc: dict[str, Any] = {"service": self.service, "ts": now}
        try:
            doc["schema_skew"] = schema_skew_summary().model_dump(mode="json")
        except Exception as exc:             # noqa: BLE001 - liveness first; health WARNs "block unreadable"
            doc["schema_skew"] = {"error": type(exc).__name__}          # the type, never the message
            _note_skew_build_failure(self.service)
        if self._steal is not None:
            try:
                steal = self._steal.sample(now)
            except Exception:                # noqa: BLE001 - liveness first; the steal check is then omitted
                log.debug("heartbeat %s: cpu steal sample failed", self.service, exc_info=True)
                steal = None
            if steal is not None:
                doc["cpu_steal"] = steal
        try:
            write_atomic(self.path, json.dumps(doc), durable=False)
        except OSError:
            log.exception("heartbeat %s", self.service)
            return False
        self._last = now
        return True


def start_heartbeat(state_dir: str | Path, service: str, every_s: float = HEARTBEAT_EVERY_S) -> threading.Thread:
    """A daemon thread beating for a service whose loop lives elsewhere (uvicorn, the Telegram bot, a scheduler
    blocked in a long job): it proves the process is alive; the service's own checks judge its loop."""
    hb = Heartbeat(state_dir, service, every_s, proc_stat=PROC_STAT)

    def loop() -> None:  # pragma: no cover - runs for the life of the process
        while True:
            hb.beat()
            time.sleep(every_s)
    t = threading.Thread(target=loop, name=f"heartbeat-{service}", daemon=True)
    t.start()
    return t


# --------------------------------------------------------------------------------------------- report
def _guarded(name: str, fn: Callable[[], "Check | list[Check] | None"]) -> list[Check]:
    """One check; an exception (a type-corrupt state file, a bug) becomes a FAIL named after it instead of aborting the
    whole report (trading-safety review LOW-3)."""
    try:
        out = fn()
    except Exception as exc:                 # noqa: BLE001 - every check is independent
        log.exception("health check %s raised", name)
        return [Check(name=name, status="fail", reason=f"the check raised {type(exc).__name__}: its state file is "
                                                       "corrupt or the check has a bug (health log)")]
    return [] if out is None else out if isinstance(out, list) else [out]


def run_checks(ctx: HealthContext, *, static_only: bool = False) -> HealthReport:
    """All checks in a fixed order: the registry's (goldbot/ops/checks/registry.py). `static_only`: settings, accounts,
    secrets and disk (no service needs to run). Each check is guarded (`_guarded`): one that raises is a FAIL of its
    own, never a missing report. An account read as reclaimed (P9-RECLAIM-EXPECTED, goldbot/ops/checks/reclaim.py)
    has no per-account checks: its one line is `reclaimed:<account>`."""
    g = _guarded
    checks: list[Check] = []
    ctx.memo["static_only"] = static_only
    gone = frozenset() if static_only else reclaimed_accounts(ctx)
    for scope, specs in check_blocks(static_only=static_only):
        specs = [s for s in specs if s.when is None or s.when(ctx)]
        if scope == "account":
            for a in ctx.accounts:
                if a.account_id in gone:
                    continue
                for s in specs:
                    checks += g(f"{s.guard}:{a.account_id}",
                                partial(resolve(s.fn), ctx, a if s.pass_account else a.account_id))
        elif scope == "service":
            for svc in specs[0].services if specs else ():
                for s in specs:
                    checks += g(f"{s.guard}:{svc}", partial(resolve(s.fn), ctx, svc))
        else:
            for s in specs:
                checks += g(s.guard, partial(resolve(s.fn), ctx))
    return HealthReport(ts=ctx.now, status=_worst([c.status for c in checks]), checks=checks)


def render(report: HealthReport) -> str:
    width = max((len(c.name) for c in report.checks), default=10)
    lines = [f"{c.status.upper():4}  {c.name:<{width}}  {c.reason}" for c in report.checks]
    n = report.counts()
    lines.append(f"overall: {report.status} ({n['fail']} fail, {n['warn']} warn, {n['ok']} ok) at {report.ts:%Y-%m-%d %H:%M:%S} UTC")
    return "\n".join(lines)


def exit_code(report: HealthReport, baseline: HealthReport | None = None) -> int:
    """1 when something fails; with a baseline, only fails that were not already failing in it count."""
    fails = report.failing() - (baseline.failing() if baseline is not None else set())
    return 1 if fails else 0


def worsened(report: HealthReport, baseline: HealthReport) -> list[str]:
    """Checks whose status is worse than in the baseline (ok < warn < fail; a check new since the baseline counts
    from ok; one that disappeared is not worse), sorted. goldbot-deploy embeds the same rule (WORSE_PY) so it also
    works against a release that predates this function."""
    before = {c.name: _RANK[c.status] for c in baseline.checks}
    return sorted(c.name for c in report.checks if _RANK[c.status] > before.get(c.name, 0))


# --------------------------------------------------------------------------------------------- alerts
MAX_ALERT = 3900                   # Telegram's limit is 4096 characters


# warnings the owner is told about (R11, X6; a missed backup night, so a broken backup is not first seen at 72 h;
# deploy_read: no version could be offered for 2 h, incident 2026-11-10)
NOTIFY_ON_WARN = ("daily_cap:", "weekly_cap:", "order_failed:", "backup_age", "backup_prune", "object_storage", "tick_errors:",
                  "throttle:", "entry_windows:", "open_risk:", "schema_skew:", "kill_switch:",
                  "history_gap:", "long_history:", "entry_silence:", "deploy_read", "news_blackout_cap",
                  "arm_load:",  # REGISTRY-MISSING-HEALTH: a running arm demoted or refused at load (12-15)
                  "limits_coverage",  # ADR 0031: an account turned adaptive while the limits job has no volatility input
                  "level_window:",  # BXL-LIVE-BOX-WINDOW: a box-level arm refused at every close for 24 h (12-24)
                  "reclaimed:",  # P9-RECLAIM-EXPECTED: a reclaimed box's positions unproven, or its marker contradicted
                  "feedback_loop",   # R140: a loop writer whose state cannot be read ("can't check") is told, not passed
                  "learning_jobs",   # plan 2026-12-11: a learning job that produced nothing (its own check, SRE HIGH 1)
                  "cpu_steal", "needrestart",   # outage 2026-11-12..14: a CPU-starved host, a missing needrestart rule
                  "swap_reconcile",  # BACKLOG 175: a weekend crypto hold's broker swap off the seven-night projection
                  "discovered_arm_reads",   # F7 (reviews of 611d5adb): a discovered arm unverified 2 nights running
                  "discovery_last_run",  # ADR 0090 SRE GO: an enabled discovery job with no successful night in 26 h
                  "duplicate_engine:",   # ADR 0091 S1: a second engine refused, told once
                  "duplicate_engine_1h:",   # ... and again once the refusals have run an hour
                  "quote_age:",  # incident 2026-11-18/19: a traded symbol's quote stale in its open session
                  "rl_chain",  # rl-v1: a chain step left its mark pending (the day's fit skipped) or a posterior > 49 h
                  "bars:dukascopy",  # SRE review 12-09 C1: research bars stale past 8.5 d (a failed or throttled pull)
                  "deploy_slot",  # DEPLOY-SLOT-MISSED: a planned deploy the host does not run
                  "work_cycle",  # CYCLE-SIGNIN-EXPIRY: the unattended cycle stopped, or its sign-in is about to end
                  "checkout_drift")  # incident 2026-12-01: brain and checkout_drift:mt5:<box>; tracked changes or a moved HEAD

# Hysteresis exceptions (owner complaint 2026-11-04): a failing check on this list alerts on the first poll. Real money
# and position safety must not wait (a loss cap, a kill switch, an order that failed, a broken backup), and the
# bridge, service heartbeat and engine loop checks already wait before they fail: 5 min
# (BRIDGE_DOWN_FAIL_S, HEARTBEAT_SILENT_S) and 150 s (LOOP_FAIL_S; SRE review MEDIUM on
# b6ca26c2: a dead or hung engine alerts in about 3 min, not 8), so a second window would only delay a real outage.
# engine:<account> is NOT here: it FAILs on a tick error under 120 s old, so one refused order emailed the owner
# down/up (live 2026-11-04); a dead engine is engine_loop:'s, a stuck one waits out the window like any check.
IMMEDIATE_NAMES = ("kill_switch:", "daily_cap:", "weekly_cap:", "order_failed:", "backup_age", "backup_prune",
                   "object_storage", "bridge:", "heartbeat:", "engine_loop:")
# ...and any check whose reason starts with one of these: CRITICAL (open positions goldbot cannot close; the generic
# marker for a check that adds one, e.g. open_risk), a terminal refusing every order (goldbot/ops/checks/bridge.py
# _TERMINAL_FAIL autotrading_off, wrong_account)
IMMEDIATE_REASONS = ("CRITICAL", "MT5 terminal AutoTrading is off", "MT5 terminal logged in to a different account")
FLAP_WINDOW = pd.Timedelta(hours=1)


def _alerting(name: str, status: str) -> bool:
    return status == "fail" or (status == "warn" and name.startswith(NOTIFY_ON_WARN))


def alerts_at_once(check: Check) -> bool:
    """True for an alerting check on the immediate list (IMMEDIATE_NAMES, IMMEDIATE_REASONS)."""
    return _alerting(check.name, check.status) and (check.name.startswith(IMMEDIATE_NAMES)
                                                     or check.reason.startswith(IMMEDIATE_REASONS))


class AlertPolicy(FrozenRecord):
    """When a change of a check's alert state is told to the owner (telegram.alert_confirm_polls / alert_confirm_min /
    alert_flap_note). The defaults are the rule before 2026-11-04 (every change at once), kept for the check-level
    tests; the Telegram service uses `from_settings`."""
    confirm_polls: int = Field(1, ge=1)
    confirm_s: float = Field(0.0, ge=0)
    flap_note_at: int = Field(0, ge=0)          # 0: no flapping note

    @classmethod
    def from_settings(cls, t: TelegramSettings) -> AlertPolicy:
        return cls(confirm_polls=t.alert_confirm_polls, confirm_s=t.alert_confirm_min * 60.0,
                   flap_note_at=t.alert_flap_note)


class AlertStep(FrozenRecord):
    """One health pass through the alert rule: the message (None: nothing to tell), the state to persist once it was
    delivered, and what the message carries (for the alert log)."""
    text: str | None
    state: WatchState
    kinds: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()
    ended: tuple[str, ...] = ()       # told notices that left the report: logged, never sent (SRE-STUCK-ALERTS)
    reasons: dict[str, str] = Field(default_factory=dict)   # check -> its reason, for each new failure or notice sent


def _changes(prev: dict[str, Status], report: HealthReport) -> tuple[list[Check], list[str]]:
    """Checks that turned fail (or a NOTIFY_ON_WARN warning) since `prev`, and alerted checks that recovered. A check
    that stays failing is not repeated; a fail that eases to a notice is not news; a notice that simply ages out of the
    report (an old failed order) is not announced as recovered."""
    now = {c.name: c.status for c in report.checks}
    new = [c for c in report.checks if _alerting(c.name, c.status) and prev.get(c.name) != c.status
           and prev.get(c.name) != "fail"]
    recovered = sorted(n for n, s in prev.items() if _alerting(n, s) and not _alerting(n, now.get(n, "ok"))
                       and (s == "fail" or n in now))
    return new, recovered


def _message(new: list[Check], recovered: list[str], now: dict[str, Status], still: list[str],
             flapping: list[str]) -> str | None:
    if not new and not recovered and not flapping:
        return None
    lines = []
    if new:
        nf = sum(c.status == "fail" for c in new)
        heads = [f"{nf} new failure(s)"] if nf else []
        heads += [f"{len(new) - nf} new notice(s)"] if len(new) > nf else []
        lines.append("goldbot health: " + ", ".join(heads))
        lines += [f"{c.status.upper()} {c.name}: {c.reason}" for c in new]
    if recovered:
        lines.append("recovered: " + ", ".join(f"{n} ({now.get(n, 'gone')})" for n in recovered))
    if still:
        lines.append("still failing: " + ", ".join(still))
    lines += flapping
    text = "\n".join(lines)
    return text if len(text) <= MAX_ALERT else text[:MAX_ALERT - 40].rstrip() + "\n... (python -m goldbot.ops.run health)"


def alert_text(prev: dict[str, Status], report: HealthReport) -> str | None:
    """The message for checks that turned fail (or a NOTIFY_ON_WARN warning) since `prev` and for alerted checks that
    recovered, every change at once (no hysteresis); None when nothing changed state. A check that stays failing is
    not repeated. A notice that simply ages out of the report (an old failed order) is not announced as recovered."""
    new, recovered = _changes(prev, report)
    now = {c.name: c.status for c in report.checks}
    return _message(new, recovered, now, sorted(report.failing() - {c.name for c in new}), [])


def step_alerts(state: WatchState, report: HealthReport, policy: AlertPolicy,
                hold: tuple[str, ...] = ()) -> AlertStep:
    """The alert rule with hysteresis (owner complaint 2026-11-04: one-off blips sent a FAIL and a "recovered"
    minutes later). A change against what the owner was last told (`state.announced`) is told only once it held on
    `confirm_polls` consecutive passes AND for `confirm_s` since first seen; a new failure on the immediate list
    (`alerts_at_once`) is told at once. A failure that clears inside the window sends nothing and counts as a flap; a
    check with `flap_note_at` flaps in the last hour gets one "flapping" line, at most once an hour. `hold`
    (goldbot/ops/deploy_window.py, inside a deploy's own window): a new alert of a check with one of these prefixes
    waits in `pending` (first seen kept, so it is told on the first poll after the window if still bad) and is never
    a flap when it clears. Pure: the caller persists `state` after the message was delivered."""
    ts = report.ts
    told = state.announced
    new, recovered = _changes(told, report)
    now = {c.name: c.status for c in report.checks}
    by_name = {c.name: c for c in report.checks}
    events: dict[str, Literal["new", "recovered"]] = {c.name: "new" for c in new}
    events |= {n: "recovered" for n in recovered}
    announced = {n: s for n, s in now.items() if n not in events}       # no change to tell: follow the report
    announced |= {n: told[n] for n in events if n in told}               # a change waiting: the owner's view stays
    pending: dict[str, AlertStreak] = {}
    sent_new: list[Check] = []
    sent_rec: list[str] = []
    for name, kind in events.items():
        old = state.pending.get(name)
        streak = (AlertStreak(kind=kind, first_seen=old.first_seen, polls=old.polls + 1)
                  if old is not None and old.kind == kind else AlertStreak(kind=kind, first_seen=ts))
        held = (streak.polls >= policy.confirm_polls
                and (ts - streak.first_seen).total_seconds() >= policy.confirm_s)
        if kind == "new" and hold and name.startswith(hold):          # a deploy's own noise: deferred
            pending[name] = streak
        elif not held and not (kind == "new" and alerts_at_once(by_name[name])):
            pending[name] = streak
        elif kind == "new":
            sent_new.append(by_name[name])
            announced[name] = now[name]
        else:
            sent_rec.append(name)
            if name in now:
                announced[name] = now[name]
            else:
                announced.pop(name, None)
    flaps = {n: [t for t in v if ts - t < FLAP_WINDOW] for n, v in state.flaps.items()}
    for name, s in state.pending.items():
        if s.kind == "new" and events.get(name) != "new" and not (hold and name.startswith(hold)):
            flaps.setdefault(name, []).append(ts)                          # cleared before it was confirmed
    flaps = {n: v for n, v in flaps.items() if v}
    noted = {n: t for n, t in state.flap_noted.items() if ts - t < FLAP_WINDOW}
    sent_names = {c.name for c in sent_new}
    flapping: list[str] = []
    for name in sorted(flaps):
        if (policy.flap_note_at and len(flaps[name]) >= policy.flap_note_at and name not in noted
                and name not in sent_names):
            flapping.append(f"flapping (not alerted): {name} failed and cleared {len(flaps[name])} times in the last "
                            "hour, each time inside the alert window")
            noted[name] = ts
    still = sorted(n for n, s in announced.items() if s == "fail" and n not in sent_names)
    text = _message(sent_new, sorted(sent_rec), now, still, flapping)
    kinds = tuple(k for k, on in (("new", sent_new), ("recovered", sent_rec), ("flapping", flapping)) if on)
    names = (*(c.name for c in sent_new), *sorted(sent_rec),
             *(n for n in sorted(flaps) if noted.get(n) == ts and n not in state.flap_noted))
    new_state = WatchState(ts=ts, statuses=now, announced=announced, pending=pending, flaps=flaps, flap_noted=noted)
    ended = tuple(sorted(n for n, s in told.items() if _alerting(n, s) and n not in now and n not in events))
    return AlertStep(text=text, state=new_state, kinds=kinds, checks=names, ended=ended,
                     reasons={c.name: c.reason for c in sent_new})


class HealthWatch:
    """Persisted alert state (state/health_last.json). `poll()` is called by the Telegram service; `policy` is the
    hysteresis (AlertPolicy.from_settings there; none, every change at once, for the check-level tests)."""

    def __init__(self, state_dir: str | Path, policy: AlertPolicy | None = None):
        self.path = Path(state_dir) / WATCH_FILE
        self.policy = policy or AlertPolicy()
        try:
            self.state = (load_record_json(WatchState, self.path.read_text(encoding="utf-8"), source=WATCH_FILE)
                          if self.path.exists() else WatchState())
        except (ValueError, OSError):
            self.state = WatchState()       # unreadable: start clean (current fails are announced once more)

    def step(self, report: HealthReport) -> AlertStep:
        """The message for this report and the state after it (alerts a deploy causes itself are held inside its
        window, goldbot/ops/deploy_window.py). Records nothing."""
        from goldbot.ops.deploy_window import held
        return step_alerts(self.state, report, self.policy, hold=held(self.path.parent, report.ts))

    def alert(self, report: HealthReport) -> str | None:
        """The text to send for this report (None: nothing to tell). Does not record anything."""
        return self.step(report).text

    def record(self, report: HealthReport, step: AlertStep | None = None) -> None:
        """Advance the state past this report; call after the alert was delivered so a failed send is retried."""
        self.state = (step or self.step(report)).state
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(self.state.model_dump_json(), encoding="utf-8")
        tmp.replace(self.path)

    def poll(self, report: HealthReport) -> str | None:
        step = self.step(report)
        self.record(report, step)
        return step.text

    def failing(self) -> set[str]:
        """The failures the owner was told about and not told recovered: the confirmed ones (the dead man's switch
        pings /fail for these only)."""
        return {n for n, s in self.state.announced.items() if s == "fail"}


# --------------------------------------------------------------------------------------------- CLI
def _load_report(path: str) -> HealthReport | None:
    p = Path(path)
    if not p.exists():
        return None
    try:
        return load_record_json(HealthReport, p.read_text(encoding="utf-8"), source="health report")
    except ValueError:
        return None


def main(argv: list[str], ctx: HealthContext | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m goldbot.ops.run health")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    ap.add_argument("--static", action="store_true", help="only checks that need no running service")
    ap.add_argument("--out", help="also write the JSON report to this file (UTF-8)")
    ap.add_argument("--baseline", help="a previous --out report: exit 1 only for fails not failing there")
    ap.add_argument("--state-dir", default="state")
    args = ap.parse_args(argv)
    ctx = ctx or HealthContext.from_runtime(args.state_dir)
    report = run_checks(ctx, static_only=args.static)
    print(report.model_dump_json(indent=1) if args.json else render(report))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(report.model_dump_json(indent=1), encoding="utf-8")
    baseline = _load_report(args.baseline) if args.baseline else None
    if args.baseline and baseline is not None and baseline.failing():
        print(f"baseline already failing (ignored for the exit code): {', '.join(sorted(baseline.failing()))}", file=sys.stderr)
    if baseline is not None and (worse := worsened(report, baseline)):
        print(f"worse than the baseline: {', '.join(worse)}", file=sys.stderr)
    return exit_code(report, baseline)
