"""Quant condition 1-C on the 2026-12-08 bleeding-arms ruling: the day-clustered bootstrap behind its CIs.

- the same frame, seed and B give the same table; seeds 1 and 20261209 give different intervals on a 5-day frame;
- a group's interval does not depend on which other groups are in the file (one generator per group);
- whole days are resampled, never single trades: with two days of +1 R and -1 R trades the trade-weighted mean of a
  draw can only be -1, 0 or +1;
- the window keeps fills opened in [start, end) and closed by end; voided rows count in net GBP but not in R;
  censored rows leave R unless `keep_censored`; n_net and the basis flag are reported;
- the session-day key rolls at 17:00 New York across DST; the CR1-t interval is wider than the percentile one on 5
  days; `emulate_1208` (one shared generator, seed 7, B 4000) differs from the per-group mode."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("arm_day_cluster_ci", ROOT / "scripts" / "research" / "arm_day_cluster_ci.py")
assert _spec is not None and _spec.loader is not None
M = importlib.util.module_from_spec(_spec)
sys.modules["arm_day_cluster_ci"] = M
_spec.loader.exec_module(M)

START, END = pd.Timestamp("2026-12-01", tz="UTC"), pd.Timestamp("2026-12-08", tz="UTC")


def _row(t: pd.Timestamp, r: float, *, arm: str = "A1", pnl: float | None = None, voided: bool = False,
         censored: bool = False, net: bool = True) -> dict[str, Any]:
    return {"account": "acct-a", "kind": "exploration", "family": "fam", "arm_id": arm, "opened_utc": t,
            "exit_utc": t + pd.Timedelta(minutes=5), "pnl": 2.0 * r if pnl is None else pnl, "r": r,
            "voided": voided, "censored": censored, "net": net}


def _frame() -> pd.DataFrame:
    rows = [_row(pd.Timestamp(f"{day} 0{h}:00", tz="UTC"), r)
            for day, r in (("2026-12-01", 1.0), ("2026-12-02", -1.0)) for h in (1, 2, 3)]
    rows.append(_row(pd.Timestamp("2026-12-03 01:00", tz="UTC"), -3.0, pnl=-5.0, voided=True))
    return pd.DataFrame(rows)


def _five_days(arm: str = "A1") -> pd.DataFrame:
    rs = {1: [1.0, -1.0, 2.0], 2: [-1.0, -1.0], 3: [0.5, 3.0, -1.0, -1.0], 4: [-1.0], 5: [2.0, -1.0]}
    return pd.DataFrame([_row(pd.Timestamp(f"2026-12-0{d} {h + 1:02d}:00", tz="UTC"), r, arm=arm)
                         for d, v in rs.items() for h, r in enumerate(v)])


def test_whole_days_are_resampled_not_trades() -> None:
    df = M.prepare(_frame(), cluster_key="utc_date")
    days = M.day_terms(df[~df["voided"]])
    stats = M.boot_mean_r(days, rng=np.random.default_rng(1), draws=2000)
    assert set(np.round(stats, 9)) <= {-1.0, 0.0, 1.0}
    assert len(set(np.round(stats, 9))) == 3


def test_seed_determinism_and_voided_rows() -> None:
    a = M.table(_frame(), start=START, end=END, seed=20261209, draws=1000)
    b = M.table(_frame(), start=START, end=END, seed=20261209, draws=1000)
    pd.testing.assert_frame_equal(a, b)
    row = a.iloc[0]
    assert row["n_trades"] == 7 and row["n_r"] == 6 and row["n_days"] == 2
    assert row["net_gbp"] == -5.0                 # voided rows are still money
    assert row["mean_r"] == 0.0                   # but not evidence


def test_another_seed_moves_the_interval() -> None:
    a = M.table(_five_days(), start=START, end=END, seed=20261209, draws=1000).iloc[0]
    b = M.table(_five_days(), start=START, end=END, seed=1, draws=1000).iloc[0]
    assert (a["r_ci90_lo"], a["r_ci90_hi"], a["r_ci95_lo"]) != (b["r_ci90_lo"], b["r_ci90_hi"], b["r_ci95_lo"])


def test_groups_are_independent() -> None:
    alone = M.table(_five_days(), start=START, end=END, seed=3, draws=1000)
    both = M.table(pd.concat([_five_days("A0"), _five_days()]), start=START, end=END, seed=3, draws=1000)
    pd.testing.assert_series_equal(alone.iloc[0], both[both["arm"] == "A1"].iloc[0], check_names=False)


def test_window_bounds() -> None:
    t = M.table(_frame(), start=pd.Timestamp("2026-12-01 02:00", tz="UTC"),
                end=pd.Timestamp("2026-12-02 02:00", tz="UTC"), seed=1, draws=200)
    assert int(t.iloc[0]["n_trades"]) == 3        # 12-01 02:00, 03:00 and 12-02 01:00


def test_session_day_rolls_at_17_new_york_across_dst() -> None:
    times = ["2026-12-01 01:00", "2026-07-01 21:30", "2026-07-01 20:30", "2026-12-01 21:30", "2026-12-01 22:30"]
    df = M.prepare(pd.DataFrame([_row(pd.Timestamp(t, tz="UTC"), 1.0) for t in times]),
                   cluster_key="ny17_session_day")
    # EDT (UTC-4): 17:00 New York is 21:00 UTC; EST (UTC-5): 22:00 UTC
    assert list(df["day"]) == ["2026-12-01", "2026-07-02", "2026-07-01", "2026-12-01", "2026-12-02"]


def test_censored_rows_leave_r() -> None:
    frame = pd.concat([_five_days(), pd.DataFrame([_row(pd.Timestamp("2026-12-06 01:00", tz="UTC"), -5.0,
                                                        pnl=-7.0, censored=True)])])
    out = M.table(frame, start=START, end=END, seed=1, draws=200).iloc[0]
    assert out["n_trades"] == 13 and out["n_r"] == 12 and out["n_days"] == 5
    assert out["net_gbp"] == round(float(_five_days()["pnl"].sum()) - 7.0, 2)   # still money
    kept = M.table(frame, start=START, end=END, seed=1, draws=200, keep_censored=True).iloc[0]
    assert kept["n_r"] == 13 and kept["n_days"] == 6 and kept["mean_r"] < out["mean_r"]


def test_net_count_reported() -> None:
    full = M.table(_five_days(), start=START, end=END, seed=1, draws=200).iloc[0]
    assert full["n_net"] == 12 and full["basis"] == "net"
    frame = _five_days()
    frame.loc[0, "net"] = False
    part = M.table(frame, start=START, end=END, seed=1, draws=200)
    assert part.iloc[0]["n_net"] == 11 and part.iloc[0]["basis"] == "not all net"
    assert "not all net" in M.markdown(part)


def test_t_interval_wider_than_percentile_on_few_days() -> None:
    out = M.table(_five_days(), start=START, end=END, seed=20261209, draws=10_000).iloc[0]
    assert out["n_days"] == 5 and bool(out["few_days"])
    for tag in ("90", "95"):
        assert out[f"r_t{tag}_hi"] - out[f"r_t{tag}_lo"] > out[f"r_ci{tag}_hi"] - out[f"r_ci{tag}_lo"]
        assert out[f"r_t{tag}_lo"] < out["mean_r"] < out[f"r_t{tag}_hi"]


def test_emulate_ruling_1208_differs_from_per_group_mode() -> None:
    frame = pd.concat([_five_days("A0"), _five_days()])
    per = M.table(frame, start=START, end=END, seed=M.EMULATE_SEED, draws=M.EMULATE_DRAWS)
    emu = M.table(frame, start=START, end=END, emulate_1208=True)
    pd.testing.assert_series_equal(per["mean_r"], emu["mean_r"])
    pd.testing.assert_series_equal(per["net_ci95_lo"], emu["net_ci95_lo"])     # net columns stay per group
    # the same data in both groups: a fresh default_rng(7) per group would draw identically; the shared stream
    # gives the first group (sorted) exactly those draws and the second group the stream's continuation
    draws = M.emulate_ruling_1208(M.prepare(frame, cluster_key="utc_date"))
    days = M.day_terms(M.prepare(_five_days(), cluster_key="utc_date"))
    rng = np.random.default_rng(M.EMULATE_SEED)
    fresh = np.asarray([(lambda i: days["sum_r"].to_numpy()[i].sum() / days["n"].to_numpy()[i].sum())(
        rng.integers(0, 5, 5)) for _ in range(M.EMULATE_DRAWS)])
    np.testing.assert_array_equal(draws[("acct-a", "A0")], fresh)
    assert not np.array_equal(draws[("acct-a", "A1")], fresh)


def test_an_export_with_a_fill_inside_the_sealed_holdout_is_refused(tmp_path):
    import pandas as pd
    import pytest

    from goldbot.data.holdout_guard import HoldoutSealed

    p = tmp_path / "trades.csv"
    pd.DataFrame({"opened_utc": ["2026-06-01T10:00:00Z"], "pnl": [1.0]}).to_csv(p, index=False)
    with pytest.raises(HoldoutSealed):
        M.load(p)
    pd.DataFrame({"opened_utc": ["2026-11-30T10:00:00Z"], "pnl": [1.0]}).to_csv(p, index=False)
    assert len(M.load(p)) == 1
