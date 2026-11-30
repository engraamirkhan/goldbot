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
SLIP = HR.HistoryCosts.model_fields["prior_usd"].default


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
FV = "fv-test"


def write_store(tmp: Path, *, parity_pass: set[str] | None = None, arms: tuple[str, ...] = ("Z9D",),
                tf: str = "5m", cost_model: str | None = None) -> Path:
    rng = np.random.default_rng(0)
    n = 6
    dec = pd.date_range("2013-03-06 14:00", periods=n, freq="1D", tz=UTC)
    rows = pd.DataFrame({"candidate_id": [f"{arms[i % len(arms)]}:{i}" for i in range(n)],
                         "arm": [arms[i % len(arms)] for i in range(n)], "tf": tf, "native": True,
                         "side": rng.choice([-1.0, 1.0], n), "decision_utc": dec,
                         "horizon_end_utc": dec + pd.Timedelta(hours=2), "label_exit_utc": dec + pd.Timedelta(hours=1),
                         "max_hold_s": 3600.0, "session_day": H.session_day(dec).astype(str),
                         "label_sim_r": rng.normal(size=n), "label_mid_r": rng.normal(size=n),
                         "label_barrier": "time", "cost_model_version": HR.COST_MODEL_VERSION})
    for c in sr.FEATURES:
        rows[c] = rng.normal(size=n)
    d = tmp / "rows"
    meta = {"feature_version": FV, **({"cost_model": cost_model} if cost_model else {})}
    HR.write_rows(rows, d, name="rows_native", meta=meta)
    ok = sr.FEATURES if parity_pass is None else tuple(parity_pass)
    rep = {"spec": HR.PARITY_SPEC, "feature_version": FV,
           "brokers": {b: {tf: {c: {"pass": c in ok, "why": "test"} for c in sr.FEATURES}} for b in HR.PARITY_BROKERS}}
    (d / "parity.json").write_text(json.dumps(rep))
    vm = {"arms": {a: {"pass": True} for a in HR.CARD_C}}
    (d / "volmatch.json").write_text(json.dumps(vm))
    return d


def pinned(d: Path) -> dict[str, str]:
    return {"rows_native": json.loads((d / "rows_native.json").read_text())["sha256"]}


def load(d: Path, **kw: object) -> pd.DataFrame:
    kw.setdefault("broker", "icm")
    kw.setdefault("parity", d / "parity.json")
    kw.setdefault("expected_sha", pinned(d))
    kw.setdefault("volmatch", d / "volmatch.json")
    return HR.load_history_rows(d, **kw)  # type: ignore[arg-type]


def test_an_arm_failing_the_vol_match_is_refused(tmp_path):
    """Quant H1 acceptance, fail closed: an arm recorded pass false (or never judged) in the volmatch record is never
    returned; the literal-$ sensitivity needs no record."""
    d = write_store(tmp_path, arms=("Z9D", "Z2P"))
    assert set(load(d)["arm_id"]) == {"Z9D", "Z2P"}
    vm = json.loads((d / "volmatch.json").read_text())
    vm["arms"]["Z2P"]["pass"] = False
    (d / "volmatch.json").write_text(json.dumps(vm))
    rows = load(d)
    assert set(rows["arm_id"]) == {"Z9D"} and "Z2P" in rows.attrs["volmatch_refused"]
    with pytest.raises(ValueError, match="H1"):
        load(d, arm="Z2P")
    del vm["arms"]["Z9D"]
    (d / "volmatch.json").write_text(json.dumps(vm))
    assert load(d).empty                                              # an unjudged arm is refused too
    with pytest.raises(FileNotFoundError, match="volmatch"):
        load(d, volmatch=d / "missing.json")


def test_loader_masks_the_structural_pair_and_parity_failures(tmp_path):
    d = write_store(tmp_path, parity_pass=set(sr.FEATURES) - {"spread_atr"})
    rows = load(d)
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
        load(d, parity=d / "missing.json")
    rep = json.loads((d / "parity.json").read_text())
    rep["brokers"]["vantage"]["5m"]["rsi14"]["pass"] = False          # fails at the other broker only
    (d / "parity.json").write_text(json.dumps(rep))
    assert load(d)["rsi14"].isna().all()


def test_loader_refuses_a_changed_file_and_a_row_past_the_seal(tmp_path):
    d = write_store(tmp_path)
    p = d / "rows_native.parquet"
    want = pinned(d)
    df = pd.read_parquet(p)
    df.loc[0, "label_sim_r"] = 9.0
    df.to_parquet(p, index=False)
    with pytest.raises(ValueError, match="sha256"):
        load(d, expected_sha=want)
    d2 = write_store(tmp_path / "b")
    p2 = d2 / "rows_native.parquet"
    df = pd.read_parquet(p2)
    df.loc[0, "horizon_end_utc"] = pd.Timestamp("2018-01-02", tz=UTC)    # a row edited past the seal on disk
    df.to_parquet(p2, index=False)
    man = json.loads((d2 / "rows_native.json").read_text())
    man["sha256"] = HR._sha256(p2)
    (d2 / "rows_native.json").write_text(json.dumps(man))
    with pytest.raises(HR.WindowBreach):
        load(d2)
    with pytest.raises(HR.WindowBreach):                                # and the writer refuses it in the first place
        HR.write_rows(df, tmp_path / "c", name="rows_native", meta={})


# ---------------------------------------------------------------------------------------------- quant M2 on #542
def test_a_stale_horizon_with_an_edited_hold_is_refused(tmp_path):
    d = write_store(tmp_path)
    p = d / "rows_native.parquet"
    df = pd.read_parquet(p)
    df.loc[0, "max_hold_s"] = 6 * 3600.0                             # stored horizon (decision + 2 h) now stale
    df.to_parquet(p, index=False)
    man = json.loads((d / "rows_native.json").read_text())
    man["sha256"] = HR._sha256(p)                                    # re-signed beside the file
    (d / "rows_native.json").write_text(json.dumps(man))
    with pytest.raises(HR.WindowBreach, match="horizon"):
        load(d)
    with pytest.raises(HR.WindowBreach, match="horizon"):
        HR.assert_sealed(df)


def test_a_re_signed_manifest_is_refused_against_the_pinned_sha(tmp_path):
    d = write_store(tmp_path)
    want = pinned(d)
    p = d / "rows_native.parquet"
    df = pd.read_parquet(p)
    df.loc[0, "label_mid_r"] = 3.0
    df.to_parquet(p, index=False)
    man = json.loads((d / "rows_native.json").read_text())
    man["sha256"] = HR._sha256(p)
    (d / "rows_native.json").write_text(json.dumps(man))
    with pytest.raises(ValueError, match="pinned"):
        load(d, expected_sha=want)
    with pytest.raises(ValueError, match="pin"):
        load(d, expected_sha={})


def test_feature_version_replay_version_and_cost_model_must_match(tmp_path):
    d = write_store(tmp_path)
    rep = json.loads((d / "parity.json").read_text())
    rep["feature_version"] = "another"
    (d / "parity.json").write_text(json.dumps(rep))
    with pytest.raises(ValueError, match="feature_version"):
        load(d)
    d2 = write_store(tmp_path / "lit", cost_model=f"{HR.LITERAL_COST_MODEL}:abc")
    with pytest.raises(ValueError, match="cost model"):
        load(d2)                                                     # the literal-$ sensitivity is never read by default
    assert len(load(d2, cost_model=HR.LITERAL_COST_MODEL)) == 6
    man = json.loads((d2 / "rows_native.json").read_text())
    man["replay_version"] = "r1"
    (d2 / "rows_native.json").write_text(json.dumps(man))
    with pytest.raises(ValueError, match="replay_version"):
        load(d2, cost_model=HR.LITERAL_COST_MODEL)


# ---------------------------------------------------------------------------------------------- quant L1, L3 on #542
def test_non_card_arms_are_never_returned(tmp_path):
    d = write_store(tmp_path, arms=("Z9D", "F1A", "RB1H"))
    rows = load(d)
    assert set(rows["arm_id"]) == {"Z9D"}
    with pytest.raises(ValueError, match="card"):
        load(d, arm="F1A")


def test_z1p_stays_on_the_volmatch_record_but_is_never_loaded(tmp_path):
    """Quant ruling 1 on #542: Z1P failed the vol-match gate (0.257) and was dropped at 0 K. volcheck keeps it on
    record (every pre-named stop arm but F1A); the loader never returns it, the record's pass false or not."""
    S = _rows_script()
    assert "Z1P" in S.VOLCHECK_ARMS and "F1A" not in S.VOLCHECK_ARMS and "Z1P" not in HR.CARD_C
    assert set(S.ARMS) == set(HR.CARD_C) and len(S.ARMS) == 8 and set(S.ARMS) < set(S.VOLCHECK_ARMS)
    d = write_store(tmp_path, arms=("Z9D", "Z1P"))
    vm = json.loads((d / "volmatch.json").read_text())
    for verdict in (False, True):                       # a passing record would not admit a non-card arm either
        vm["arms"]["Z1P"] = {"pass": verdict}
        (d / "volmatch.json").write_text(json.dumps(vm))
        assert set(load(d)["arm_id"]) == {"Z9D"}
        with pytest.raises(ValueError, match="card"):
            load(d, arm="Z1P")


@pytest.mark.parametrize("key", ["../rows_native", "sub/rows_native", "/abs/rows_native", "", "..", "."])
def test_an_expected_sha_key_that_is_not_a_bare_name_is_refused(tmp_path, key):
    d = write_store(tmp_path)
    with pytest.raises(ValueError, match="bare rows file name"):
        load(d, expected_sha={key: pinned(d)["rows_native"]})


def test_a_timeframe_with_no_passing_column_is_refused(tmp_path):
    d = write_store(tmp_path, tf="4h", parity_pass=set())
    with pytest.raises(ValueError, match="4h"):
        load(d)


def test_an_arm_gets_only_its_card_order(tmp_path):
    d = write_store(tmp_path)
    rows = load(d, arm="Z9D")
    want = HR.arm_order(json.loads((d / "parity.json").read_text()), "Z9D", "5m")["order"]
    assert rows.attrs["order"]["5m"] == want and len(want) == HR.CARD_C["Z9D"]
    assert set(sr.FEATURES) & set(rows.columns) == set(want) - {"side"}
    assert list(sr.design(rows).columns) == list(sr.INPUTS)          # the trainer still reads it (others NaN)


def test_vol_of_vol_60_never_enters_an_order():
    every = set(sr.FEATURES)
    rep = {"spec": HR.PARITY_SPEC, "brokers": {b: {"1m": {c: {"pass": True} for c in every}} for b in HR.PARITY_BROKERS}}
    from goldbot.research.sr_v3 import P30_REST
    big = dict(HR.CARD_C, Z2P=40)
    import unittest.mock as um
    with um.patch.dict(HR.CARD_C, big):
        order = HR.arm_order(rep, "Z2P", "1m")["order"]
    assert "vol_of_vol_60" in P30_REST and "vol_of_vol_60" not in order
    assert "vol_of_vol_60" in HR.ORDER_EXCLUDED


# ---------------------------------------------------------------------------------------------- quant H1 on #542
def test_k_is_computed_for_every_arm_including_structural_stops():
    """ADR 0114 decision 1 as amended (quant ruling 2 on #542): k = L60 / L_REF for every arm, RBR15 included."""
    level = np.array([0.4, 1.2, np.nan])
    kr = HR.vol_k("RBR15", "15m", level)
    assert kr[0] == pytest.approx(0.4 / HR.L_REF["15m"]) and np.isnan(kr[2])
    k = HR.vol_k("Z9D", "5m", level)
    assert k[0] == pytest.approx(0.4 / HR.L_REF["5m"]) and np.isnan(k[2])
    assert HR.ATR_STOP_ARMS == frozenset({"RBR15"})
    assert set(HR.L_REF) >= {"1m", "5m", "15m"} and all(v > 0 for v in HR.L_REF.values())


def test_structural_stop_arm_scales_costs_and_band_not_its_stop(monkeypatch):
    """RBR15: its structural stop is never multiplied; its $1/$40 skip band and its costs are (x k)."""
    S = _rows_script()
    stops = np.array([0.15, 0.5, 2.0, 9.5, 12.0])
    db = H.decision_bars(minutes("2013-01-01 22:00", 3), "15m")
    fake = pd.DataFrame({"idx": np.arange(100, 105), "side": [1, -1, 1, -1, 1], "risk_usd": stops,
                         "target_r": 2.0, "max_bars": 95})
    seen: dict = {}

    def cands(arm, ctx):
        seen["params"] = dict(arm.params)
        return fake
    monkeypatch.setattr(S.R, "candidates", cands)
    monkeypatch.setattr(HR, "vol_level", lambda db_, dec, **kw: (np.full(len(dec), 0.25 * HR.L_REF["15m"]),
                                                                  np.full(len(dec), 60)))
    bl = (np.zeros(0, np.int64), np.zeros(0, np.int64))
    rows = S.candidate_rows("RBR15", "15m", db, db, bl)
    assert "min_stop_usd" not in seen["params"] and "max_stop_usd" not in seen["params"]   # band applied x k after
    # k = 0.25: the band is [$0.25, $10]: 0.15 and 12.0 are skipped, the rest keep their structural stop unscaled
    assert rows["stop_dist"].tolist() == [0.5, 2.0, 9.5]
    assert np.allclose(rows["vol_k"], 0.25) and np.allclose(rows["target_dist"], 2.0 * rows["stop_dist"])
    lit = S.candidate_rows("RBR15", "15m", db, db, bl, literal=True)
    assert "min_stop_usd" in seen["params"] and (lit["vol_k"] == 1.0).all()
    # its costs: the label charges the scaled prior and commission (as every arm)
    c = HR.HistoryCosts(dtb3=dtb3([("2013-01-01", 0.10)]))
    m = c.model(start=pd.Timestamp("2013-01-02", tz=UTC), price=1300.0, rate_pct=0.1, k=0.25)
    assert m.prior_usd == pytest.approx(0.25 * SLIP) and m.commission_rt_per_oz == pytest.approx(0.25 * 0.08)


def test_spread_paid_is_the_label_path_residual():
    """Quant F1 on #542: spread_paid_usd is what the bid/ask path paid against mid, entry AND exit:
    (mid_r - sim_r) x stop - entry_charge - exit_charge - overshoot - commission - swap. On a fast stop-out whose exit
    spread widens it is larger than the entry quote."""
    b = flat_bars("2013-03-06 13:00", 300)
    hit = pd.to_datetime(b["ts_utc"], utc=True) == pd.Timestamp("2013-03-06 14:10", tz=UTC)
    b.loc[hit, ["bid_open", "bid_close"]] = 1299.0                     # the bid side gaps away: spread 1.15
    b.loc[hit, "bid_low"] = 1297.0                                     # through the long's stop (ask 1300.15 - 2)
    r = HR.label_rows(b, row_frame(target_dist=50.0, max_hold_s=7200), costs()).iloc[0]
    assert r["label_barrier"] == "stop"
    total = (r["spread_paid_usd"] + r["entry_charge_usd"] + r["exit_charge_usd"] + r["stop_overshoot_usd"]
             + 0.08 + r["swap_usd"])
    assert total == pytest.approx((r["label_mid_r"] - r["label_sim_r"]) * 2.0)
    assert r["spread_paid_usd"] > 0.30 and r["stop_overshoot_usd"] == pytest.approx(SLIP)
    flat = HR.label_rows(flat_bars("2013-03-06 13:00", 300), row_frame(target_dist=50.0, max_hold_s=1800),
                         costs()).iloc[0]
    assert flat["label_barrier"] == "time" and flat["spread_paid_usd"] == pytest.approx(0.30)   # entry + exit halves


def test_scaled_priors_give_live_cost_in_r():
    """Slippage prior and commission x k, with stop_usd x k: their cost in R is the live one at any k."""
    c = HR.HistoryCosts(dtb3=dtb3([("2013-01-01", 0.10)]))
    start = pd.Timestamp("2013-03-05 22:00", tz=UTC)
    stop_usd = 4.5
    live = c.model(start=start, price=1300.0, rate_pct=0.1, k=1.0)
    for k in (0.2, 0.37, 1.0, 2.5):
        m = c.model(start=start, price=1300.0, rate_pct=0.1, k=k)
        assert m.prior_usd / (stop_usd * k) == pytest.approx(live.prior_usd / stop_usd)
        assert m.commission_rt_per_oz / (stop_usd * k) == pytest.approx(live.commission_rt_per_oz / stop_usd)
        assert m.swap == live.swap                                   # the swap stays dated on the decision price
    with pytest.raises(ValueError):
        c.model(start=start, price=1300.0, rate_pct=0.1, k=float("nan"))


def test_label_charges_each_leg_the_scaled_prior():
    b = flat_bars("2013-03-06 13:00", 300)
    row = row_frame(stop_dist=1.0, target_dist=50.0, max_hold_s=1800).assign(vol_k=0.4)
    r = HR.label_rows(b, row, costs()).iloc[0]
    assert r["entry_charge_usd"] == pytest.approx(0.4 * SLIP) and r["exit_charge_usd"] == pytest.approx(0.4 * SLIP)
    assert r["spread_paid_usd"] == pytest.approx(0.30)


def test_vol_level_is_point_in_time_and_vol_matching_is_price_level_free():
    """L_tf reads only sessions before the decision's; scaling every price by 3 scales L_tf by 3, so stop / ATR14 of a
    vol-matched stop does not depend on the era's price level."""
    m = minutes("2013-01-01 22:00", 100)
    db = H.decision_bars(m, "5m")
    at = pd.DatetimeIndex(pd.to_datetime(["2013-04-02 14:00"], utc=True))
    lvl, used = HR.vol_level(db, at)
    assert used[0] == HR.VOL_SESSIONS and np.isfinite(lvl[0])
    later = db[pd.to_datetime(db["ts_utc"], utc=True) >= pd.Timestamp("2013-04-02", tz=UTC)].index
    poked = db.copy()
    for c in [c for c in db.columns if c.startswith(("bid_", "ask_"))]:
        poked.loc[later, c] = poked.loc[later, c] * 50                 # anything from the decision's day on
    assert HR.vol_level(poked, at)[0][0] == lvl[0]
    big = db.copy()
    for c in [c for c in db.columns if c.startswith(("bid_", "ask_"))]:
        big[c] = big[c] * 3
    assert HR.vol_level(big, at)[0][0] == pytest.approx(3 * lvl[0])
    assert np.isnan(HR.vol_level(db, pd.DatetimeIndex(pd.to_datetime(["2013-01-10 14:00"], utc=True)))[0][0])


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
    assert HR.card_inputs("F1A") == 1 and HR.card_inputs("RB1H") == 1 and HR.card_inputs("Z1P") == 1
    assert set(HR.CARD_C) == set(sr.PRENAMED) - {"F1A", "Z1P"} and len(HR.CARD_C) == 8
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


def test_spread_s60_is_the_trailing_session_median_of_the_quoted_spread():
    m = minutes("2013-01-01 22:00", 100)
    at = pd.DatetimeIndex(pd.to_datetime(["2013-04-02 14:00", "2013-01-10 14:00"], utc=True))
    s = HR.spread_s60(m, at)
    assert s[0] == pytest.approx(0.30, abs=0.01) and np.isnan(s[1])             # fewer than 60 sessions before: none
    wide = m.copy()
    day = pd.to_datetime(wide["ts_utc"], utc=True) >= pd.Timestamp("2013-04-01 22:00", tz=UTC)
    wide.loc[day, "ask_close"] = wide.loc[day, "ask_close"] + 5.0     # the decision's own session never counts
    assert HR.spread_s60(wide, at[:1])[0] == s[0]


def test_manifest_and_rows_carry_the_fields_the_sr_v4_trainer_reads(tmp_path):
    """#555 reads these names exactly: manifest cost_model, s_ref (1m/5m/15m), s_ref_sha256, sha256, feature_version,
    replay_version; rows cost_model_version (hr-r2-vm-v2...), vol_k, spread_paid_usd, spread_s60_usd."""
    d = write_store(tmp_path)
    man = json.loads((d / "rows_native.json").read_text())
    for key in ("cost_model", "s_ref", "s_ref_sha256", "sha256", "feature_version", "replay_version"):
        assert key in man, key
    assert man["cost_model"].startswith("hr-r2-vm-v2") and HR.COST_MODEL_VERSION == "hr-r2-vm-v2"
    assert set(man["s_ref"]) >= {"1m", "5m", "15m"} and all(v > 0 for v in man["s_ref"].values())
    assert man["s_ref_sha256"] == HR.REF_INPUTS_SHA256 and man["replay_version"] == "r2"
    assert set(man["l_ref"]) >= {"1m", "5m", "15m"} and man["l_ref_sha256"] == HR.REF_INPUTS_SHA256
    assert {"spread_paid_usd", "cost_model_version"} <= set(HR.LABEL_COLS)
    b = flat_bars("2013-03-06 13:00", 300)
    r = HR.label_rows(b, row_frame(target_dist=50.0, max_hold_s=1800).assign(vol_k=0.5), costs()).iloc[0]
    assert r["cost_model_version"].startswith("hr-r2-vm-v2:")


def test_decision_quote_is_the_last_available_bar_and_a_stale_one_is_none():
    b = flat_bars("2013-03-06 13:00", 60)                             # 13:00 .. 14:00, spread 0.30 at 1300
    at = pd.DatetimeIndex(pd.to_datetime(["2013-03-06 13:30", "2013-03-06 14:04", "2013-03-06 14:06"], utc=True))
    spread, price = HR.decision_quotes(b, at)
    assert spread[0] == pytest.approx(0.30) and price[0] == pytest.approx(1300.0)
    assert spread[1] == pytest.approx(0.30)                           # last close 14:00, 4 min old: kept
    assert np.isnan(spread[2]) and np.isnan(price[2])                 # 6 min old: stale, excluded by the caller
    late = b.copy()
    late["available_utc"] = pd.to_datetime(late["visible_at"], utc=True)
    late.loc[late.index[-1], "available_utc"] = pd.Timestamp("2013-03-06 15:00", tz=UTC)   # a revised minute
    late.loc[late.index[-1], ["ask_close"]] = 1399.0
    assert HR.decision_quotes(late, at[:1])[0][0] == pytest.approx(0.30)


@pytest.mark.parametrize("tf", ["1m", "5m", "15m"])
def test_l60_and_s60_read_only_the_sessions_before_the_decision_session(tf):
    """Quant on #555: L60 and S60 from the 60 sessions strictly before the decision's session: bars truncated at the
    decision's session start give the same values as the full store."""
    m = minutes("2013-01-01 22:00", 100)
    at = pd.DatetimeIndex(pd.to_datetime(["2013-04-02 14:00", "2013-04-03 09:30"], utc=True))
    db = H.decision_bars(m, tf)
    full_l, full_s = HR.vol_level(db, at)[0], HR.spread_s60(m, at)
    for i, t in enumerate(at):
        start = pd.Timestamp(H.session_day(pd.DatetimeIndex([t]))[0]).tz_localize("America/New_York") \
            - pd.Timedelta(hours=7)
        cut_m = m[pd.to_datetime(m["ts_utc"], utc=True) < start].reset_index(drop=True)
        cut_db = H.decision_bars(cut_m, tf)
        assert HR.vol_level(cut_db, at[i:i + 1])[0][0] == full_l[i]
        assert HR.spread_s60(cut_m, at[i:i + 1])[0] == full_s[i]


def _rows_script():
    import importlib.util
    import sys
    path = Path(__file__).resolve().parents[2] / "scripts" / "research" / "history_replay_rows.py"
    spec = importlib.util.spec_from_file_location("history_replay_rows", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["history_replay_rows"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_band_rule_per_day_at_k1_equals_the_full_run(monkeypatch):
    """S1A/S1B stop = clip(ATR5m, $3, $6): volatility matching scales the band edges by the day's k. At k = 1 the
    per-day run equals the rule run once over the whole series (same bars, sides and stops)."""
    from goldbot.research import arm_rules as R
    S = _rows_script()
    m = minutes("2013-01-01 22:00", 100)
    db = H.decision_bars(m, "5m")
    bl = (np.zeros(0, np.int64), np.zeros(0, np.int64))
    arm = H.load_arm("S1B")
    assert S.is_band_arm(arm) and not S.is_band_arm(H.load_arm("Z9D"))
    monkeypatch.setattr(HR, "vol_k", lambda a, tf, level: np.where(np.isfinite(level), 1.0, np.nan))
    whole = R.candidates(arm, R.RuleContext(bars=db, b1=m, blackout_lo=bl[0], blackout_hi=bl[1]))
    band = S.band_candidates(arm, "5m", m, db, bl)
    day = HR.bar_session_day(db)
    _, first = np.unique(day, return_index=True)
    lvl, _ = HR.vol_level(db, pd.DatetimeIndex(db["visible_at"].iloc[first]))
    start = int(first[np.flatnonzero(np.isfinite(lvl))[0]])
    w = whole[whole["idx"] >= start].reset_index(drop=True)
    assert len(band) and np.array_equal(w["idx"].to_numpy(), band["idx"].to_numpy())
    assert np.allclose(w["risk_usd"].to_numpy(), band["risk_usd"].to_numpy(), rtol=0, atol=1e-9)
    monkeypatch.setattr(HR, "vol_k", lambda a, tf, level: np.where(np.isfinite(level), 0.25, np.nan))
    quarter = S.band_candidates(arm, "5m", m, db, bl)
    assert (quarter["risk_usd"] <= 6.0 * 0.25 + 1e-12).all() and (quarter["risk_usd"] >= 3.0 * 0.25 - 1e-12).all()


# ---------------------------------------------------------------------------------------------- provenance (quant on #542)
@pytest.mark.parametrize(("porcelain", "dirty"), [
    ("", False),
    ("?? .DS_Store\n?? docs/finance/ledger.md\n", False),        # untracked notes are not code
    ("?? goldbot/research/new.py\n", True),                      # untracked code can be imported
    ("?? scripts/x.py\n", True),
    (" M docs/BACKLOG.md\n", True),                              # any tracked change
    ("M  goldbot/research/history_rows.py\n", True),
])
def test_is_dirty_names_a_change_that_can_alter_a_build(porcelain, dirty):
    assert _rows_script().is_dirty(porcelain) is dirty


def test_git_state_reads_this_checkout():
    head, dirty = _rows_script().git_state()
    assert len(head) == 40 and isinstance(dirty, bool)


@pytest.mark.parametrize("phase", ["native", "variants", "volcheck", "oracle", "verdict", "candparity", "stamp"])
def test_a_writing_phase_refuses_a_dirty_tree_and_a_dry_run_writes_nothing(tmp_path, monkeypatch, capsys, phase):
    S = _rows_script()
    assert phase in S.WRITING_PHASES and "lref" not in S.WRITING_PHASES
    monkeypatch.setattr(S, "git_state", lambda root=None: ("a" * 40, True))
    called: list[str] = []
    monkeypatch.setattr(S, "build", lambda ph, a: called.append(ph))
    for name in ("volcheck", "oracle", "verdict", "candparity", "stamp"):
        monkeypatch.setattr(S, name, lambda a, _n=name: called.append(_n))
    out = tmp_path / "out"
    with pytest.raises(SystemExit, match="uncommitted"):
        S.main([phase, "--out", str(out)])
    assert S.main([phase, "--out", str(out), "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert plan["git_dirty"] is True and plan["would_refuse"] is True and plan["phase"] == phase
    assert called == [] and not out.exists()
    monkeypatch.setattr(S, "git_state", lambda root=None: ("b" * 40, False))
    assert S.main([phase, "--out", str(out)]) == 0 and called == [phase]


def test_provenance_records_head_and_dirty(monkeypatch):
    S = _rows_script()
    monkeypatch.setattr(S, "git_state", lambda root=None: ("c" * 40, False))
    assert S.provenance() == {"git_head": "c" * 40, "git_dirty": False}
