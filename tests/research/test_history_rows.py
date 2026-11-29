"""goldbot/research/history_rows.py (backlog 278 Stage 1, quant ruling C5 on PR #533, Q1/Q2 on PR #534): r2-labelled
history-replay training rows for the self_retrain per-arm filters. Synthetic bars only."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from goldbot.data.holdout_guard import HoldoutSealed
from goldbot.research import history_replay as H
from goldbot.research import history_rows as HR
from goldbot.research import self_retrain as sr

UTC = "UTC"


def minutes(start: str, days: float, seed: int = 3, price: float = 1300.0) -> pd.DataFrame:
    """Weekday 1m bid/ask bars (no Saturday, no Sunday before 22:00), visible at their close."""
    ts = pd.date_range(start, periods=int(days * 1440), freq="1min", tz=UTC)
    ts = ts[~((ts.dayofweek == 5) | ((ts.dayofweek == 6) & (ts.hour < 22)) | ((ts.dayofweek == 4) & (ts.hour >= 21)))]
    rng = np.random.default_rng(seed)
    mid = price + np.cumsum(rng.normal(0, 0.25, len(ts)))
    out = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1)})
    for side, sh in (("bid", -0.15), ("ask", 0.15)):
        out[f"{side}_open"] = mid + sh
        out[f"{side}_close"] = mid + sh + rng.normal(0, 0.05, len(ts))
        out[f"{side}_high"] = np.maximum(out[f"{side}_open"], out[f"{side}_close"]) + 0.1
        out[f"{side}_low"] = np.minimum(out[f"{side}_open"], out[f"{side}_close"]) - 0.1
    out["tick_count"] = rng.integers(20, 200, len(ts)).astype(float)
    out["spread_mean"] = 0.3
    out["spread_max"] = 0.4
    return out


def flat_bars(start: str, n: int, mid: float = 1300.0, spread: float = 0.30) -> pd.DataFrame:
    ts = pd.date_range(start, periods=n, freq="1min", tz=UTC)
    out = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1)})
    for side, sh in (("bid", -spread / 2), ("ask", spread / 2)):
        for c in ("open", "high", "low", "close"):
            out[f"{side}_{c}"] = mid + sh
    out["tick_count"], out["spread_mean"], out["spread_max"] = 50.0, spread, spread
    return out


def dtb3(rows: list[tuple[str, float]]) -> pd.DataFrame:
    return pd.DataFrame({"available_utc": pd.to_datetime([a for a, _ in rows], utc=True, format="ISO8601"),
                         "rate_pct": [r for _, r in rows]})


def row_frame(**kw: object) -> pd.DataFrame:
    base = {"candidate_id": "Z9D:1", "arm": "Z9D", "tf": "15m", "side": 1.0, "stop_dist": 2.0, "target_dist": 1.0,
            "max_hold_s": 3600, "decision_utc": pd.Timestamp("2013-03-06 14:00", tz=UTC)}
    base.update(kw)
    r = pd.DataFrame([base])
    r["decision_utc"] = pd.to_datetime(r["decision_utc"], utc=True)
    r["session_day"] = H.session_day(r["decision_utc"]).astype(str)
    return r


# ---------------------------------------------------------------------------------------------- the seal (C5)
def sealed_rows(dec: str, end: str, exit_: str | None = None) -> pd.DataFrame:
    return pd.DataFrame({"decision_utc": pd.to_datetime([dec], utc=True),
                         "horizon_end_utc": pd.to_datetime([end], utc=True),
                         "label_exit_utc": pd.to_datetime([exit_ or end], utc=True)})


def test_seal_accepts_learn_rows():
    HR.assert_sealed(sealed_rows("2012-05-01 10:00", "2012-05-01 12:00"))


@pytest.mark.parametrize("dec,end,exit_", [
    ("2018-01-02 10:00", "2018-01-02 12:00", None),            # decided in confirm
    ("2017-12-29 20:00", "2018-01-02 01:00", "2017-12-29 21:00"),  # horizon crosses into 2018
    ("2017-12-29 20:00", "2017-12-31 01:00", "2018-01-02 00:00"),  # label exit after the seal (weekend gap)
    ("2009-12-31 10:00", "2009-12-31 12:00", None),            # test_old
    ("2025-11-03 10:00", "2025-11-03 12:00", None),            # holdout
])
def test_seal_refuses_any_row_reaching_outside_learn(dec, end, exit_):
    with pytest.raises((HR.WindowBreach, HoldoutSealed)):
        HR.assert_sealed(sealed_rows(dec, end, exit_))


def test_seal_refuses_unknown_horizon():
    r = sealed_rows("2012-05-01 10:00", "2012-05-01 12:00")
    r["label_exit_utc"] = pd.NaT
    with pytest.raises(HR.WindowBreach):
        HR.assert_sealed(r)


def test_label_bars_are_cut_at_the_seal():
    b = flat_bars("2017-12-29 20:00", 60 * 80)
    cut = HR.label_bars(b)
    assert pd.to_datetime(cut["ts_utc"], utc=True).max() < HR.SEAL
    assert pd.to_datetime(cut["visible_at"], utc=True).max() <= HR.SEAL


# ---------------------------------------------------------------------------------------------- r2 labels
def costs(rate: list[tuple[str, float]] | None = None) -> HR.HistoryCosts:
    return HR.HistoryCosts(dtb3=dtb3(rate or [("2013-01-01", 0.10)]))


def test_r2_label_spread_once_slippage_commission_and_no_swap_intraday():
    b = flat_bars("2013-03-06 13:00", 300)
    b.loc[b["ts_utc"] >= pd.Timestamp("2013-03-06 14:20", tz=UTC), [f"bid_{c}" for c in ("open", "high", "low", "close")]] = 1302.0
    out = HR.label_rows(b, row_frame(), costs())
    r = out.iloc[0]
    assert r["label_barrier"] == "target"
    entry, target = 1300.15, 1301.15                    # ask entry, target 1.0 above it on the bid
    c = HR.HistoryCosts(dtb3=dtb3([("2013-01-01", 0.10)]))
    want = (target - entry - c.prior_usd - c.prior_usd - c.commission_rt_per_oz) / 2.0
    assert r["label_sim_r"] == pytest.approx(want)
    assert r["swap_usd"] == 0.0
    assert r["cost_model_version"].startswith(HR.COST_MODEL_VERSION)


def test_r2_label_charges_dated_swap_per_rollover_and_ignores_a_later_publication():
    # a long held from Wednesday 14:00 to Thursday 15:00 crosses the Wednesday server midnight: 3 nights (triple day)
    b = flat_bars("2013-03-06 13:00", 60 * 30)
    row = row_frame(target_dist=50.0, max_hold_s=25 * 3600)
    early = HR.label_rows(b, row, costs([("2013-01-01", 1.00)])).iloc[0]
    # a release published after the row's session day started must not change its label (as-of on availability)
    late = HR.label_rows(b, row, costs([("2013-01-01", 1.00), ("2013-03-06 12:00", 25.0)])).iloc[0]
    assert early["label_barrier"] == "time"
    price = 1300.0
    nightly = price * (1.00 + 0.74) / 100 / 365
    assert early["swap_usd"] == pytest.approx(3 * nightly, rel=1e-6)
    assert late["swap_usd"] == pytest.approx(early["swap_usd"])
    assert late["label_sim_r"] == pytest.approx(early["label_sim_r"])


def test_r2_short_swap_is_paid_only_when_its_rate_is_negative():
    b = flat_bars("2013-03-06 13:00", 60 * 30)
    row = row_frame(side=-1.0, target_dist=50.0, max_hold_s=25 * 3600)
    low = HR.label_rows(b, row, costs([("2013-01-01", 0.10)])).iloc[0]     # 0.10 - 0.74 < 0: the short pays
    high = HR.label_rows(b, row, costs([("2013-01-01", 5.00)])).iloc[0]    # a credit is never counted
    assert low["swap_usd"] == pytest.approx(3 * 1300.0 * 0.64 / 100 / 365, rel=1e-6)
    assert high["swap_usd"] == 0.0


def test_unresolved_label_at_the_seal_is_dropped_never_censored():
    b = flat_bars("2017-12-29 18:00", 120)
    row = row_frame(decision_utc=pd.Timestamp("2017-12-29 18:30", tz=UTC), max_hold_s=10 * 86400, target_dist=50.0)
    assert HR.label_rows(HR.label_bars(b), row, costs()).empty


# ---------------------------------------------------------------------------------------------- features
@pytest.fixture(scope="module")
def mins() -> pd.DataFrame:
    return H.history_minutes(minutes("2013-01-01 22:00", 75))


def test_engine_rows_equal_the_engine_snapshot_function(mins):
    """The sr-v2 columns of `engine_rows` equal `history_replay.features_at` (feature_snapshots.decision_features,
    what the nightly snapshot and the engine's shadow scorer serve) bit for bit."""
    dec = pd.DatetimeIndex(pd.to_datetime(["2013-03-07 14:00", "2013-03-12 09:15", "2013-03-14 16:45"], utc=True))
    for tf in ("1m", "5m", "15m", "1h"):
        ref = H.features_at(mins, tf, dec).set_index("decision_utc")
        got = HR.engine_rows(mins, tf, dec).set_index("decision_utc")
        for c in sr.FEATURES:
            a, b = got[c].to_numpy(float), ref[c].to_numpy(float) if c in ref else np.full(len(dec), np.nan)
            assert np.array_equal(a, b, equal_nan=True), (tf, c, a, b)


def test_structural_d1_pair_is_nan_as_in_the_engine(mins):
    dec = pd.DatetimeIndex(pd.to_datetime(["2013-03-14 16:45"], utc=True))
    got = HR.engine_rows(mins, "15m", dec)
    assert got[list(HR.STRUCTURAL_NAN)].isna().all().all()
    assert got["d1_slope_ema20"].notna().all()


@pytest.mark.parametrize("tf", ["1m", "5m", "15m", "1h", "4h", "1d", "1w"])
def test_truncation_equals_full_store(mins, tf):
    """Quant C5: features at a decision from bars truncated at it equal those from the full store; a higher-timeframe
    bar is visible only at its open + tf."""
    rng = np.random.default_rng(7)
    ts = pd.to_datetime(mins["visible_at"], utc=True)
    pool = ts[(ts > pd.Timestamp("2013-03-01", tz=UTC))].to_numpy()
    for at in pd.DatetimeIndex(pd.to_datetime(rng.choice(pool, 3, replace=False), utc=True)):
        full = HR.engine_rows(mins, tf, pd.DatetimeIndex([at]))
        cut = HR.engine_rows(mins[ts <= at].reset_index(drop=True), tf, pd.DatetimeIndex([at]))
        assert np.array_equal(full[list(sr.FEATURES)].to_numpy(float), cut[list(sr.FEATURES)].to_numpy(float),
                              equal_nan=True)


def test_engine_rows_raise_on_a_bar_claiming_availability_after_the_decision(mins, monkeypatch):
    real = HR.engine_row

    def leaky(seen, tf, at):
        r = real(seen, tf, at)
        return {**r, "available_utc_max": at + pd.Timedelta(minutes=1)} if r else r
    monkeypatch.setattr(HR, "engine_row", leaky)
    with pytest.raises(ValueError, match="look-ahead"):
        HR.engine_rows(mins, "1m", pd.DatetimeIndex([pd.Timestamp("2013-03-12 10:00", tz=UTC)]))


def test_a_bar_is_not_seen_before_its_close(mins):
    # one minute before a 1h bar closes, that bar is not in the frame: its row equals the row at the previous close
    close = pd.Timestamp("2013-03-12 10:00", tz=UTC)
    a = HR.engine_rows(mins, "1h", pd.DatetimeIndex([close - pd.Timedelta(minutes=1)]))
    b = HR.engine_rows(mins, "1h", pd.DatetimeIndex([close - pd.Timedelta(hours=1)]))
    c = HR.engine_rows(mins, "1h", pd.DatetimeIndex([close]))
    cols = [x for x in sr.FEATURES if x not in ("min_since_london_open", "min_since_newyork_open")]
    assert np.array_equal(a[cols].to_numpy(float), b[cols].to_numpy(float), equal_nan=True)
    assert not np.array_equal(a[cols].to_numpy(float), c[cols].to_numpy(float), equal_nan=True)


@pytest.mark.parametrize("tf", ["1m", "5m", "15m", "1h"])
def test_a_minute_available_after_the_decision_is_never_read(mins, tf):
    at = pd.Timestamp("2013-03-12 10:00", tz=UTC)
    m = mins.copy()
    late = (pd.to_datetime(m["ts_utc"], utc=True) == at - pd.Timedelta(minutes=1)).to_numpy()
    m.loc[late, "available_utc"] = at + pd.Timedelta(hours=5)          # a revision written later
    m.loc[late, [c for c in m.columns if c.startswith(("bid_", "ask_"))]] = 9999.0
    got = HR.engine_rows(m, tf, pd.DatetimeIndex([at]))
    ref = HR.engine_rows(mins[~late].reset_index(drop=True), tf, pd.DatetimeIndex([at]))
    assert np.array_equal(got[list(sr.FEATURES)].to_numpy(float), ref[list(sr.FEATURES)].to_numpy(float),
                          equal_nan=True)


# ---------------------------------------------------------------------------------------------- parity (C5)
def parity_frames(n: int = 60, shift: float = 0.0, nan_b: int = 0) -> tuple[pd.DataFrame, pd.DataFrame]:
    rng = np.random.default_rng(1)
    dec = pd.date_range("2026-10-20", periods=n, freq="15min", tz=UTC)
    a = pd.DataFrame({"decision_utc": dec, "x": rng.normal(size=n), "k": np.ones(n)})
    b = a.copy()
    b["x"] = b["x"] + shift
    if nan_b:
        b.loc[: nan_b - 1, "x"] = np.nan
    return a, b


def test_parity_passes_identical_and_fails_shift_mask_and_thin():
    a, b = parity_frames()
    assert HR.parity_stats(a, b, ["x", "k"])["x"]["pass"]
    assert HR.parity_stats(a, b, ["x", "k"])["k"]["pass"]           # a constant column passes when equal
    a, b = parity_frames(shift=1.0)
    assert not HR.parity_stats(a, b, ["x"])["x"]["pass"]
    a, b = parity_frames(nan_b=5)
    assert not HR.parity_stats(a, b, ["x"])["x"]["pass"]
    a, b = parity_frames()
    b["x"] = b["x"] * 1.4                                            # same rank, wrong scale (quant R2)
    s = HR.parity_stats(a, b, ["x"])["x"]
    assert not s["pass"] and "sd ratio" in s["why"]
    a, b = parity_frames()
    b["x"] = b["x"] + 0.15 * a["x"].std(ddof=0)                     # same rank, level shifted 0.15 sd
    s = HR.parity_stats(a, b, ["x"])["x"]
    assert not s["pass"] and "mean diff" in s["why"]
    a, b = parity_frames(n=HR.PARITY_MIN_N - 1)
    s = HR.parity_stats(a, b, ["x"])["x"]
    assert not s["pass"] and "n" in s["why"]


def test_parity_all_nan_on_both_feeds_fails_closed():
    a, b = parity_frames()
    a["x"], b["x"] = np.nan, np.nan
    assert not HR.parity_stats(a, b, ["x"])["x"]["pass"]


# ---------------------------------------------------------------------------------------------- loader
def write_store(tmp: Path, *, parity_pass: set[str] | None = None) -> Path:
    rng = np.random.default_rng(0)
    n = 6
    dec = pd.date_range("2013-03-06 14:00", periods=n, freq="1D", tz=UTC)
    rows = pd.DataFrame({"candidate_id": [f"Z9D:{i}" for i in range(n)], "arm": "Z9D", "tf": "5m", "native": True,
                         "side": rng.choice([-1.0, 1.0], n), "decision_utc": dec,
                         "horizon_end_utc": dec + pd.Timedelta(hours=2), "label_exit_utc": dec + pd.Timedelta(hours=1),
                         "max_hold_s": 3600.0, "session_day": H.session_day(dec).astype(str),
                         "label_sim_r": rng.normal(size=n), "label_mid_r": rng.normal(size=n),
                         "label_barrier": "time", "cost_model_version": HR.COST_MODEL_VERSION})
    for c in sr.FEATURES:
        rows[c] = rng.normal(size=n)
    d = tmp / "rows"
    HR.write_rows(rows, d, name="rows_native", meta={"test": True})
    ok = sr.FEATURES if parity_pass is None else tuple(parity_pass)
    rep = {"spec": HR.PARITY_SPEC, "brokers": {b: {"5m": {c: {"pass": c in ok, "why": "test"} for c in sr.FEATURES}}
                                               for b in HR.PARITY_BROKERS}}
    (d / "parity.json").write_text(json.dumps(rep))
    return d


def test_loader_masks_the_structural_pair_and_parity_failures(tmp_path):
    d = write_store(tmp_path, parity_pass=set(sr.FEATURES) - {"spread_atr"})
    rows = HR.load_history_rows(d, broker="icm", parity=d / "parity.json")
    assert len(rows) == 6
    assert rows[list(HR.STRUCTURAL_NAN)].isna().all().all()
    assert rows["spread_atr"].isna().all()
    assert rows["rsi14"].notna().all()
    assert rows.attrs["masked"]["5m"] == sorted({"spread_atr", *HR.STRUCTURAL_NAN})
    X = sr.design(rows)                                              # self_retrain's own design accepts them
    assert list(X.columns) == list(sr.INPUTS)
    assert (rows["source"] == HR.SOURCE).all() and (rows["broker"] == "icm").all()


def test_loader_refuses_without_a_parity_report_or_for_another_broker(tmp_path):
    d = write_store(tmp_path)
    with pytest.raises(FileNotFoundError):
        HR.load_history_rows(d, broker="icm", parity=d / "missing.json")
    rows = HR.load_history_rows(d, broker="pepperstone", parity=d / "parity.json")
    assert rows[list(sr.FEATURES)].isna().all().all()                # no parity for that broker: every column masked
    rep = json.loads((d / "parity.json").read_text())
    rep["brokers"]["vantage"]["5m"]["rsi14"]["pass"] = False          # fails at the other broker only
    (d / "parity.json").write_text(json.dumps(rep))
    assert HR.load_history_rows(d, broker="icm", parity=d / "parity.json")["rsi14"].isna().all()


def test_loader_refuses_a_changed_file_and_a_row_past_the_seal(tmp_path):
    d = write_store(tmp_path)
    p = d / "rows_native.parquet"
    df = pd.read_parquet(p)
    df.loc[0, "label_sim_r"] = 9.0
    df.to_parquet(p, index=False)
    with pytest.raises(ValueError, match="sha256"):
        HR.load_history_rows(d, broker="icm", parity=d / "parity.json")
    d2 = write_store(tmp_path / "b")
    p2 = d2 / "rows_native.parquet"
    df = pd.read_parquet(p2)
    df.loc[0, "horizon_end_utc"] = pd.Timestamp("2018-01-02", tz=UTC)    # a row edited past the seal on disk
    df.to_parquet(p2, index=False)
    man = json.loads((d2 / "rows_native.json").read_text())
    man["sha256"] = HR._sha256(p2)
    (d2 / "rows_native.json").write_text(json.dumps(man))
    with pytest.raises(HR.WindowBreach):
        HR.load_history_rows(d2, broker="icm", parity=d2 / "parity.json")
    with pytest.raises(HR.WindowBreach):                                # and the writer refuses it in the first place
        HR.write_rows(df, tmp_path / "c", name="rows_native", meta={})


def test_inputs_38_names_the_spec():
    assert len(HR.INPUTS_38) == 38 and not set(HR.STRUCTURAL_NAN) & set(HR.INPUTS_38)
    assert set(HR.INPUTS_38) | set(HR.STRUCTURAL_NAN) == set(sr.INPUTS)


def test_arm_parity_needs_every_column_of_its_order():
    rep = {"spec": HR.PARITY_SPEC, "brokers": {"icm": {"5m": {"a": {"pass": True}, "b": {"pass": False}}}}}
    assert HR.arm_parity(rep, "icm", "5m", ["a"])
    assert not HR.arm_parity(rep, "icm", "5m", ["a", "b"])
    assert not HR.arm_parity(rep, "icm", "5m", ["a", "c"])          # a column the report never judged fails
    assert not HR.arm_parity(rep, "vantage", "5m", ["a"])


def test_card_inputs_is_per_arm_capacity_plus_intercept():
    # sr-v4 card rev 3 R4: c (frozen) + 1, never 0; F1A and RB1H were dropped (intercept only if ever read)
    assert HR.card_inputs("Z2P") == 8 and HR.card_inputs("RBR15") == 3 and HR.card_inputs("S1A") == 4
    assert HR.card_inputs("F1A") == 1 and HR.card_inputs("RB1H") == 1
    assert set(HR.CARD_C) == set(sr.PRENAMED) - {"F1A"}
    assert all(HR.card_inputs(a) >= 1 for a in sr.PRENAMED)


def _report(passing: dict[str, set[str]]) -> dict:
    cols = (*HR.CORE_12[1:], "atr_ratio_14_100", "atr14_pct")
    return {"spec": HR.PARITY_SPEC, "brokers": {b: {"5m": {c: {"pass": c in ok} for c in cols}}
                                                for b, ok in passing.items()}}


def test_arm_order_replaces_a_failing_column_with_the_next_and_needs_both_brokers():
    every = set(HR.CORE_12[1:]) | {"atr_ratio_14_100", "atr14_pct"}
    full = HR.arm_order(_report({"icm": every, "vantage": every}), "S1A", "5m")
    assert full["order"] == ["side", "tsmom_score", "dist_vwap48_atr"] and full["pass"]
    # dist_vwap48_atr fails at vantage only: it is removed, rv_ratio takes its place, the arm still passes
    one = HR.arm_order(_report({"icm": every, "vantage": every - {"dist_vwap48_atr"}}), "S1A", "5m")
    assert one["order"] == ["side", "tsmom_score", "rv_ratio"] and one["removed"] == ["dist_vwap48_atr"]
    assert one["pass"] and one["card_inputs"] == 4
    # too few passing columns to fill c: served at the largest passing prefix count, parity[arm] fails
    thin = HR.arm_order(_report({"icm": {"tsmom_score"}, "vantage": {"tsmom_score"}}), "Z2P", "5m")
    assert thin["served_c"] == 2 and not thin["pass"]


# ---------------------------------------------------------------------------------------------- review LOWs (#542)
def test_memory_of_matches_engine_rows_and_flags_a_short_memory(mins):
    from goldbot.research import feature_snapshots as fsnap
    dec = pd.DatetimeIndex(pd.to_datetime(["2013-01-02 10:00", "2013-03-14 16:45"], utc=True))
    got = HR.engine_rows(mins, "15m", dec)
    mem = HR.memory_of(mins, dec)
    assert got["memory_minutes"].tolist() == mem["memory_minutes"].tolist()
    assert mem["memory_minutes"].iloc[0] < fsnap.ENGINE_MINUTES             # a day after the first minute
    assert pd.Timestamp(mem["memory_from_utc"].iloc[0]) == pd.Timestamp(mins["ts_utc"].iloc[0])
    full = HR.memory_of(mins, pd.DatetimeIndex([mins["visible_at"].iloc[-1]]))
    assert full["memory_minutes"].iloc[0] == min(len(mins), fsnap.ENGINE_MINUTES)


def test_drop_short_memory_keeps_only_full_engine_memory():
    from goldbot.research import feature_snapshots as fsnap
    rows = pd.DataFrame({"arm": ["Z1P", "Z1P", "Z9D"], "tf": ["1m", "1m", "5m"],
                         "memory_minutes": [fsnap.ENGINE_MINUTES - 1, fsnap.ENGINE_MINUTES, 10]})
    kept, dropped = HR.drop_short_memory(rows)
    assert kept["memory_minutes"].tolist() == [fsnap.ENGINE_MINUTES]
    assert dropped == {"Z1P|1m": 1, "Z9D|5m": 1}


def test_concat_rows_of_only_empty_frames_is_an_empty_frame():
    cols = list(HR.ROW_COLS)
    assert list(HR.concat_rows([], cols).columns) == cols
    assert HR.concat_rows([pd.DataFrame(columns=cols)], cols).empty
