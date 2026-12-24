"""box-learn-v1 Stage A feature tables: the 97 POOL columns (goldbot/research/box_learn_features.py, card §B1) for every
primary candidate of a Stage A window, from the local Dukascopy 1m bars as known at each decision
(docs/research/prereg-2026-12-15-box-learn-v1.md, frozen at 4e7a3261).

    uv run python scripts/research/box_learn_features_build.py --window-dir ~/tmp/box-learn/stage-a/learn --workers 4

Reads, in the window dir (outside the repository; ADR 0048): manifest.json (window, bars dir, span, warm-up) and
candidates_<tf>.parquet for tf in 15m/1h/4h. Never opens labels.parquet or entries.parquet and computes no outcome
statistic. Writes next to them features_<tf>.parquet (event_id, tf, decision_utc, side + POOL, candidate order) and
features_manifest.json (pool sha, columns, rows, NaN share per column per tf, timings).

The pool module is pinned: the build refuses to run when its sha256 is not POOL_SHA. Minutes are the Stage A
manifest's: from `warmup_days` before the span (card ruling 16: learn reads 2008-09 as warm-up state only; learn_old
starts at the series' first minute) to the window's end, and each chunk of candidates reads only the minutes visible
by its last decision (`build_features` is prefix-identical, the per-event truncation test). Chunks are contiguous in
time and run in a process pool (--workers, default 4).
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

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldbot.data.release import read_bar_files, read_us_calendar_files  # noqa: E402
from goldbot.data.timeutil import epoch_ns, utc_index  # noqa: E402
from goldbot.research import box_learn_features as F  # noqa: E402
from goldbot.research import windows as WN  # noqa: E402

POOL_SHA = "8c466b29e5e10be3dcebfab23588dd7501bb41069ef38a77c9ed6e31630eedb3"     # round 2: 1d added, other rows unchanged
FEATURES_FILE = ROOT / "goldbot" / "research" / "box_learn_features.py"
FIT_WINDOWS = ("learn_old", "learn")
KEYS = ("event_id", "tf", "decision_utc", "side")
NEEDED = ("decision_utc", "side", "tf", "level")
MINUTES_FILE = "_features_minutes.parquet"


class Refused(RuntimeError):
    """A precondition does not hold; nothing was written."""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_pin(path: Path = FEATURES_FILE, want: str = POOL_SHA) -> str:
    got = _sha256(path)
    if got != want:
        raise Refused(f"{path} sha256 {got} is not the pinned pool {want}: refusing to build")
    return got


def read_manifest(win: Path) -> dict[str, Any]:
    man = json.loads((win / "manifest.json").read_text())
    if man.get("window") not in FIT_WINDOWS:
        raise Refused(f"{win}: window {man.get('window')!r} is not a fit window ({', '.join(FIT_WINDOWS)})")
    return man


def plan(cands: pd.DataFrame, n: int) -> list[np.ndarray]:
    """`n` (at most) chunks of row positions, contiguous in decision time."""
    order = np.argsort(epoch_ns(utc_index(cands["decision_utc"])), kind="stable")
    return [p for p in np.array_split(order, max(1, min(n, len(order)))) if len(p)]


def load_minutes(man: dict[str, Any]) -> tuple[pd.DataFrame, pd.Timestamp, pd.Timestamp]:
    lo = pd.Timestamp(man["span"][0]) - pd.Timedelta(days=int(man["warmup_days"]))
    cut = pd.Timestamp(man["cut"])
    b = read_bar_files(Path(man["bars_dir"]), max(lo.year, 2003), cut.year)
    keep = (utc_index(b["ts_utc"]) >= lo) & (utc_index(b["visible_at"]) <= cut)
    return b.loc[keep].reset_index(drop=True), lo, cut


def _job(args: tuple[Path, str, int, pd.DataFrame, pd.DataFrame]) -> tuple[str, int, pd.DataFrame, float]:
    minutes_path, tf, k, chunk, cal = args
    t0 = time.perf_counter()
    last = pd.Timestamp(pd.to_datetime(chunk["decision_utc"], utc=True).max())
    m = pd.read_parquet(minutes_path)
    m = m[utc_index(m["visible_at"]) <= last].reset_index(drop=True)
    out = F.build_features(chunk, m, calendar=cal)
    return tf, k, out, time.perf_counter() - t0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--window-dir", type=Path, required=True)
    ap.add_argument("--tfs", default=",".join(F.PRIMARY_TFS))
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--chunk-rows", type=int, default=3000)
    a = ap.parse_args(argv)
    win = a.window_dir.expanduser().resolve()
    if ROOT in win.parents or win == ROOT:
        raise Refused("--window-dir inside the repository: market-derived rows stay local (ADR 0048)")
    pool_sha = check_pin()
    man = read_manifest(win)
    tfs = [t for t in a.tfs.split(",") if t]
    if set(tfs) - set(F.PRIMARY_TFS):
        raise Refused(f"primary timeframes only {F.PRIMARY_TFS}, not {sorted(set(tfs) - set(F.PRIMARY_TFS))}")
    w_lo, w_hi = WN.bounds(man["window"])
    t0 = time.perf_counter()
    minutes, m_lo, cut = load_minutes(man)
    minutes_path = win / MINUTES_FILE
    minutes.to_parquet(minutes_path, index=False)
    n_minutes = len(minutes)
    del minutes
    cal_dir = Path(man["bars_dir"]) / "calendar"
    cal = read_us_calendar_files(cal_dir)
    load_s = time.perf_counter() - t0
    cands: dict[str, pd.DataFrame] = {}
    dropped: dict[str, int] = {}
    jobs = []
    for tf in tfs:
        c = pd.read_parquet(win / f"candidates_{tf}.parquet")
        dec = utc_index(c["decision_utc"])
        inside = (dec >= w_lo) & (dec < w_hi)
        dropped[tf] = int((~inside).sum())
        c = c[inside].reset_index(drop=True)
        cands[tf] = c
        cols = [x for x in NEEDED if x in c.columns]
        for k, pos in enumerate(plan(c, -(-len(c) // max(1, a.chunk_rows)))):
            jobs.append((minutes_path, tf, k, c.iloc[np.sort(pos)][cols], cal))
    jobs.sort(key=lambda j: -len(j[3]) * pd.Timestamp(j[3]["decision_utc"].max()).value)  # big and late first
    parts: dict[str, dict[int, pd.DataFrame]] = {tf: {} for tf in tfs}
    secs: dict[str, float] = dict.fromkeys(tfs, 0.0)
    t1 = time.perf_counter()
    try:
        if a.workers <= 1:
            for tf, k, out, dt in map(_job, jobs):
                parts[tf][k], secs[tf] = out, secs[tf] + dt
        else:
            with ProcessPoolExecutor(max_workers=a.workers) as pool:
                for tf, k, out, dt in pool.map(_job, jobs):
                    parts[tf][k], secs[tf] = out, secs[tf] + dt
                    print(f"{man['window']} {tf} chunk {k}: {len(out)} rows {dt:.0f} s", flush=True)
    finally:
        minutes_path.unlink(missing_ok=True)
    build_s = time.perf_counter() - t1
    nan_share: dict[str, dict[str, float]] = {}
    rows: dict[str, int] = {}
    files: dict[str, str] = {}
    for tf in tfs:
        c = cands[tf]
        feats = (pd.concat(parts[tf].values()) if parts[tf] else pd.DataFrame(columns=list(F.POOL))).reindex(c.index)
        out = pd.concat([c[list(KEYS)], feats[list(F.POOL)].astype(np.float64)], axis=1)
        path = win / f"features_{tf}.parquet"
        out.to_parquet(path, index=False)
        rows[tf] = len(out)
        files[tf] = _sha256(path)
        nan_share[tf] = {col: float(out[col].isna().mean()) if len(out) else 1.0 for col in F.POOL}
    manifest: dict[str, Any] = {
        "spec": "box-learn-v1-features", "card": F.CARD, "card_sha": F.CARD_SHA, "pool_sha256": pool_sha,
        "window": man["window"], "window_bounds": [str(w_lo), str(w_hi)], "columns": list(F.POOL),
        "keys": list(KEYS), "minutes": {"bars_dir": man["bars_dir"], "from_ts_utc": str(m_lo),
                                        "to_visible_at": str(cut), "n": n_minutes,
                                        "rule": "each chunk reads minutes visible by its last decision"},
        "calendar": {"dir": str(cal_dir), "rows": int(len(cal))}, "rows": rows,
        "candidates_outside_window": dropped, "feature_files_sha256": files, "nan_share": nan_share,
        "over_half_nan": {tf: [c for c, s in nan_share[tf].items() if s > 0.5] for tf in tfs},
        "timing_s": {"load_s": load_s, "build_wall_s": build_s, **{f"{tf}_cpu_s": secs[tf] for tf in tfs},
                     "total_s": time.perf_counter() - t0},
        "workers": a.workers, "chunk_rows": a.chunk_rows}
    (win / "features_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
    print(json.dumps({"window": man["window"], "rows": rows, "over_half_nan": manifest["over_half_nan"],
                      "timing_s": {k: round(v, 1) for k, v in manifest["timing_s"].items()}}, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
