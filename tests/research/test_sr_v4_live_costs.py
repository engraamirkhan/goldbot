"""The sr-v4 `--live-costs` builder (scripts/research/sr_v4_train.py `live-slip-export` -> `live-rows` -> `live-costs`;
goldbot/research/sr_v4_live.py; card rev 5 §2 "Live cost(x)", quant rulings 1 and 8 on #555). Synthetic rows only."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.data import holdout_guard
from goldbot.data.timeutil import utc_index
from goldbot.research import exploration_data as EX
from goldbot.research import history_replay as H
from goldbot.research import history_rows as HR
from goldbot.research import self_retrain as sr
from goldbot.research import sr_v4 as V4
from goldbot.research import sr_v4_live as L
from tests.research.test_sr_v4 import (
    BUILD,
    DC,
    PRIORS,
    _script,
    _shift_frames,
    parity_report,
    registry_rows,
    synth,
)

UTC = "UTC"


# ---------------------------------------------------------------------------------------------- fixtures
def _store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, dict[str, Any]]:
    """A synthetic #542-shaped store whose fit path DROPS rows: a C-tier month and decisions with no quote in the
    bars (so night_share depends on the exact filter path), plus a booked K row for Z9D."""
    from goldbot.research import windows as W
    rows = synth(start="2010-01-04", end="2017-12-15", per_day=1, seed=7).drop(columns=["spread_dec_usd",
                                                                                        "price_dec"])
    hold = pd.to_timedelta(np.where(np.arange(len(rows)) % 10 == 0, 86_400.0, 3_600.0), unit="s")
    dec = pd.DatetimeIndex(rows["decision_utc"])
    rows["max_hold_s"] = hold.total_seconds().to_numpy()                  # some holds span rollovers
    rows["horizon_end_utc"] = sr.horizon_end(rows)
    rows["label_exit_utc"] = dec + hold * np.random.default_rng(3).uniform(0.05, 1.0, len(rows))
    d = tmp_path / "rows"
    HR.write_rows(rows.rename(columns={"arm_id": "arm"}), d, name="rows_native",
                  meta={"cost_model": f"{BUILD}:t", "feature_version": "f-rows", "cost_priors": PRIORS,
                        "s_ref": DC.s_ref, "s_ref_sha256": DC.s_ref_sha256, "l_ref": DC.l_ref,
                        "l_ref_sha256": DC.l_ref_sha256})
    (d / "parity.json").write_text(json.dumps(parity_report() | {"feature_version": "f-rows"}))
    sha = json.loads((d / "rows_native.json").read_text())["sha256"]
    months = pd.period_range("2009-09", "2017-12", freq="M").astype(str)
    tiers = pd.DataFrame({"key": "XAUUSD", "month": months, "tier": "A"})
    tiers.loc[tiers["month"].isin(["2012-06", "2015-02"]), "tier"] = "C"
    tiers.to_csv(tmp_path / "tiers.csv", index=False)
    ts = pd.DatetimeIndex(rows["decision_utc"]).floor("min") - pd.Timedelta(minutes=1)
    quoted = np.arange(len(rows)) % 7 != 0                                # every 7th decision has no quote
    bars = pd.DataFrame({"ts_utc": ts[quoted], "visible_at": ts[quoted] + pd.Timedelta(minutes=1),
                         "bid_close": 1300.0, "ask_close": 1300.3})
    monkeypatch.setattr(W, "read_window_bars", lambda *a, **k: bars)
    reg = tmp_path / "registry.jsonl"
    reg.write_text("\n".join(json.dumps(r) for r in registry_rows(("Z9D",))))
    (tmp_path / "volmatch.json").write_text(json.dumps({"arms": {a: {"pass": True} for a in HR.CARD_C}}))
    mod = _script()
    monkeypatch.setattr(mod, "shift_frames", lambda minutes, r, tf, n, seed: _shift_frames(r))
    common = ["--k-booked", "7000", "--registry", str(reg), "--rows-dir", str(d), "--bars", str(tmp_path),
              "--tiers", str(tmp_path / "tiers.csv"), "--arms", "Z9D", "--expected-sha", sha,
              "--volmatch", str(tmp_path / "volmatch.json")]
    return mod, {"rows": rows, "common": common, "sha": sha}


def _live_rows(n: int = 60) -> pd.DataFrame:
    """Decision-time live rows as `live-rows` writes them, at both brokers."""
    rng = np.random.default_rng(5)
    dec = pd.date_range("2026-10-05 08:00", periods=n, freq="7h", tz=UTC)
    return pd.DataFrame({"broker": np.where(np.arange(n) % 2 == 0, "icm", "vantage"), "arm": "Z9D", "tf": "5m",
                         "decision_utc": dec, "side": rng.choice([-1.0, 1.0], n), "stop_dist": rng.uniform(2.0, 5.0, n),
                         "spread_dec_usd": rng.uniform(0.2, 0.6, n), "price_dec": 4000.0 + rng.normal(0, 20, n),
                         "dtb3_pct": 3.9, "max_hold_s": 2 * 3_600.0, "slip_ub95_usd": rng.uniform(0.15, 0.4, n),
                         "session_day": H.session_day(dec).astype(str), "session": "london"})


# ---------------------------------------------------------------------------------------------- K first
def test_live_costs_refuses_without_a_k_booked_ref(tmp_path):
    with pytest.raises(SystemExit):                       # argparse: --k-booked is required
        _script().main(["live-costs", "--rows-dir", str(tmp_path / "none"), "--live-rows", str(tmp_path / "x.parquet"),
                        "--out", str(tmp_path / "live.json")])


def test_live_costs_refuses_an_unbooked_k_before_reading_any_row_or_writing_a_document(tmp_path):
    """It reads label_exit_utc (an outcome) for night_share, so K is checked against the registry first: here the
    rows dir does not even exist and the refusal is still KNotBooked."""
    reg = tmp_path / "registry.jsonl"
    reg.write_text("\n".join(json.dumps(r) for r in registry_rows(("Z9D",))))
    with pytest.raises(V4.KNotBooked, match="Z2P"):
        _script().main(["live-costs", "--k-booked", "7000", "--registry", str(reg), "--arms", "Z9D,Z2P",
                        "--rows-dir", str(tmp_path / "none"), "--expected-sha", "s" * 64,
                        "--volmatch", str(tmp_path / "vm.json"), "--tiers", str(tmp_path / "t.csv"),
                        "--live-rows", str(tmp_path / "x.parquet"), "--out", str(tmp_path / "live.json")])
    with pytest.raises(V4.KNotBooked):
        _script().main(["live-costs", "--k-booked", "7000", "--registry", str(tmp_path / "absent.jsonl"),
                        "--arms", "Z9D", "--rows-dir", str(tmp_path / "none"), "--expected-sha", "s" * 64,
                        "--volmatch", str(tmp_path / "vm.json"), "--tiers", str(tmp_path / "t.csv"),
                        "--live-rows", str(tmp_path / "x.parquet"), "--out", str(tmp_path / "live.json")])
    assert not (tmp_path / "live.json").exists()


# ---------------------------------------------------------------------------------------------- parity with fit
def test_live_costs_night_share_is_the_fits_to_1e_12_after_the_tier_and_unquoted_drops(tmp_path, monkeypatch):
    """The document's night_share is v0's as the fit recomputes it (the same arm_rows path: tier drop, decision
    quotes, unquoted drop, then v0's rows), and the document passes the fit's check_live_costs unchanged."""
    mod, s = _store(tmp_path, monkeypatch)
    _live_rows().to_parquet(tmp_path / "live_rows.parquet")
    doc_path = tmp_path / "live.json"
    mod.main(["live-costs", *s["common"], "--live-rows", str(tmp_path / "live_rows.parquet"), "--out", str(doc_path)])
    doc = json.loads(doc_path.read_text())
    out = tmp_path / "fit"
    mod.main(["fit", *s["common"], "--out", str(out), "--live-costs", str(doc_path),
              "--live-costs-sha", HR._sha256(doc_path)])
    rec = json.loads((out / "Z9D.json").read_text())
    assert rec["tiers"]["dropped"] > 0 and rec["unquoted_dropped"] > 0          # the filter path mattered
    assert abs(doc["arms"]["Z9D"]["night_share"] - rec["night_share_v0"]) <= 1e-12
    naive = V4.night_share_of(V4.v0_rows(s["rows"]), DC)                        # the unfiltered rows differ
    assert abs(naive - rec["night_share_v0"]) > 1e-6
    assert rec["verdict"]["live_cost_r"] == pytest.approx(doc["arms"]["Z9D"]["median_cost_r"])


def test_the_live_costs_document_round_trips_through_check_live_costs_and_records_its_inputs(tmp_path, monkeypatch):
    mod, s = _store(tmp_path, monkeypatch)
    live = _live_rows()
    live.to_parquet(tmp_path / "live_rows.parquet")
    doc_path = tmp_path / "live.json"
    mod.main(["live-costs", *s["common"], "--live-rows", str(tmp_path / "live_rows.parquet"), "--out", str(doc_path)])
    doc = json.loads(doc_path.read_text())
    sha = HR._sha256(doc_path)
    ns = {"Z9D": doc["arms"]["Z9D"]["night_share"]}
    got = V4.check_live_costs(doc, file_sha256=sha, expected_sha=sha, night_share=ns, arms=("Z9D",))
    want = V4.live_median_cost_r(live[sorted(V4.LIVE_COST_COLUMNS)], night_share=ns["Z9D"],
                                 slip_ub95_usd=live["slip_ub95_usd"].to_numpy(float), dc=DC)
    assert got["Z9D"] == pytest.approx(want)
    cell = doc["arms"]["Z9D"]
    assert cell["brokers"] == {"icm": 30, "vantage": 30} and cell["n"] == 60
    assert cell["slip_ub95_usd"] >= 0.15 and cell["slip_ub95_usd_max"] == pytest.approx(live["slip_ub95_usd"].max())
    assert doc["provenance"]["live_rows_sha256"] == HR._sha256(tmp_path / "live_rows.parquet")
    assert doc["provenance"]["rows_sha256"] == s["sha"] and doc["provenance"]["k_rows"]["Z9D"]["trial"] == 7000
    # quant on #570: both the pooled and the icm-only median cost per arm are recorded (provenance only)
    icm = live[live["broker"] == "icm"]
    medians = doc["provenance"]["arms"]["Z9D"]["median_cost_r"]
    assert medians["pooled"] == pytest.approx(got["Z9D"])
    assert medians["icm_only"] == pytest.approx(V4.live_median_cost_r(
        icm[sorted(V4.LIVE_COST_COLUMNS)], night_share=ns["Z9D"], slip_ub95_usd=icm["slip_ub95_usd"].to_numpy(float),
        dc=DC))
    assert not {"label_mid_r", "label_sim_r", "label_exit_utc"} & set(doc["columns"])


# ---------------------------------------------------------------------------------------------- brokers
def test_live_rows_pool_the_brokers_where_the_arms_parity_passes():
    rep = parity_report()
    assert L.live_brokers(rep, "Z9D", ["side", "tsmom_score"]) == (("icm", "vantage"), "pooled: parity passes at "
                                                                                       "icm, vantage")
    rep["brokers"]["vantage"]["5m"]["tsmom_score"]["pass"] = False
    assert L.live_brokers(rep, "Z9D", ["side", "tsmom_score"])[0] == ("icm",)


def test_an_arm_whose_parity_passes_at_no_broker_falls_back_to_icm_and_says_so():
    rep = parity_report(pass_cols=set())
    brokers, why = L.live_brokers(rep, "Z9D", ["side", "tsmom_score"])
    assert brokers == ("icm",) and "fallback" in why


# ---------------------------------------------------------------------------------------------- slippage (ub95)
def _legs(ts: pd.DatetimeIndex, *, broker: str, leg: str, slip: np.ndarray) -> pd.DataFrame:
    side = np.ones(len(ts))
    return pd.DataFrame({"client_order_id": [f"{broker}{leg}{i}" for i in range(len(ts))], "account_id": f"{broker}-1",
                         "broker": broker, "leg": leg, "ts_utc": ts, "side": side, "level": 4000.0,
                         "requested": 4000.0, "filled": 4000.0 + slip})


def test_the_live_slip_is_the_r2_leg_table_of_the_brokers_cell_before_the_decisions_session_day():
    """Ruling 1: max(0.15, the measured per-leg ub95 of the broker's cell as of the decision), the r2 rule
    (`exploration_data.replay_costs_v2`): fills after the session day's start are not seen; per leg the round trip's
    worst case, (entry + the dearest exit leg) / 2; legs dated in the holdout are cut."""
    rng = np.random.default_rng(1)
    early = pd.DatetimeIndex(np.concatenate([pd.date_range(f"2026-10-{d:02d} 09:00", periods=12, freq="10min",
                                                           tz=UTC) for d in (6, 7, 8, 9, 13)]))   # 60 london fills
    entry = _legs(early, broker="icm", leg="entry", slip=0.30 + rng.normal(0, 0.01, len(early)))
    late = _legs(pd.date_range("2026-10-20 09:00", periods=60, freq="10min", tz=UTC), broker="icm", leg="entry",
                 slip=np.full(60, 3.0))
    sealed = _legs(pd.date_range("2026-09-20 09:00", periods=60, freq="10min", tz=UTC), broker="icm", leg="entry",
                   slip=np.full(60, 5.0))
    legs = pd.concat([entry, late, sealed], ignore_index=True)
    got = L.live_slip(legs, brokers=("icm", "vantage"), days=["2026-10-05", "2026-10-19"], min_fills=50,
                      prior_usd=0.15, dtb3=pd.DataFrame({"available_utc": [pd.Timestamp("2026-10-02 23:00", tz=UTC)],
                                                         "rate_pct": [3.9]}))
    assert got.legs_cut_holdout == 60
    assert got.per_leg("icm", "2026-10-05", "london") == pytest.approx(0.15)             # nothing measured yet
    want = EX.replay_costs_v2(EX.ReplayCosts(broker="icm", version="t", effective_utc=pd.Timestamp("2026-10-01",
                                                                                                   tz=UTC)),
                              holdout_guard.cut(legs, what="t"), before=EX.session_start("2026-10-19"), min_fills=50)
    assert got.charges["icm"]["2026-10-19"] == want.charges
    entry_ub = want.charges["london:entry"]
    assert 0.29 < entry_ub < 0.35                                                       # the late $3 fills unseen
    assert got.per_leg("icm", "2026-10-19", "london") == pytest.approx((entry_ub + 0.15) / 2)
    assert got.per_leg("vantage", "2026-10-19", "london") == pytest.approx(0.15)
    with pytest.raises(ValueError, match="2026-11-02"):
        got.per_leg("icm", "2026-11-02", "london")
    assert L.LiveSlip.model_validate_json(got.model_dump_json()) == got


# ---------------------------------------------------------------------------------------------- live rows
def test_live_rows_take_the_decision_quote_the_dated_dtb3_and_the_cells_slip_and_count_what_they_exclude():
    dec = pd.DatetimeIndex(["2026-10-01 10:00", "2026-10-06 10:00", "2026-10-06 14:00", "2026-11-09 10:00",
                            "2026-10-07 10:00"], tz=UTC)
    cands = pd.DataFrame({"broker": "icm", "arm": "Z9D", "tf": "5m", "decision_utc": dec, "side": [1.0, -1.0, 1.0, 1.0, 1.0],
                          "stop_usd": 3.0, "atr14_usd": 1.5, "max_hold_s": 1_800.0})
    m = pd.DatetimeIndex([d - pd.Timedelta(minutes=1) for d in dec[:4]])        # 10-07 has no quote
    bars = pd.DataFrame({"ts_utc": m, "visible_at": m + pd.Timedelta(minutes=1), "bid_close": 4000.0,
                         "ask_close": 4000.4})
    dtb3 = pd.DataFrame({"available_utc": pd.DatetimeIndex(["2026-10-02 23:00", "2026-10-05 23:00"], tz=UTC),
                         "rate_pct": [3.9, 3.8]})
    slip = L.live_slip(pd.DataFrame(), brokers=("icm",), days=L.window_days(), min_fills=50, prior_usd=0.15,
                       dtb3=dtb3)
    rows, counts = L.live_rows(cands, {"icm": bars}, slip)
    assert list(rows["decision_utc"]) == list(dec[1:3])                         # in window, quoted, rated
    assert counts == {"outside_window": 1, "stale_quote": {"icm|Z9D": 1}, "no_dtb3": {"icm|Z9D": 1}}
    assert np.allclose(rows["spread_dec_usd"], 0.4) and np.allclose(rows["price_dec"], 4000.2)
    assert np.allclose(rows["dtb3_pct"], 3.9) and np.allclose(rows["stop_dist"], 3.0)
    assert np.allclose(rows["slip_ub95_usd"], 0.15)
    assert V4.LIVE_COST_COLUMNS <= set(rows.columns)
    assert not [c for c in rows.columns if c.startswith("label") or "exit" in c]   # decision time only


def test_live_rows_refuse_a_holdout_dtb3_value():
    dtb3 = pd.DataFrame({"available_utc": pd.DatetimeIndex(["2026-09-29 23:00"], tz=UTC), "rate_pct": [4.0]})
    with pytest.raises(holdout_guard.HoldoutSealed):
        L.live_slip(pd.DataFrame(), brokers=("icm",), days=L.window_days(), min_fills=50, prior_usd=0.15, dtb3=dtb3)


def test_the_window_days_cover_every_session_day_of_the_live_cost_window():
    days = L.window_days()
    lo, hi = (pd.Timestamp(x, tz=UTC) for x in V4.LIVE_COST_WINDOW)
    edge = pd.DatetimeIndex([lo, hi + pd.Timedelta(hours=23, minutes=59)])
    assert set(H.session_day(edge).astype(str)) <= set(days)


def test_fit_and_live_costs_share_one_arm_rows_path():
    src = (Path(__file__).parents[2] / "scripts" / "research" / "sr_v4_train.py").read_text()
    assert src.count("arm_rows(") == 3 and src.count("v0_night_share(") == 3            # def + fit + live-costs
    assert "V4.night_share_of(V4.v0_rows(" in src.split("def v0_night_share")[1].split("\ndef ")[0]


@pytest.mark.parametrize("route", ["fred", "csv"])
def test_the_brain_slip_export_reads_aux_db_without_writing_it_and_keeps_dtb3_out_of_the_holdout(tmp_path, monkeypatch,
                                                                                                  route):
    """Code review LOW 1 on #570: aux.db is read through a read-only URI, so its bytes, its mode and the absence of
    -wal/-shm side files are unchanged; quant F2: no DTB3 value dated in the holdout, by either route."""
    import os

    from goldbot.data import macro
    from goldbot.db.connection import Database
    from goldbot.ops import accounts as ACC
    state = tmp_path / "state"
    Database.open(state, "aux")                                       # a migrated aux.db, as on the brain
    db_file = state / "aux.db"
    for side in ("-wal", "-shm"):
        Path(f"{db_file}{side}").unlink(missing_ok=True)
    os.chmod(db_file, 0o640)
    before = (HR._sha256(db_file), os.stat(db_file).st_mode, sorted(p.name for p in state.iterdir()))
    obs = pd.DataFrame({"value_date": pd.to_datetime(["2026-09-29", "2026-09-30", "2026-10-01", "2026-10-02"]),
                        "value": [4.0, 4.0, 3.9, 3.9]})
    monkeypatch.setattr(macro, "fetch_fred_csv", lambda *a, **k: obs)
    monkeypatch.setattr(ACC, "load_accounts", lambda *a, **k: {})
    extra: list[str] = []
    if route == "csv":
        csv = tmp_path / "dtb3.csv"
        obs.rename(columns={"value_date": "observation_date", "value": "DTB3"}).to_csv(csv, index=False)
        extra = ["--fredgraph-csv", str(csv)]
    out = tmp_path / "slip.json"
    _script().main(["live-slip-export", "--state-dir", str(state), "--out", str(out), *extra])
    assert (HR._sha256(db_file), os.stat(db_file).st_mode, sorted(p.name for p in state.iterdir())) == before
    slip = L.LiveSlip.model_validate_json(out.read_text())
    assert set(slip.charges) == set(HR.PARITY_BROKERS) and set(slip.charges["icm"]) == set(L.window_days())
    assert [p.value_date for p in slip.dtb3] == ["2026-10-01", "2026-10-02"]     # 2026-09-30 is a holdout value
    assert min(p.available_utc for p in slip.dtb3) >= holdout_guard.HOLDOUT_END


def test_the_brain_slip_export_refuses_a_state_dir_without_aux_db_and_creates_nothing(tmp_path):
    wrong = tmp_path / "nowhere"
    with pytest.raises(FileNotFoundError, match="aux.db"):
        _script().main(["live-slip-export", "--state-dir", str(wrong), "--out", str(tmp_path / "slip.json")])
    assert not wrong.exists() and not (tmp_path / "slip.json").exists()


def test_the_brain_slip_export_cuts_holdout_legs_before_the_stop_legs_and_reads_no_holdout_bars():
    """Code review LOW 2 on #570: holdout legs are cut (and counted) before `bar_implied_stop_legs`, so a stop leg in
    the holdout never asks for bars, and the bars read start at the end of the holdout."""
    sealed = _legs(pd.date_range("2026-09-20 09:00", periods=3, freq="h", tz=UTC), broker="icm", leg="stop",
                   slip=np.zeros(3))
    kept = _legs(pd.date_range("2026-10-20 09:00", periods=2, freq="h", tz=UTC), broker="icm", leg="stop",
                 slip=np.zeros(2))
    legs, cut = L.cut_holdout_legs(pd.concat([sealed, kept], ignore_index=True))
    assert cut == 3 and len(legs) == 2 and not holdout_guard.in_holdout(legs).any()
    assert L.LEG_BARS_FROM == holdout_guard.HOLDOUT_END


# ---------------------------------------------------------------------------------------------- hold and time
def test_live_max_hold_is_the_rows_builds_nominal_span_not_the_wall_clock_horizon():
    """The pinned history rows (rows_native f025cff1) carry max_hold_s = (max_bars + 1) x tf, one value per arm
    (`history_replay_rows.candidate_rows`), and v0's night_share counts full-hold nights over that window. The live
    rows use the same function, so a Friday-evening decision's hold is the nominal span, never the weekend-stretched
    `history_replay.horizon_seconds` (quant F1 on #570, declined with this evidence)."""
    from goldbot.research import history_replay as HRP
    from tests.research.test_history_rows import minutes
    m = minutes("2026-10-01", 30, price=4000.0)
    bo = (np.array([], dtype="int64"), np.array([], dtype="int64"))
    pinned = {"Z2P": 900.0, "Z9D": 3600.0, "Z10D": 1800.0, "Z5P": 1800.0, "Z3D": 1800.0, "S1B": 3600.0,
              "S1A": 3600.0, "RBR15": 86400.0}                     # rows_native f025cff1: one value per arm
    for arm in V4.ARMS:
        c = L.broker_candidates(arm, m, bo, after=pd.Timestamp("2026-10-04", tz=UTC))
        assert set(c["max_hold_s"]) == {pinned[arm]}, arm
        a = HRP.load_arm(arm, replay_as=L.REPLAY_AS.get(arm))
        wall = HRP.candidates(arm, a, m, pd.Timestamp("2026-10-04", tz=UTC), pd.Timestamp("2026-11-01", tz=UTC), bo)
        fri = np.asarray(utc_index(wall["decision_utc"]).dayofweek == 4)
        if fri.any():                                              # horizon_seconds stretches the weekend hold
            assert (wall["max_hold_s"].to_numpy()[fri] > pinned[arm]).any(), arm
    src = (Path(__file__).parents[2] / "scripts" / "research" / "history_replay_rows.py").read_text()
    assert "L.engine_hold_s(" in src.split("def candidate_rows")[1].split("\ndef ")[0]


def test_broker_candidates_are_point_in_time_for_every_card_arm():
    """Quant F5 on #570: the candidates decided at or before T are identical on the store cut one bar after T and on
    the full store, for every card arm."""
    from tests.research.test_history_rows import minutes
    m = minutes("2026-10-01", 30, price=4000.0)
    bo = (np.array([], dtype="int64"), np.array([], dtype="int64"))
    after = pd.Timestamp("2026-10-04", tz=UTC)
    t = pd.Timestamp("2026-10-20 14:00", tz=UTC)
    for arm in V4.ARMS:
        full = L.broker_candidates(arm, m, bo, after=after)
        tf = pd.Timedelta(V4.NATIVE_TF[arm])
        cut = L.broker_candidates(arm, m[utc_index(m["visible_at"]) <= t + tf].reset_index(drop=True), bo, after=after)
        upto = lambda f: f[np.asarray(utc_index(f["decision_utc"]) <= t)].reset_index(drop=True)   # noqa: E731
        assert len(upto(full)) > 0, arm
        pd.testing.assert_frame_equal(upto(full), upto(cut), check_dtype=False, obj=arm)
