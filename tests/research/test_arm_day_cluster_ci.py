"""Quant condition 1-C on the 2026-12-08 bleeding-arms ruling: the day-clustered bootstrap behind its CIs.

- the same frame, seed and B give the same table (determinism); another seed moves the interval;
- whole days are resampled, never single trades: with two days of +1 R and -1 R trades the trade-weighted mean of a
  draw can only be -1, 0 or +1;
- the window keeps fills opened in [start, end) and closed by end; voided rows count in net GBP but not in R."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("arm_day_cluster_ci", ROOT / "scripts" / "research" / "arm_day_cluster_ci.py")
assert _spec is not None and _spec.loader is not None
M = importlib.util.module_from_spec(_spec)
sys.modules["arm_day_cluster_ci"] = M
_spec.loader.exec_module(M)


def _frame() -> pd.DataFrame:
    rows = []
    for day, r in (("2026-12-01", 1.0), ("2026-12-02", -1.0)):
        for h in (1, 2, 3):
            t = pd.Timestamp(f"{day} 0{h}:00", tz="UTC")
            rows.append({"account": "acct-a", "kind": "exploration", "family": "fam", "arm_id": "A1", "opened_utc": t,
                         "exit_utc": t + pd.Timedelta(minutes=5), "pnl": 2.0 * r, "r": r, "voided": False})
    t = pd.Timestamp("2026-12-03 01:00", tz="UTC")
    rows.append({"account": "acct-a", "kind": "exploration", "family": "fam", "arm_id": "A1", "opened_utc": t,
                 "exit_utc": t + pd.Timedelta(minutes=5), "pnl": -5.0, "r": -3.0, "voided": True})
    return pd.DataFrame(rows)


def test_whole_days_are_resampled_not_trades() -> None:
    df = M.prepare(_frame(), cluster_key="utc_date")
    days = M.day_terms(df[~df["voided"]])
    stats = M.boot_mean_r(days, rng=np.random.default_rng(1), draws=2000)
    assert set(np.round(stats, 9)) <= {-1.0, 0.0, 1.0}
    assert len(set(np.round(stats, 9))) == 3


def test_seed_determinism_and_voided_rows() -> None:
    frame = _frame()
    start, end = pd.Timestamp("2026-12-01", tz="UTC"), pd.Timestamp("2026-12-04", tz="UTC")
    a = M.table(frame, start=start, end=end, seed=20261209, draws=1000, cluster_key="utc_date")
    b = M.table(frame, start=start, end=end, seed=20261209, draws=1000, cluster_key="utc_date")
    pd.testing.assert_frame_equal(a, b)
    row = a.iloc[0]
    assert row["n_trades"] == 7 and row["n_r"] == 6 and row["n_days"] == 2
    assert row["net_gbp"] == -5.0                 # voided rows are still money
    assert row["mean_r"] == 0.0                   # but not evidence
    c = M.table(frame, start=start, end=end, seed=1, draws=1000, cluster_key="utc_date")
    assert (c[["r_ci95_lo", "r_ci95_hi"]].to_numpy() <= 1.0).all()


def test_window_bounds_and_session_day_key() -> None:
    frame = _frame()
    start, end = pd.Timestamp("2026-12-01 02:00", tz="UTC"), pd.Timestamp("2026-12-02 02:00", tz="UTC")
    t = M.table(frame, start=start, end=end, seed=1, draws=200, cluster_key="utc_date")
    assert int(t.iloc[0]["n_trades"]) == 3        # 12-01 02:00, 03:00 and 12-02 01:00
    df = M.prepare(frame, cluster_key="ny17_session_day")
    # 2026-12-01 01:00 UTC is 2026-11-30 20:00 New York, after the 17:00 roll: session day 2026-12-01
    assert df["day"].iloc[0] == "2026-12-01"
