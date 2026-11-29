"""Backlog 278 Stage 0 (outcome-blind): history-replay training-row supply for the self_retrain per-arm filter.

For each pre-named arm (self_retrain.PRENAMED; RBR15 replays its predecessor RB15's rule, RB1H counted alongside as the
1h red-box arm with live rows) and each timeframe (the arm's own plus 15m, 1h, 2h, 4h, 1d, 1w: the rule replayed
unchanged on that timeframe's decision bars, a variant, not a new pre-registration), count the candidates decided in
the W2 learn window 2010-01..2017-12 and learn_old 2003-01..2005-12 whose whole horizon also ends inside the window.
A seeded sample of each cell's decisions gets the engine's default feature row (`history_replay.features_at`, as-of
`available_utc`) to measure the share with all 39 market inputs of sr-v2 (+ side = the full 40) and per-feature
availability from Dukascopy history.

Quant ruling C5 on PR #533, enforced here:
- only learn and learn_old are read; bars are read with NO warm-up, so no test_old (2006-02..2009), confirm (2018-2025)
  or holdout minute is ever loaded (`assert_bars_sealed`); a decision and its horizon end both lie inside the window
  (`keep_inside`, then `assert_rows_sealed` raises on a breach);
- decision bars are visible only at their close (open + tf; 1d at its feature-day settlement), tested by truncation;
- no label, outcome or score is computed or read: `history_replay.label` and the barrier replay are never called.

Market data stays local (raw/ yearly parquet); outputs are counts only (--out, default ~/tmp/hr-counts-1129).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from goldbot.data import holdout_guard  # noqa: E402
from goldbot.data.timeutil import epoch_ns, utc_index  # noqa: E402
from goldbot.research import arm_rules as R  # noqa: E402
from goldbot.research import history_replay as H  # noqa: E402
from goldbot.research import self_retrain as sr  # noqa: E402
from goldbot.research import windows as W  # noqa: E402

WINDOWS: tuple[str, ...] = ("learn", "learn_old")
TFS: tuple[str, ...] = ("15m", "1h", "2h", "4h", "1d", "1w")
TF_SECONDS: dict[str, int] = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200, "4h": 14_400,
                              "1d": 86_400, "1w": 604_800}
ARMS: tuple[str, ...] = (*sr.PRENAMED, "RB1H")
REPLAY_AS: dict[str, str] = {new: old for old, new in sr.HISTORY_OF.items()}
MAX_SEND_DELAY = sr.MAX_SEND_DELAY
MIN_TRAIN = sr.MIN_TRAIN
PER_INPUT = 430                                  # sufficiency contract: 430 n_eff per input (sr-v3 card rev 2)
N_INPUTS = len(sr.INPUTS)                        # 40 = 39 market columns + side
NEED_FULL = PER_INPUT * N_INPUTS
SAMPLE = 30                                      # decisions per (window, arm, tf) cell given a feature row
SEED = 20261129
ROW_COLS: tuple[str, ...] = ("window", "arm", "tf", "decision_utc", "side", "horizon_end_utc", "session_day")
CELL_COLS: tuple[str, ...] = ("window", "arm", "tf", "native", "candidates", "dropped_horizon", "days", "sampled",
                              "full_share", "full_est", "reduced_share", "reduced_inputs", "reduced_est",
                              "need_full", "need_reduced", "vs_min_train", "error")

# what a later Stage (training rows, not this count) still needs: quant ruling C5 on PR #533
NOTES: tuple[str, ...] = (
    "Stage 0 is outcome-blind: no label, outcome or score was computed or read.",
    "Training rows need r2 relabelling: spread charged once; slippage, commission and swap per rollover from dated "
    "priors (not the W2 bps label of history_replay.label).",
    "Training rows need a per-feature Dukascopy-vs-broker parity report on bars from 2026-10 onward before any "
    "history row trains a model that scores broker features.",
    "Non-native timeframes replay the arm's rule unchanged (same params in bars and USD): variants, not pre-registered.",
    "full_share / reduced_share are from a seeded sample of each cell's decisions (n = sampled).",
)


class WindowBreach(RuntimeError):
    """A bar, decision or horizon outside the counted window (quant ruling C5): never an assert, never stripped."""


def window_span(window: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    if window not in WINDOWS:
        raise ValueError(f"{window!r} is sealed for this count; only {', '.join(WINDOWS)}")
    return W.bounds(window)


def assert_bars_sealed(b: pd.DataFrame, lo: pd.Timestamp, hi: pd.Timestamp) -> None:
    if not len(b):
        return
    holdout_guard.refuse(b, what="history-replay count bars")
    for col in ("ts_utc", "visible_at"):
        t = utc_index(b[col])
        late = t > hi if col == "visible_at" else t >= hi
        if (t < lo).any() or late.any():
            raise WindowBreach(f"bar {col} outside [{lo.date()}, {hi.date()}): {t.min()} .. {t.max()}")


def keep_inside(rows: pd.DataFrame, lo: pd.Timestamp, hi: pd.Timestamp) -> tuple[pd.DataFrame, int]:
    """Rows decided in [lo, hi) whose horizon end is known and before hi; the number dropped for the horizon."""
    dec = utc_index(rows["decision_utc"])
    end = pd.DatetimeIndex(pd.to_datetime(rows["horizon_end_utc"], utc=True))
    inside = np.asarray((dec >= lo) & (dec < hi))
    ok = inside & np.asarray(end.notna()) & np.asarray(end < hi, dtype=bool)
    return rows[ok].reset_index(drop=True), int((inside & ~ok).sum())


def assert_rows_sealed(rows: pd.DataFrame, lo: pd.Timestamp, hi: pd.Timestamp) -> None:
    if not len(rows):
        return
    dec = utc_index(rows["decision_utc"])
    end = pd.DatetimeIndex(pd.to_datetime(rows["horizon_end_utc"], utc=True))
    if (dec < lo).any() or (dec >= hi).any():
        raise WindowBreach(f"a decision outside [{lo.date()}, {hi.date()})")
    if bool(np.asarray(end.isna()).any()) or bool(np.asarray(end >= hi).any()):
        raise WindowBreach(f"a horizon end at or after {hi.date()} (or unknown)")


def decision_bars(b1: pd.DataFrame, tf: str) -> pd.DataFrame:
    return H.decision_bars(b1, tf)


def horizon_end(db: pd.DataFrame, idx: np.ndarray, *, hold_bars: np.ndarray | int, tf: str) -> pd.DatetimeIndex:
    """Decision close + MAX_SEND_DELAY + the wall-clock span to the close of decision bar idx + 1 + hold (never less
    than the nominal (hold + 1) x tf). Unknown (NaT) when that bar is beyond the frame: such a row is dropped."""
    idx = np.asarray(idx, dtype=int)
    held = np.broadcast_to(np.asarray(hold_bars, dtype=int), idx.shape)
    close = epoch_ns(utc_index(db["visible_at"]))
    last = idx + 1 + held
    clipped = last >= len(db)
    wall = close[np.minimum(last, len(db) - 1)] - close[idx]
    nominal = (held + 1).astype(np.int64) * TF_SECONDS[tf] * 1_000_000_000
    ns = close[idx] + np.maximum(wall, nominal) + MAX_SEND_DELAY.value
    ns = np.where(clipped, np.iinfo(np.int64).min, ns)          # int64 min is NaT
    return pd.DatetimeIndex(pd.to_datetime(ns, utc=True))


def candidate_rows(window: str, arm_id: str, tf: str, b1: pd.DataFrame, db: pd.DataFrame,
                   blackout: tuple[np.ndarray, np.ndarray]) -> tuple[pd.DataFrame, int]:
    """Outcome-blind candidates of `arm_id`'s rule on `tf` decision bars, sealed to the window."""
    lo, hi = window_span(window)
    arm = H.load_arm(arm_id, replay_as=REPLAY_AS.get(arm_id)).model_copy(update={"timeframe": tf})
    c = R.candidates(arm, R.RuleContext(bars=db, b1=b1, blackout_lo=blackout[0], blackout_hi=blackout[1]))
    if c.empty:
        return pd.DataFrame(columns=list(ROW_COLS)), 0
    idx = c["idx"].to_numpy(int)
    hold = np.maximum(c["max_bars"].to_numpy(float), float(arm.params["hold_bars"])).astype(int)
    dec = utc_index(db["visible_at"])[idx]
    rows = pd.DataFrame({"window": window, "arm": arm_id, "tf": tf, "decision_utc": dec,
                         "side": c["side"].to_numpy(float), "horizon_end_utc": horizon_end(db, idx, hold_bars=hold, tf=tf),
                         "session_day": H.session_day(dec).astype(str)})
    kept, dropped = keep_inside(rows, lo, hi)
    assert_rows_sealed(kept, lo, hi)
    return kept[list(ROW_COLS)], dropped


def full_row(f: pd.DataFrame) -> pd.Series:
    """All 39 market inputs of sr-v2 present (side is always known): the full 40-input row."""
    return f.reindex(columns=list(sr.FEATURES)).notna().all(axis=1)


def sample_features(minutes: pd.DataFrame, tf: str, decisions: pd.DatetimeIndex) -> pd.DataFrame:
    """`history_replay.features_at` with one more guard: every minute the as-of join admits at a decision has closed
    by it (ts_utc + 1 min <= decision). A minute that claims to be available before it ended raises (look-ahead)."""
    m = minutes.sort_values("available_utc", kind="stable").reset_index(drop=True)
    avail = epoch_ns(utc_index(m["available_utc"]))
    ends = np.maximum.accumulate(epoch_ns(utc_index(m["ts_utc"]))) + 60_000_000_000
    at = epoch_ns(pd.DatetimeIndex(decisions))
    pos = np.searchsorted(avail, at, side="right") - 1
    bad = (pos >= 0) & (ends[np.maximum(pos, 0)] > at)
    if bad.any():
        raise ValueError(f"look-ahead: a minute ending after its decision is available at {decisions[bad][0]}")
    return H.features_at(m, tf, decisions)


def cell_rows(window: str, arm_id: str, tf: str, b1: pd.DataFrame, db: pd.DataFrame,
              blackout: tuple[np.ndarray, np.ndarray], cell: dict[str, Any]) -> tuple[pd.DataFrame, int]:
    """`candidate_rows` of one cell. A seal breach (WindowBreach, HoldoutSealed) stops the run; any other error is
    recorded on the cell (label-blind) and the cell counts 0."""
    try:
        return candidate_rows(window, arm_id, tf, b1, db, blackout)
    except (WindowBreach, holdout_guard.HoldoutSealed):
        raise
    except Exception as exc:  # noqa: BLE001 - recorded per cell, label-blind
        cell["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return pd.DataFrame(columns=list(ROW_COLS)), 0


def concat_rows(frames: list[pd.DataFrame]) -> pd.DataFrame:
    """The cells' rows in one frame; an empty ROW_COLS frame when every cell is empty or errored."""
    kept = [r for r in frames if len(r)]
    return pd.concat(kept, ignore_index=True) if kept else pd.DataFrame(columns=list(ROW_COLS))


# ---------------------------------------------------------------------------------------------- the run
_G: dict[str, Any] = {}


def _feature_job(job: tuple[str, str, list[int]]) -> pd.DataFrame:
    window, tf, ns = job
    dec = pd.DatetimeIndex(pd.to_datetime(np.asarray(ns, dtype=np.int64), utc=True))
    f = sample_features(_G["minutes"], tf, dec)
    f["tf"] = tf
    return f


def _sample(rows: pd.DataFrame, n: int, seed: int) -> pd.DatetimeIndex:
    dec = pd.DatetimeIndex(utc_index(rows["decision_utc"])).unique()
    if len(dec) <= n:
        return dec.sort_values()
    rng = np.random.default_rng(seed)
    return dec[np.sort(rng.choice(len(dec), n, replace=False))]


def run_window(window: str, bars_dir: Path, calendar: Path, workers: int, sample: int,
               out: Path) -> tuple[list[dict[str, Any]], pd.DataFrame]:
    lo, hi = window_span(window)
    b1 = W.read_window_bars(bars_dir, window, warmup_days=0)
    assert_bars_sealed(b1, lo, hi)
    blackout = H.load_blackout(calendar)
    cells: list[dict[str, Any]] = []
    all_rows: list[pd.DataFrame] = []
    for tf in sorted({*TFS, *(H.load_arm(a, replay_as=REPLAY_AS.get(a)).timeframe for a in ARMS)},
                     key=lambda t: TF_SECONDS[t]):
        db = decision_bars(b1, tf)
        for arm_id in ARMS:
            native = H.load_arm(arm_id, replay_as=REPLAY_AS.get(arm_id)).timeframe
            if tf not in TFS and tf != native:
                continue
            cell: dict[str, Any] = {"window": window, "arm": arm_id, "tf": tf, "native": tf == native, "error": None}
            rows, dropped = cell_rows(window, arm_id, tf, b1, db, blackout, cell)
            cell.update(candidates=len(rows), dropped_horizon=dropped, days=int(rows["session_day"].nunique()))
            cells.append(cell)
            all_rows.append(rows)
            print(f"{window} {tf} {arm_id}: {len(rows)} (dropped {dropped}) {cell['error'] or ''}", flush=True)
    rows = concat_rows(all_rows)
    rows.to_parquet(out / f"rows_{window}.parquet", index=False)        # decisions only: no price, no label
    # feature sample: SAMPLE decisions per (arm, tf) cell, features computed once per distinct (tf, decision)
    picks = {(c["arm"], c["tf"]): _sample(rows[(rows["arm"] == c["arm"]) & (rows["tf"] == c["tf"])], sample,
                                          SEED + i) for i, c in enumerate(cells) if c["candidates"]}
    by_tf: dict[str, set[int]] = {}
    for (_, tf), dec in picks.items():
        by_tf.setdefault(tf, set()).update(epoch_ns(dec).tolist())
    jobs = [(window, tf, sorted(ns)[i::workers]) for tf, ns in by_tf.items() for i in range(workers)]
    jobs = [j for j in jobs if j[2]]
    if not jobs:                                   # every cell empty or errored: nothing to sample
        return cells, pd.DataFrame(columns=["tf", "decision_utc", *sr.FEATURES])
    _G["minutes"] = H.history_minutes(b1)
    import multiprocessing as mp
    with ProcessPoolExecutor(workers, mp_context=mp.get_context("fork")) as ex:
        feats = pd.concat(list(ex.map(_feature_job, jobs)), ignore_index=True)
    feats["decision_utc"] = pd.to_datetime(feats["decision_utc"], utc=True)
    feats.reindex(columns=["tf", "decision_utc", *sr.FEATURES]).to_parquet(out / f"features_sample_{window}.parquet",
                                                                          index=False)
    return cells, feats


def score_cells(cells: list[dict[str, Any]], rows: pd.DataFrame, feats: pd.DataFrame,
                sample: int) -> tuple[list[dict[str, Any]], dict[str, dict[str, float]]]:
    """Full-row and reduced-row shares per cell from its sampled decisions. Reduced = the inputs Dukascopy history
    builds at that timeframe (non-null on >= 95 % of the tf's sample)."""
    avail: dict[str, dict[str, float]] = {}
    for tf, g in feats.groupby("tf"):
        avail[str(tf)] = {c: round(float(g[c].notna().mean()), 3) if c in g else 0.0 for c in sr.FEATURES}
    for i, c in enumerate(cells):
        c.update(sampled=0, full_share=None, full_est=0, reduced_share=None, reduced_inputs=None, reduced_est=0,
                 need_full=NEED_FULL, need_reduced=None, vs_min_train=None)
        if not c["candidates"]:
            continue
        r = rows[(rows["arm"] == c["arm"]) & (rows["tf"] == c["tf"]) & (rows["window"] == c["window"])]
        dec = _sample(r, sample, SEED + i)
        f = feats[(feats["tf"] == c["tf"]) & feats["decision_utc"].isin(dec)].drop_duplicates("decision_utc")
        built = [k for k, v in avail.get(c["tf"], {}).items() if v >= 0.95]
        reduced = f.reindex(columns=built).notna().all(axis=1) if built else pd.Series(False, index=f.index)
        full = full_row(f)
        n = len(f)
        c.update(sampled=n, full_share=round(float(full.mean()), 3) if n else None,
                 reduced_share=round(float(reduced.mean()), 3) if n else None, reduced_inputs=len(built) + 1)
        c["full_est"] = int(round(c["candidates"] * (c["full_share"] or 0.0)))
        c["reduced_est"] = int(round(c["candidates"] * (c["reduced_share"] or 0.0)))
        c["need_reduced"] = PER_INPUT * c["reduced_inputs"]
        c["vs_min_train"] = round(c["full_est"] / MIN_TRAIN, 1)
    return cells, avail


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bars", default=str(ROOT / "raw"))
    ap.add_argument("--calendar", default=None, help="calendar-v1 files (default: <bars>/calendar)")
    ap.add_argument("--out", default=str(Path.home() / "tmp" / "hr-counts-1129"))
    ap.add_argument("--workers", type=int, default=max(1, min(4, (os.cpu_count() or 2) // 3)))
    ap.add_argument("--sample", type=int, default=SAMPLE)
    ap.add_argument("--window", choices=WINDOWS, action="append")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cal = Path(a.calendar) if a.calendar else Path(a.bars) / "calendar"
    all_cells: list[dict[str, Any]] = []
    availability: dict[str, Any] = {}
    for window in a.window or WINDOWS:
        if not W.available_years(Path(a.bars), window):
            print(f"{window}: no bar files, skipped", flush=True)
            continue
        cells, feats = run_window(window, Path(a.bars), cal, a.workers, a.sample, out)
        rows = pd.read_parquet(out / f"rows_{window}.parquet")
        cells, avail = score_cells(cells, rows, feats, a.sample)
        all_cells += cells
        availability[window] = avail
    table = pd.DataFrame(all_cells, columns=list(CELL_COLS))
    table.to_csv(out / "cells.csv", index=False)
    (out / "stage0.json").write_text(json.dumps(
        {"stage": "0", "outcome_blind": True, "windows": {w: [str(x) for x in window_span(w)] for w in WINDOWS},
         "notes": list(NOTES), "need_full": NEED_FULL, "per_input": PER_INPUT, "min_train": MIN_TRAIN, "sample": a.sample, "seed": SEED,
         "cells": all_cells, "feature_availability": availability}, indent=1, default=str))
    print(table.drop(columns=["error"]).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
