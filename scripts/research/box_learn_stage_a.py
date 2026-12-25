"""box-learn-v1 Stage A build: candidates and path labels for one span of a fit window, from the local Dukascopy 1m
bars (docs/research/prereg-2026-12-15-box-learn-v1.md, frozen at 4e7a3261, sections A1-A2).

    uv run python scripts/research/box_learn_stage_a.py --window learn --from 2012-03-01 --to 2012-04-01 \
        --out ~/tmp/box-learn/2012-03

Writes, under --out (outside the repository; market-derived rows never enter it, ADR 0048):
- rows_1m.parquet: the 1m rows file (ts_utc, visible_at, mid OHLC) the path index points into; its sha256 is in the
  manifest, so every (event, entry) path [path_start, path_end) is pinned;
- candidates_<tf>.parquet: every box break on T (primary and secondary), decision-time state only;
- entries.parquet / labels.parquet: the five entries and the 11 x 6 stop/exit menu per entry (primary T only);
- manifest.json: card sha, label spec and its hash, window, span, input files, row counts, timings.

Windows: learn_old (2003-2005) and learn (2010-2017) only. test_old, the embargo, confirm and the holdout are refused
(read once, by the evaluator's booked read, never by a build). Bars are loaded from WARMUP_DAYS before the span (state
only: boxes, ATR, key zones) and never past the window's end: a label needing a later minute is TRUNCATED. Nothing here
computes a statistic, books K or reads an outcome beyond writing the labels.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldbot.data.release import read_bar_files  # noqa: E402
from goldbot.data.timeutil import utc_index  # noqa: E402
from goldbot.research import box_learn_candidates as BC  # noqa: E402
from goldbot.research import box_learn_labels as BL  # noqa: E402
from goldbot.research import windows as WN  # noqa: E402

FIT_WINDOWS = ("learn_old", "learn")
WARMUP_DAYS = 560          # key zones mature after 540 days (key_levels.MATURE_DAYS); 1d boxes need 313 bars
TAIL_DAYS = 35             # minutes after the span for the 4-bar entry life and the longest hold (1d: 10 bars)
DEFAULT_BARS = Path.home() / "myproject" / "goldbot" / "raw"
DEFAULT_OUT = Path.home() / "tmp" / "box-learn"


class Refused(RuntimeError):
    """A precondition does not hold; nothing was written."""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def span(window: str, lo: str, hi: str) -> tuple[pd.Timestamp, pd.Timestamp, pd.Timestamp]:
    """(lo, hi, cut): the decision span inside a fit window and the window's end (no minute after it is read)."""
    if window not in FIT_WINDOWS:
        raise Refused(f"window {window!r} is not a fit window ({', '.join(FIT_WINDOWS)}); read-once windows are opened "
                      "by the evaluator's booked read, never by this build")
    w_lo, w_hi = WN.bounds(window)
    a, b = pd.Timestamp(lo, tz="UTC"), pd.Timestamp(hi, tz="UTC")
    if not (w_lo <= a < b <= w_hi):
        raise Refused(f"span [{a.date()}, {b.date()}) is not inside {window} [{w_lo.date()}, {w_hi.date()})")
    return a, b, w_hi


def fit_events(cands: pd.DataFrame, window: str) -> pd.DataFrame:
    """Only events decided inside the fit window reach the rows: warm-up bars from an earlier window (learn reads
    2008-09 test_old bars as state, quant 2026-12-15 item 7) never give a labelled event, whatever its horizon."""
    lo, hi = WN.bounds(window)
    dec = utc_index(cands["decision_utc"])
    return cands[(dec >= lo) & (dec < hi)].reset_index(drop=True)


def load_bars(bars_dir: Path, lo: pd.Timestamp, hi: pd.Timestamp, cut: pd.Timestamp) -> pd.DataFrame:
    first = (lo - pd.Timedelta(days=WARMUP_DAYS)).year
    last = min(hi + pd.Timedelta(days=TAIL_DAYS), cut).year
    b = read_bar_files(bars_dir, max(first, 2003), last)
    ts, vis = utc_index(b["ts_utc"]), utc_index(b["visible_at"])
    keep = (ts >= lo - pd.Timedelta(days=WARMUP_DAYS)) & (vis <= min(hi + pd.Timedelta(days=TAIL_DAYS), cut))
    return b.loc[keep].reset_index(drop=True)


def _candidates(args: tuple[Path, str, pd.Timestamp, pd.Timestamp]) -> tuple[str, pd.DataFrame, float]:
    bars_path, tf, lo, hi = args
    t0 = time.perf_counter()
    b = pd.read_parquet(bars_path)
    return tf, BC.build_candidates(b, tf, lo, hi), time.perf_counter() - t0


def _labels(args: tuple[Path, Path, pd.DataFrame, BL.LabelSpec, pd.Timestamp]
            ) -> tuple[pd.DataFrame, pd.DataFrame, float]:
    bars_path, rows_path, cands, spec, cut = args
    t0 = time.perf_counter()
    b, rows = pd.read_parquet(bars_path), pd.read_parquet(rows_path)
    e, lab = BL.label_candidates(cands, rows, b, spec, cut)
    return e, lab, time.perf_counter() - t0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--window", required=True, choices=FIT_WINDOWS)
    ap.add_argument("--from", dest="lo", required=True)
    ap.add_argument("--to", dest="hi", required=True)
    ap.add_argument("--tfs", default=",".join(BC.TIMEFRAMES))
    ap.add_argument("--bars-dir", type=Path, default=DEFAULT_BARS)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=7)
    ap.add_argument("--chunks", type=int, default=4, help="label chunks per primary timeframe")
    a = ap.parse_args(argv)
    out = a.out.expanduser().resolve()
    if ROOT in out.parents or out == ROOT:
        raise Refused("--out inside the repository: market-derived rows stay local (ADR 0048)")
    tfs = [t for t in a.tfs.split(",") if t]
    unknown = sorted(set(tfs) - set(BC.TIMEFRAMES))
    if unknown:
        raise Refused(f"unknown timeframes {unknown}")
    lo, hi, cut = span(a.window, a.lo, a.hi)
    spec = BL.LabelSpec()
    out.mkdir(parents=True, exist_ok=True)
    timing: dict[str, float] = {}
    t0 = time.perf_counter()
    bars = load_bars(a.bars_dir, lo, hi, cut)
    bars_path = out / "bars_1m.parquet"
    bars.to_parquet(bars_path, index=False)
    rows_path = out / "rows_1m.parquet"
    BL.rows_file(bars).to_parquet(rows_path, index=False)
    timing["load_s"] = time.perf_counter() - t0
    t1 = time.perf_counter()
    cands: dict[str, pd.DataFrame] = {}
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        for tf, c, dt in pool.map(_candidates, [(bars_path, tf, lo, hi) for tf in tfs]):
            cands[tf] = c
            timing[f"candidates_{tf}_s"] = dt
            c.to_parquet(out / f"candidates_{tf}.parquet", index=False)
    timing["candidates_wall_s"] = time.perf_counter() - t1
    t2 = time.perf_counter()
    jobs = []
    for tf in (t for t in tfs if t in BC.PRIMARY_TFS):
        c = fit_events(cands[tf], a.window)
        n = max(1, min(a.chunks, len(c)))
        for k in range(n):
            part = c.iloc[k * len(c) // n:(k + 1) * len(c) // n]
            if len(part):
                jobs.append((bars_path, rows_path, part, spec, cut))
    ents, labs = [], []
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        for e, lab, _ in pool.map(_labels, jobs):
            ents.append(e)
            labs.append(lab)
    entries = pd.concat(ents, ignore_index=True) if ents else pd.DataFrame(columns=list(BL.ENTRY_COLS))
    labels = pd.concat(labs, ignore_index=True) if labs else pd.DataFrame(columns=list(BL.LABEL_COLS))
    entries.to_parquet(out / "entries.parquet", index=False)
    labels.to_parquet(out / "labels.parquet", index=False)
    timing["labels_wall_s"] = time.perf_counter() - t2
    bars_path.unlink()                                    # the rows file is the record; the raw copy is not kept
    timing["total_s"] = time.perf_counter() - t0
    manifest: dict[str, Any] = {
        "event_ids": {k: v for c in cands.values() for k, v in BC.event_ids(c).items()},
        "spec": BC.SPEC_ID, "card": BC.CARD, "card_sha": BC.CARD_SHA, "window": a.window,
        "span": [str(lo), str(hi)], "cut": str(cut), "warmup_days": WARMUP_DAYS, "tail_days": TAIL_DAYS,
        "bars_dir": str(a.bars_dir), "label_spec": spec.model_dump(mode="json"), "label_hash": spec.label_hash(),
        "rows_1m_sha256": _sha256(rows_path), "n_rows_1m": int(len(bars)),
        "n_candidates": {tf: int(len(c)) for tf, c in cands.items()},
        "gbpusd": spec.gbpusd, "gbpusd_source": spec.gbpusd_source,
        "official": spec.gbpusd is not None, "n_entries": int(len(entries)), "n_labels": int(len(labels)), "timing_s": timing}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
    print(json.dumps({"out": str(out), "n_candidates": manifest["n_candidates"], "n_labels": manifest["n_labels"],
                      "timing_s": {k: round(v, 1) for k, v in timing.items()}}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
