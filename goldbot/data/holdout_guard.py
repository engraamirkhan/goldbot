"""The one holdout guard every loader and ingest outside `research/windows.py` calls (quant-reviewer ruling R10,
plan 2026-11-25 S1).

R10: "holdout 2025-10-01..2026-09-30 never used ... EVERY new loader refuses the holdout explicitly (forward_replay,
closed-bar seed, dense/augment generators, free 1m pulls, broker backfills) - live paths bypass windows.py; m1_backfill
--days N and 'to present' pulls put holdout minutes into stores."

* A research or judging frame that touches the holdout raises `HoldoutSealed` (`refuse`). A loader whose files hold
  holdout rows by construction (a yearly file, a broker store) drops them before anything reads them (`cut`), and an
  ingest that must keep them stores them apart (`split`).
* A pull of research history or a broker backfill splits its span around the holdout (`pull_spans`). Not every pull
  does: the Dukascopy gold yearly build (scripts/dukascopy_year.py, gold has no era cut) may re-download holdout months
  (2025-10..2026-09) when the inbox copy is absent or a month is short, and the weekly brain pull
  (scripts/dukascopy_pull.py, ADR 0118) delivers that file. That is storage, not a read: the yearly file holds holdout
  rows by construction, as data-v1 always did, and every research reader cuts or refuses them (`read_bar_files`,
  `load_research_bars`, `load_explore_bars`, `cut_at_holdout`). The pull never passes --refetch-all or --retry-flagged.
* The holdout seal is irreversible. Once a minute of it is read, no later read of it is fresh, so the guard runs
  where the data comes in, not where a result goes out.
* `release.read_bar_files`, the default raw/ loader, cuts the holdout unless a gated holdout read asks for it
  (`include_holdout=True`), so every research caller of it is covered (W1-E, PR #453).
* Live paths are exempt only when listed (`LIVE_EXEMPT`, with the reason). Research scripts written before this
  guard that open bar files without one are frozen in `UNGUARDED`: none may join, and a script leaves the list by
  calling the guard (tests/data/test_holdout_guard.py holds both lists to the code).

`research/windows.py` seals more (everything from 2025-10-01 on is outside its windows) and keeps its own checks; its
`HoldoutSealed` is this class. Nothing here imports goldbot.research, so ingest and ops code can call it.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

__all__ = ["HOLDOUT_END", "HOLDOUT_START", "LIVE_EXEMPT", "UNGUARDED", "HoldoutSealed", "cut", "cut_labels",
           "in_holdout", "label_in_holdout", "pull_spans", "refuse", "refuse_labels", "split"]

HOLDOUT_START = pd.Timestamp("2025-10-01", tz="UTC")
HOLDOUT_END = pd.Timestamp("2026-10-01", tz="UTC")       # exclusive: the holdout is 2025-10-01 .. 2026-09-30


class HoldoutSealed(PermissionError):
    """The holdout (2025-10-01 .. 2026-09-30) was asked for or reached a research frame. Nothing in research reads it."""


TimeLike = pd.DataFrame | pd.Series | pd.DatetimeIndex | Iterable[pd.Timestamp]


def _utc(ts: TimeLike, col: str) -> pd.DatetimeIndex:
    if isinstance(ts, pd.DataFrame):
        ts = ts[col]
    idx = pd.DatetimeIndex(pd.to_datetime(pd.Series(list(ts)) if not isinstance(ts, (pd.Series, pd.DatetimeIndex))
                                          else ts))
    return idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")


def in_holdout(ts: TimeLike, col: str = "ts_utc") -> np.ndarray:
    """True per row inside [HOLDOUT_START, HOLDOUT_END). Naive timestamps are read as UTC; any unit (s/ms/us/ns)."""
    idx = _utc(ts, col)
    return np.asarray((idx >= HOLDOUT_START) & (idx < HOLDOUT_END), dtype=bool)


def refuse(ts: TimeLike, *, what: str, col: str = "ts_utc") -> None:
    """Raise `HoldoutSealed` when any row of `ts` (a frame's `col`, a series or an index) is inside the holdout."""
    hit = in_holdout(ts, col)
    if hit.any():
        first = _utc(ts, col)[hit].min()
        raise HoldoutSealed(f"{what}: {int(hit.sum())} row(s) inside the sealed holdout "
                            f"({HOLDOUT_START.date()} .. {(HOLDOUT_END - pd.Timedelta(days=1)).date()}), first "
                            f"{first}: refused")


def cut(frame: pd.DataFrame, *, what: str, col: str = "ts_utc") -> pd.DataFrame:
    """`frame` without its holdout rows (logged when any are dropped): for loaders whose files hold them by
    construction (a yearly file, a broker store), before any reader sees the frame."""
    hit = in_holdout(frame, col)
    if hit.any():
        log.info("%s: %d holdout row(s) dropped at load", what, int(hit.sum()))
    return frame.loc[~hit].reset_index(drop=True)


def split(frame: pd.DataFrame, col: str = "ts_utc") -> tuple[pd.DataFrame, pd.DataFrame]:
    """(research part, sealed part): an ingest that keeps the holdout writes the sealed part to its own partition,
    which no research loader opens."""
    hit = in_holdout(frame, col)
    return frame.loc[~hit].reset_index(drop=True), frame.loc[hit].reset_index(drop=True)


def label_in_holdout(labels: pd.DataFrame, *, decision_col: str = "decision_utc",
                     hold_col: str = "max_hold_s") -> np.ndarray:
    """True per label whose [decision, decision + max hold] intersects the holdout: a label decided on 2025-09-30
    23:30 and held 1 h reads holdout bars (quant N1 on PR #450)."""
    d = _utc(labels, decision_col)
    end = d + pd.to_timedelta(labels[hold_col].to_numpy(dtype=float), unit="s")
    return np.asarray((d < HOLDOUT_END) & (end > HOLDOUT_START), dtype=bool)


def refuse_labels(labels: pd.DataFrame, *, what: str, decision_col: str = "decision_utc",
                  hold_col: str = "max_hold_s") -> None:
    """Raise `HoldoutSealed` when any label's span reaches into the holdout (`label_in_holdout`)."""
    hit = label_in_holdout(labels, decision_col=decision_col, hold_col=hold_col)
    if hit.any():
        raise HoldoutSealed(f"{what}: {int(hit.sum())} label(s) decided or still open inside the sealed holdout, first "
                            f"decided {_utc(labels, decision_col)[hit].min()}: refused")


def cut_labels(labels: pd.DataFrame, *, what: str, decision_col: str = "decision_utc",
               hold_col: str = "max_hold_s") -> pd.DataFrame:
    """`labels` without those whose span reaches into the holdout (logged when any are dropped)."""
    hit = label_in_holdout(labels, decision_col=decision_col, hold_col=hold_col)
    if hit.any():
        log.info("%s: %d label(s) reaching the holdout dropped", what, int(hit.sum()))
    return labels.loc[~hit].reset_index(drop=True)


def pull_spans(start: pd.Timestamp, end: pd.Timestamp) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """The parts of the pull [start, end) outside the holdout, in time order (empty when it lies inside it)."""
    a, z = pd.Timestamp(start), pd.Timestamp(end)
    out = [(a, min(z, HOLDOUT_START)), (max(a, HOLDOUT_END), z)]
    return [(s, e) for s, e in out if s < e]


# Live paths that read or write holdout minutes on purpose (the engine trades on today's bars; these stores also hold
# 2025-10..2026-09). They are never research inputs: a research reader of them calls `refuse` or `cut` first.
LIVE_EXEMPT: dict[str, str] = {
    "goldbot.ops.dp_artifacts": "np.load of the committed synthetic seq1_np parity fixture (tests/research/fixtures); "
                                "reads no market bars",
    "scripts.ops.dp_prc": "np.load of the committed synthetic seq1_np parity fixture for the brain PRC; reads no "
                          "market bars",
    "goldbot.data.store": "the live store (ticks, bars, broker M1, fills) the engine and bridge write and read; "
                          "research readers of it guard at their own call",
    "scripts.dukascopy_pull": "ingest: delivers the builder's yearly 1m file into the brain inbox; reads only ts_utc to "
                              "refuse a shrinking file (ADR 0118), no research output",
    "goldbot.data.compact": "compacts the live store's closed months in place; reads and writes the same rows",
    "goldbot.data.quarantine": "moves live-store rows that failed a data-quality check aside; no research output",
    "goldbot.data.ticks": "the live tick store reader the engine and reconcile use; research reads bars through "
                          "windows.py or a guarded loader",
    "goldbot.data.calendar_versions": "economic calendar events and their receipt times from the live store and its "
                                      "backups; reads no market bars",
    "goldbot.data.daily": "daily bars for the engine's 1d/1w warm-up; research daily readers filter < holdout",
    "goldbot.data.long_history": "the long daily history the engine's 1d/1w warm-up reads to today; research "
                                 "position loaders filter < holdout at read",
    "goldbot.data.loaders": "CSV loaders for the owner's broker statements and calendars, no market bars",
    "goldbot.data.macro": "FRED macro series as published, read point in time by the engine's macro features",
    "goldbot.data.positioning": "CFTC positioning as published, point in time for the engine's features",
    "goldbot.data.positioning_local": "the local positioning store the engine features read point in time",
    "goldbot.data.us_calendar": "the economic calendar archive the engine's news blackout reads",
    "goldbot.ops.long_history": "appends the live store's complete days to raw/daily (the engine's 1d/1w warm-up); "
                                "research readers of raw/daily filter < holdout",
    "goldbot.engine.long_bars": "the engine's 1d/1w bars from raw/daily up to now, live trading only",
    "goldbot.research.feature_snapshots": "lookback warm-up only for decisions on/after HOLDOUT_END (ADR 0100); a "
                                          "decision inside the holdout is refused",
    # live-store readers (store.read / store.sql / account_bars_1m), quant C2 on PR #450
    "goldbot.data.account_bars": "account_bars_1m: the account's live 1m bars as of a time, for the engine and the "
                                 "live labellers; research callers guard",
    "goldbot.data.crossfeed": "the nightly feed reconcile and broker M1 back-fill of the live store",
    "goldbot.data.news": "live news rows for the engine's blackout and news features",
    "goldbot.data.news_collector": "the live news collector's own dedupe reads",
    "goldbot.data.news_coverage": "the news collector's coverage readout, a health check",
    "goldbot.ops.checks.engine": "engine health check on today's live rows",
    "goldbot.ops.checks.feeds": "feed health check on today's live rows",
    "goldbot.ops.gates_phase": "store_buy_hold: gold's buy-and-hold over the paper period only (ADR 0106 promotion "
                               "gate), the same live span the engine already traded; no fit or research output",
    "goldbot.ops.jobs": "scheduler jobs on live rows; research jobs read through their own guarded modules",
    "goldbot.ops.limits_job": "daily limit job on the live account's fills and bars",
    "goldbot.ops.limits_replay": "replays today's limit decisions on the live store",
    "goldbot.ops.observe": "the observe service's live bars",
    "goldbot.ops.perf_report": "performance report on live fills",
    "goldbot.ops.smoke": "smoke test of the live store after a deploy",
    "goldbot.engine.exploration_context": "the engine's live context for exploration entries",
    "goldbot.engine.exploration_cohort": "shadow_weeks: the account's own decisions journal since the cohort's start "
                                         "(store.read 'decisions'), live cohort control only; reads no market bars",
    "goldbot.engine.history": "the engine's warm-up from the live store",
    "goldbot.engine.key_zones": "the engine's live key zones",
    "goldbot.engine.level_touch": "levels armed before a restart: the account's own decisions journal of the last 7 "
                                  "days (store.read 'decisions'); reads no market bars",
    "goldbot.engine.replica_context": "the engine's live replica context",
    "goldbot.engine.runner": "the engine loop's live bars",
    "scripts.crossfeed_check": "operator check of the live store's feeds",
    "scripts.store_parts_report": "operator report of the live store's parts",
}

# Scripts that open bar files with no guard call the static check recognises, written before this guard (2026-11-25
# inventory; some cut by other means, e.g. model_zoo_history's min(end, HOLDOUT_FROM), unverified here). Frozen: none
# may join; each calls `refuse`/`cut` (or windows.py) before its next research run, and then leaves the list.
UNGUARDED: frozenset[str] = frozenset({
    "scripts/check_coverage.py", "scripts/cross_asset_fetch.py", "scripts/daily_fetch.py",
    "scripts/dukascopy_year.py", "scripts/fred_macro.py", "scripts/mlprob/h94_gate.py",
    "scripts/mlprob/mlnet_pool.py", "scripts/mlprob/probtrend_screen.py", "scripts/profile_arm_rules.py",
    "scripts/quarantine_tz_ticks_2026_10_26.py", "scripts/replica_backtest_parity.py", "scripts/replica_parity.py",
    "scripts/replica_render.py", "scripts/research/meta_label_screen.py", "scripts/research/micro_tick_screen.py",
    "scripts/research/model_zoo_history.py", "scripts/research/tight_stop_entry_study.py", "scripts/research_pass.py",
    "scripts/ship_long_history.py", "scripts/sprint200/patterns_ctrl_diag.py",
})
