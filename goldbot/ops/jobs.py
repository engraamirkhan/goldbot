"""The scheduler's jobs (design: Retraining and promotion, Bounded research loop, Execution costs).

* nightly_costs     per enabled account: spread table from its own ticks, slippage table from its own fills,
                    swap and commission as the terminal reports them (state/broker_terms_<account>.json, written by
                    the engine; settings commission and the swap prior while missing or older than
                    BROKER_TERMS_MAX_AGE_DAYS) -> state/costs_<account>.json (read by the engine every bar).
                    It also re-runs the account classifier: every night while the stored class is unknown (so a thin
                    first Friday does not block entries for a week), on Fridays only once a class is known (two
                    consecutive disagreements to change).
                    With at least `costs.spread_profile_min_days` recorded broker-tick days in the cost window
                    (tick_record) the table also carries their spread profile by UTC hour and session
                    (`recorded_spread_profile`, aggregates only, reported and not charged).
                    With `costs.publish_release` and a github-token it then publishes the canonical broker's table
                    (costs only) to release costs-v1 for research.yml (`publish_costs`).
                    Last, exploration arms (`exploration_learn`, research/exploration_data.py; H-61/H-62): the bar-
                    replayed net-R labels of resolved candidates, the arms' shares within each style (equal among
                    the enterable arms by default, Thompson only when research.exploration.allocator says so; floor
                    5%, cap 30%) -> aux.db exploration_broker_weights, and on Sundays, only while
                    research.exploration.meta_labeller is on (retired 2026-11-13), the H-62 style models whose retrain
                    is due (a failure is reported and never stops the cost table; stale weights read as equal shares).
                    Then the candidates' point-in-time feature snapshots (research/feature_snapshots.py), bounded.
* cost_refresh_check after each weekday nightly_costs (ADR 0084 point 6, quant MED-2 2026-12-02, ops/cost_refresh.py):
                    `cost_of_record.refresh_review` over the trailing 10 session days against the v3 table in force
                    (cells of 30+ fills over 5+ days), and v1's broker x session cells against what a screen charges
                    for them (`ArmCosts.charged_round_trip_usd`, trusted overshoot). Read-only; cell names, counts
                    and aggregate USD in the job record only (health costs:refresh_due, WARN-only).
* saturday_retrain  refresh bars from the data release (best effort), then per specialist: evaluate any challenger
                    that has a shadow record against the promotion gates (promote automatically when all pass),
                    and, only while research.specialist_retrain is on (retired 2026-11-13, ML review), retrain on the
                    rolling window. A family keeps at most one challenger in shadow; a new one
                    replaces it only after it is decided or has been in shadow for CHALLENGER_MAX_WEEKS.
* tournament        weekly after the retrain: the population round (fitness, retirement, promotion to live,
                    cloning, capital shares) -> state/agents.json for the dashboard's league table. Promotion to
                    live also needs CPCV/PBO evidence for the quarter, run on demand (research/cpcv_gate.py, M16).
* research_director weekly: scores every family's evidence (trial registry, shadow book,
                    population) and splits what is left of the quarter's trial budget after the pre-registered
                    queue's reservation (research.reserved_trials_quarter) -> state/research_plan.json
                    (research/director.py). It decides what to research, never what goes live: promotion stays with
                    the gates. Trials scored on the held-out year are never used as evidence.
* model_watch       daily: a new champion whose shadow returns trip the CUSUM alarm against its backtest within its
                    watch (two weeks or its first cusum.WATCH_MIN_TRADES trades, whichever is later, capped at
                    cusum.WATCH_MAX_WEEKS) is replaced by the previous champion (design: Retraining and promotion).
                    A watch whose trade count cannot reach the 5%-rate h reports `cannot_alarm` (job output,
                    state/model_watch.json, a health warning): such slow agents rely on drift_watch and the drawdown
                    halt. Also every self-retrain filter that may gate demo entries (owner 2026-11-25 "auto-rollback
                    on harm"; research/self_retrain.watch_served): demoted on forward harm read on its served
                    scores, model_watch.json `self_retrain`.
* recalibrate       weekly after the retrain (proposal P9): refits only the probability map of every champion and
                    challenger on its recent counterfactual shadow outcomes (every candidate, taken or not), shrunk
                    toward the current calibration and capped per run; a minor version in the model registry with
                    before/after ECE (also state/recalibration.jsonl). Promotes and retires nothing.
* drift_watch       daily (design: Drift and health): per champion, PSI of recent candidates' inputs against the
                    training distribution, ECE/Brier on the trailing taken shadow trades, a residual CUSUM, and the
                    30-day drawdown against backtest -> state/drift.json (size factors, halted agents, system halt).
                    Halts are sticky until the owner clears them (`run.py drift-review --clear`) or a new champion
                    version replaces the halted one. Entries only: exits are never affected.
* backup            daily: encrypted restic snapshot of the SQLite files (online backup API), state JSON, trial
                    registry, models and the brain's own Parquet to Oracle Object Storage, append only: retention
                    runs from the owner's Mac (scripts/backup_retention.sh) -> state/backup_last.json (health checks
                    backup_age, backup_prune).
* restore_drill     weekly: restores the latest snapshot to a temp dir and verifies it -> state/restore_drill_last.json.
* attribution       daily (BACKLOG 12, G12): deterministic attribution of the shadow book, engine fills and orders
                    against the canonical cost table -> state/attribution.json + attribution.md, which the improvement
                    agent and research analyst read (`read_attribution`). Reporting only: changes nothing.
* feed_reconcile    daily (D12): per account, the engine's tick-built 1m bars against the broker's own M1 for the last
                    day; divergence and unconfirmed spikes -> dq_events, broker M1 -> bars_1m_broker, report ->
                    state/reconcile_<account>.json (health check reconcile:<account>). Then re-pulls the broker M1's
                    holes over the last 7 days (crossfeed.BACKFILL_MAX; never graded). Skipped without a broker.
* broker_ledger     daily (finance audit GAP-07/GAP-08, RC-8/RC-9): per account, read-only, a balance snapshot (balance,
                    equity, margin, currency) and the deposits, withdrawals and adjustments in the broker's deal history,
                    the balance tied out against the deals, and goldbot's closed records and open trades reconciled
                    with the broker by position id -> aux.db (ops/ledger.py; health check reconcile:<account>).
                    Skipped without a broker.
* tick_record       daily (BACKLOG 79, goldbot/data/ticks.py): per account, the broker's ticks of every closed server
                    day not yet recorded (copy_ticks, read-only, paged; missed days back-filled) ->
                    state/ticks/<account>/<date>.parquet + index.json, older than ticks.retain_days pruned (health
                    check ticks:<account>). Research data for the H-A holiday diagnostic. Skipped without a broker.
* limits_job        daily before the risk-day roll (ADR 0031, goldbot/ops/limits_job.py): per demo account with the
                    owner's ceilings, the adaptive limits for the next risk day from its demo fills and the shadow book
                    since each strategy's freeze (core.db adaptive_state / adaptive_changes; health check
                    limits_controller:<account>); an FYI to the owner on every change. Places nothing.
* daily_review      daily at 06:15, after the nightly learner and before the 06:45 owner report
                    (goldbot/research/daily_review.py): the learning hosts' costs, fill rate, refusals, volume against
                    the plan, arm health (breached / ok only) and integrity for the opportunity day before the slot ->
                    state/aux/daily_review/<day>.json; retires an arm at its pre-registered H-61 stop, refits a
                    (broker, session) slippage cell after 200 fills (never cheaper within a day), a learning-ops issue on
                    an incident or two low-volume days and one comment on #34 (github-token from the keyring, else
                    state/aux/daily_review/outbox/). Changes no arm, threshold, prior, cap or the bandit.
* loop_check        daily at 07:05 (R140, goldbot/ops/checks/loop.py): the feedback-loop check (learner weights,
                    review files, weekly proposals read, trial-registry sync, errored jobs); when not ok, one comment a
                    day on the `ci-loop` issue (else state/aux/daily_review/outbox/). Reads only.
* findings_check    daily at 07:15 (owner 2026-11-20, goldbot/ops/findings.py): every config/findings.yaml row (owner,
                    due date, severity, a registered check) re-measured on the brain's data -> aux.db findings_history;
                    new, regressed, closed and past-due rows in one comment a day on the status issue (#34), plus one
                    Telegram line for critical/high events; without a token or on a failed post they stay pending.
                    Reads only.
* registry_outbox   daily at 10:20, after the Mac's registry publish (incident 2026-11-18, registry_sync.check_outbox):
                    reads the trial-registry release (read-only, the brain's github-token) and clears
                    state/registry_outbox/ once it holds every outbox row, so feedback_loop does not wait for the
                    weekly sync. No read while the outbox is empty; a failed read keeps it (health judges its age).
* weekly_review     Saturday after research_director (goldbot/research/weekly_review.py): per family net result
                    against its matched control (the strategy ranking's figures; no control reads "unpaired"), loss
                    attribution, cost drift against the cost of record, reads due at their registered size, MFE/MAE
                    exit diagnostics and the Monday roll-up's proposals -> a ranked list in aux.db review_actions (one
                    set a week) that the next research_director run consumes once; backlog suggestions to a GitHub
                    issue labelled `review`. Automatic: only a stop already registered (tighten only).
* arm_lifecycle     daily at 06:25 after the daily review (owner directive 2026-11-18, build 2;
                    goldbot/research/arm_lifecycle.py): per decided arm of the demo probe_only hosts, net GBP, fills,
                    mean R, the excess over its matched replay twin and the fill-replay gap -> aux.db
                    arm_lifecycle_reads (every decision journalled); RETIRE by a kill rule or the worse e-process (applied
                    through exploration_arm_status, the engines' retirement), else HOLD. Kill-only: never promotes or sizes.
                    A discovered learning arm's voids read the engines' journal and the bracket recomputed from the
                    minutes each engine stored (prereg-amendment-2026-11-18-discovered-arms.md 4, 5.1 (5), 2.2).
* twin_report       daily at 06:40 (autonomous cycle 2026-12-05; goldbot/research/twin_report.py): REPORT ONLY, K 0.
                    Per broker, each demo learning cohort arm (spec-retired, so arm_lifecycle never reads it) against
                    its random control's replay twin by the lifecycle's matching: matched and unmatched candidates, cell
                    excess R (cumulative and same-day twin), settled days only, day-clustered CI, ~money per R, flags
                    -> aux.db twin_report (evidence false; not the G3 read). Never decides, retires or freezes; also
                    counts lifecycle writes of the last 7 days.
* tva_scores        daily after feed_reconcile and nightly_costs (prereg-2026-10-28-tv-author-ideas.md section 6,
                    research/tv_ideas.py): the shadow score of the followed authors' live gold ideas from their
                    first-seen snapshot (state/tv_ideas.db read-only), direction read for both sides net of costs on
                    the canonical broker's own minutes -> aux.db tva_scores; counts and forward-read progress only.
                    No order, no RiskGate path, no arm. Every idea is `unlabelled` until an extractor is admitted.
* har_days          daily at 22:05 (N-3, prereg-2026-11-07-n3-har.md, research/har_abstention.py): the next trading
                    day's HAR range forecast from bars visible at the 22:00 UTC close, one frozen fit before the
                    holdout, low = bottom quintile of the trailing 250 forecasts -> aux.db har_days (first row kept).
                    The engine refuses learning entries on a low day and, once a row exists, on a day without one
                    (`engine/refusals_novel.py`); a stale or short input fails the job and writes nothing.
* monthly_review    daily, UTC (R142, ops/monthly_review.py): builds the calendar month before the slot on the 1st (or a
                    later tick within monthly_review.catch_up_days; a failed build is rebuilt every tick) and resends
                    any review whose message or issue has not gone out; a done month is a no-op. Per account (monthly report, net P&L tied out against the broker balances in aux.db:
                    an unreconciled difference above a small tolerance FLAGS, never passes), agent and hosting spend,
                    the quarter's trial budget used (K), and a reliability scorecard (scheduler_jobs, health_alerts) ->
                    aux.db monthly_reviews, one Telegram message, one GitHub issue labelled review-monthly (no login,
                    host or balance). Reads only: never a broker, an order, a halt or a setting.
* discovery_nightly daily at 01:00 (ADR 0090, research/autodisc/discovery.py), only with research.discovery.enabled
                    and bars_path: a bounded G2 search on 1h/4h/1d, explore window only, every spec power-gated (ADR
                    0085) before it counts in K, the night's planned K inside the quarter's trial budget, steered by
                    priors from demo labels and discovered arms' forward results; in a child at nice 15 under a memory
                    cap, killed at its budget. Survivors -> candidate arm rows (the registration hand-off); the run
                    record -> aux.db discovery_runs. No arm, no config, no order.
* self_retrain      weekly, Sunday 15:00 (owner 2026-11-24, research/self_retrain.py,
                    prereg-2026-11-24-self-retrain.md), while research.self_retrain.enabled: per broker and strategy arm,
                    the fixed meta-label filter retrained on every resolved gold candidate's replay label (taken or not)
                    with a strictly point-in-time snapshot; purged walk-forward; ACTIVE only if it beats no-model and the
                    random control out of sample net of costs (Holm across arms), else shadow; an active model whose
                    edge decays is demoted -> aux.db self_retrain_runs / self_retrain_models; one registry row per judged
                    (broker, arm), written before any status change (sr-v2).
                    Places nothing: the engine does not read these tables yet.
* monthly_walkforward monthly, the 1st at 04:30 UTC (ADR 0106 decision 7, research/monthly_walkforward.py): each
                    model_quality.monthly_trainers entry refits on data before 00:00 UTC that day and records its run
                    manifests (models/manifests/); a failed trainer or a manifest past the window fails the job after
                    every trainer ran. Never promotes, restores or changes a model's status.
"""
from __future__ import annotations

import functools
import hashlib
import itertools
import json
import logging
import pickle
import sqlite3
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any, Callable, cast

import numpy as np
import pandas as pd

from goldbot.agents.runner import AgentRunner
from goldbot.base import Record, load_record, write_atomic
from goldbot.config import Settings
from goldbot.data.account_bars import account_bars_1m
from goldbot.data.quarantine import QuarantineReadError
from goldbot.data.release import store_macro
from goldbot.data.store import Store
from goldbot.db.connection import Database
from goldbot.engine import cost_probe
from goldbot.engine.shadow import ShadowBook
from goldbot.execution.classifier import PersistentClassifier, classify
from goldbot.execution.costs import (
    BrokerTerms,
    CostTable,
    SpreadProfile,
    apply_probe_slippage,
    build_cost_table,
    probe_entry_fills,
    probe_slippage,
    publishable,
    spread_profile,
)
from goldbot.execution.market_watch import account_symbols
from goldbot.features.mtf import TF_LABEL, context_tfs
from goldbot.features.registry import versions_for
from goldbot.labels.triple_barrier import SwapSpec
from goldbot.ops.accounts import Account
from goldbot.ops.scheduler import Scheduler, schedule_of
from goldbot.research import cpcv_gate
from goldbot.research import run_manifest as rm
from goldbot.research.cusum import (
    WATCH_MAX_WEEKS,
    WATCH_MIN_TRADES,
    WATCH_WEEKS,
    calibrated_h,
    can_alarm,
    watch_trades,
)
from goldbot.research.director import (
    PLAN_FILE,
    RETIRED_EXPLORATION,
    AgentEvidence,
    ResearchPlan,
    ShadowEvidence,
    build_plan,
    holdout_window,
    later_preregistration,
    later_refusal,
    load_attribution,
    load_hypotheses,
    pending_preregistration,
    quarter_budget,
    reserved_trials,
    retired_quarter_trials,
    rule_preregistration,
)
from goldbot.research.drift import AgentHealth, assess, system_halt_reasons
from goldbot.research.exploration_data import (
    GOLD,
    REPLAY_V2,
    STALE_CELLS_TAG,
    CostOfDay,
    ReplayCosts,
    ReplayCostsV2,
    bar_implied_stop_legs,
    daily_costs_v2,
    entry_bar_missing,
    label_candidates,
    label_candidates_v2,
    label_excursions,
    learn,
    ledger_legs,
    read_obs,
    replay_costs_v2,
    stamp_brokers,
    synthetic_stop_fills,
    void_non_gold_labels,
)
from goldbot.research.model import DEFAULT_PARAMS, RecalibratedCalibrator, fit_recalibration
from goldbot.research.model_quality import (
    BASELINE_FAMILY,
    rows_key,
    seed_list,
    seed_stability,
    servable_reasons,
)
from goldbot.research.model_registry import ModelEntry, ModelRegistry
from goldbot.research.pipeline import (
    DEFAULT_FEATURE_NAMES,
    MACRO_FEATURE_NAMES,
    ResearchResult,
    build_decision_frame,
    evaluate,
    prepare,
    run_specialist,
)
from goldbot.research.population import Population
from goldbot.research.promotion import EVIDENCE_START_UTC, PerfStats, cusum_alarm, evaluate_promotion
from goldbot.research.registry import (
    TrialBudgetExceeded,
    TrialRegistry,
    config_hash,
    latest_evaluated,
    quarter_of,
)
from goldbot.research.registry_sync import read_rows
from goldbot.research.review_actions import ReviewAction
from goldbot.research.review_actions import consume as consume_review_actions
from goldbot.specialists import SPECIALISTS
from goldbot.specialists.base import Specialist

log = logging.getLogger("goldbot.jobs")

CHALLENGER_MAX_WEEKS = 8
CLASSIFIER_WEEKDAY = 4          # Friday's nightly run re-classifies a known class (design: weekly, nightly cost job)
CONTEXT_EXTRA_MONTHS = 2        # daily/4h/1h context needs history before the decision window starts
WATCH_GRACE = pd.Timedelta(days=1)   # the daily job evaluates a champion watch once more after it closes
MODEL_WATCH_FILE = "model_watch.json"   # the last run's per-agent watch status (health: ops/health.check_model_watch)
CANNOT_ALARM_NOTE = ("too few trades for a CUSUM alarm at the 5% false-alarm rate: this champion relies on drift_watch "
                     "(quarterly residual CUSUM, calibration, PSI) and the drawdown halt")
BROKER_TERMS_MAX_AGE_DAYS = 7     # older terminal readings are not trusted (the engine refreshes them every few hours)
PLAN_MAX_AGE_DAYS = 21          # an older research plan is stale evidence (`current_plan`: no reinstated family)


class JobContext(Record):
    settings: Settings
    store: Store
    state_dir: Path
    models: ModelRegistry
    trials: TrialRegistry
    accounts: list[Account]
    sync_bars: Callable[[Store], dict[str, int]] | None = None   # release -> store refresh before retraining
    sync_trials: Callable[[Path], int] | None = None            # union the trial registry with the release copy
    check_outbox: Callable[[Path], dict[str, Any]] | None = None  # clear the registry outbox the release holds (read-only)
    population: Population
    agent_runner: AgentRunner | None = None                      # None when no Anthropic API key is in the keyring
    fetch_calendar: Callable[[], str] | None = None              # Forex Factory weekly JSON (network, VPS only)
    upload_costs: Callable[[bytes], str] | None = None           # published cost table -> release costs-v1 (VPS only)
    broker_for: Callable[[Account], Any] | None = None           # read-only Broker per account (feed_reconcile, broker_ledger)
    get_secret: Callable[[str], str | None] | None = None        # backup credentials (default: goldbot.ops.accounts)
    clock: Callable[[], pd.Timestamp] | None = None              # tick_record's wall clock (default: now, UTC)
    sleep: Callable[[float], None] | None = None                 # tick_record's pause between pages (default: time.sleep)


# ---------------------------------------------------------------------------------------------- nightly costs
def nightly_costs(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    r = ctx.settings.research
    out: dict[str, Any] = {}
    for acc in ctx.accounts:
        ticks = ctx.store.read("ticks", source=acc.account_id, symbol=acc.symbol, start=slot - pd.Timedelta(days=r.cost_window_days))
        fills = ctx.store.read("fills", source=acc.account_id, symbol=acc.symbol, start=slot - pd.Timedelta(days=r.fills_window_days))
        terms, notes = _broker_terms(ctx, acc.account_id, slot)
        commission = ctx.settings.costs.commission_per_lot_side_usd.get(acc.broker, 0.0)
        measured = terms is not None and terms.commission_per_lot_round_trip_usd is not None
        if terms is not None and terms.commission_per_lot_round_trip_usd is not None:
            commission = terms.commission_per_lot_round_trip_usd / 2
        swap = terms.swap_spec(acc.server_tz, ctx.settings.costs.swap_triple_weekday) if terms is not None else None
        profile, profile_note = recorded_spread_profile(ctx.state_dir, acc.account_id, slot,
                                                        window_days=r.cost_window_days,
                                                        min_days=ctx.settings.costs.spread_profile_min_days)
        table = build_cost_table(acc.account_id, ticks, fills, commission_per_lot_side_usd=commission,
                                 slippage_prior_usd=ctx.settings.costs.slippage_prior_usd,
                                 min_fills=r.min_fills_for_slippage, now=slot, swap=swap, commission_measured=measured,
                                 notes=[*notes, profile_note], spread_profile=profile)
        if measured and terms is not None:
            table = table.model_copy(update={"commission_lots": terms.commission_lots})
        n_probe = 0
        try:     # scheduled-probe fills raise a session's slippage when proven above the prior; never in `fills` (K7)
            window_start = slot - pd.Timedelta(days=r.fills_window_days)
            try:
                held = _held_spans(ctx, acc, slot)
            except QuarantineReadError as exc:
                # backlog 158 / safety S-1: spans unknown. Hold nothing out: apply_probe_slippage only ever raises a
                # cell, so a possibly-void probe can only overstate the cost; dropping to the prior would lower it
                log.warning("quarantine spans of %s unreadable (%s): probes counted with none held out",
                            acc.account_id, type(exc.__cause__ or exc).__name__)
                held = []
                table = table.model_copy(update={"notes": [
                    *table.notes, "quarantine spans unreadable: scheduled probes counted with none held out"]})
            prows = probe_entry_fills(cost_probe_rows(ctx.state_dir, acc.account_id, window_start, slot, held=held))
            n_probe = len(prows)
            table = apply_probe_slippage(table, probe_slippage(prows, ctx.settings.costs.slippage_prior_usd), n_probe)
        except (sqlite3.Error, OSError, ValueError) as exc:     # unreadable aux.db: the prior stands
            log.warning("cost probes for %s unreadable (%s): slippage keeps the prior", acc.account_id, type(exc).__name__)
            table = table.model_copy(update={"notes": [*table.notes, "scheduled-probe fills unreadable: slippage keeps the prior"]})
        table.save(ctx.state_dir / f"costs_{acc.account_id}.json")
        row: dict[str, Any] = {"ticks": len(ticks), "fills": len(fills), "probe_fills": n_probe,
                               "round_trip_usd": {s: table.round_trip_usd_per_oz(s) for s in ("asia", "london", "newyork")},
                               "swap_measured": swap is not None, "commission_measured": measured,
                               "spread_profile_days": profile.days if profile is not None else 0}
        try:
            persistent = PersistentClassifier(ctx.state_dir / f"classifier_{acc.account_id}.json")
            if slot.dayofweek == CLASSIFIER_WEEKDAY or not persistent.is_known():
                c = classify(ticks, fills)
                row["account_class"] = persistent.update(c)
                row["classifier_reason"] = c.reason
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:   # a torn file: not the other accounts
            log.exception("classifier for %s failed", acc.account_id)
            row["classifier_error"] = f"{type(exc).__name__}: classifier file unreadable or invalid"
        out[acc.account_id] = row
    if ctx.upload_costs is not None:            # costs.publish_release and a github-token: research reads it
        out["publish"] = publish_costs(ctx.settings, ctx.accounts, ctx.state_dir, ctx.upload_costs, slot)
    try:          # exploration arms: never in the way of the cost table (a nightly slot of its own needs config)
        out["exploration"] = exploration_learn(ctx, slot)
    except Exception as exc:       # noqa: BLE001 - weights fall back to equal shares when stale
        log.exception("exploration learner failed")
        out["exploration"] = {"error": type(exc).__name__}
    try:          # research only, after the learner: never in the way of the cost table or the weights
        out["feature_snapshots"] = feature_snapshots(ctx, slot)
    except Exception as exc:       # noqa: BLE001 - the candidates are snapshotted another night
        log.exception("exploration feature snapshots failed")
        out["feature_snapshots"] = {"error": type(exc).__name__}
    if errors := nightly_errors(out):
        out["errors"] = errors
    return out


def nightly_errors(out: Mapping[str, Any]) -> list[str]:
    """The failures nightly_costs nests in its result, each "<path>: <reason>" (the reasons are exception type names or
    the job's own short tags): exploration.error, exploration.brokers.<b>.error, exploration.label_void.error,
    exploration.replay_v2.error, feature_snapshots.error and each account's classifier_error (its exception type
    only). Listed at the top level (`errors`) so feedback_loop's jobs line FAILs on them (code review of d8d1e14a: they
    were recorded as an ok run). The last two were added 2026-12-02 after none of them was set in the brain's journal
    over the 15 nights before (so they do not turn health red every night)."""
    found: list[str] = []
    exp = out.get("exploration")
    if isinstance(exp, Mapping):
        if exp.get("error"):
            found.append(f"exploration: {exp['error']}")
        brokers = exp.get("brokers")
        if isinstance(brokers, Mapping):
            found += [f"exploration.brokers.{b}: {o['error']}" for b, o in sorted(brokers.items())
                      if isinstance(o, Mapping) and o.get("error")]
        void = exp.get("label_void")
        if isinstance(void, Mapping) and void.get("error"):
            found.append(f"exploration.label_void: {void['error']}")
        r2 = exp.get("replay_v2")
        if isinstance(r2, Mapping) and r2.get("error"):
            found.append(f"exploration.replay_v2: {r2['error']}")
    snaps = out.get("feature_snapshots")
    if isinstance(snaps, Mapping) and snaps.get("error"):
        found.append(f"feature_snapshots: {snaps['error']}")
    found += [f"{acc}.classifier: {str(row['classifier_error']).split(':', 1)[0]}" for acc, row in sorted(out.items())
              if isinstance(row, Mapping) and row.get("classifier_error")]
    return found


def cost_refresh_check(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """ADR 0084 point 6: "any cell whose realised mean over a later 10-session-day window exceeds its charge forces
    `.N+1` (`cost_of_record.refresh_due`)" (goldbot/ops/cost_refresh.py). Read-only: writes nothing under config/ or
    state/; the result (cell names, counts, aggregate USD) lives in the job record only."""
    from goldbot.ops import cost_refresh
    costs = ctx.settings.costs
    bars = costs.refresh_bars_path or ctx.settings.research.discovery.bars_path
    return cost_refresh.run(ctx.accounts, ctx.state_dir, ctx.store, slot, bars_path=bars,
                            stale_quote_s=float(ctx.settings.risk.stale_tick_seconds))


def gold_symbols(accounts: Sequence[Any]) -> dict[str, str]:
    """Each account's gold store symbol: its traded symbol, under which its engine and the broker-M1 reconcile store
    its minutes (engine/books.py `store_symbol` of the primary book; Vantage: XAUUSD+). Never a default: the weekly
    audit read vantage under XAUUSD and excluded every vantage snapshot (label unlock 2026-11-25)."""
    return {str(acc.account_id): _gold_symbol(acc) for acc in accounts}


def _gold_symbol(acc: Any) -> str:
    """The account's traded gold symbol; an account record without one (test doubles, old records) reads the
    canonical XAUUSD, as before. A configured Account always carries its own (vantage: XAUUSD+)."""
    sym = getattr(acc, "symbol", None)
    return str(sym) if sym else "XAUUSD"


def feature_snapshots(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """The gold exploration candidates' point-in-time default-feature rows (research/feature_snapshots.py, ML review
    2026-11-13 improvement B), at most research.exploration.snapshot_max_decisions decision bars a night, newest first,
    and the last day's coverage (candidates, snapshots, with features). Off when research.exploration.feature_snapshots
    is false."""
    from goldbot.research import feature_snapshots as fs
    e = ctx.settings.research.exploration
    if not e.feature_snapshots:
        return {"enabled": False}
    # label unlock 2026-11-25: per-timeframe quotas (fs.TF_QUOTAS, the slowest first) under the settings cap, and a
    # wall-clock budget that never runs into the 00:45-04:05 UTC research window
    clock = getattr(ctx, "clock", None)
    deadline = fs.snapshot_deadline(clock() if clock is not None else pd.Timestamp.now(tz="UTC"))
    if deadline is None:
        return {"skipped": "inside the 00:45-04:05 UTC research window: the candidates are snapshotted another night"}
    db = Database.open(ctx.state_dir, "aux")
    rep = fs.snapshot_pending(db, ctx.store, broker_of={acc.account_id: acc.broker for acc in ctx.accounts},
                              symbol_of=gold_symbols(ctx.accounts), as_of=slot, max_decisions=e.snapshot_max_decisions,
                              quotas=fs.scaled_quotas(fs.TF_QUOTAS, e.snapshot_max_decisions), deadline=deadline,
                              clock=clock)      # the deadline is checked on the clock it was computed from
    rep["coverage_1d"] = fs.coverage(db, since=slot - pd.Timedelta(days=1))
    return rep


def cost_probe_rows(state_dir: Path, account_id: str, lo: pd.Timestamp, hi: pd.Timestamp,
                    held: Sequence[tuple[pd.Timestamp, pd.Timestamp, str]] = ()) -> list[Any]:
    """The account's probes sent in [lo, hi] that may feed its cost table: none void for the cost cells (aux.db
    evidence_exclusions, prereg Amendment 4: a scheduled probe entered inside a dq quarantine span), and, in memory
    only, no scheduled probe entered inside a `held` span (one whose engine restart is not recorded yet)."""
    from goldbot.research.evidence_exclusions import SCHEDULED_PURPOSE, excluded_ids
    rows = [p for p in cost_probe.probes(state_dir, account_id) if lo <= p.sent_utc <= hi]
    if not rows:
        return rows
    void = excluded_ids(Database.open(state_dir, "aux"), "cost_cells")
    return [p for p in rows if p.client_order_id not in void
            and not (p.purpose == SCHEDULED_PURPOSE and any(a <= p.sent_utc < b for a, b, _ in held))]


# ---------------------------------------------------------------------------------------------- exploration arms
EXPLORATION_LABEL_DAYS = 30      # candidates still unlabelled after this long are left (their bars are long gone)


def exploration_arms(ctx: JobContext, broker: str | None = None
                     ) -> tuple[dict[str, str], list[str], dict[str, float]]:
    """(strategy arm -> style, control arms, arm -> share ceiling) from each account's `exploration` block when it has
    one (read by attribute: accounts.yaml owns it), only `broker`'s accounts when given (the learner always gives it:
    one broker's arms never enter another's run); arms without a style are learnt from their candidates."""
    styles: dict[str, str] = {}
    controls: list[str] = []
    ceilings: dict[str, float] = {}
    for acc in ctx.accounts:
        if broker is not None and getattr(acc, "broker", None) != broker:
            continue
        arms = getattr(getattr(acc, "exploration", None), "arms", None) or {}
        items = arms.items() if isinstance(arms, dict) else ((getattr(a, "arm_id", None), a) for a in arms)
        for arm_id, a in items:
            if not arm_id:
                continue
            if getattr(a, "control_share", None) is not None or getattr(a, "is_control", False):
                controls.append(str(arm_id))
                continue
            if isinstance(style := getattr(a, "style", None), str):
                styles[str(arm_id)] = style
            if isinstance(cap := getattr(a, "max_share", None), (int, float)):
                ceilings[str(arm_id)] = float(cap)
    return styles, controls, ceilings


def broker_cost_table(accounts: list[Account], state_dir: Path, broker: str) -> tuple[CostTable, Account] | None:
    """The readable nightly cost table of an account on `broker` resting on the most fills (its accounts share one
    cost basis; the first in accounts.yaml order on a tie), with its account; None before one exists."""
    best: tuple[CostTable, Account] | None = None
    for acc in accounts:
        if acc.broker != broker:
            continue
        try:
            table = CostTable.load(state_dir / f"costs_{acc.account_id}.json")
        except ValueError:
            table = None
        if table is not None and (best is None or table.n_fills > best[0].n_fills):
            best = (table, acc)
    return best


def exploration_costs(ctx: JobContext, slot: pd.Timestamp, broker: str) -> ReplayCosts:
    """`broker`'s label replay cost model, point in time (ADR 0043 amendment, quant 2026-10-26: "costs are keyed by
    broker; never pooled across brokers"): its own measured table as built (slippage per leg from its market cells,
    its commission, its swap), else the conservative settings priors (the slippage prior, the dearest configured
    commission, the swap prior). Never another broker's measurements. A table resting on fewer than
    `research.min_fills_for_slippage` fills charges the slippage prior, whatever its cells say."""
    from goldbot.execution.costs import settings_swap
    prior_swap = settings_swap(ctx.settings)
    c = ctx.settings.costs
    found = broker_cost_table(ctx.accounts, ctx.state_dir, broker)
    if found is not None and found[0].built_utc <= slot:
        table, acc = found
        swap = table.swap_spec(acc.server_tz, prior_swap.triple_weekday)
        slips = [max(v.mean, 0.0) for k, v in table.slippage.items() if k.endswith(":market")]
        measured = table.n_fills >= ctx.settings.research.min_fills_for_slippage and slips
        costs = ReplayCosts(broker=broker, version=f"costs:{acc.account_id}:{table.built_utc:%Y%m%dT%H%M}",
                            effective_utc=table.built_utc,
                            slippage_usd=max(slips) if measured else max(table.slippage_prior_usd, c.slippage_prior_usd),
                            commission_rt_per_oz=2 * table.commission_per_lot_side_usd / 100.0,
                            swap=swap if swap is not None else prior_swap)
    else:
        costs = ReplayCosts(broker=broker, version=f"settings-priors:{broker}",
                            effective_utc=pd.Timestamp("2026-01-01", tz="UTC"), slippage_usd=c.slippage_prior_usd,
                            commission_rt_per_oz=2 * max(c.commission_per_lot_side_usd.values(), default=0.0) / 100.0,
                            swap=prior_swap)
    return _with_refit_cells(ctx.state_dir, broker, slot, costs)


def _with_refit_cells(state_dir: Path, broker: str, slot: pd.Timestamp, costs: ReplayCosts) -> ReplayCosts:
    """The daily review's refit slippage cells (research/daily_review.py), point in time: charged only when dearer
    than the slippage above, so a refit can raise a broker's replay cost and never lower it. A cell older than
    `daily_review.CELL_MAX_AGE` at `slot` (slot - through_ns) is stale but is still the broker's last measurement, so
    it keeps charging (quant #507: a host that stopped filling has not shown cheaper slippage; H-60 "never credited").
    When a stale cell is what sets the charge the version records `+cells-stale:<newest stale day>`
    (`exploration_data.cost_cells_stale`), so reads can tell a measured-fresh cost from a carried-forward one, and
    `effective_utc` moves to that cell's fitted time (provenance of the charge)."""
    from goldbot.research.daily_review import replay_cells
    cells = replay_cells(state_dir, broker, slot)
    if cells is None:
        return costs
    out = costs
    fresh, effective = cells.slippage_usd, cells.effective_utc
    if fresh is not None and effective is not None and fresh > costs.slippage_usd:
        out = out.model_copy(update={"slippage_usd": fresh, "version": f"{out.version}+cells:{cells.day}",
                                     "effective_utc": max(out.effective_utc, effective)})
    if (cells.stale_day is not None and cells.stale_slippage_usd is not None
            and cells.stale_effective_utc is not None and cells.stale_slippage_usd > out.slippage_usd):
        out = out.model_copy(update={"slippage_usd": cells.stale_slippage_usd,
                                     "version": f"{out.version}{STALE_CELLS_TAG}{cells.stale_day}",
                                     "effective_utc": max(out.effective_utc, cells.stale_effective_utc)})
    return out


def exploration_learn(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Nightly (inside nightly_costs; research/exploration_data.py), per BROKER (ADR 0043 amendment: evidence and
    costs are never pooled across brokers): key any unkeyed rows by their account's broker, replay-label the
    candidates whose label resolved (bar replay on each account's own 1m bid/ask bars, with its broker's own cost
    model), then each broker's arm shares (`learner_options`: equal among its own accounts' enterable arms within
    each style, or the H-61 bandit on its own evidence when research.exploration.allocator is thompson) -> aux.db
    exploration_broker_weights; on Sundays, only while research.exploration.meta_labeller is on (retired 2026-11-13),
    each broker's H-62 style models whose retrain is due (state/models/h62/<broker>/).

    EVAL-2 Lane 5A, before any read: every non-gold r1 label is voided (`void_non_gold_labels`; if that fails the r1
    labels are still written, but neither r2 nor the learner runs). After the r1 labels, replay r2
    (`label_candidates_v2`) on the same bars: each label costed from its broker's exploration ledger fills before its
    own session day (`ledger_legs` -> `bar_implied_stop_legs` -> `daily_costs_v2`, quant C1/C6), and the count of stops
    a bar gapped through that still filled at the level (quant vantage ruling 2026-11-09 (b)). r2 covers the
    candidates of the last EXPLORATION_LABEL_DAYS only. The learner still reads r1, by name: an arm's read moves to r2
    only under its own prereg (method section 5). An r2 failure never stops r1 or the learner."""
    db = Database.open(ctx.state_dir, "aux")
    stamped = stamp_brokers(db, {acc.account_id: acc.broker for acc in ctx.accounts})
    try:        # prereg Amendment 4, before any read (criterion v1)
        void, held = evidence_exclusions(ctx, db, slot)
    except Exception as exc:       # noqa: BLE001 - fail closed: no posterior on evidence not screened (weights age out)
        log.exception("evidence exclusions not computed: the exploration learner does not run tonight")
        return {"error": f"evidence_exclusions:{type(exc).__name__}"}
    voided_ok = True
    try:        # prereg-2026-11-09-eval2.md section 6.5, before any read
        label_void: dict[str, Any] = void_non_gold_labels(db, now=slot)
    except Exception as exc:       # noqa: BLE001 - r1 labels still written; no r2 and no learner on unscreened labels
        log.exception("non-gold labels not voided: r1 labels only tonight, no replay v2 and no learner")
        label_void, voided_ok = {"error": f"label_void:{type(exc).__name__}"}, False
    pending = read_obs(db)
    pending = pending[pending["label_sim_r"].isna()]
    pending_v2 = read_obs(db, replay_version=REPLAY_V2, instrument=GOLD)     # r2 is gold only
    pending_v2 = pending_v2[pending_v2["label_sim_r"].isna() & pending_v2["broker"].notna()]
    unkeyed = int(pending["broker"].isna().sum())
    if unkeyed:
        log.warning("%d exploration candidates have no broker (account not in accounts.yaml): never learnt", unkeyed)
    pending = pending[pending["broker"].notna()]
    labelled: dict[str, int] = {}
    labelled_v2: dict[str, int] = {}
    no_entry_bar: dict[str, dict[str, int]] = {"r1": {}, "r2": {}}
    gold_ids = set(read_obs(db, instrument=GOLD)["candidate_id"])     # the only rows r1 replays
    synthetic: dict[str, int] = {}
    excursions: dict[str, dict[str, Any]] = {}      # MFE / MAE written per account (aux 55)
    costs: dict[str, ReplayCosts] = {}
    of_day: dict[str, CostOfDay] = {}
    tonight: dict[str, ReplayCostsV2] = {}
    both = pd.concat([pending[["account_id", "broker", "decision_utc"]],
                      pending_v2[["account_id", "broker", "decision_utc"]]], ignore_index=True)
    # one bar window for r1, r2 and the bar-implied stop legs (C6): the labeller's whole window
    start = slot - pd.Timedelta(days=EXPLORATION_LABEL_DAYS)
    keys = sorted({(str(a), str(b)) for a, b in zip(both["account_id"], both["broker"], strict=True)})
    broker_of = {acc.account_id: acc.broker for acc in ctx.accounts}
    symbol_of = gold_symbols(ctx.accounts)
    r2_error: str | None = None if voided_ok else "label_void failed"
    legs, leg_excluded = pd.DataFrame(), dict[str, int]()
    if voided_ok:
        try:    # r2 is research only: its failure never stops the r1 labels or the learner
            legs, leg_excluded = ledger_legs(db, broker_of=broker_of, as_of=slot)
        except Exception as exc:   # noqa: BLE001 - logged and reported; r1 carries on
            log.exception("exploration ledger legs unreadable: no replay v2 tonight")
            r2_error = f"ledger_legs:{type(exc).__name__}"
    bars_of: dict[str, pd.DataFrame] = {}

    def bars_for(account: str, broker: str) -> pd.DataFrame:
        if account not in bars_of:
            # the account's own broker minutes, point in time (data/account_bars.py; never `bars_1m` alone: on the
            # brain it holds only the reference feed, and 0 of 349 candidates were labelled until 2026-10-27)
            bars_of[account] = account_bars_1m(ctx.store, account_id=account, broker=broker,
                                               symbol=symbol_of.get(account, "XAUUSD"), start=start, end=slot,
                                               as_of=slot)
        return bars_of[account]
    stop_no_bar = 0
    if r2_error is None and not legs.empty:
        try:
            for account in sorted(set(legs.loc[legs["leg"] == "stop", "account_id"].astype(str))):
                bars_for(account, broker_of[account])
            legs, stop_no_bar = bar_implied_stop_legs(legs, bars_of)
        except Exception as exc:   # noqa: BLE001 - no r2 tonight; r1 carries on
            log.exception("bar-implied stop legs failed: no replay v2 tonight")
            r2_error = f"stop_legs:{type(exc).__name__}"
    no_bars: list[str] = []
    for account, broker in keys:
        if broker not in costs:
            costs[broker] = exploration_costs(ctx, slot, broker)
            if r2_error is None:
                try:
                    min_fills = ctx.settings.research.min_fills_for_slippage
                    of_day[broker] = daily_costs_v2(costs[broker], legs, min_fills=min_fills)
                    tonight[broker] = replay_costs_v2(costs[broker], legs, before=slot, min_fills=min_fills)
                except Exception as exc:   # noqa: BLE001 - no r2 for this broker tonight; r1 carries on
                    log.exception("replay v2 cost model failed for broker %s", broker)
                    r2_error = f"{broker}:{type(exc).__name__}"
        bars = bars_for(account, broker)
        if bars.empty:
            no_bars.append(account)
            log.warning("no 1m bars for %s (%s) in bars_1m_live / bars_1m_broker / bars_1m: its exploration "
                        "candidates are not labelled tonight", account, broker)
        # quant re-check N4: candidates left unresolved because their entry minute has no bar (r1 and r2)
        no_entry_bar["r1"][account] = entry_bar_missing(bars, pending[(pending["account_id"] == account)
                                                                     & pending["candidate_id"].isin(gold_ids)])
        if broker in of_day:
            no_entry_bar["r2"][account] = entry_bar_missing(bars, pending_v2[pending_v2["account_id"] == account])
        n = label_candidates(db, bars, costs[broker], cutoff=slot, account_id=account,
                             symbol=symbol_of.get(account, "XAUUSD")) if not bars.empty else 0
        labelled[account] = labelled.get(account, 0) + n
        if not bars.empty and broker in of_day:
            try:
                n2 = label_candidates_v2(db, bars, of_day[broker], broker=broker, cutoff=slot, account_id=account,
                                         symbol=symbol_of.get(account, "XAUUSD"))
                labelled_v2[account] = labelled_v2.get(account, 0) + n2
                # MFE / MAE along each r2 label's path (aux 55; learning lane 1), taken and skipped alike; a failure
                # is the account's own entry, never an r2 error
                try:
                    excursions[account] = label_excursions(db, bars, broker=broker, cutoff=slot, account_id=account)
                except Exception as exc:   # noqa: BLE001 - the labels stand; the excursions wait for the next night
                    log.exception("excursions failed for %s", account)
                    excursions[account] = {"error": type(exc).__name__}
                mine = legs[legs["account_id"] == account] if not legs.empty else legs
                synthetic[account] = synthetic_stop_fills(mine, bars)       # within tonight's bar window
            except Exception as exc:   # noqa: BLE001 - one account's r2 never stops r1 or another account
                log.exception("replay v2 failed for %s", account)
                r2_error = f"{account}:{type(exc).__name__}"
    replay_v2 = {"labelled": labelled_v2, "cost_model": {b: m.version for b, m in tonight.items()},
                 "legs": {b: dict(m.fills) for b, m in tonight.items()},
                 "entry_at_quote_share": {b: m.entry_at_quote_share for b, m in tonight.items()},
                 "legs_excluded": {**leg_excluded, "stop_no_bar": stop_no_bar},
                 "synthetic_stop_fills": synthetic, "excursions": excursions, "error": r2_error}
    out: dict[str, Any] = {}
    if voided_ok:
        seen = read_obs(db)["broker"].dropna()
        # ADR 0116 (code review LOW-1 on 023727d2): the self-retrain run's brokers, those with rows or arms
        brokers = sorted(({str(b) for b in seen} | {acc.broker for acc in ctx.accounts if acc.exploration.arms})
                         & set(learning_brokers(ctx)))
        for broker in brokers:
            styles, controls, ceilings = exploration_arms(ctx, broker)
            try:                       # one broker's failure never skips another's run
                out[broker] = learn(db, broker=broker, as_of=slot, arms=styles, controls=controls,
                                    ceilings=ceilings, seed=int(slot.value % (2**32)),
                                    models_dir=ctx.state_dir / "models", held_out=held,
                                    **learner_options(ctx.settings, slot))
            except Exception as exc:   # noqa: BLE001 - its weights age into equal shares; the others still learn
                log.exception("exploration learner failed for broker %s", broker)
                out[broker] = {"error": type(exc).__name__}
    return {"labelled": labelled, "no_bars": no_bars, "cost_model": {b: m.version for b, m in costs.items()},
            "stamped": stamped,
            "unkeyed": unkeyed, "evidence_exclusions": void, "brokers": out, "label_void": label_void,
            "replay_v2": replay_v2, "no_entry_bar": no_entry_bar}


def learning_brokers(ctx: JobContext) -> list[str]:
    """The brokers that learn (ADR 0116): those of the enabled accounts (`ctx.accounts` is `enabled_accounts()`)
    with exploration on, minus research.self_retrain.retired_brokers. Rows in exploration_obs alone never make one:
    the nightly learner and the weekly self-retrain read the same list."""
    retired = set(ctx.settings.research.self_retrain.retired_brokers)
    return sorted({acc.broker for acc in ctx.accounts if acc.exploration.enabled} - retired)


def unread_prenamed(ctx: JobContext, db: Database, broker: str, prenamed: Collection[str]) -> list[str]:
    """F4 (prereg-2026-11-24-self-retrain.md section 3, amendment 2026-11-30): the pre-named arms registered on a
    broker whose read failed, which enter the run's Holm family at p = 1: those configured on its accounts
    (accounts.yaml exploration arms) and those with rows of the broker in exploration_obs. Either read failing: every
    pre-named arm (the larger m, never a smaller one)."""
    try:
        mine = {str(getattr(a, "arm_id", a)) for acc in ctx.accounts if acc.broker == broker
                for a in (getattr(acc.exploration, "arms", None) or ())}
        with db.connection() as conn:
            mine |= {str(a) for (a,) in conn.execute("SELECT DISTINCT arm_id FROM exploration_obs WHERE broker = ?",
                                                    (broker,))}
    except Exception as exc:  # noqa: BLE001 - the conservative family: every pre-named arm at p = 1
        log.warning("self-retrain: arms of %s unreadable (%s): every pre-named arm enters Holm at p = 1", broker,
                    type(exc).__name__)
        return sorted(prenamed)
    return sorted(mine & set(prenamed))


def learner_options(settings: Settings, slot: pd.Timestamp) -> dict[str, Any]:
    """The learner's switches from settings research.exploration (ML review 2026-11-13): the allocator (`equal` by
    default, the H-61 bandit only when `thompson`), and the H-62 Sunday retrain only while `meta_labeller` is on
    ("Retire the meta-labeller. Keep the candidate log and propensities")."""
    e = settings.research.exploration
    return {"allocator": e.allocator, "retrain": bool(e.meta_labeller and slot.dayofweek == 6)}


def evidence_exclusions(ctx: JobContext, db: Database, slot: pd.Timestamp, *, brokers: Collection[str] | None = None
                        ) -> tuple[dict[str, Any], frozenset[str]]:
    """Criterion v1 (research/evidence_exclusions.py) before the learner reads: the exclusions of every span whose
    engine restart (R) is recorded are written (append-only, idempotent); a span with no recorded R writes nothing
    (over-voiding cannot be undone) and its decisions from the span's start are returned to be held out in memory.
    `brokers`: only these brokers' accounts are screened (the self-retrain run's list: an account it does not read is
    never read here either, ADR 0116)."""
    from goldbot.research import evidence_exclusions as ev
    inserted, held, open_ = 0, set[str](), list[str]()
    accs = [acc for acc in ctx.accounts if brokers is None or acc.broker in brokers]
    for symbol in sorted({_gold_symbol(acc) for acc in accs}):
        hosts = {acc.account_id: acc.broker for acc in accs if _gold_symbol(acc) == symbol}
        found = ev.screen(db, ctx.store, hosts=hosts, symbol=symbol, now=slot)
        inserted += ev.record(db, found.exclusions)
        held |= found.held_out
        open_ += found.unresolved
    if open_:
        log.warning("quarantine span with no recorded engine restart on %s: decisions held out of learning, not "
                    "voided (run scripts/evidence_exclusions.py)", ", ".join(sorted(open_)))
    return {"inserted": inserted, "held_out": len(held), "unresolved": sorted(open_)}, frozenset(held)


def _held_spans(ctx: JobContext, acc: Account, slot: pd.Timestamp) -> list[tuple[pd.Timestamp, pd.Timestamp, str]]:
    """The account's quarantine spans with no recorded engine restart (its scheduled probes inside them are held out
    of the cost table in memory)."""
    from goldbot.research import evidence_exclusions as ev
    spans = ev.spans_of(ctx.store, {acc.account_id: acc.broker}, symbol=acc.symbol, now=slot).get(acc.account_id, [])
    rel = ev.reloads(Database.open(ctx.state_dir, "aux")) if spans else {}
    return [s for s in spans if (acc.account_id, s[2]) not in rel]


COSTS_PUBLISHED_FILE = "costs_published.json"    # state: when the table last reached release costs-v1 (health reads it)


def publish_costs(settings: Settings, accounts: list[Account], state_dir: Path, upload: Callable[[bytes], str],
                  now: pd.Timestamp) -> dict[str, Any]:
    """Upload the canonical broker's cost table to release costs-v1 (asset costs_measured.json) for research.yml.
    Costs only (`PublishedCostTable`: no account id, login, balance or equity). Refused while swap or the spread is
    unmeasured (`publishable`); without enough fills the slippage is published as the prior and labelled so
    (costs-binding-2026-10-18.md K3), never as a measurement. An upload failure is recorded, never raised (the cost
    table itself is already saved). state/costs_published.json keeps the last success and the last attempt for the
    health check."""
    path = state_dir / COSTS_PUBLISHED_FILE
    try:
        rec: dict[str, Any] = json.loads(path.read_text()) if path.exists() else {}
    except (ValueError, OSError):
        rec = {}
    found = canonical_cost_table(settings, accounts, state_dir)
    if found is None:
        pub, reason = None, "no cost table on the canonical-cost broker yet"
    else:
        pub, reason = publishable(found[0], found[1].broker)
    result: dict[str, Any] = {"published": False, "reason": reason}
    if pub is not None:
        try:
            url = upload(pub.model_dump_json(indent=1).encode())
            result = {"published": True, "reason": "ok", "measured_at": pub.measured_at.isoformat(), "url": url}
            rec.update(published_utc=now.isoformat(), measured_at=pub.measured_at.isoformat())
        except Exception as exc:                # network or GitHub error: keep the cost job green, report it
            log.warning("cost table upload failed: %s", exc)
            result = {"published": False, "reason": f"upload failed: {type(exc).__name__}: {exc}"[:300]}
    rec.update(last_attempt_utc=now.isoformat(), last_result=result["reason"])
    write_atomic(path, json.dumps(rec), durable=False)
    return result


def recorded_spread_profile(state_dir: Path, account_id: str, slot: pd.Timestamp, *, window_days: int,
                            min_days: int) -> tuple[SpreadProfile | None, str]:
    """The spread profile of the broker ticks `tick_record` recorded (state/ticks/<account>/, read with
    `ticks.load_day`, sha256 checked) for the closed server dates of the last `window_days` days (the slot's own date is
    partial and never counted), and a note; None below
    `min_days` usable days (costs-binding-2026-10-18.md section 1.4 step 4: read only after >= 10 trading days, so the
    medians are not one quiet week's). A day that cannot be read or fails its digest is skipped and counted, never
    used. Only the aggregate leaves this function."""
    from goldbot.data.ticks import load_day, recorded_days
    first = (slot - pd.Timedelta(days=window_days)).date()
    try:
        days = [d for d in recorded_days(account_id, state_dir=state_dir) if first <= d < slot.date()]   # today: partial
    except (ValueError, OSError) as exc:                 # no such label, or an unreadable index: no profile
        return None, f"spread profile: tick record index unreadable ({type(exc).__name__})"
    skipped: list[str] = []

    def frames() -> Any:
        for d in days:
            try:
                yield load_day(account_id, d, state_dir=state_dir)
            except (ValueError, OSError, KeyError) as exc:   # digest mismatch, torn, missing file or column
                skipped.append(d.isoformat())
                log.warning("tick record %s %s not used for the spread profile: %s", account_id, d, exc)
    prof = spread_profile(frames(), first_day=days[0], last_day=days[-1]) if days else None
    used = prof.days if prof is not None else 0
    tail = f", {len(skipped)} skipped (unreadable or digest mismatch)" if skipped else ""
    if prof is None or used < min_days:
        return None, f"spread profile: {used} recorded days in {window_days} d{tail}, fewer than {min_days}: not built"
    kept = [d for d in days if d.isoformat() not in skipped]
    prof = prof.model_copy(update={"days_skipped": len(skipped), "first_day": kept[0], "last_day": kept[-1]})
    return prof, f"spread profile: {used} recorded days {kept[0]}..{kept[-1]}{tail}"


def _broker_terms(ctx: JobContext, account_id: str, slot: pd.Timestamp) -> tuple[BrokerTerms | None, list[str]]:
    """The engine's latest terminal reading of swap and commission, if fresh; else None and the reason."""
    path = ctx.state_dir / f"broker_terms_{account_id}.json"
    try:
        terms = BrokerTerms.load(path)
    except ValueError as exc:
        log.warning("%s unreadable, using the settings costs: %s", path.name, exc)
        return None, [f"broker terms unreadable ({exc}): settings commission and swap prior"]
    if terms is None:
        return None, ["no broker terms from the terminal yet: settings commission and swap prior"]
    age = slot - terms.measured_utc
    if age > pd.Timedelta(days=BROKER_TERMS_MAX_AGE_DAYS):
        log.warning("%s is %s old, using the settings costs", path.name, age)
        return None, [f"broker terms stale (measured {terms.measured_utc:%Y-%m-%d %H:%M}): settings commission and swap prior"]
    return terms, [f"broker terms measured {terms.measured_utc:%Y-%m-%d %H:%M}: " + "; ".join(terms.notes)]


# ---------------------------------------------------------------------------------------------- retrain
def _bars(ctx: JobContext, tf: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    return ctx.store.read(f"bars_{tf}", start=start, end=end).drop(columns=["source", "symbol", "year", "month"], errors="ignore")


def live_extra_cost_usd(ctx: JobContext) -> float:
    """Round-trip cost per oz the canonical-cost broker charges beyond the quoted spread, from its nightly cost table:
    entry and exit slippage (the measured mean, or the conservative prior until enough fills exist) plus commission
    both sides. Before the first table exists: the configured slippage prior plus commission (never 0, so research and
    retraining are always charged more than the spread)."""
    from goldbot.execution.costs import settings_extra_cost_usd
    found = canonical_cost_table(ctx.settings, ctx.accounts, ctx.state_dir)
    return found[0].extra_cost_usd() if found is not None else settings_extra_cost_usd(ctx.settings)


def canonical_cost_table(settings: Settings, accounts: list[Account], state_dir: Path) -> tuple[CostTable, Account] | None:
    """The first readable nightly cost table of an account on the canonical-cost broker (design: IC Markets' tables
    are the canonical ones for backtests), with its account; None before one exists."""
    canonical = {b for b, cfg in settings.brokers.items() if cfg.canonical_costs}
    for acc in accounts:
        if acc.broker not in canonical:
            continue
        try:
            table = CostTable.load(state_dir / f"costs_{acc.account_id}.json")
        except ValueError:
            table = None
        if table is not None:
            return table, acc
    return None


def live_swap(ctx: JobContext) -> SwapSpec:
    """Swap the canonical-cost broker charges, from its nightly cost table when the table carries the terminal's swap
    rates; otherwise the settings prior (`costs.swap_*`)."""
    from goldbot.execution.costs import settings_swap
    prior = settings_swap(ctx.settings)
    found = canonical_cost_table(ctx.settings, ctx.accounts, ctx.state_dir)
    spec = found[0].swap_spec(found[1].server_tz, prior.triple_weekday) if found is not None else None
    return spec if spec is not None else prior


def live_cost_source(ctx: JobContext) -> str:
    """Where `live_extra_cost_usd` and `live_swap` come from, in the words research_pass.py records
    (`costs.research_costs`): the canonical broker's nightly cost table, or PRIORS ONLY before one exists. Recorded on
    every walk-forward row as `cost_source`, which `TrialRegistry.passed_gates` requires."""
    from goldbot.execution.costs import research_costs
    found = canonical_cost_table(ctx.settings, ctx.accounts, ctx.state_dir)
    return research_costs(ctx.settings, found[0] if found is not None else None)[2]


def _wf_inputs(ctx: JobContext, spec: Specialist, end: pd.Timestamp,
               months: int) -> tuple[pd.DataFrame, dict[str, pd.DataFrame], float] | None:
    """The decision bars, their context bars and the window's length in years, or None when the store has no bars."""
    start = end - pd.DateOffset(months=months)
    dec = _bars(ctx, spec.timeframe, start, end)
    if dec.empty:
        return None
    ctx_start = start - pd.DateOffset(months=CONTEXT_EXTRA_MONTHS)
    context = {TF_LABEL[tf]: _bars(ctx, tf, ctx_start, end) for tf in context_tfs(spec.timeframe)}
    years = max((pd.to_datetime(dec["ts_utc"].iloc[-1]) - pd.to_datetime(dec["ts_utc"].iloc[0])).days / 365.25, 1e-9)
    return dec, context, years


def _wf_metrics(ctx: JobContext, res: ResearchResult, years: float) -> ResearchResult:
    res.metrics["cost_source"] = live_cost_source(ctx)        # with the swap in metrics: the row's cost treatment
    if res.n_candidates:
        res.metrics["trades_per_year"] = res.n_candidates / years
    return res


def _walk_forward(ctx: JobContext, spec: Specialist, end: pd.Timestamp, months: int, n_trials: int = 1,
                  holdout: tuple[pd.Timestamp, pd.Timestamp] | None = None) -> ResearchResult | None:
    """Walk-forward on the store. Research trials pass the settings' holdout window (never seen); the Saturday retrain
    passes none, because a model that will trade must learn from the latest data."""
    got = _wf_inputs(ctx, spec, end, months)
    if got is None:
        return None
    dec, context, years = got
    # learn against what the broker actually charges: the live cost table's slippage and commission
    res = run_specialist(spec, dec, context=context, n_trials=n_trials, extra_cost_usd=live_extra_cost_usd(ctx),
                         holdout=holdout, swap=live_swap(ctx))
    return _wf_metrics(ctx, res, years)


def _walk_forward_seeds(ctx: JobContext, spec: Specialist, end: pd.Timestamp, months: int,
                        seeds: Sequence[int]) -> tuple[list[ResearchResult], pd.DataFrame,
                                                       dict[str, pd.DataFrame]] | None:
    """The Saturday retrain's walk-forward, once per seed (LightGBM `random_state`; bagging and feature fraction
    draw from it) on one set of features and labels: the results in `seeds` order, the decision bars and the context
    bars read.
    model_quality (quant Q1): "Every seed fitted is recorded, and `seed_stability` covers all of them"."""
    got = _wf_inputs(ctx, spec, end, months)
    if got is None:
        return None
    dec, context, years = got
    extra = live_extra_cost_usd(ctx)
    prep = prepare(spec, dec, context, extra_cost_usd=extra, swap=live_swap(ctx))
    return [_wf_metrics(ctx, evaluate(prep, extra_cost_usd=extra, model_params={"random_state": int(s)}), years)
            for s in seeds], dec, context


def backtest_stats(res: ResearchResult) -> PerfStats | None:
    s = res.metrics.get("model_filtered") or {}
    if not s.get("n"):
        return None
    tpy = float(res.metrics.get("trades_per_year", 0.0)) * s["n"] / max(res.metrics.get("all_candidates", {}).get("n", s["n"]), 1)
    return PerfStats(n_trades=int(s["n"]), sharpe_ann=float(s["sharpe_ann"]), hit_rate=float(s["hit_rate"]),
                     max_dd=float(s["max_dd"]), trades_per_week=tpy / 52.0, mean_ret=s.get("mean_ret"), std_ret=s.get("std_ret"))


def shadow_stats(ctx: JobContext, entry: ModelEntry) -> PerfStats | None:
    """Shadow record written by the engine's shadow book (state/shadow_<version>.json), if any yet."""
    f = ctx.state_dir / f"shadow_{entry.version}.json"
    return load_record(PerfStats, json.loads(f.read_text()), source="shadow_<version>.json") if f.exists() else None


def _backtest_stats(entry: ModelEntry) -> PerfStats | None:
    """The backtest a model was registered with (models/registry.json), None when it has none."""
    return load_record(PerfStats, entry.backtest, source="models/registry.json:backtest") if entry.backtest else None


# Trading-safety LOW-4 (review 2026-12-16): a new champion is only safe with its CUSUM rollback (model_watch) running;
# the focus ruling 2026-12-15 unscheduled model_watch, so a challenger passing every gate waits as a challenger
PROMOTION_WATCH = "model_watch"
PROMOTION_SKIPPED = "no model_watch scheduled (focus 2026-12-15)"


def _decide_challengers(ctx: JobContext, agent_id: str, slot: pd.Timestamp) -> list[dict[str, Any]]:
    """Each challenger of the agent: promoted when every gate passes and model_watch is scheduled (else
    `promotion_skipped`), retired when final and failed, expired after CHALLENGER_MAX_WEEKS, else waiting."""
    out: list[dict[str, Any]] = []
    champion = ctx.models.champion(agent_id)
    champ_shadow = shadow_stats(ctx, champion) if champion else None
    champ_turnover = champ_shadow or (_backtest_stats(champion) if champion else None)
    for ch in ctx.models.by_agent(agent_id, "challenger"):
        bt = _backtest_stats(ch)
        sh = shadow_stats(ctx, ch)
        if bt is not None and sh is not None:
            d = evaluate_promotion(bt, sh, champ_turnover)
            refused = ctx.models.serving_refusal(ch) if d.promote else None
            if refused is not None:      # PR #494 safety MEDIUM-3: never promote what the engine will not load
                log.error("challenger %s passed the gates but the serving rule refuses it: %s", ch.version, refused)
                out.append({"version": ch.version, "action": "promotion_refused", "refused": refused})
                continue
            if d.promote and PROMOTION_WATCH not in JOBS:
                if slot - ch.created_utc > pd.Timedelta(weeks=CHALLENGER_MAX_WEEKS):   # skipped still expires
                    ctx.models.retire(ch.version, f"no decision after {CHALLENGER_MAX_WEEKS} weeks in shadow")
                    out.append({"version": ch.version, "action": "expired"})
                else:
                    out.append({"version": ch.version, "action": "promotion_skipped", "reason": PROMOTION_SKIPPED})
                continue
            if d.promote:
                ctx.models.promote(ch.version, now=slot, note="all promotion gates passed")
                out.append({"version": ch.version, "action": "promoted"})
                continue
            if d.ready:
                ctx.models.retire(ch.version, "failed promotion gates: " + ", ".join(d.failed))
                out.append({"version": ch.version, "action": "retired", "failed": d.failed})
                continue
        if slot - ch.created_utc > pd.Timedelta(weeks=CHALLENGER_MAX_WEEKS):
            ctx.models.retire(ch.version, f"no decision after {CHALLENGER_MAX_WEEKS} weeks in shadow")
            out.append({"version": ch.version, "action": "expired"})
        else:
            out.append({"version": ch.version, "action": "waiting", "shadow_trades": sh.n_trades if sh else 0,
                        "shadow_clusters": sh.n_clusters if sh else 0})
    return out


RETRAIN_RETIRED = ("skipped: specialist retrain retired (ML review 2026-11-13: shadow AUC 0.44 on 145 trades, Brier "
                   "worse than the base rate, 0 live agents; settings research.specialist_retrain)")


def saturday_retrain(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Bar sync, founders, the challengers in shadow judged (`_decide_challengers`), then a new walk-forward
    challenger per agent only while settings research.specialist_retrain is on (retired 2026-11-13: "Retire the
    models and their weekly retrain. R-07 already applies; keep the code"). Each refit fits seed_list(key) seeds and
    records its run manifest before it is registered (`_register_retrain`, ADR 0109). Recalibration, drift and decay
    watchers are separate jobs and keep running."""
    out: dict[str, Any] = {}
    if ctx.sync_bars is not None:
        try:
            out["bars_synced"] = ctx.sync_bars(ctx.store)
        except Exception as exc:   # network trouble must not stop the retrain on what we already have
            log.warning("bar sync failed, retraining on the store as is: %s", exc)
            out["bars_synced"] = f"failed: {exc}"
    ctx.population.ensure_founders(slot)
    for m in sorted(ctx.population.active("live", "shadow"), key=lambda m: m.agent_id):
        agent: dict[str, Any] = {"challengers": _decide_challengers(ctx, m.agent_id, slot)}
        if not ctx.settings.research.specialist_retrain:
            agent["retrain"] = RETRAIN_RETIRED
            out[m.agent_id] = agent
            continue
        if ctx.models.by_agent(m.agent_id, "challenger"):
            agent["retrain"] = "skipped: a challenger is still in shadow"
            out[m.agent_id] = agent
            continue
        spec = m.specialist()
        if getattr(spec, "barriers_on_1m", False):    # labelled on 1m barriers: a frozen rule agent, never retrained
            agent["retrain"] = "skipped: a frozen rule agent labelled on 1m barriers (scored by its rule, ADR 0038)"
            out[m.agent_id] = agent
            continue
        if spec.timeframe not in ctx.settings.walkforward:   # settings.walkforward: 15m, 1h, 4h (1d research-only)
            agent["retrain"] = f"skipped: no walk-forward window configured for {spec.timeframe}"
            out[m.agent_id] = agent
            continue
        wf = ctx.settings.walkforward[spec.timeframe]
        # rolling train window plus enough test history for out-of-fold backtest stats
        months = wf.train_months + 4 * wf.test_months
        key = f"saturday_retrain|{m.agent_id}|{slot.isoformat()}"
        fit = _walk_forward_seeds(ctx, spec, slot, months, seed_list(key))
        if fit is None or not fit[0] or fit[0][0].model is None:
            agent["retrain"] = "no model: not enough bars or candidates"
        else:
            agent["retrain"] = _register_retrain(ctx, m.agent_id, m.family, spec.timeframe, slot, key, months, *fit)
        out[m.agent_id] = agent
    ctx.population.save(ctx.state_dir / "agents.json")
    return out


def _net_edge(res: ResearchResult) -> float:
    """Mean net R per scored OOF row, 0 where the model does not trade (model_quality's edge definition)."""
    rows = res.oof[res.oof["p_raw"].notna()]
    if rows.empty:
        return float("nan")
    risk = rows["risk"].to_numpy(dtype=float)
    r = np.where(risk > 0, rows["ret"].to_numpy(dtype=float) / np.where(risk > 0, risk, 1.0), 0.0)
    return float(np.mean(np.where(rows["taken"].to_numpy(dtype=bool), r, 0.0)))


def _data_version(timeframe: str, dec: pd.DataFrame, context: dict[str, pd.DataFrame]) -> str:
    """The bars a refit read: sha256 over the decision bars, then each context frame in sorted label order."""
    h = hashlib.sha256()
    for frame in (dec, *(context[k] for k in sorted(context))):
        h.update(pd.util.hash_pandas_object(frame, index=False).to_numpy().tobytes())
        h.update(b"|")
    return f"store:bars_{'+'.join([timeframe, *sorted(context)])}:{h.hexdigest()}"


def _register_retrain(ctx: JobContext, agent_id: str, family: str, timeframe: str, slot: pd.Timestamp, key: str,
                      months: int, results: list[ResearchResult], dec: pd.DataFrame,
                      context: dict[str, pd.DataFrame]) -> dict[str, Any] | str:
    """Record the run manifest of one Saturday refit and register seed 0's model as a challenger with it (ADR 0109:
    "A fitted registry model created at or after MANIFEST_REQUIRED_FROM serves only with a run manifest"; PR #494
    safety HIGH-1). Seeds are `seed_list(key)`, served is seed index 0, declared here before any result is read; the
    seed_stability verdict reads every seed on the learn-window walk-forward OOF rows. Nothing is registered when the
    manifest cannot be recorded or the serving rule refuses it: a refused challenger would never shadow-trade yet
    would block every later retrain of the agent. The returned string says why, in the job's record."""
    seeds = seed_list(key)
    res = results[0]
    assert res.model is not None
    rows = res.oof[res.oof["p_raw"].notna()]
    verdict = seed_stability({s: _net_edge(r) for s, r in zip(seeds, results)},
                             rows=rows_key(pd.DatetimeIndex(pd.to_datetime(rows["ts_utc"], utc=True))))
    bt = backtest_stats(res)
    labels = res.oof
    train_end = pd.Timestamp(pd.to_datetime(labels["ts_utc"], utc=True).max())
    settings = json.loads(json.dumps({
        "agent_id": agent_id, "family": family, "timeframe": timeframe, "months": months,
        "walkforward": res.metrics.get("walkforward"), "params": {**DEFAULT_PARAMS},
        "extra_cost_usd": res.metrics.get("extra_cost_usd"), "cost_source": res.metrics.get("cost_source"),
        "swap": res.metrics.get("swap")}, default=str))
    try:
        man = rm.record(model=f"saturday_retrain:{family}:{timeframe}", family=BASELINE_FAMILY,
                        artifact=pickle.dumps(res.model), data_version=_data_version(timeframe, dec, context),
                        settings=settings, manifest_key=key, served="seed0", seeds=seeds, train_end=train_end,
                        # no fitted transform reads features past the last decision instant: the calibrator is fit
                        # on OOF scores at decision times <= train_end; the outcomes it learns from resolve by
                        # label_end_max, which the manifest records separately (quant Q4)
                        scaler_fit_end=train_end,
                        label_end_max=pd.Timestamp(pd.to_datetime(labels["ts_exit"], utc=True).max()),
                        unit=agent_id, fold_keys=[f"{k}:{n}" for k, n in
                                                  enumerate(res.metrics.get("fold_test_sizes", []))],
                        results={"backtest": bt.model_dump() if bt else {}}, quality=[verdict], schedule="weekly",
                        root=ctx.models.manifests, repo=rm.ROOT, now=slot)
    except (rm.ManifestError, ValueError) as exc:
        log.error("saturday_retrain: %s: run manifest not recorded: %s", agent_id, exc)
        return f"no challenger: the run manifest could not be recorded ({exc})"
    why = servable_reasons(man, lookup=lambda i: rm.load(i, ctx.models.manifests))
    if why:
        log.warning("saturday_retrain: %s: refit refused for serving: %s", agent_id, "; ".join(why))
        return f"no challenger: the serving rule refuses it ({'; '.join(why)}); manifest {man.manifest_id}"
    e = ctx.models.add_challenger(res.model, family=family, agent_id=agent_id, backtest=bt.model_dump() if bt else {},
                                  now=slot, manifest=man,
                                  notes=[f"walk-forward {res.n_folds} folds, {res.n_candidates} candidates"])
    # the challenger shadow-trades from now on; it becomes this agent's champion only through the gates
    return {"challenger": e.version, "backtest": e.backtest, "manifest": man.manifest_id}


# ---------------------------------------------------------------------------------------------- model watch
def model_watch(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """CUSUM watch of each new champion against its backtest (design: a new champion that trips the alarm early is
    replaced by the previous one). The watch covers the trades exited in the first two weeks or the first
    cusum.WATCH_MIN_TRADES, whichever is more, and closes at the later of two weeks and that trade's exit, never past
    cusum.WATCH_MAX_WEEKS (CUSUM re-verify: two weeks of a 2-2.5 trades/week agent are 4-5 trades, where no 5%-rate
    alarm can fire). h is calibrated for `cusum.watch_trades` trades. When the statistic cannot exceed h in the
    watch's trades (`cusum.can_alarm`), the agent is reported `cannot_alarm` instead of a silent "ok"; such agents
    rely on drift_watch and the drawdown halt. Shadow trades whose path missed bars over an engine restart
    (`restart_gap`, backlog 165) are left out: a missing barrier touch must never trigger a model rollback. Then the
    self-retrain filters that may gate demo entries (`_watch_self_retrain`). Writes state/model_watch.json for the
    health check (`agents`: champions; `self_retrain`: filters by model version)."""
    book = ShadowBook(ctx.state_dir)   # read-only view of the engine's shadow book
    d = ctx.settings.drift
    cap_age = pd.Timedelta(weeks=WATCH_MAX_WEEKS)
    out: dict[str, Any] = {}
    for agent_id in ctx.models.agent_ids():
        ch = ctx.models.champion(agent_id)
        if ch is None or ch.promoted_utc is None or slot - ch.promoted_utc > cap_age + WATCH_GRACE:
            continue
        if not ctx.models.by_agent(agent_id, "previous"):
            continue                    # a first model has nothing to fall back to
        start = ch.promoted_utc
        closed = book.books[ch.version].closed if ch.version in book.books else []
        # (exit time, return) of the taken trades exited since promotion, oldest exit first
        trades = sorted((pd.Timestamp(t.exit_ts), float(t.ret)) for t in closed
                        if t.taken and t.ret is not None and t.exit_ts is not None
                        and (not t.restart_gap or float(t.ret) < 0)    # a gap loss still counts (S-1 rule)
                        and start <= t.exit_ts <= min(slot, start + cap_age))
        two_weeks = start + pd.Timedelta(weeks=WATCH_WEEKS)
        window = trades[:max(sum(1 for ts, _ in trades if ts <= two_weeks), WATCH_MIN_TRADES)]
        closes = (max(two_weeks, window[WATCH_MIN_TRADES - 1][0]) if len(window) >= WATCH_MIN_TRADES
                  else start + cap_age)
        if slot > closes + WATCH_GRACE:
            continue                    # closed, and evaluated by the run after it closed
        is_open = slot < closes
        bt = _backtest_stats(ch)
        if bt is None or bt.mean_ret is None or bt.std_ret is None:
            out[agent_id] = {"version": ch.version, "watch": "no backtest moments; cannot run CUSUM"}
            continue
        p = bt.hit_rate if 0 < bt.hit_rate < 1 else None
        n_watch = watch_trades(bt.trades_per_week)
        # M25: h for a 5% false-alarm rate over the watch's own trade count, on two-point returns that win with the
        # backtest's hit rate
        h = calibrated_h(bt.trades_per_week, d.cusum_k, d.cusum_false_alarm, p=p, trades=n_watch)
        n_reach = (n_watch or WATCH_MIN_TRADES) if is_open else len(window)
        info = {"version": ch.version, "trades": len(window), "watch_trades": n_watch, "h": round(h, 4),
                "window": "open" if is_open else "closed", "closes": closes.isoformat()}
        rets = [r for _, r in window]
        if not can_alarm(h, n_reach, d.cusum_k, p):
            out[agent_id] = {**info, "action": "cannot_alarm", "note": CANNOT_ALARM_NOTE}
        elif cusum_alarm(rets, bt.mean_ret, bt.std_ret, k=d.cusum_k, h=h):
            why = f"CUSUM alarm on {len(rets)} shadow trades in the new-champion watch (h {h:.3f})"
            prev = ctx.models.by_agent(agent_id, "previous")
            refused = ctx.models.serving_refusal(prev[-1]) if prev else None
            if refused is not None:
                # trading-safety L1 on #494: never restore a model the serving rule refuses; the alarmed champion is
                # retired anyway (the agent then trades no model) and health fails on the action
                ctx.models.retire(ch.version, f"{why}; previous not restored: {refused}")
                log.error("model_watch: %s alarmed, previous %s would not serve: %s", agent_id, prev[-1].version,
                          refused)
                out[agent_id] = {**info, "action": "restore_refused", "refused": refused}
            else:
                restored = ctx.models.restore_previous(agent_id, why)
                out[agent_id] = {**info, "action": "restored_previous", "restored": restored.version}
        else:
            out[agent_id] = {**info, "action": "ok"}
    filters = _watch_self_retrain(ctx)
    write_atomic(ctx.state_dir / MODEL_WATCH_FILE,
                 json.dumps({"ts": slot.isoformat(), "agents": out, "self_retrain": filters}, default=str))
    return out | ({"self_retrain": filters} if filters else {})


def _watch_self_retrain(ctx: JobContext) -> dict[str, Any]:
    """The demo gate's filters (`shadow_scoring.GATE_SPECS`) judged on their served scores and demoted on forward harm
    (`self_retrain.watch_served`). Nothing without an aux.db (a host that records no candidate); a failure is logged
    and reported in the file (`error`), never raised: the champions' watch above is already done."""
    from goldbot.db.connection import db_path
    from goldbot.engine.shadow_scoring import GATE_SPECS
    from goldbot.research import self_retrain as sr
    if not db_path(ctx.state_dir, "aux").exists():
        return {}
    try:
        return sr.watch_served(Database.open(ctx.state_dir, "aux"), specs=GATE_SPECS)
    except Exception as exc:          # noqa: BLE001 - reported; health then shows the filters unwatched
        log.exception("model_watch: self-retrain filters not watched")
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}


def sr_v4_harm(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Daily at 00:20 UTC, after the 23:10 r2 labelling (prereg rev 9 item 9; research/sr_v4_harm.py): the H-v0 harm
    watch of (icm-probe, RBR15) enters every closed session day whose candidates are all resolved, one step per
    candidate; M >= FIRE_THRESHOLD writes the gate's suspension (sr_v4_inputs.suspend), never a demotion. A candidate
    the gate did not price is scored offline (`OfflineScorer`, code review M2: the decision-time vector, its cost from
    inputs available at its decision; the account's minutes are read only if a cost is recomputed). Nothing without
    an aux.db or without v0. A failure raises: job:sr_v4_harm goes red (a harm watch is never silently off); a v0 the
    scorer cannot load leaves those rows unscored (counted, health sr_v4_harm WARNs on their share)."""
    from goldbot.db.connection import db_path
    from goldbot.research import exploration_data as EX
    from goldbot.research import sr_v4_harm as H
    if not db_path(ctx.state_dir, "aux").exists():
        return {}
    db = Database.open(ctx.state_dir, "aux")
    offline, err = _harm_scorer(ctx, db)
    out = H.run(db, today=EX.session_day(slot), offline=offline)
    return out | ({"offline_error": err} if err else {})


def _harm_scorer(ctx: JobContext, db: Database) -> tuple[Any, str | None]:
    """The harm watch's offline scorer of v0 (`sr_v4_harm.OfflineScorer.for_v0`) on the account's minute versions as
    of now, read lazily; (None, why) when v0 cannot be loaded, (None, None) without v0. Shared by the daily job and
    its one-off re-record, so both score a row the same way."""
    from goldbot.data.account_bars import minute_versions
    from goldbot.research import sr_v4_harm as H
    now = ctx.clock() if ctx.clock is not None else pd.Timestamp.now(tz="UTC")
    v = H.v0_version(db)
    if v is None:
        return None, None
    symbol = gold_symbols(ctx.accounts).get(H.ACCOUNT, "XAUUSD")

    def minutes(activation_ns: int = v[1]) -> pd.DataFrame:
        start = pd.Timestamp(activation_ns, unit="ns", tz="UTC") - pd.Timedelta(hours=1)
        return minute_versions(ctx.store, account_id=H.ACCOUNT, broker=H.BROKER, symbol=symbol, start=start,
                               end=now, as_of=now)
    try:
        return H.OfflineScorer.for_v0(db, model_version=v[0], broker=H.BROKER, minutes=minutes), None
    except ValueError as exc:
        err = str(exc)[:300]
        log.warning("sr_v4_harm: offline scorer unavailable (%s): unpriced rows stay unscored", err)
        return None, err


def sr_v4_harm_rerecord(ctx: JobContext, now: pd.Timestamp, *, account: str, arm: str, model_version: str, day: str,
                        reason: str) -> dict[str, Any]:
    """The one-off audited re-record of one session day (quant F2 condition 2; `sr_v4_harm.rerecord`) with the daily
    job's own scorer. Not scheduled: run by `python -m goldbot.research.sr_v4_harm rerecord` under the job's lock.
    Refused (`RerecordRefused`) without an aux.db or when the scorer cannot load v0 (a re-record never runs on a
    weaker reader than the job's)."""
    from goldbot.db.connection import db_path
    from goldbot.research import exploration_data as EX
    from goldbot.research import sr_v4_harm as H
    if not db_path(ctx.state_dir, "aux").exists():
        raise H.RerecordRefused(f"no aux.db in {ctx.state_dir}")
    db = Database.open(ctx.state_dir, "aux")
    offline, err = _harm_scorer(ctx, db)
    if offline is None:
        raise H.RerecordRefused(f"the offline scorer is unavailable: {err or 'no v0'}")
    return H.rerecord(db, account=account, arm=arm, model_version=model_version, day=day, reason=reason,
                      today=str(EX.session_day(now)), offline=offline)


# ---------------------------------------------------------------------------------------------- recalibration
def recalibrate(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Weekly bounded recalibration (proposal P9). For every champion and challenger: the closed shadow candidates of
    the last `recal_window_days` that were recorded with their decision and raw score (taken or not, so the sample is
    not selected by the model's own threshold), re-scored through the VALIDATED calibrator; with at least
    `recal_min_samples` of them a Platt layer shrunk toward the validated map (prior worth `recal_prior_trades`) and
    capped at +-`recal_max_shift` replaces any earlier layer and is stored as a minor version. Refitting from the
    validated map each week keeps overlapping windows from compounding. The trees, features, status and shadow record
    are untouched; promotion stays with the gates. A model that cannot be loaded is reported and skipped."""
    r = ctx.settings.research
    book = ShadowBook(ctx.state_dir)            # read-only view of the engine's shadow book
    since = slot - pd.Timedelta(days=r.recal_window_days)
    out: dict[str, Any] = {}
    for e in [x for x in ctx.models.entries if x.status in ("champion", "challenger")]:
        sample = [t for t in book.outcomes(e.version, since) if t.p_raw is not None]
        if len(sample) < r.recal_min_samples:
            out[e.version] = {"action": "skipped", "n": len(sample),
                              "reason": f"fewer than {r.recal_min_samples} recorded outcomes in {r.recal_window_days} days"}
            continue
        try:
            model = ctx.models.load(e)
        except (ValueError, TypeError, OSError) as exc:
            log.error("recalibrate: %s not loaded: %s", e.version, exc)
            out[e.version] = {"action": "error", "reason": str(exc)}
            continue
        validated = RecalibratedCalibrator.validated(model.calibrator)
        raw = np.array([t.p_raw for t in sample], dtype=float)
        p_val = np.asarray(validated.predict(raw) if validated is not None else raw, dtype=float)
        y = np.array([t.barrier == "target" for t in sample], dtype=float)
        fit = fit_recalibration(p_val, y, prior_weight=r.recal_prior_trades, max_shift=r.recal_max_shift,
                                min_samples=r.recal_min_samples)
        if fit is None:
            out[e.version] = {"action": "skipped", "n": len(sample), "reason": "no fit"}
            continue
        model.calibrator = RecalibratedCalibrator.replacing(model.calibrator, fit.layer())
        n_taken = int(sum(t.taken for t in sample))
        record = {"ts": slot.isoformat(), **fit.model_dump(), "n_taken": n_taken, "n_not_taken": len(sample) - n_taken,
                  "window_from": since.isoformat()}
        try:
            entry = ctx.models.recalibrate(e.version, model, record)
        except Exception as exc:   # noqa: BLE001 - one model (e.g. retired by a rollback meanwhile) never stops the job
            log.error("recalibrate: %s not recalibrated: %s", e.version, exc)
            out[e.version] = {"action": "error", "reason": f"{type(exc).__name__}: {exc}"}
            continue
        with open(ctx.state_dir / "recalibration.jsonl", "a") as f:
            f.write(json.dumps({"version": e.version, "agent_id": e.agent_id, "status": entry.status, **record}) + "\n")
        out[e.version] = {"action": "recalibrated", "minor": len(entry.recalibrations), "n": fit.n, "n_taken": n_taken,
                          "n_not_taken": len(sample) - n_taken, "ece_before": fit.ece_before,
                          "ece_after": fit.ece_after, "max_abs_shift": fit.max_abs_shift}
    return out


# ---------------------------------------------------------------------------------------------- drift
DRIFT_WARMUP_DAYS = 90          # bars before the PSI window so every feature's lookback is filled


def _recent_candidates(ctx: JobContext, spec: Any, slot: pd.Timestamp, days: int,
                       feature_version: str = "") -> pd.DataFrame | None:
    """Decision-frame features (plus `side`) of the specialist's candidates in the last `days`, built exactly as for
    training (same context timeframes and feature registry), at the champion's own `feature_version` (legacy
    implementations where it needs them, `registry.versions_for`), over the default set or, for a model trained with
    the macro drivers, the default set plus MACRO_FEATURE_NAMES with the store's macro rows as context. None when no
    registered implementation reproduces that version, or a macro model finds no macro rows: its PSI cannot be
    computed on the features it was trained on."""
    names: list[str] | None = None
    versions: dict[str, str] | None = {}
    feat_ctx: dict[str, Any] | None = None
    if feature_version:
        versions = versions_for(DEFAULT_FEATURE_NAMES, feature_version)
        if versions is not None:
            names = list(DEFAULT_FEATURE_NAMES)
        else:
            versions = versions_for([*DEFAULT_FEATURE_NAMES, *MACRO_FEATURE_NAMES], feature_version)
            if versions is None:
                return None
            macro = store_macro(ctx.store)
            if macro.empty:
                return None
            names, feat_ctx = [*DEFAULT_FEATURE_NAMES, *MACRO_FEATURE_NAMES], {"macro": macro}
    start = slot - pd.Timedelta(days=days + DRIFT_WARMUP_DAYS)
    dec = _bars(ctx, spec.timeframe, start, slot)
    if dec.empty:
        return pd.DataFrame()
    ctx_start = start - pd.DateOffset(months=CONTEXT_EXTRA_MONTHS)
    context = {TF_LABEL[tf]: _bars(ctx, tf, ctx_start, slot) for tf in context_tfs(spec.timeframe)}
    m, X = build_decision_frame(dec.reset_index(drop=True), context, feature_names=names, ctx=feat_ctx,
                                versions=versions)
    cands = spec.candidates(m, X)
    if cands.empty:
        return pd.DataFrame()
    idx = cands["idx"].to_numpy()
    feats = X.iloc[idx].reset_index(drop=True)
    feats["side"] = cands["side"].to_numpy()
    recent = pd.to_datetime(feats["ts_utc"], utc=True) >= slot - pd.Timedelta(days=days)
    return feats[recent.to_numpy()].drop(columns=["ts_utc"]).replace([np.inf, -np.inf], np.nan).reset_index(drop=True)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return cast(dict[str, Any], json.loads(path.read_text())) if path.exists() else {}
    except (ValueError, OSError):
        return {}


def drift_watch(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Daily drift and health check of every champion (design: Drift and health) -> state/drift.json."""
    d = ctx.settings.drift
    prev = _read_json(ctx.state_dir / "drift.json")
    review = _read_json(ctx.state_dir / "drift_review.json")
    cleared = pd.Timestamp(review["cleared_utc"]) if review.get("cleared_utc") else None
    book = ShadowBook(ctx.state_dir)
    health: list[AgentHealth] = []
    errors: dict[str, str] = {}
    for e in [x for x in ctx.models.entries if x.status == "champion"]:
        member = ctx.population.members.get(e.agent_id)
        unbuildable = False
        try:
            model = ctx.models.load(e)
            live = None
            if member is not None:
                live = _recent_candidates(ctx, member.specialist(), slot, d.window_days, e.feature_version)
                unbuildable = live is None
        except Exception as exc:                       # one broken model must not hide the others' health
            log.exception("drift_watch: %s", e.version)
            errors[e.agent_id] = f"{type(exc).__name__}: {exc}"
            continue
        vb = book.books.get(e.version)
        exited = [(pd.Timestamp(t.exit_ts), t) for t in (vb.closed if vb else []) if t.taken and t.exit_ts is not None]
        exited.sort(key=lambda x: x[0])
        closed = [t for _, t in exited]
        recent = [t for ts, t in exited if ts >= slot - pd.Timedelta(days=d.dd_window_days)]
        bt_dd = (e.backtest or {}).get("max_dd")
        tpw = (e.backtest or {}).get("trades_per_week")      # sets the CUSUM's h (M25: 5% quarterly false alarms)
        health.append(assess(e.agent_id, e.version, model=model, live=live, closed_taken=closed, recent_taken=recent,
                             backtest_dd=float(bt_dd) if bt_dd is not None else None, s=d,
                             trades_per_week=float(tpw) if tpw else None))
        if unbuildable:
            health[-1].notes.append(f"feature version {e.feature_version} cannot be rebuilt by any registered "
                                    "implementation: PSI not computed")
    # sticky: an agent stays halted while the same version is champion, until the owner clears it
    prev_halts = prev.get("halted") or {}
    halted: dict[str, Any] = {}
    for h in health:
        old = prev_halts.get(h.agent_id)
        still = old is not None and old.get("version") == h.version and \
            (cleared is None or cleared < pd.Timestamp(old["since"]))
        if h.halted or still:
            halted[h.agent_id] = old if still else {"version": h.version, "since": slot.isoformat(), "reasons": h.notes}
            h.halted = True
    reasons = system_halt_reasons(health, d)
    old_sys = prev.get("system_halt") or None
    if old_sys and (cleared is None or cleared < pd.Timestamp(old_sys["since"])):
        system = old_sys                               # pending the owner's review
    elif reasons:
        system = {"since": slot.isoformat(), "reasons": reasons}
    else:
        system = None
    sr_drift = _self_retrain_drift(ctx, errors)
    out = {"ts": slot.isoformat(), "agents": {h.agent_id: h.model_dump() for h in health}, "halted": halted,
           "size_factor": {h.agent_id: h.size_factor for h in health if h.size_factor < 1}, "system_halt": system,
           "errors": errors, "self_retrain": sr_drift}
    write_atomic(ctx.state_dir / "drift.json", json.dumps(out, default=str))
    return {"agents": len(health), "self_retrain": len(sr_drift), "halted": sorted(halted),
            "size_down": sorted(out["size_factor"]), "system_halt": bool(system), "errors": errors}


def _self_retrain_drift(ctx: JobContext, errors: dict[str, str]) -> dict[str, Any]:
    """S5 (plan 2026-11-25 W1-C, SRE review of #456 H1/M2): PSI of inputs and scores of every self-retrain model in
    shadow or active (research/drift.py `self_retrain_drift`), read-only from aux.db, stored under drift.json
    `self_retrain` so health watch:drift_watch sees each model id covered. Reported only: never a halt or a size-down
    (a filter is judged forward by its own demotion rule). A failed read is an error entry, never a missing report."""
    import sqlite3

    from goldbot.db.connection import db_path
    from goldbot.research.drift import self_retrain_drift
    path = db_path(ctx.state_dir, "aux")
    if not path.exists():
        return {}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        try:
            return self_retrain_drift(con, ctx.settings.drift)
        finally:
            con.close()
    except Exception as exc:                      # one broken read must not lose the champions' report
        log.exception("drift_watch: self-retrain models")
        errors["self_retrain"] = f"{type(exc).__name__}: {exc}"
        return {}


# ---------------------------------------------------------------------------------------------- tournament
def tournament(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Weekly population round (research/population.py): fitness from shadow trades, retirement, shadow -> live
    promotion through the DSR gate, cloning of winners, capital shares; writes state/agents.json for the dashboard.
    Agents whose six months of retired shadow trading are over leave the model registry's book.

    Shadow -> live also needs a research trial of the agent's exact configuration that passed the design's gates; a
    clone has its own configuration hash, so it needs its own passed trial (no inheritance from its parent: the design
    counts real trials). Agents held back for that are reported under `awaiting_research`."""
    synced = _sync_trials(ctx)            # the research workflow's trials live on the release copy until synced
    rows = read_rows(ctx.trials.path)
    run = _cpcv_runner(ctx, slot)
    cpcv_refused: dict[str, str] = {}

    def research_passed(m: Any) -> bool:
        """The passed trial must also clear CPCV/PBO for the quarter (research/cpcv_gate.py; ADR 0003 veto only)."""
        cfg = {**SPECIALISTS[m.family].default_config, **m.config}
        if not ctx.trials.passed_gates(m.family, cfg):
            return False
        row = latest_evaluated(rows, m.family, config_hash(cfg))
        why = ("the passed trial is not in the synced registry" if row is None else
               cpcv_gate.promotion_refusal(ctx.trials, row, rows, now=slot.to_pydatetime(), run=run))
        if why is not None:
            cpcv_refused[m.agent_id] = why
            log.warning("tournament: %s held back: %s", m.agent_id, why)
        return why is None

    summary = ctx.population.tournament(
        ShadowBook(ctx.state_dir), slot, research_passed=research_passed,
        evidence_start=EVIDENCE_START_UTC)       # H-52: trades opened before the history-gap fix are quarantined
    for aid in summary["expired"]:
        ctx.models.retire_agent(aid, "retired agent's six months of shadow trading are over")
    ctx.population.save(ctx.state_dir / "agents.json")
    summary["registry_sync"] = synced
    summary["cpcv_refused"] = cpcv_refused
    return summary


CPCV_HISTORY_MONTHS = 12 * 30   # CPCV at promotion reads everything the store has before the holdout


def _cpcv_runner(ctx: JobContext, slot: pd.Timestamp) -> cpcv_gate.Runner:
    """CPCV for a promotion (research/cpcv_gate.py): the store's bars up to the holdout (never into it), the canonical
    broker's costs and swap, the configurations compared on shared groups. A trial whose recorded feature version
    differs from the one the bars build now is skipped (cpcv_gate then refuses), not re-run on different inputs.
    Without a configured holdout the run raises (quant review): it could not know where the sealed data starts."""
    from goldbot.research import cpcv

    def run(compare: list[dict[str, Any]], selection: list[int], tf: str) -> dict[str, Any]:
        holdout = ctx.settings.research.holdout_window()
        if holdout is None:
            raise ValueError("no holdout window configured (research.holdout_from/holdout_to): CPCV at promotion "
                             "will not run on data that may include the sealed holdout")
        end = min(slot, holdout[0])
        start = end - pd.DateOffset(months=CPCV_HISTORY_MONTHS)
        dec = _bars(ctx, tf, start, end)
        if dec.empty:
            raise ValueError(f"no {tf} bars in the store before {end:%Y-%m-%d}")
        ctx_start = start - pd.DateOffset(months=CONTEXT_EXTRA_MONTHS)
        context = {TF_LABEL[x]: _bars(ctx, x, ctx_start, end) for x in context_tfs(tf)}
        return cpcv.cpcv_trials(compare, dec, context, extra_cost_usd=live_extra_cost_usd(ctx), holdout=holdout,
                                swap=live_swap(ctx), selection=selection, skip_stale_features=True)
    return run


# ---------------------------------------------------------------------------------------------- research director
def research_families() -> list[str]:
    """The families the research director, the label grid, the monthly loop and the research analyst plan and spend
    trials on: every registered family except one under its pre-registered rule-only screen (`Specialist.screening`,
    e.g. asia_drift / H-04), whose only trial is the pre-registered one (research.yml), as it is kept out of the
    default founders and the pools (quant review M1)."""
    return sorted(f for f, cls in SPECIALISTS.items() if not cls.screening and not cls.requires_tv)   # TV: no input (retired)


def research_budget(ctx: JobContext) -> tuple[int, int]:
    """(most trials the plan may hand out, per-family cap). The plan never exceeds the quarter's remaining budget
    (build_plan); on top of that it is bounded by the flat monthly loop (budget x families) when the grid runs, and
    by the quarter budget alone while the grid is paused; a family is capped at the label grid's size or the quarter
    budget, whichever is larger (pre-registered trials are not limited to grid variants)."""
    r = ctx.settings.research
    q = quarter_budget(r)
    families = research_families()
    grid = max(len(label_grid(SPECIALISTS[f].default_config, r.label_grid_step)) for f in families)
    total = min(q, r.trial_budget_per_month * len(families)) if r.trial_budget_per_month > 0 else q
    return total, max(grid, q)


def director_evidence(ctx: JobContext) -> tuple[list[ShadowEvidence], list[AgentEvidence]]:
    shadow = []
    for e in ctx.models.entries:
        st = shadow_stats(ctx, e)
        if st is not None:
            shadow.append(ShadowEvidence(family=e.family, version=e.version, stats=st))
    agents = [AgentEvidence(family=m.family, agent_id=m.agent_id, status=m.status, n=int(m.stats.get("n", 0)),
                            sharpe_per_trade=float(m.stats.get("sharpe_per_trade", 0.0)), fitness=m.fitness,
                            ece=float(m.stats.get("ece", 1.0)))
              for m in ctx.population.members.values() if m.in_shadow_book]
    return shadow, agents


def research_director(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Weekly research plan (research/director.py): evidence per family -> trial budget per family and a ranked focus
    list, saved to state/research_plan.json for the research director agent and `_reinstated`. Decides what to
    research; promotes nothing."""
    synced = _sync_trials(ctx)            # count the research workflow's trials (and their lookahead checks) too
    budget, cap = research_budget(ctx)
    queue = review_queue(ctx, slot)
    shadow, agents = director_evidence(ctx)
    r = ctx.settings.research
    plan = build_plan(slot, research_families(), read_rows(ctx.trials.path), shadow, agents,
                      quarter_budget=quarter_budget(r), monthly_total=budget, trial_budget_per_month=r.trial_budget_per_month,
                      floor=r.director_floor, cap=cap, holdout=holdout_window(r),
                      attribution=load_attribution(ctx.state_dir), hypotheses=load_hypotheses(),
                      retired=r.retired_families, promoted={e.version: e.promoted_utc for e in ctx.models.entries},
                      reserved_setting=r.reserved_for(quarter_of(slot.tz_convert("UTC").to_pydatetime())),
                      grid_paused=r.label_grid_paused,
                      evidence_start=EVIDENCE_START_UTC,   # H-52: attribution rows opened before the fix are quarantined
                      review_queue=queue)
    plan.save(ctx.state_dir / PLAN_FILE)
    return {"quarter": plan.quarter, "quarter_used": plan.quarter_used, "quarter_reserved": plan.quarter_reserved,
            "budget": plan.budget, "grid_budget": plan.grid_budget, "unallocated": plan.unallocated,
            "focus": [f.family for f in plan.focus], "blocked": [s.family for s in plan.evidence if s.blocked],
            "retired": [s.family for s in plan.evidence if s.retired], "retired_explore": plan.retired_explore,
            "hypotheses_drift": plan.hypotheses_drift, "review_queue": len(plan.review_queue),
            "registry_sync": synced}


def review_queue(ctx: JobContext, slot: pd.Timestamp) -> list[ReviewAction]:
    """The weekly review's unconsumed actions, consumed by this director slot (a rerun of the slot gets the same set).
    An unreadable aux.db gives an empty queue: the plan never waits on advice."""
    try:
        return consume_review_actions(Database.open(ctx.state_dir, "aux"), f"research_director:{slot.isoformat()}",
                                      now=slot)
    except (sqlite3.Error, OSError, ValueError) as exc:
        log.warning("research director: review actions unreadable, empty queue: %s", exc)
        return []


def current_plan(ctx: JobContext, slot: pd.Timestamp) -> ResearchPlan | None:
    """The director's plan if one exists and is at most PLAN_MAX_AGE_DAYS old at `slot`."""
    try:
        plan = ResearchPlan.load(ctx.state_dir / PLAN_FILE)
    except ValueError as exc:               # a corrupt plan is no plan: the flat budget applies
        log.warning("research plan unreadable, using the flat budget: %s", exc)
        return None
    if plan is None or slot - plan.created_utc > pd.Timedelta(days=PLAN_MAX_AGE_DAYS):
        return None
    return plan


# ---------------------------------------------------------------------------------------------- calendar
def calendar_archive(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Archive this week's Forex Factory calendar; engines read tier-1 events from it for the news blackout."""
    from goldbot.data.econ_calendar import parse_ff_week
    if ctx.fetch_calendar is None:
        return {"skipped": "no calendar fetcher configured"}
    df = parse_ff_week(ctx.fetch_calendar(), slot, ctx.settings.risk.blackout.events)
    if df.empty:
        raise RuntimeError("calendar feed returned no events: the feed format may have changed")
    n = ctx.store.append("calendar_events", df, source="forexfactory")
    tier1 = df[(df["tier"] == 1) & (df["ts_utc"] >= slot)].sort_values("ts_utc")
    return {"events": n, "by_tier": {str(k): int(v) for k, v in df["tier"].value_counts().items()},
            "next_tier1": [f"{t:%a %H:%M} {x}" for t, x in zip(tier1["ts_utc"], tier1["title"])][:8]}


# ---------------------------------------------------------------------------------------------- research loop
def label_grid(base: dict[str, Any], step: float) -> list[dict[str, Any]]:
    """+-step around target_atr, stop_atr and max_bars (the base itself excluded: it is the champion's config)."""
    f = (1 - step, 1.0, 1 + step)
    out = []
    for a, b, c in itertools.product(f, f, f):
        if (a, b, c) == (1.0, 1.0, 1.0):
            continue
        out.append({"target_atr": round(base["target_atr"] * a, 4), "stop_atr": round(base["stop_atr"] * b, 4),
                    "max_bars": max(1, int(round(base["max_bars"] * c)))})
    return out


def make_trial_runner(ctx: JobContext, now: Callable[[], pd.Timestamp] | None = None
                      ) -> Callable[[str, dict[str, Any], str], dict[str, Any]]:
    """The research analyst's trial: the family's default config with overrides, walk-forward over the whole store,
    recorded in the trial registry (so it counts toward the deflated Sharpe like every monthly-loop trial). It is
    charged to the quarter's pre-registered trial budget and never sees the holdout window. Like the director and the
    label grid it spends only budget - used - reserved (`reserved_trials`, research.reserved_trials_quarter); only a
    trial of a configuration with a pending `preregistered` row of the quarter may use the reservation, and its row is
    linked to that pre-registration (so the reservation shrinks by one). A retired family (research.retired_families)
    that the director's current plan has not reinstated gets no trial from the open budget beyond the retired
    families' ONE shared exploration trial a quarter (director.RETIRED_EXPLORATION, counted from the registry as the
    director counts it); only a pending pre-registration of exactly that configuration lifts the refusal. A
    configuration queued for a later quarter is refused (`director.later_preregistration`)."""
    def run(family: str, overrides: dict[str, Any], rationale: str) -> dict[str, Any]:
        end = now() if now is not None else pd.Timestamp.now("UTC")
        r = ctx.settings.research
        if family in SPECIALISTS and SPECIALISTS[family].screening:
            return {"error": f"{family} is under its pre-registered screen: its only trial is the pre-registered one "
                             "(research.yml, docs/research/preregistration-2027Q1.md); the analyst runs none"}
        config = {**SPECIALISTS[family].default_config, **overrides}
        _sync_trials(ctx)                 # count the research workflow's trials before charging the budget
        with ctx.trials.locked():
            rows = read_rows(ctx.trials.path)
            q_now = quarter_of()          # the quarter the row will be stamped in (check_budget's)
            prereg = pending_preregistration(rows, q_now, family, config_hash(config))
            later = None if prereg is not None else later_preregistration(rows, q_now, family, config_hash(config))
            if later is not None:
                return {"error": later_refusal(family, later)}
            reserved = reserved_trials(rows, q_now, r.reserved_for(q_now)).reserved
            cap = quarter_budget(r, q_now) if prereg is not None else max(quarter_budget(r, q_now) - reserved, 0)
            try:
                quarter = ctx.trials.check_budget(1, cap)
            except TrialBudgetExceeded as exc:
                held = "" if prereg is not None else f" ({reserved} of the quarter held for the pre-registered queue)"
                return {"error": f"{exc}{held}"}
            retired = {e.family for e in r.retired_families}
            exploring = prereg is None and family in retired - _reinstated(ctx, end)
            if exploring:
                used = retired_quarter_trials(rows, quarter, retired)
                if used >= RETIRED_EXPLORATION:
                    return {"error": f"{family} is retired (research.retired_families) and not reinstated: the retired "
                                     f"families share {RETIRED_EXPLORATION} exploration trial a quarter and {quarter} "
                                     f"has used it ({used} retired-family trial(s)); pre-register the configuration "
                                     f"to run it from the queue"}
            link = prereg
            if prereg is None and r.open_budget_capped(quarter):
                # E-5 cap (research.open_budget_preregistered_only): the open budget is not a default pool
                link = rule_preregistration(rows, family, config_hash(config))
                if link is None and not exploring:
                    return {"error": f"E-5 cap: {quarter}'s open budget is spent only on an ad-hoc pre-registration "
                                     f"naming a pre-registered rule (TrialRegistry.preregister(..., rule_ref=)) or on "
                                     f"the retired families' shared exploration trial; {family} "
                                     f"{config_hash(config)} has neither (research.open_budget_preregistered_only)"}
            res = _walk_forward(ctx, SPECIALISTS[family](**overrides), end, 12 * 30, n_trials=ctx.trials.n_trials + 1,
                                holdout=r.holdout_window())
            if res is None:
                return {"error": "no bars in the store for this family's timeframe"}
            row = ctx.trials.record(agent_id=res.agent_id, family=family, config=config,
                                    feature_version=res.feature_version, results=res.metrics, status="evaluated",
                                    rationale=rationale, budget_quarter=quarter, preregistration=link)
        keep = ("n_candidates", "n_folds", "threshold", "all_candidates", "model_filtered", "trades_per_year", "rule_only",
                "gates")
        return {"trial": row["trial"], "registry_total": ctx.trials.n_trials, **{k: res.metrics[k] for k in keep if k in res.metrics}}
    return run


def _reinstated(ctx: JobContext, slot: pd.Timestamp) -> set[str]:
    """Retired families the director's current plan reinstated (attribution after the retirement date); none without
    a fresh plan, so a retired family stays retired when the evidence cannot be read."""
    plan = current_plan(ctx, slot)
    return {s.family for s in plan.evidence if s.retired_id is not None and not s.retired} if plan else set()


def _sync_trials(ctx: JobContext) -> int | str | None:
    if ctx.sync_trials is None:
        return None
    try:
        return ctx.sync_trials(ctx.trials.path)
    except Exception as exc:   # the loop still runs; the next sync unions whatever was written meanwhile
        log.warning("trial registry sync failed: %s", exc)
        return f"failed: {exc}"


# ---------------------------------------------------------------------------------------------- attribution (BACKLOG 12)
def attribution(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Daily deterministic attribution (research/attribution.py) -> state/attribution.json and attribution.md.
    Reads the shadow book, every account's fills and pending_orders table, the cost tables and 1h bars (regime);
    writes nothing else, so no trade, setting, model or budget changes. A missing input degrades the report (it
    says so in its notes), never the job."""
    from goldbot.execution.costs import settings_swap
    from goldbot.research.attribution import (
        CostModel,
        VersionRole,
        build_report,
        daily_realised_vol,
        save_report,
    )
    a = ctx.settings.attribution
    since = slot - pd.Timedelta(days=a.window_days)
    trades = [t for b in ShadowBook(ctx.state_dir).books.values() for t in b.closed]
    found = canonical_cost_table(ctx.settings, ctx.accounts, ctx.state_dir)
    costs = CostModel.from_table(found[0], live_swap(ctx)) if found is not None else CostModel.from_settings(ctx.settings)
    try:
        vol = daily_realised_vol(_bars(ctx, "1h", since - pd.Timedelta(days=365), slot))
    except (ValueError, OSError, KeyError) as exc:
        log.warning("attribution: 1h bars unreadable, regime unknown: %s", exc)
        vol = pd.Series(dtype=float)
    fills, orders, tables = {}, {}, {}
    for acc in ctx.accounts:
        try:
            fills[acc.account_id] = ctx.store.read("fills", source=acc.account_id, start=since, end=slot)
        except (ValueError, OSError) as exc:
            log.warning("attribution: fills of %s unreadable: %s", acc.account_id, exc)
            fills[acc.account_id] = pd.DataFrame()
        orders[acc.account_id] = _read_json(ctx.state_dir / f"orders_{acc.account_id}.json")
        try:
            table = CostTable.load(ctx.state_dir / f"costs_{acc.account_id}.json")
        except ValueError:
            table = None
        tables[acc.account_id] = CostModel.from_table(table, settings_swap(ctx.settings)) if table is not None else None
    roles = {e.version: VersionRole(status=e.status, promoted_utc=e.promoted_utc) for e in ctx.models.entries}
    rep = build_report(trades, now=slot, costs=costs, settings=a, daily_vol=vol, roles=roles, fills=fills,
                       orders=orders, tables=tables, evidence_start=EVIDENCE_START_UTC)   # H-52 quarantine
    save_report(rep, ctx.state_dir)
    return {"taken": rep.n_taken, "candidates": rep.n_candidates, "net_r": rep.overall.mean_r_net,
            "verdict": rep.overall.verdict, "costs": costs.source}


# ---------------------------------------------------------------------------------------------- feed reconcile (D12)
def broker_m1_copy(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Daily (ADR 0105 (ii)): the reference account's broker M1 from the store into raw/broker_m1/: the current month,
    the previous month until it freezes, and every closed month missing or incomplete (sha256 per file, gap log per
    month; goldbot/data/broker_capture.py). Reads the store only: no broker call, no order path. A missed session day
    is reported in the result and judged by `learning:broker_m1_capture`; the job fails only when the copy fails."""
    from goldbot.data import broker_capture as BC
    months = BC.months_to_copy(slot, raw_dir=BC.RAW_DIR)
    start = max(BC.CAPTURE_FROM, pd.Period(months[0], freq="M").to_timestamp().tz_localize("UTC"))
    bars = BC.read_capture(ctx.store, BC.REFERENCE_ACCOUNT, start=start)
    out = BC.copy_months(bars, slot, months=months, raw_dir=BC.RAW_DIR)
    out["capture"] = BC.judge_capture(bars, slot)[1]
    return out


# ---------------------------------------------------------------------------------------------- reclaimed boxes (P9)
RECLAIMED_SKIP = ("reclaimed (P9-RECLAIM-EXPECTED, goldbot/ops/reclaim.py): its MT5 box is gone, nothing to read until "
                  "the box is rebuilt and the record cleared")


def _reclaimed(ctx: JobContext) -> frozenset[str]:
    """The demo accounts the operator recorded as reclaimed (`python -m goldbot.ops.reclaim mark`): the read-only bridge
    jobs (feed_reconcile, broker_ledger, tick_record) still try the bridge and report its failure on such an account
    as skipped instead of failing every run against a box that no longer exists (incident 2026-12-22: 5 health FAILs a
    day after the 12-21 reclaim, none actionable). Health's rule, marked AND not answering: a box that answers again is
    read as usual even if the record was never cleared (review L1 of e41696fa). A real-money account is never in it
    (its failure stays loud, security S1 of the reclaim review). An unreadable record is no record (every account
    judged as usual, the FAIL direction). Never raises."""
    from goldbot.ops import reclaim
    try:
        marks = reclaim.marked(ctx.state_dir)
    except Exception:                          # noqa: BLE001 - a torn record skips nothing
        log.warning("reclaim record unreadable: every account's bridge is read as usual")
        return frozenset()
    return frozenset(a.account_id for a in ctx.accounts if a.account_id in marks and a.mode != "live")


def feed_reconcile(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Daily (design: Data architecture, D12/D20): per enabled account, the engine's tick-built 1m bars against the
    broker's own M1 over the last day (goldbot/data/crossfeed.py) -> dq_events, bars_1m_broker, state/reconcile_<acc>.json."""
    from goldbot.data.crossfeed import reconcile_account
    if ctx.broker_for is None:
        return {"skipped": "no broker connection configured for the scheduler"}
    out: dict[str, Any] = {}
    failed: list[str] = []
    gone = _reclaimed(ctx)
    for acc in ctx.accounts:
        broker = None
        try:                                  # one unreachable terminal does not stop the other account's check
            broker = ctx.broker_for(acc)
            if broker is None:
                out[acc.account_id] = {"skipped": "no read-only broker connection for this account"}
                continue
            rep = reconcile_account(ctx.store, broker, acc.account_id, acc.symbol, slot, state_dir=ctx.state_dir)
            out[acc.account_id] = rep.model_dump(mode="json", exclude={"account_id"})
        except Exception as exc:
            if acc.account_id in gone:        # marked AND not answering: the reclaimed state, not a failure (P9)
                out[acc.account_id] = {"skipped": f"{RECLAIMED_SKIP} ({type(exc).__name__})"}
            else:
                failed.append(f"{acc.account_id}: {type(exc).__name__}: {exc}")
        finally:
            if broker is not None and hasattr(broker, "shutdown"):
                broker.shutdown()
    if failed:                                # the scheduler records the failure (health: scheduler check)
        raise RuntimeError("feed_reconcile failed for " + "; ".join(failed) + f" (done: {sorted(out)})")
    return out


# ---------------------------------------------------------------------------------------------- broker ledger (GAP-07/08)
def broker_ledger(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Daily, per enabled account (goldbot/ops/ledger.py): RC-9 "Opening balance + net closed P&L + deposits -
    withdrawals = closing balance" and RC-8 "Every engine position ... in the broker's deals has exactly one closed
    record or is still open". Read-only on the broker; snapshot, balance deals and report -> aux.db. The output holds
    counts only: amounts stay in aux.db."""
    from goldbot.db import Database
    from goldbot.ops.ledger import run_ledger
    if ctx.broker_for is None:
        return {"skipped": "no broker connection configured for the scheduler"}
    db = Database.open(ctx.state_dir, "aux")
    out: dict[str, Any] = {}
    failed: list[str] = []
    gone = _reclaimed(ctx)
    for acc in ctx.accounts:
        broker = None
        try:                                  # one unreachable terminal does not stop the other account's ledger
            broker = ctx.broker_for(acc)
            if broker is None:
                out[acc.account_id] = {"skipped": "no read-only broker connection for this account"}
                continue
            out[acc.account_id] = run_ledger(db, broker, acc, ctx.state_dir, slot, ctx.settings.ledger).summary()
        except Exception as exc:
            if acc.account_id in gone:        # marked AND not answering: the reclaimed state, not a failure (P9)
                out[acc.account_id] = {"skipped": f"{RECLAIMED_SKIP} ({type(exc).__name__})"}
            else:
                failed.append(f"{acc.account_id}: {type(exc).__name__}: {exc}")
        finally:
            if broker is not None and hasattr(broker, "shutdown"):
                broker.shutdown()
    if failed:                                # the scheduler records the failure (health: scheduler check)
        raise RuntimeError("broker_ledger failed for " + "; ".join(failed) + f" (done: {sorted(out)})")
    return out


# ---------------------------------------------------------------------------------------------- broker tick record (BACKLOG 79)
def tick_record(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Daily, per enabled account (goldbot/data/ticks.py): the broker's ticks of every closed server day not yet on
    disk -> state/ticks/<account>/<date>.parquet (copy_ticks, read-only, paged), then retention. Health: ticks:<acc>.
    Runs only while gold is closed (daily break or weekend, `market_quiet`), time-boxed and paced, so the shared
    bridge is never busy in trading hours (trading-safety review); `slot` is not used as the time. The account's other
    instruments (multi-instrument demo, `market_watch.account_symbols`) are recorded under their own directory and only
    at the weekend (`weekend_quiet`: gold's daily break is not quiet for the US indices or energy); on a weekday each
    is reported skipped under `<account>:<symbol>`. Bounded so it cannot hold the single-threaded scheduler (outage
    2026-11-13: 22:10 to 22:47 on copy_ticks timeouts, the 22:15 backup failed as overdue): the whole run stops at
    `ticks.job_budget_s`, and an account whose last `ticks.max_page_timeouts` pulls in a row each ended on a page
    timeout or a slow page has its remaining instruments skipped for this run. The account whose gold record is
    furthest behind is pulled first (`_most_behind_first`; vantage-demo 2026-11-30: listed last, it got 401 pages of
    the budget after a holiday backlog and fell behind 2), and each account gets at most the time left divided by the
    accounts still to page (its `deadline`), so one that never finishes a day cannot starve the others; a second pass
    then gives the time left to the accounts the budget deferred, furthest behind first (a day needing more than one
    share is still written in one run), bounded by the same job deadline and `market_quiet`."""
    import time

    from goldbot.data.ticks import market_quiet, record_ticks, weekend_quiet
    if ctx.broker_for is None:
        return {"skipped": "no broker connection configured for the scheduler"}
    clock = ctx.clock or (lambda: pd.Timestamp.now("UTC"))
    if not market_quiet(clock()):
        return {"skipped": f"market open at {clock().isoformat()}: runs only in the daily break or at the weekend"}
    from goldbot.config import TickRecordSettings
    cfg = getattr(ctx.settings, "ticks", None) or TickRecordSettings()      # no settings: the defaults' budget
    deadline = clock() + pd.Timedelta(seconds=cfg.job_budget_s)
    spent = f"job budget of {cfg.job_budget_s:.0f} s spent: pulled by a later run"
    out: dict[str, Any] = {}
    failed: list[str] = []
    gone = _reclaimed(ctx)
    order = _most_behind_first(ctx.state_dir, ctx.accounts)
    paged = [a.account_id for a in order if getattr(a, "sessions", "broker") != "always_open"]
    for acc in order:
        if clock() >= deadline:
            out[acc.account_id] = {"skipped": spent}
            continue
        # review L1 of 90c6dd47: an account's share is the time left over the accounts still to page, so one that
        # cannot finish a server day never holds the whole budget run after run (it sorts first every night); a share
        # it leaves unused rolls on to the next account
        left = len(paged) - paged.index(acc.account_id) if acc.account_id in paged else 1
        share = min(deadline, clock() + (deadline - clock()) / max(left, 1))
        if getattr(acc, "sessions", "broker") == "always_open":
            # ADR 0062: its quiet hours are not gold's (it trades the weekend this job pulls in) and it has weekend
            # server days the weekday pull skips; its engine records every tick it sees (store `ticks`, its own
            # account and XAUUSD247) and its 1m bars (`bars_1m_live`, its own broker key), so its bridge is not paged
            out[acc.account_id] = {"skipped": "always open: recorded by its engine (store ticks and bars_1m_live)"}
            continue
        broker = None
        try:                                  # one unreachable terminal does not stop the other account's record
            broker = ctx.broker_for(acc)
            if broker is None:
                out[acc.account_id] = {"skipped": "no read-only broker connection for this account"}
                continue
            res = record_ticks(broker, ctx.state_dir, acc.account_id, acc.symbol, acc.server_tz, cfg, clock=clock,
                               sleep=ctx.sleep or time.sleep, deadline=share)
            out[acc.account_id] = res
            timeouts = 1 if res.get("page_timeout") else 0      # timed-out pulls in a row on this account's bridge
            for sym in account_symbols(acc)[1:]:
                key = f"{acc.account_id}:{sym}"
                if not weekend_quiet(clock()):
                    out[key] = {"skipped": "another instrument: pulled only at the weekend, when every market is shut"}
                    continue
                if clock() >= share:
                    out[key] = {"skipped": spent}
                    continue
                if timeouts >= cfg.max_page_timeouts:
                    out[key] = {"skipped": f"{timeouts} consecutive page timeouts on this account's bridge: the rest "
                                           "of its instruments wait for a later run"}
                    continue
                res = record_ticks(broker, ctx.state_dir, acc.account_id, sym, acc.server_tz, cfg, clock=clock,
                                   sleep=ctx.sleep or time.sleep, instrument=sym, deadline=share)
                out[key] = res
                timeouts = timeouts + 1 if res.get("page_timeout") else 0
        except Exception as exc:
            if acc.account_id in gone:        # marked AND not answering: the reclaimed state, not a failure (P9)
                out[acc.account_id] = {"skipped": f"{RECLAIMED_SKIP} ({type(exc).__name__})"}
            else:
                failed.append(f"{acc.account_id}: {type(exc).__name__}: {exc}")
        finally:
            if broker is not None and hasattr(broker, "shutdown"):
                broker.shutdown()
    # review N1 of eaca0513: a capped share can be shorter than one whole server day of the furthest-behind account,
    # and a deferred day is discarded (data/ticks.py), so it would never catch up. Second pass: the run time the
    # others left goes to the accounts whose gold pull was deferred by the budget (not a page timeout), furthest
    # behind first, each up to the job deadline, while the market is still quiet
    for acc in order:
        first = out.get(acc.account_id) or {}
        if "deferred" not in first or first.get("page_timeout"):
            continue
        if clock() >= deadline or not market_quiet(clock()):
            break
        broker = None
        try:
            broker = ctx.broker_for(acc)
            if broker is None:
                continue
            res = record_ticks(broker, ctx.state_dir, acc.account_id, acc.symbol, acc.server_tz, cfg, clock=clock,
                               sleep=ctx.sleep or time.sleep, deadline=deadline)
            res["written"] = list(first.get("written", [])) + list(res.get("written", []))
            res["second_pass"] = True
            out[acc.account_id] = res
        except Exception as exc:
            if acc.account_id in gone:
                out[acc.account_id] = {"skipped": f"{RECLAIMED_SKIP} ({type(exc).__name__})"}
            else:
                failed.append(f"{acc.account_id} (second pass): {type(exc).__name__}: {exc}")
        finally:
            if broker is not None and hasattr(broker, "shutdown"):
                broker.shutdown()
    if failed:                                # the scheduler records the failure (health: scheduler check)
        raise RuntimeError("tick_record failed for " + "; ".join(failed) + f" (done: {sorted(out)})")
    return out


def _most_behind_first(state_dir: Path | None, accounts: list[Any]) -> list[Any]:
    """`accounts` ordered by their newest recorded gold tick day, oldest first, so a bounded run spends its budget
    where the record lags most. No record, or an index that cannot be read, sorts first (furthest behind); ties keep
    the config order (a stable sort), so a night with every account level pulls as before."""
    from datetime import date

    from goldbot.data.ticks import read_index

    def newest(acc: Any) -> date:
        if state_dir is None:
            return date.min
        try:
            days = read_index(state_dir, acc.account_id)
        except (ValueError, OSError):             # unreadable: the pull rewrites it; never a crash of the job
            return date.min
        return max((r.server_date for r in days.values()), default=date.min)
    return sorted(accounts, key=newest)


# ---------------------------------------------------------------------------------------------- journal compaction (BACKLOG 170)
def _previous_result(state_dir: Path | None, job: str) -> dict[str, Any] | None:
    """`job`'s last recorded result from the scheduler status (aux.db, else scheduler.json); None when there is none,
    it cannot be read, or the job's last run raised (the scheduler keeps the last successful result then, which is no
    longer the previous run's; code review 2026-11-14). The caller then starts any count over: never an error of the
    job itself; the failed run is reported by health `job:<name>`."""
    if state_dir is None:
        return None
    from goldbot.db.bookkeeping import scheduler_status
    try:
        doc = scheduler_status(state_dir)
        if doc is None:
            f = Path(state_dir) / "scheduler.json"
            doc = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
    except (OSError, ValueError, sqlite3.Error):
        return None
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    entry = jobs.get(job) if isinstance(jobs, dict) else None
    if not isinstance(entry, dict) or entry.get("last_ok") is False:
        return None
    result = entry.get("last_result")
    return result if isinstance(result, dict) else None


def journal_compact(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Nightly, off the engine tick: every closed month partition (before `slot`'s UTC month) of every account's
    `decisions` journal folder is rewritten into one part (goldbot/data/compact.py: under the partition's writer lock,
    atomic, every row kept, crash-safe by manifest). The open month, which the engines write, is touched only for
    the tables in `compact.closed_days_tables` and only in its parts of closed UTC days (BACKLOG 260).
    BACKLOG 179: the same for every table in settings `compact.tables` (fills, dq_events, observe_ticks; ticks once
    measured), in that order, sharing one time box (`compact.time_box_s`; what is left is `deferred` to the next
    night, not an error) and paced (`compact.pause_s`). Totals at the top level, each table under `tables`.
    BACKLOG 242: each table also carries `deferred_streak`, the consecutive runs that deferred (health check
    `compaction` WARNs at 3), counted on from the previous result in the scheduler status."""
    import time

    from goldbot.config import CompactSettings
    from goldbot.data import compact as compact_mod
    compact_table = compact_mod.compact_table
    settings = getattr(ctx, "settings", None)
    cfg = getattr(settings, "compact", None) or CompactSettings()
    t0 = time.monotonic()
    tables: dict[str, dict[str, Any]] = {}
    for table in cfg.tables:
        left = max(cfg.time_box_s - (time.monotonic() - t0), 0.0)
        tables[table] = compact_table(ctx.store, table, before=slot, min_parts=cfg.min_parts, time_box_s=left,
                                      pause_s=cfg.pause_s, memory_limit=cfg.memory_limit, threads=cfg.threads,
                                      row_group_rows=cfg.row_group_rows,
                                      closed_days=table in cfg.closed_days_tables).summary()
    streaks = compact_mod.deferred_streaks(_previous_result(getattr(ctx, "state_dir", None), "journal_compact"),
                                           tables)
    for table, streak in streaks.items():
        tables[table]["deferred_streak"] = streak
    out: dict[str, Any] = {k: sum(int(t[k]) for t in tables.values())
                           for k in ("partitions", "parts_before", "parts_after", "rows", "recovered", "skipped",
                                     "deferred")}
    out["errors"] = [f"{name}: {e}" for name, t in tables.items() for e in t["errors"]]
    out["tables"] = tables
    out["duration_s"] = round(time.monotonic() - t0, 3)
    if out["errors"]:                         # the scheduler records the failure (health: job:journal_compact)
        raise RuntimeError(f"journal_compact failed for {out['errors']} (done: {out['partitions']} partitions)")
    return out


# ---------------------------------------------------------------------------------------------- backups (state store step 2)
def _backup_args(ctx: JobContext) -> tuple[Any, Callable[[str], str | None]]:
    from goldbot.ops import backup as backup_mod
    if ctx.get_secret is not None:
        get_secret = ctx.get_secret
    else:
        from goldbot.ops.accounts import get_secret
    return backup_mod.BackupPaths.from_settings(ctx.settings, ctx.state_dir), get_secret


def backup(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Daily: SQLite (online backup API), state JSON, trial registry, models and the brain's own Parquet -> restic,
    encrypted, to Oracle Object Storage, append only (retention runs from the owner's Mac,
    scripts/backup_retention.sh); state/backup_last.json (health: backup_age, backup_prune)."""
    from goldbot.ops import backup as backup_mod
    paths, get_secret = _backup_args(ctx)
    b = ctx.settings.backup
    try:
        return backup_mod.backup_job(paths, get_secret, host=b.host, timeout_s=b.timeout_s)
    finally:   # also after a failed backup: a full bucket is a likely cause (health: object_storage, BACKLOG 67)
        try:
            from goldbot.ops import storage_size
            storage_size.record_size(ctx.state_dir, get_secret)
        except Exception as exc:   # the probe must never replace the backup's own result or error
            log.warning("object storage probe failed: %s", type(exc).__name__)


def restore_drill(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Weekly: restore the latest snapshot to a temp dir, verify checksums, integrity_check, schema versions, row
    counts and model artefacts, `restic check` a data subset; state/restore_drill_last.json (health: restore_drill)."""
    from goldbot.ops import backup as backup_mod
    paths, get_secret = _backup_args(ctx)
    b = ctx.settings.backup
    return backup_mod.drill_job(paths, get_secret, host=b.host, check_subset=b.check_subset, timeout_s=b.timeout_s)


# ---------------------------------------------------------------------------------------------- wiring
def _limits_job(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    from goldbot.ops.limits_job import limits_job
    return limits_job(ctx, slot)


def daily_review(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """The daily learning-ops review of the opportunity day before `slot` (research/daily_review.py) over the enabled
    accounts with exploration on; issue text goes to GitHub with the keyring's github-token, else to state."""
    from goldbot.ops.report_days import day_before
    from goldbot.research.daily_review import run_daily_review, sink_for, summary, trials_left
    hosts = {a.account_id: a.broker for a in ctx.accounts if a.exploration.enabled}
    if not hosts:
        return {"skipped": "no enabled account has exploration on"}
    review = run_daily_review(settings=ctx.settings, state_dir=ctx.state_dir, store=ctx.store, hosts=hosts,
                              day=day_before(slot), now=slot, sink=sink_for(ctx.settings, ctx.get_secret),
                              trials_left=trials_left(ctx.settings, ctx.trials, slot))
    return summary(review)


def loop_check(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """R140: the daily feedback-loop check (goldbot/ops/checks/loop.py); when it is not ok, a comment on the open
    GitHub issue labelled `ci-loop` (or a new one) with the keyring's github-token, else the text stays in state.
    Reads only; the health alert path carries the same check every pass."""
    from goldbot.ops.checks.loop import run_loop_check
    from goldbot.research.daily_review import sink_for
    return run_loop_check(ctx.state_dir, slot, ctx.settings, sink_for(ctx.settings, ctx.get_secret))


def findings_check(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Owner 2026-11-20, "feedback must close itself": every row of the findings register re-measured; what changed
    goes out once a day on the status issue (goldbot/ops/findings.py). GitHub reads and the comment use the keyring's
    github-token; without one the GitHub checks read can't check and the events stay pending. Reads only."""
    from goldbot.ops.findings import run_findings_check
    from goldbot.ops.github_issues import GitHubIssues
    from goldbot.research.daily_review import sink_for
    sink = sink_for(ctx.settings, ctx.get_secret)
    github = sink if isinstance(sink, GitHubIssues) else None
    return run_findings_check(ctx.state_dir, slot, ctx.settings, sink, github=github)


def registry_outbox(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Incident 2026-11-18: "the brain clears the outbox whenever the release holds its rows, without waiting for the
    weekly sync" (registry_sync.check_outbox; read-only on the release). Skipped without a github-token."""
    if ctx.check_outbox is None:
        return {"skipped": "no github-token: the release cannot be read"}
    return ctx.check_outbox(ctx.trials.path)


def weekly_review(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """The weekly review (research/weekly_review.py) of the seven days before `slot`: the ranked action list in aux.db
    review_actions, the backlog issue (github-token from the keyring, else state), registered stops only. The ranking
    is built here, as the API and the reports build it, and handed in as figures (ADR 0053 6f: research never imports
    it); an unreadable ranking is reported and the rest of the review still runs."""
    from goldbot.api.schema import RankingView
    from goldbot.research.daily_review import sink_for
    from goldbot.research.weekly_review import run_weekly_review, summary
    from goldbot.telegram.ranking_text import load_ranker
    week_view: RankingView | None = None
    life_view: RankingView | None = None
    try:
        ranker = load_ranker(ctx.state_dir, slot)
        week_view, life_view = ranker("7d"), ranker("all")
    except Exception as exc:              # noqa: BLE001 - a broken ledger source must not stop the stops and proposals
        log.warning("weekly review: ranking unreadable (%s)", type(exc).__name__)
    review = run_weekly_review(settings=ctx.settings, state_dir=ctx.state_dir, week_view=week_view,
                               life_view=life_view, now=slot, sink=sink_for(ctx.settings, ctx.get_secret))
    return summary(review)


def registry_rows(aux: Database) -> list[Any]:
    """The hot-loaded registry's rows when its chain verifies, else none (logged): an altered registry is never read."""
    from goldbot.engine import arm_registry
    try:
        rows = arm_registry.read_rows(aux)
    except (sqlite3.Error, OSError) as exc:
        log.warning("arm lifecycle: hot-loaded registry unreadable (%s): its arms are not read tonight",
                    type(exc).__name__)
        return []
    if (why := arm_registry.chain_break(rows)) is not None:
        log.warning("arm lifecycle: hot-loaded registry chain broken (%s): its arms are not read tonight", why)
        return []
    return rows


def arm_lifecycle(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Build 2 (owner directive 2026-11-18; research/arm_lifecycle.py): the kill-only read and decision of every
    decided arm on the demo probe_only exploring hosts for the day before `slot`. The matched controls are the strategy
    ranking's pairing, built here as the API builds it and handed in (ADR 0053 6f: research never imports it); the
    arms are the ARM-SPEC, the discovered arms and the hot-loaded registry's rows. A discovered learning arm's read
    gets the engines' journal (`arm_registry_bracket_void`, `arm_registry_control_changed`) and the recompute from
    their stored minutes (`arm_integrity.integrity_inputs`), so its voids and its integrity kill act, and its read is evidence only
    when the journal and the minutes cover every candidate. A RETIRE goes to
    aux.db exploration_arm_status, which the engines read once a minute. Never a real-money account."""
    from goldbot.api.strategy_labels import load_catalog
    from goldbot.engine import exploration as X
    from goldbot.ops.accounts import exploration_arm_caps
    from goldbot.ops.report_days import day_before
    from goldbot.research import arm_integrity
    from goldbot.research.arm_lifecycle import run, summary
    from goldbot.research.arms import Arm, load_arms
    if not ctx.settings.research.arm_lifecycle.enabled:
        return {"skipped": "research.arm_lifecycle.enabled is false"}
    demo = [a for a in ctx.accounts if a.exploration.enabled and a.mode == "demo" and a.probe_only]
    if not demo:
        return {"skipped": "no demo probe_only account has exploration on"}
    caps: dict[str, float] = {}
    for a in demo:
        for arm_id, cap in exploration_arm_caps(a).items():
            caps[arm_id] = max(cap, caps.get(arm_id, 0.0))
    arms: dict[str, Arm] = {a.id: a for a in load_arms(X.SPEC_PATH, check_hash=False)}
    if X.SPEC_ARMS_PATH.exists():
        arms.update({a.id: a for a in load_arms(X.SPEC_ARMS_PATH, check_hash=False) if a.id not in arms})
    aux = Database.open(ctx.state_dir, "aux")
    for r in registry_rows(aux):
        if r.arm_id in arms:
            continue
        try:                                     # R9: one bad row is left out alone, the rest are read
            arms[r.arm_id] = X.spec_arm_row(json.loads(r.row))
            caps[r.arm_id] = max(r.max_loss, caps.get(r.arm_id, 0.0))
        except (ValueError, TypeError) as exc:
            log.warning("arm lifecycle: hot-loaded row %s unreadable (%s): not read tonight", r.arm_id,
                        type(exc).__name__)
    cat = load_catalog()
    controls = {k: v.control_arm for k, v in cat.arms.items() if v.control_arm}
    # a discovered learning arm's voids (amendment 2026-11-18 4, 5.1 (5), 2.2): the engines' journal and the bracket
    # recomputed from the minutes each engine stored, as it held them at the decision; read only when one is decided
    # hosts: account -> (broker, symbol); the night reads the account's own live key (books.live_key: account, symbol)
    # and the broker's legacy key under it (account_bars.live_rows). Sharers: before the per-account key every account
    # of any mode or role on a host's broker key (books.legacy_live_key: broker, symbol) wrote the minutes the night
    # reads, so for a candidate decided then their late minutes void too (quant re-check of 5a9c15ba). Enabled or not:
    # one disabled tonight may have written inside READ_DAYS (quant and code review of 6fec4099); `keys` lets the
    # night read dq_events evidence from accounts the config has on no other key. A candidate with a boot id needs
    # none of them: its window is proven its own engine's (ADR 0091)
    keys = {a.account_id: (a.broker, a.symbol) for a in ctx.accounts}
    night = arm_integrity.integrity_inputs(ctx.store, {a.account_id: (a.broker, a.symbol) for a in demo},
                                           list(arms.values()), now=slot, db=aux,
                                           sharers=arm_integrity.key_sharers(keys), keys=keys)
    reads = run(aux, hosts={a.account_id: a.broker for a in demo},
                arms=list(arms.values()), controls=controls, caps=caps, day=day_before(slot), now=slot,
                journal=night.journal, recompute=night.recompute, hosts_read=night.hosts)
    return summary(reads)


def twin_report(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Autonomous cycle 2026-12-05 (research/twin_report.py): "REPORT ONLY, K 0: it never decides, retires, freezes or
    sizes anything". Per broker, every arm of the demo probe_only accounts' learning cohorts (ADR 0095; spec-retired, so
    arm_lifecycle never reads them) against its random control (the ARM-SPEC's named control, else the strategy
    catalogue's pairing, else its learning block's), for the day before `slot` -> aux.db twin_report. Every running
    learning arm registered on such an account is a member too, from its learning `since`, cohort or not (scorecard
    2026-12-15: GD-1, the only arm that can send, had no row). The result also counts the arm_lifecycle_terms and
    arm_lifecycle_reads rows written in the last 7 days (the scorecard's check that the decided path still produces
    anything). Never a real-money account."""
    from goldbot.api.strategy_labels import load_catalog
    from goldbot.engine import exploration as X
    from goldbot.ops.report_days import day_before
    from goldbot.research import twin_report as T
    from goldbot.research.arms import Arm, load_arms
    if not ctx.settings.research.twin_report.enabled:
        return {"skipped": "research.twin_report.enabled is false"}
    from goldbot.research.arm_lifecycle import _learning, decided
    arms: dict[str, Arm] = {a.id: a for a in load_arms(X.SPEC_PATH, check_hash=False)}
    if X.SPEC_ARMS_PATH.exists():
        arms.update({a.id: a for a in load_arms(X.SPEC_ARMS_PATH, check_hash=False) if a.id not in arms})
    members: dict[str, dict[str, str | None]] = {}
    # broker -> arm -> the accounts whose cohort or learning set names it: gbp_per_r reads their fills only (quant RF3)
    accounts: dict[str, dict[str, set[str]]] = {}
    currencies: dict[str, set[str | None]] = {}
    for a in ctx.accounts:
        if not (a.exploration.enabled and a.mode == "demo" and a.probe_only):
            continue
        cohort = a.exploration.cohort
        # a running learning arm registered here (GD-1: its prereg's arm-vs-control read), from its learning since
        learning = {arm_id: block.since for arm_id in a.exploration.arms
                    if (arm := arms.get(arm_id)) is not None and arm.role == "learning" and decided(arm)
                    and (block := _learning(arm)) is not None}
        if cohort is None and not learning:
            continue
        currencies.setdefault(a.broker, set()).add(a.currency)
        m = members.setdefault(a.broker, {})
        joins = [(i, cohort.since) for i in cohort.arms] if cohort is not None else []
        joins += learning.items()
        for arm_id, since in joins:               # the earliest window naming it on the broker opens it
            m[arm_id] = min(m.get(arm_id) or since, since)
            accounts.setdefault(a.broker, {}).setdefault(arm_id, set()).add(a.account_id)
    aux = Database.open(ctx.state_dir, "aux")
    recent = T.recent_lifecycle_writes(aux, slot)
    if not members:
        return {"skipped": "no demo probe_only account has a learning cohort or a running learning arm", **recent}
    catalogue = {k: v.control_arm for k, v in load_catalog().arms.items() if v.control_arm}
    # gbp_per_r's account currency: the one every cohort account of the broker declares, else None (undeclared/mixed)
    currency = {b: next(iter(c)) if len(c) == 1 else None for b, c in currencies.items()}
    rows = T.run(aux, members=members, arms=arms, named=named_controls(), catalogue=catalogue, accounts=accounts,
                 day=day_before(slot), now=slot, currency=currency)
    return {**T.summary(rows), **recent}


def tva_scores(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """The TradingView author ideas' nightly shadow score (research/tv_ideas.py): costs from the canonical broker's
    cost table (`research_costs`, priors before one exists), minutes from its own feeds. Reporting only."""
    from goldbot.research.tv_ideas import ScoreCosts, run_job
    found = canonical_cost_table(ctx.settings, ctx.accounts, ctx.state_dir)
    costs = ScoreCosts.from_research(ctx.settings, found[0] if found is not None else None)
    return run_job(ctx.settings, ctx.state_dir, store=ctx.store, accounts=ctx.accounts, slot=slot, costs=costs)


def har_days(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """N-3: the next trading day's HAR forecast row (research/har_abstention.py); fails when it cannot write one."""
    from goldbot.research.har_abstention import run_job
    return run_job(ctx, slot)


def swap_reconcile(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """BACKLOG 175: every closed weekend hold of a seven-night (crypto) book not reconciled yet, its broker swap (the
    exploration ledger, from the deals) against the seven-night projection, stored once in aux.db
    (ops/swap_reconcile.py; health `swap_reconcile` warns past `costs.swap_reconcile_tolerance`). Reads only: never a
    broker or an order; no weekend hold, nothing written."""
    from goldbot.ops.swap_reconcile import run
    return run(ctx.state_dir, ctx.accounts, tolerance=ctx.settings.costs.swap_reconcile_tolerance, now=slot)


def monthly_review(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """R142: the review of the calendar month (UTC) before `slot` (ops/monthly_review.py) over the configured accounts;
    the issue goes to GitHub with the keyring's github-token, else to state. Reads only: never a broker or an order."""
    from goldbot.ops.monthly_review import issue_sink, run_monthly_review, summary
    review = run_monthly_review(settings=ctx.settings, state_dir=ctx.state_dir, slot=slot,
                                account_ids=[a.account_id for a in ctx.accounts], trials=ctx.trials,
                                sink=issue_sink(ctx.settings, ctx.get_secret))
    return summary(review)


def long_history_refresh(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """BACKLOG 251: the engine store's complete days appended to the 1d/1w long daily history (ops/long_history.py),
    so a live 1d/1w arm's warm-up keeps reaching the engine window. Writes only that file, atomically."""
    from goldbot.ops.long_history import refresh_job
    return refresh_job(ctx.settings, ctx.store, ctx.accounts, slot)


def news_coverage(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """BACKLOG 212: the news collector's coverage readout and outage check (goldbot/data/news_coverage.py)."""
    from goldbot.data.news_coverage import run
    return run(ctx.store, slot)


DISCOVERY_WARN_SHARE = 0.8          # the night's health warns once it uses more than this share of budget_s
# the SRE's memory budget for the child (SRE GO 2026-11-18, "MemoryMax about 2 GB"; 1.2 GB measured in the brain dry
# run). No per-child cgroup MemoryMax without a unit change on the host (Delegate=yes), so the hard bound stays
# RLIMIT_DATA memory_mb (4 GB) + oom_score_adj 500 (ops/bounded.py); this is the early warning below it
DISCOVERY_RSS_WARN_MB = 2048.0


def discovery_nightly(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """ADR 0090: the bounded discovery night (research/autodisc/discovery.py) in a child process at
    research.discovery.nice under memory_mb, killed at budget_s + kill_grace_s (ops/bounded.py), so the single-threaded
    scheduler and the engines on the brain keep their CPU (ADR 0083's reasons). Off: skipped without a child. A killed
    or failed child writes a discovery_runs row and fails the job (health shows it); its K is in the ledger and the
    next night's sync counts it (and job:discovery_nightly FAILs, which the health -> Telegram path tells the owner).
    The result carries the child's elapsed time and peak RSS; the health line warns past 80 % of budget_s and past the
    SRE's 2 GB memory budget (DISCOVERY_RSS_WARN_MB)."""
    cfg = ctx.settings.research.discovery
    if cfg.stopped:                       # plan 2026-11-25 S6: no child, no run row
        return {"skipped": "research.discovery.stopped (plan 2026-11-25 S6: discovery stops; no run is logged)"}
    if not cfg.enabled:
        return {"skipped": "research.discovery.enabled is false (ADR 0090: on per host with bars_path)"}
    from goldbot.ops import bounded
    from goldbot.research.autodisc.discovery import record_failed, run_job
    out = bounded.run_bounded(run_job, (ctx.settings, ctx.state_dir, slot), budget_s=cfg.budget_s + cfg.kill_grace_s,
                              nice=cfg.nice, memory_mb=cfg.memory_mb)
    if not out.ok:
        record_failed(ctx.state_dir, slot, "killed" if out.timed_out else "failed", out.error or "no error text")
        raise RuntimeError(f"discovery_nightly: {out.error}")
    res = dict(cast(dict[str, Any], out.value))
    res |= {"elapsed_s": round(out.elapsed_s, 1),
            "max_rss_mb": None if out.max_rss_mb is None else round(out.max_rss_mb, 1)}
    if "health" in res and out.elapsed_s > DISCOVERY_WARN_SHARE * cfg.budget_s:
        res["health"] = (f"WARN: {out.elapsed_s:,.0f} s is over 80 % of budget_s {cfg.budget_s:,.0f} s (lower "
                         f"population or drop a timeframe); {res['health']}")
    if "health" in res and out.max_rss_mb is not None and out.max_rss_mb > DISCOVERY_RSS_WARN_MB:
        res["health"] = (f"WARN: peak RSS {out.max_rss_mb:,.0f} MB is over the {DISCOVERY_RSS_WARN_MB:,.0f} MB budget "
                         f"(hard cap RLIMIT_DATA {cfg.memory_mb:,} MB; lower population or drop a timeframe); "
                         f"{res['health']}")
    return res


def named_controls(path: Path | None = None) -> dict[str, str]:
    """Strategy arm -> its named random control from the ARM-SPEC (a learning arm's `learning.control`, or a control
    row's params.control "learning:<id>,<id>" or "replay:<id>"); arms with none fall back to their style's controls in
    the self-retrain. "RBRC15 is RBR15's named control" (prereg-2026-11-24-self-retrain.md; its row's control is
    "replay:RBR15"; erratum prereg-amendment-2026-12-07-rbr15-control-erratum.md)."""
    import yaml

    from goldbot.research import arms as arm_spec
    prefixes = (arm_spec.LEARNING_CONTROL_PREFIX, "replay:")
    raw = yaml.safe_load(Path(arm_spec.REPO_ROOT / "config" / "exploration_arms.yaml" if path is None else path)
                         .read_text()) or {}
    out: dict[str, str] = {}
    for r in raw.get("arms", []):
        if not isinstance(r, dict) or "id" not in r:
            continue
        lrn = r.get("learning")
        if isinstance(lrn, dict) and isinstance(lrn.get("control"), str):
            out[str(r["id"])] = lrn["control"]
        named = (r.get("params") or {}).get("control") if r.get("role") == "control" else None
        prefix = next((p for p in prefixes if isinstance(named, str) and named.startswith(p)), None)
        if prefix is not None:
            for a in str(named).removeprefix(prefix).split(","):
                out.setdefault(a.strip(), str(r["id"]))
    return out


def self_retrain(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Sunday (owner 2026-11-24; research/self_retrain.py, prereg-2026-11-24-self-retrain.md, sr-v2): per broker the
    reads (`compute_broker`), ONE gate over every (broker, arm) of the run (`decide`: Holm across the run's judged
    pairs), the K rows (one per judged pair, at least one when any arm was fitted) written BEFORE any status change
    (`apply`; unwritten: nothing becomes active), the run recorded (aux.db self_retrain_runs). Switched off: a
    `disabled` row and every active model demoted, so health says learning is off.
    ADR 0116 (failure isolation, 2026-11-30): the run reads only `learning_brokers` (the enabled accounts with
    exploration on, minus research.self_retrain.retired_brokers). A broker with rows in exploration_obs outside that
    list is never read (its journal, store, minutes and rows), has no run row and no judged pair, so its failure can
    never hold the enabled brokers; its active models are demoted (fail closed: nothing serves that no run watches):
    "broker retired: no enabled account" when the ADR lists it, else "broker dropped: not retired by ADR (exploration
    off?)" and the run WARNs, as it does when no broker is left ("learning must never be silently off").
    F4 (prereg section 3 amendment 2026-11-30): "when a run broker's read fails, every pre-named arm registered on that
    broker enters the run's Holm family at p = 1 (m may exceed MAX_JUDGED); its unread pairs book no K and its active
    models are demoted. Other brokers' pairs may activate" (`unread_prenamed`), instead of holding every broker.
    Prereg section 3 note 2026-12-02: "A run broker whose read finds no gold candidate with a full horizon by the
    cutoff (r2 voids excluded) is a skip: none of its pairs is read or enters the Holm family, and its active models
    are demoted. A broker with at least one such candidate and 0 r2 labels is a failed read under F4." The skip
    (sr.SKIP_NO_LABELS) is recorded in its row and named by health without "run failed"; the failed read is
    sr.LabelsMissing on the error path below, like any other exception in a read, recorded with its own status
    sr.LABELS_MISSING (diagnostics 2026-12-02) so health names it."""
    from goldbot.research import self_retrain as sr
    from goldbot.research.exploration_data import model_cutoff
    db = Database.open(ctx.state_dir, "aux")
    cutoff, activation = model_cutoff(slot)
    now = ctx.clock() if ctx.clock is not None else pd.Timestamp.now(tz="UTC")
    activation = max(activation, model_cutoff(now)[1])        # a catch-up run activates at the NEXT Sunday open
    cfg = ctx.settings.research.self_retrain
    brokers = learning_brokers(ctx)
    retired: dict[str, dict[str, Any]] = {}
    warns: list[str] = [] if brokers else ["learning off: no enabled exploring broker"]
    try:
        with db.connection() as conn:
            seen = {str(b) for (b,) in conn.execute("SELECT DISTINCT broker FROM exploration_obs "
                                                     "WHERE broker IS NOT NULL")}
        for broker in sorted(seen - set(brokers)):
            listed = broker in cfg.retired_brokers
            reason = "broker retired: no enabled account" if listed else \
                "broker dropped: not retired by ADR (exploration off?)"
            try:                   # quant L2: a failed demotion is reported, never a hold on the enabled brokers
                retired[broker] = {"demoted": sr.demote_broker(db, broker, reason), "listed": listed}
            except Exception as exc:   # noqa: BLE001 - logged; its models are demoted on the next run
                log.exception("self-retrain: demoting the models of %s broker %s failed",
                              "retired" if listed else "dropped", broker)
                retired[broker] = {"demoted": None, "listed": listed, "error": type(exc).__name__}
        if dropped := [b for b, r in retired.items() if not r["listed"]]:
            warns.insert(0, f"broker(s) {', '.join(dropped)} dropped from self-retrain without a retirement record "
                            "(research.self_retrain.retired_brokers, ADR 0116): their active models demoted")
        if not cfg.enabled:
            demoted = sr.demote_all(db, "research.self_retrain.enabled is off")
            for broker in brokers:
                sr.record_failure(db, broker=broker, slot=slot, cutoff=cutoff, status="disabled", error="switched off")
            return {"enabled": False, "demoted": demoted, "health": "WARN: self-retrain switched off"}
        if not cfg.serve:
            sr.demote_all(db, "research.self_retrain.serve is off")
        _, held = evidence_exclusions(ctx, db, slot, brokers=brokers)
        controls, rules = named_controls(), sr.arm_rules()
        with db.connection() as conn:
            # a retired broker's journal is never read (ADR 0116): only the books whose rows this run reads
            accounts = {str(a) for (a, b) in conn.execute("SELECT DISTINCT account_id, broker FROM exploration_obs")
                        if b in brokers}
        # quant S1: a book's replay record truncated by the daily cap voids that (account, UTC day); unreadable: fail
        capped = sr.capped_days(ctx.store, accounts, start=sr.CAP_FROM, end=slot)
    except Exception as exc:       # noqa: BLE001 - fail closed and recorded: health WARNs on the failed run
        log.exception("self-retrain: run setup failed")
        for broker in brokers or ["unknown"]:
            sr.record_failure(db, broker=broker, slot=slot, cutoff=cutoff, status="error",
                              error=f"setup:{type(exc).__name__}: {exc}")
        return {"error": f"setup:{type(exc).__name__}"}
    try:                           # quant S5: nominal snapshots admitted only when audited clean; failure: none admitted
        from goldbot.research.snapshot_audit import audit
        symbol_of = gold_symbols(ctx.accounts)      # vantage: XAUUSD+ (label unlock: never the XAUUSD default)
        audited = audit(db, ctx.store, since=sr.NOMINAL_FROM, symbol_of=symbol_of, brokers=brokers)   # quant L1
        nominal_ok: set[str] = set(audited["clean"])
        rank3: set[str] = set(audited.get("rank3_beyond_24h", set()))      # quant H2 of #451: counted every run
        audit_counts: dict[str, Any] = audited["counts"]
    except Exception as exc:       # noqa: BLE001 - written-pit rows only this run, reported
        log.warning("self-retrain: nominal snapshot audit failed (%s): no nominal snapshot admitted", type(exc).__name__)
        nominal_ok, audit_counts, rank3 = set(), {"error": type(exc).__name__}, set()
    early_ok: set[str] = set()
    if sr.SR_V3.nominal_early_brokers:      # the sr-v3 census only (counts): early rows of a broker that passed
        try:
            from goldbot.research.snapshot_audit import live_feed_audit
            early_ok = set(live_feed_audit(db, ctx.store, before=sr.SR_V3.nominal_from,
                                           brokers=[b for b in sr.SR_V3.nominal_early_brokers if b in brokers],
                                           symbol_of=gold_symbols(ctx.accounts))["clean"])
        except Exception as exc:   # noqa: BLE001 - the census then admits no early row
            log.warning("self-retrain: live-feed audit failed (%s): no early nominal row in the census",
                        type(exc).__name__)
    reads: list[dict[str, Any]] = []
    out: dict[str, Any] = {}
    counted = sr.count_only_arms(ctx.accounts)     # quant C7: vantage pairs of rl-v1's arms, counts only, never judged
    for broker in brokers:
        try:                       # one broker's failure never skips another's read
            rd = sr.compute_broker(db, broker=broker, cutoff=cutoff, holdout=ctx.settings.research.holdout_window(),
                                   named_controls=controls, rules=rules, held_out=held, nominal_ok=nominal_ok,
                                   capped=capped, rank3_beyond_24h=rank3, count_only=counted.get(broker, ()))
            reads.append(rd)
        except Exception as exc:   # noqa: BLE001 - recorded: health WARNs on a failed run
            log.exception("self-retrain failed for broker %s", broker)
            sr.record_failure(db, broker=broker, slot=slot, cutoff=cutoff,
                              status=sr.LABELS_MISSING if isinstance(exc, sr.LabelsMissing) else "error",
                              error=f"{type(exc).__name__}: {exc}")
            demoted = sr.demote_broker(db, broker, f"read failed in the run of {cutoff:%Y-%m-%d}: fail closed")
            out[broker] = {"error": type(exc).__name__, "demoted": demoted}
            continue
        try:                       # label unlock: per-(broker, class, tf) counts, sr-v2 and the sr-v3 census (0 K)
            rd["cells"] = sr.cells(db, broker=broker, by_tf=rd["counts"].get("by_tf", {}))
            if sr.SR_V3.nominal_early_brokers:
                _, c3 = sr.load_rows(db, broker=broker, cutoff=cutoff, holdout=ctx.settings.research.holdout_window(),
                                     held_out=held, nominal_ok=nominal_ok | early_ok, capped=capped, spec=sr.SR_V3,
                                     rank3_beyond_24h=rank3)
                rd["cells_sr_v3"] = sr.cells(db, broker=broker, by_tf=c3["by_tf"], spec=sr.SR_V3)
            else:                  # the same admission as sr-v2 while no broker passed the revision audit
                rd["cells_sr_v3"] = [c | {"spec": sr.SR_V3.version} for c in rd["cells"]]
        except Exception as exc:   # noqa: BLE001 - counts are a report; the run goes on without them
            log.warning("self-retrain: cell counts for %s failed (%s)", broker, type(exc).__name__)
    failed = sorted(b for b, o in out.items() if "error" in o)
    # F4: each failed broker's pre-named arms complete the Holm family at p = 1 (its models were demoted above)
    unread = {b: unread_prenamed(ctx, db, b, sr.PRENAMED) for b in failed}
    decisions = sr.decide(reads, serve=cfg.serve, unread=[(b, a) for b, arms in unread.items() for a in arms])
    holm_m = sum(1 for d in decisions.values() if d["judged"]) + sum(len(a) for a in unread.values())
    judged = [k for k, d in decisions.items() if d["judged"]]
    fitted = any(v["model"] is not None for rd in reads for v in rd["arms"].values())
    k_ok, k_rows = True, 0
    if fitted:                     # K = judged pairs (at least 1: the run looked), written before any status change
        try:
            # code review L4: a rerun of the same slot books no second row for a pair already booked
            have = {r.get("config_hash") for r in (getattr(ctx.trials, "by_family", lambda _f: [])(sr.REGISTRY_FAMILY))}
            from goldbot.research.registry import config_hash
            for broker, arm in judged or [("-", "-")]:
                d = decisions.get((broker, arm))
                config = {"spec": sr.SPEC_VERSION, "cutoff": cutoff.isoformat(), "broker": broker, "arm": arm}
                if config_hash(config) in have:
                    k_rows += 1
                    continue
                ctx.trials.record(
                    agent_id="self_retrain", family=sr.REGISTRY_FAMILY, rule_ref=sr.PREREG,
                    config=config,
                    feature_version=sr.SPEC_VERSION,
                    rationale="weekly self-retrain: one judged (broker, arm) of the run (Holm across the run)",
                    results={"n_judged": len(judged), "holm_m": holm_m,
                             **({"p_holm": d["p_holm"], "gate_pass": d["gate_pass"]} if d is not None else {})})
                k_rows += 1
        except Exception as exc:   # noqa: BLE001 - fail closed: nothing becomes active on an unbooked look
            log.warning("self-retrain: K rows not written (%s): nothing becomes active", type(exc).__name__)
            k_ok = False
    for rd in reads:
        try:
            out[rd["broker"]] = sr.apply(db, rd, decisions, slot=slot, cutoff=cutoff, activation=activation,
                                         k_ok=k_ok)
        except Exception as exc:   # noqa: BLE001 - recorded
            log.exception("self-retrain: writing broker %s failed", rd["broker"])
            sr.record_failure(db, broker=rd["broker"], slot=slot, cutoff=cutoff, status="error",
                              error=f"apply:{type(exc).__name__}: {exc}")
            out[rd["broker"]] = {"error": type(exc).__name__}
    with db.connection() as conn:
        status, reason = sr.health(sr.latest_runs(conn), slot, enabled=True)
    if warns:                      # quant C1 on 023727d2: a dropped broker or no broker at all is never an OK run
        status, reason = "warn", "; ".join([*warns, reason])
    candidates = sorted(f"{b}:{a}" for (b, a), d in decisions.items()
                        if d["status"] == "active" and k_ok)
    if candidates:
        log.warning("self-retrain: re-activation candidate(s) %s (nothing trades; learning-class route)", candidates)
    return {"brokers": out, "cutoff": cutoff.isoformat(), "activation": activation.isoformat(),
            "reactivation_candidates": candidates, "n_judged": len(judged), "nominal_audit": audit_counts,
            "capped_days": len(capped), "hold": None, "holm_unread": unread, "holm_m": holm_m, "retired": retired,
            "k_rows": k_rows, "k_ok": k_ok, "health": f"{status.upper()}: {reason}"}


def monthly_walkforward(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """The 1st of the month (ADR 0106 decision 7; research/monthly_walkforward.py): every configured trainer refits on
    data before 00:00 UTC that day and records its run manifests in models/manifests/. Never promotes."""
    from goldbot.research import monthly_walkforward as mwf
    return mwf.run(slot, trainers=ctx.settings.model_quality.monthly_trainers,
                   manifests_root=Path(ctx.settings.research.models_dir) / "manifests")


def rl_update(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Not scheduled since 2026-12-11 (rl-v1 closed 2026-12-05, learning_contract.CLOSED_SPECS); was:
    daily at 21:15 UTC (rl-v1 card section 3; research/rl_update.py): shadow decisions, then one posterior per
    enabled demo probe_only account and variant on the replay targets resolved by 21:00 UTC, each through the
    pre-serve check. Nothing without an aux.db; nothing is published while dp-v1 v0 is not served (reported in
    `not_started`). Learning versions only: 0 K, never evidence; nothing here sends an order."""
    from goldbot.db.connection import db_path
    from goldbot.research import rl_update as R
    if not db_path(ctx.state_dir, "aux").exists():
        return {}
    now = ctx.clock() if ctx.clock is not None else pd.Timestamp.now(tz="UTC")
    # the daily chain (quant M5): rl_shadow wrote the shadow rows and rl_targets the targets of this cutoff; a broker
    # without the targets mark is not fitted (`not_started`)
    out = R.update_and_publish(Database.open(ctx.state_dir, "aux"), now, accounts=ctx.accounts, shadow=False,
                               require_targets=True)
    return {k: v for k, v in out.items() if k != "rows"} | {"rows": len(out["rows"])}


def rl_shadow(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Not scheduled since 2026-12-11 (rl-v1 closed 2026-12-05, learning_contract.CLOSED_SPECS); was:
    daily at 21:05 UTC, the rl-v1 chain's first step (research/rl_update.shadow_step): one row per (event, variant)
    for the events up to the 21:00 cutoff, then the cutoff's shadow mark. Research only: nothing here sends an order."""
    from goldbot.db.connection import db_path
    from goldbot.research import rl_update as R
    if not db_path(ctx.state_dir, "aux").exists():
        return {}
    now = ctx.clock() if ctx.clock is not None else pd.Timestamp.now(tz="UTC")
    return R.shadow_step(Database.open(ctx.state_dir, "aux"), now, accounts=ctx.accounts)


def rl_targets(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Not scheduled since 2026-12-11 (rl-v1 closed 2026-12-05, learning_contract.CLOSED_SPECS); was:
    daily at 21:10 UTC, the rl-v1 chain's second step (goldbot/ops/rl_targets.py): the replay targets of the days
    settled by the 21:00 UTC cutoff, after rl_shadow's mark. Research only: writes policy_replay_targets, never an
    order or a posterior."""
    from goldbot.db.connection import db_path
    from goldbot.ops import rl_targets as T
    if not db_path(ctx.state_dir, "aux").exists():
        return {}
    now = ctx.clock() if ctx.clock is not None else pd.Timestamp.now(tz="UTC")
    return T.run(Database.open(ctx.state_dir, "aux"), now, accounts=ctx.accounts)


def geo_label(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Not scheduled since 2026-12-14 (geo-v1 closed 2026-12-12, learning_contract.CLOSED_SPECS); was:
    geo-v1 card section 10, daily at 23:35 UTC (goldbot/ops/geo_jobs.py): template labels, kill rule, auto-revert."""
    from goldbot.ops import geo_jobs
    return geo_jobs.geo_label(ctx, slot)


def geo_finetune(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Not scheduled since 2026-12-14 (geo-v1 closed 2026-12-12, learning_contract.CLOSED_SPECS); was:
    geo-v1 card section 10, daily at 23:50 UTC (goldbot/ops/geo_jobs.py): the served model's nightly fine-tune."""
    from goldbot.ops import geo_jobs
    return geo_jobs.geo_finetune(ctx, slot)


def geo_refit(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """Not scheduled since 2026-12-14 (geo-v1 closed 2026-12-12, learning_contract.CLOSED_SPECS); was:
    geo-v1 card section 10, Sunday 15:30 UTC (goldbot/ops/geo_jobs.py): the weekly full refit."""
    from goldbot.ops import geo_jobs
    return geo_jobs.geo_refit(ctx, slot)


def sr_v4_cost_inputs(ctx: JobContext, slot: pd.Timestamp) -> dict[str, Any]:
    """sr-v4 Phase B live cost inputs (goldbot/ops/sr_v4_cost_inputs.py): next session day's slip rows + DTB3."""
    from goldbot.ops import sr_v4_cost_inputs as C
    return C.job(ctx, slot)


JOBS: dict[str, Callable[[JobContext, pd.Timestamp], dict[str, Any]]] = {
    "nightly_costs": nightly_costs,
    "cost_refresh_check": cost_refresh_check,     # ADR 0084 point 6: refresh_due over 10 session days (read-only)
    "saturday_retrain": saturday_retrain,
    "calendar_archive": calendar_archive,
    "calendar_archive_sunday": calendar_archive,  # the new Forex Factory week before the weekly open (review M2)
    "drift_watch": drift_watch,
    "feed_reconcile": feed_reconcile,             # D12 daily reconciliation against the broker's M1
    "broker_m1_copy": broker_m1_copy,             # ADR 0105 (ii): reference broker M1 -> raw/broker_m1 (read-only)
    "broker_ledger": broker_ledger,               # GAP-07/08: balance snapshot, positions and balance vs the broker
    "backup": backup,                             # encrypted off-host backup (ops/backup.py)
    "restore_drill": restore_drill,               # weekly restore + verification of the latest backup
    "tick_record": tick_record,                   # BACKLOG 79: broker ticks per server day for research (H-A)
    "tick_record_winter": tick_record,            # ... the same job in the winter daily break (one slot skips)
    "limits_job": _limits_job,                    # ADR 0031: adaptive limits for the next risk day (ops/limits_job.py)
    "daily_review": daily_review,                 # learning-ops review before the owner report (research/daily_review.py)
    "loop_check": loop_check,                     # R140 feedback-loop check -> `ci-loop` issue (ops/checks/loop.py)
    "findings_check": findings_check,             # owner 2026-11-20 findings register -> issue #34 (ops/findings.py)
    "registry_outbox": registry_outbox,           # clear the registry outbox once the release holds it (incident 11-18)
    "har_days": har_days,                         # N-3 HAR low-range forecast the engine's refusals read
    "har_days_retry": har_days,                   # ... the same job at 22:35 when 22:05 failed (the first row is kept)
    "journal_compact": journal_compact,           # BACKLOG 170: closed months of the decisions journal -> one part each
    "arm_lifecycle": arm_lifecycle,               # build 2: per demo arm kill-only read, RETIRE or HOLD
    "monthly_review": monthly_review,             # R142: the month's review -> aux.db, Telegram, a review-monthly issue
    "swap_reconcile": swap_reconcile,             # BACKLOG 175: weekend crypto holds' broker swap vs the projection
    "long_history_refresh": long_history_refresh,  # BACKLOG 251: the 1d/1w warm-up file kept current (ops/long_history.py)
    "news_coverage": news_coverage,               # BACKLOG 212: news collector coverage readout + outage dq_events
    # Owner focus directive 2026-12-15, "remove anything else from the system to make it light weight and focused"
    # on box-learn-v1 (docs/research/ruling-2026-12-15-focus.md; CTO removal plan wave 1): tournament,
    # research_director, weekly_review, discovery_nightly, twin_report, attribution, recalibrate, model_watch,
    # self_retrain, sr_v4_cost_inputs (+ _summer), sr_v4_harm, monthly_walkforward and tva_scores are not scheduled.
    # Their settings.yaml slots stay until the bridge-set wave (build_scheduler walks JOBS only and prunes the rest);
    # their code goes in wave 2. CLOSED_SPECS fails health and the unit suite if a closed spec's job comes back
    # geo_label, geo_finetune and geo_refit are not scheduled: geo-v1 closed 2026-12-12 on its history read ABSTAIN
    # (docs/research/prereg-2026-12-11-geo-v1.md section 5); code, aux tables and labels kept for audit
    # rl_shadow, rl_targets and rl_update are not scheduled: rl-v1 closed by dependency 2026-12-05
    # (docs/research/prereg-2026-11-30-rl-v1.md); their code stays, and learning_contract.CLOSED_SPECS fails health
    # and the unit suite if any of them is added back (plan 2026-12-11 lane 2)
}


def build_scheduler(ctx: JobContext, clock: Callable[[], pd.Timestamp] | None = None, *,
                    heartbeat: bool = True, prune: bool = True) -> Scheduler:
    """Every JOBS entry on its `scheduler.<name>` schedule; jobs running one function (har_days and its retry, the
    two tick_record and calendar_archive slots) share one lock. run-job's: `heartbeat` False (Scheduler) and `prune`
    False (only the service drops a retired job's row; another checkout's run-job never deletes the service's rows)."""
    sch = Scheduler(ctx.state_dir / "scheduler.json", clock=clock, heartbeat=heartbeat)
    cfg = ctx.settings.scheduler
    for name, fn in JOBS.items():
        sch.add(name, schedule_of(getattr(cfg, name)), functools.partial(fn, ctx),
                lock=getattr(fn, "__name__", name).lstrip("_"))
    if prune:
        sch.prune()                               # a retired job (ADR 0066) leaves no job:<name> row in health
    return sch
