"""scripts/research/history_replay_counts.py (backlog 278 Stage 0, quant ruling C5 on PR #533): outcome-blind counts of
history-replay candidates per pre-named arm x timeframe, sealed to learn (2010-17) and learn_old (2003-05). Synthetic
bars only."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from goldbot.data.holdout_guard import HoldoutSealed
from goldbot.research import windows as W

ROOT = Path(__file__).resolve().parents[2]


def _load():
    spec = importlib.util.spec_from_file_location("history_replay_counts",
                                                  ROOT / "scripts" / "research" / "history_replay_counts.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["history_replay_counts"] = mod
    spec.loader.exec_module(mod)
    return mod


C = _load()


def bars(start: str, days: float) -> pd.DataFrame:
    n = int(days * 1440)
    rng = np.random.default_rng(1)
    ts = pd.date_range(start, periods=n, freq="1min", tz="UTC")
    mid = 1300 + np.cumsum(rng.normal(0, 0.3, n))
    out = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1)})
    for side, sh in (("bid", -0.15), ("ask", 0.15)):
        out[f"{side}_open"], out[f"{side}_close"] = mid + sh, mid + sh
        out[f"{side}_high"], out[f"{side}_low"] = mid + sh + 0.2, mid + sh - 0.2
    out["tick_count"] = rng.integers(20, 200, n)
    out["spread_mean"], out["spread_max"] = 0.3, 0.6
    return out


# ---------------------------------------------------------------------------------------------- windows and seals
def test_only_learn_and_learn_old_are_counted() -> None:
    assert C.WINDOWS == ("learn", "learn_old")
    assert C.window_span("learn") == (pd.Timestamp("2010-01-01", tz="UTC"), pd.Timestamp("2018-01-01", tz="UTC"))
    assert C.window_span("learn_old") == (pd.Timestamp("2003-01-01", tz="UTC"), pd.Timestamp("2006-01-01", tz="UTC"))
    for sealed in ("test_old", "confirm", "holdout", "embargo"):
        with pytest.raises((ValueError, PermissionError)):
            C.window_span(sealed)


def test_bars_outside_the_window_are_refused() -> None:
    lo, hi = C.window_span("learn")
    C.assert_bars_sealed(bars("2017-12-20", 3), lo, hi)            # all before 2018-01-01
    with pytest.raises(C.WindowBreach):
        C.assert_bars_sealed(bars("2017-12-31", 2), lo, hi)        # reaches confirm
    with pytest.raises(C.WindowBreach):
        C.assert_bars_sealed(bars("2009-12-31", 2), lo, hi)        # reaches back into test_old
    with pytest.raises(HoldoutSealed):
        C.assert_bars_sealed(bars("2025-09-30", 2), lo, pd.Timestamp("2027-01-01", tz="UTC"))


def test_rows_whose_horizon_reaches_the_window_end_are_dropped_then_asserted() -> None:
    lo, hi = C.window_span("learn")
    rows = pd.DataFrame({
        "decision_utc": pd.DatetimeIndex(["2017-12-20", "2017-12-31 20:00", "2017-12-31 23:00"], tz="UTC"),
        "horizon_end_utc": pd.DatetimeIndex(["2017-12-21", "2018-01-01 00:00", pd.NaT], tz="UTC")})
    kept, dropped = C.keep_inside(rows, lo, hi)
    assert len(kept) == 1 and dropped == 2            # the end itself and an unknown (clipped) horizon both go
    C.assert_rows_sealed(kept, lo, hi)
    with pytest.raises(C.WindowBreach):
        C.assert_rows_sealed(rows.iloc[[1]], lo, hi)
    with pytest.raises(C.WindowBreach):
        C.assert_rows_sealed(rows.assign(decision_utc=pd.Timestamp("2009-12-31", tz="UTC")).iloc[[0]], lo, hi)


def test_horizon_end_is_wall_clock_never_shorter_than_nominal_and_unknown_when_clipped() -> None:
    db = C.decision_bars(bars("2012-03-05", 10), "1h")
    end = C.horizon_end(db, np.array([0, len(db) - 3]), hold_bars=4, tf="1h")
    close = pd.DatetimeIndex(db["visible_at"])
    assert end[0] >= close[0] + pd.Timedelta(hours=5) + C.MAX_SEND_DELAY
    assert pd.isna(end[1])                            # idx + 1 + hold beyond the frame: unknown, so dropped


# ---------------------------------------------------------------------------------------------- point in time
@pytest.mark.parametrize("tf", ["15m", "1h", "2h", "4h", "1d", "1w"])
def test_decision_bars_are_visible_only_after_they_close_and_survive_truncation(tf: str) -> None:
    b1 = bars("2012-01-02", 60)
    full = C.decision_bars(b1, tf)
    open_, vis = pd.DatetimeIndex(full["ts_utc"]), pd.DatetimeIndex(full["visible_at"])
    if tf in ("1d",):
        assert (vis > open_).all()                    # feature-day bar: visible at its own settlement
    else:
        assert (vis == open_ + pd.Timedelta(seconds=C.TF_SECONDS[tf])).all()
    # truncation: every bar visible by T is identical when the minutes after T never existed
    for cut in (pd.Timestamp("2012-01-20 13:37", tz="UTC"), pd.Timestamp("2012-02-14 06:00", tz="UTC")):
        trunc = C.decision_bars(b1[pd.DatetimeIndex(b1["visible_at"]) <= cut], tf)
        a = full[pd.DatetimeIndex(full["visible_at"]) <= cut].reset_index(drop=True)
        b = trunc[pd.DatetimeIndex(trunc["visible_at"]) <= cut].reset_index(drop=True)
        pd.testing.assert_frame_equal(a, b, check_dtype=False)
        assert (pd.DatetimeIndex(b["visible_at"]) <= cut).all()


def test_a_feature_minute_after_the_decision_raises() -> None:
    from goldbot.research import history_replay as H
    m = H.history_minutes(bars("2012-03-05", 6))
    m.loc[m.index[-1], "available_utc"] = pd.Timestamp("2012-03-08 10:00", tz="UTC")   # seeded future release
    m.loc[m.index[-1], "visible_at"] = pd.Timestamp("2012-03-08 10:00", tz="UTC")
    m = m.sort_values("available_utc").reset_index(drop=True)
    with pytest.raises(ValueError, match="look-ahead"):
        C.sample_features(m, "5m", pd.DatetimeIndex(["2012-03-08 10:00"], tz="UTC"))


# ---------------------------------------------------------------------------------------------- outcome-blind
def test_count_frames_carry_no_label_outcome_or_score_column() -> None:
    banned = {"r", "r_mid", "label", "y", "score", "move_usd", "exit_px", "barrier_hit", "label_exit_utc", "pnl"}
    assert not banned & set(C.ROW_COLS)
    assert not banned & set(C.CELL_COLS)
    src = (ROOT / "scripts" / "research" / "history_replay_counts.py").read_text()
    assert "H.label(" not in src and "run_arm(" not in src


def test_full_row_needs_all_39_market_inputs() -> None:
    from goldbot.research import self_retrain as sr
    f = pd.DataFrame({c: [1.0, 1.0] for c in sr.FEATURES})
    f.loc[1, "d1_rv_ratio"] = np.nan
    assert C.full_row(f).tolist() == [True, False]
    assert C.NEED_FULL == 430 * 40 and C.MIN_TRAIN == sr.MIN_TRAIN


def test_learn_window_span_matches_w2() -> None:
    assert C.window_span("learn") == W.bounds("learn")


def test_the_record_states_what_later_training_rows_still_need() -> None:
    text = " ".join(C.NOTES)
    for must in ("r2", "spread charged once", "swap per rollover", "parity", "2026-10"):
        assert must in text


# ---------------------------------------------------------------------------------------------- review LOWs (#535)
@pytest.mark.parametrize("exc", [C.WindowBreach("seal"), HoldoutSealed("holdout")])
def test_a_seal_breach_in_a_cell_is_raised_never_recorded(monkeypatch, exc) -> None:
    def boom(*_a, **_k):
        raise exc
    monkeypatch.setattr(C, "candidate_rows", boom)
    cell: dict = {}
    with pytest.raises(type(exc)):
        C.cell_rows("learn", "Z9D", "15m", pd.DataFrame(), pd.DataFrame(), (np.zeros(0), np.zeros(0)), cell)


def test_any_other_cell_error_is_recorded_per_cell(monkeypatch) -> None:
    def boom(*_a, **_k):
        raise KeyError("no such arm")
    monkeypatch.setattr(C, "candidate_rows", boom)
    cell: dict = {}
    rows, dropped = C.cell_rows("learn", "Z9D", "15m", pd.DataFrame(), pd.DataFrame(), (np.zeros(0), np.zeros(0)), cell)
    assert rows.empty and dropped == 0 and list(rows.columns) == list(C.ROW_COLS)
    assert cell["error"].startswith("KeyError")


def test_concat_rows_of_only_empty_cells_is_an_empty_frame() -> None:
    empty = pd.DataFrame(columns=list(C.ROW_COLS))
    out = C.concat_rows([empty, empty])
    assert out.empty and list(out.columns) == list(C.ROW_COLS)
    assert C.concat_rows([]).empty
