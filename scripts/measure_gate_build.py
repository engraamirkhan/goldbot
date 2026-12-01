"""Measure the model gate's vector build (`feature_snapshots.decision_features`) on an engine-sized 1m frame.

shadow_scoring.GATE_WAIT_S is budgeted from this number (incident 2026-11-30/12-01: the sr-v4 gate's vector was never
built inside the wait). Run it on the host that runs the engine to check the budget there:

    python scripts/measure_gate_build.py [repeats]

Synthetic minutes (a random walk, weekdays only, ENGINE_MINUTES of them); reads and writes nothing.
"""
from __future__ import annotations

import statistics
import sys
import time

import numpy as np
import pandas as pd

from goldbot.research import feature_snapshots as fs


def frame(n: int = fs.ENGINE_MINUTES, seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2025-01-01", periods=n, freq="1min", tz="UTC")
    c = 2600 + rng.standard_normal(n).cumsum() * 0.3
    o = np.r_[c[0], c[:-1]]
    hi = np.maximum(o, c) + rng.random(n) * 0.5
    lo = np.minimum(o, c) - rng.random(n) * 0.5
    sp = 0.2
    df = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1),
                       "bid_open": o, "bid_high": hi, "bid_low": lo, "bid_close": c,
                       "ask_open": o + sp, "ask_high": hi + sp, "ask_low": lo + sp, "ask_close": c + sp,
                       "tick_count": rng.integers(10, 200, n), "spread_mean": sp, "spread_max": sp * 2,
                       "written": True})
    return df[df["ts_utc"].dt.weekday < 5].reset_index(drop=True)


def main(argv: list[str]) -> int:
    repeats = int(argv[0]) if argv else 7
    minutes = frame()
    end = pd.Timestamp(minutes["visible_at"].iloc[-1])
    for tf in ("15m", "1h", "4h"):
        took = []
        for i in range(repeats):
            t0 = time.perf_counter()
            snap = fs.decision_features(minutes, tf, end - pd.Timedelta(minutes=15 * i))
            took.append(time.perf_counter() - t0)
        print(f"{tf}: {'built' if snap is not None else 'NO VECTOR'}, median {statistics.median(took):.3f} s, "
              f"max {max(took):.3f} s over {repeats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
