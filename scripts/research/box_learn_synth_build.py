"""box-learn-v2 synthetic rows (docs/research/prereg-2026-12-24-box-learn-v2.md section 6): candidates, labels and
features of the 4h and 1d breaks on shifted bar origins, for one fit window, from the local Dukascopy 1m bars.

    uv run python scripts/research/box_learn_synth_build.py --window learn --out ~/tmp/box-learn/v2/synth/learn

Writes under --out (outside the repository, ADR 0048) the Stage A layout `box_learn_model.load_window` reads:
candidates_<tf>, entries, labels, features_<tf> and manifest.json, every shift of a T in one file (`shift_h` on the
candidates, never a model input). Windows learn_old and learn only, over their whole span; the minutes never pass the
window's end. Prints counts and timings, no statistic of an outcome.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT, ROOT / "scripts" / "research"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import box_learn_stage_a as SA  # noqa: E402

from goldbot.data.release import read_us_calendar_files  # noqa: E402
from goldbot.research import box_learn_candidates as BC  # noqa: E402
from goldbot.research import box_learn_features as BF  # noqa: E402
from goldbot.research import box_learn_labels as BL  # noqa: E402
from goldbot.research import box_learn_synth as BS  # noqa: E402
from goldbot.research import windows as WN  # noqa: E402

KEYS = ["event_id", "tf", "decision_utc", "side"]


def _job(args: tuple[Path, Path, Path, str, int, str]) -> tuple[str, int, tuple[pd.DataFrame, ...], float]:
    bars_path, rows_path, cal_dir, tf, shift, window = args
    t0 = time.perf_counter()
    lo, hi = WN.bounds(window)
    m = pd.read_parquet(bars_path)
    c = SA.fit_events(BS.candidates(m, tf, shift, lo, hi), window)
    ent, lab = BS.labels(c, pd.read_parquet(rows_path), m, BL.LabelSpec(), hi, shift)
    f = BS.features(c, m, read_us_calendar_files(cal_dir), tf, shift)
    feats = pd.concat([c[KEYS], f[list(BF.POOL)]], axis=1)
    return tf, shift, (c, ent, lab, feats), time.perf_counter() - t0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--window", required=True, choices=SA.FIT_WINDOWS)
    ap.add_argument("--bars-dir", type=Path, default=SA.DEFAULT_BARS)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)
    out = a.out.expanduser().resolve()
    if ROOT in out.parents or out == ROOT:
        raise SA.Refused("--out inside the repository: market-derived rows stay local (ADR 0048)")
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    lo, hi = WN.bounds(a.window)
    bars = SA.load_bars(a.bars_dir, lo, hi, hi)
    bars_path, rows_path = out / "bars_1m.parquet", out / "rows_1m.parquet"
    bars.to_parquet(bars_path, index=False)
    BL.rows_file(bars).to_parquet(rows_path, index=False)
    jobs = [(bars_path, rows_path, a.bars_dir / "calendar", tf, s, a.window) for tf, ss in BS.SHIFTS_H.items()
            for s in ss]
    got: dict[tuple[str, int], tuple[pd.DataFrame, ...]] = {}
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        for tf, s, parts, dt in pool.map(_job, jobs):
            got[(tf, s)] = parts
            print(f"{a.window} {tf} +{s} h: {len(parts[0])} breaks, {dt:.0f} s", flush=True)
    for k, name in ((0, "candidates"), (3, "features")):
        for tf, ss in BS.SHIFTS_H.items():
            pd.concat([got[(tf, s)][k] for s in ss], ignore_index=True).to_parquet(out / f"{name}_{tf}.parquet",
                                                                                   index=False)
    pd.concat([g[1] for g in got.values()], ignore_index=True).to_parquet(out / "entries.parquet", index=False)
    pd.concat([g[2] for g in got.values()], ignore_index=True).to_parquet(out / "labels.parquet", index=False)
    bars_path.unlink()
    spec = BL.LabelSpec()
    man = {"spec": BC.SPEC_ID, "synthetic": True, "shifts_h": {k: list(v) for k, v in BS.SHIFTS_H.items()},
           "window": a.window, "span": [str(lo), str(hi)], "cut": str(hi), "warmup_days": SA.WARMUP_DAYS,
           "bars_dir": str(a.bars_dir), "label_hash": spec.label_hash(), "label_spec": spec.model_dump(mode="json"),
           "rows_1m_sha256": SA._sha256(rows_path),
           "n_candidates": {f"{tf}+{s}h": len(g[0]) for (tf, s), g in got.items()},
           "timing_s": round(time.perf_counter() - t0, 1)}
    (out / "manifest.json").write_text(json.dumps(man, indent=2, sort_keys=True))
    print(json.dumps({"n_candidates": man["n_candidates"], "timing_s": man["timing_s"]}), flush=True)
    print("SYNTH-OK", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
