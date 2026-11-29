"""sr-v4 per-arm filter trainer (goldbot/research/sr_v4.py; docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md
rev 3 and its 2026-11-29 confirm-untestable amendment). Synthetic rows only: no history-replay label is read here."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from goldbot.config import SelfRetrainV4Settings, load_settings
from goldbot.data.timeutil import epoch_ns
from goldbot.research import history_replay as H
from goldbot.research import history_rows as HR
from goldbot.research import objective as O
from goldbot.research import self_retrain as sr
from goldbot.research import sr_v3_serve
from goldbot.research import sr_v4 as V4

ROOT = Path(__file__).parents[2]
UTC = "UTC"
CFG = SelfRetrainV4Settings()
REV4 = "hr-r2-volk-test"          # stands in for the rows lane's rev-4 cost_model_version (history_rows bumps it)


@pytest.fixture(autouse=True)
def _rev4_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(HR, "COST_MODEL_VERSION", REV4)


# ---------------------------------------------------------------------------------------------- fixtures
def synth(arm: str = "Z9D", *, start: str = "2010-01-04", end: str = "2017-12-20", per_day: int = 2, seed: int = 7,
          edge_col: str | None = None, edge: float = 0.0, hold_min: float = 60.0) -> pd.DataFrame:
    """Rows shaped like `history_rows.load_history_rows` output: weekday decisions, gross ~ N(0, 1.2) R (plus
    `edge` x the standardised `edge_col`), net = gross - the row's own decision-time cost, features N(0, 1)."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(start, end, tz=UTC)
    dec = pd.DatetimeIndex(np.concatenate([d + pd.to_timedelta(rng.integers(8 * 60, 18 * 60, per_day), unit="min")
                                           for d in days])).sort_values()
    n = len(dec)
    hold = pd.to_timedelta(np.full(n, hold_min * 60.0), unit="s")
    rows = pd.DataFrame({"candidate_id": [f"{arm}:{i}" for i in range(n)], "arm_id": arm, "tf": V4.NATIVE_TF[arm],
                         "native": True, "side": rng.choice([-1.0, 1.0], n), "decision_utc": dec,
                         "stop_dist": rng.uniform(1.5, 4.0, n), "target_dist": 3.0, "max_hold_s": hold_min * 60.0,
                         "horizon_end_utc": dec + sr.MAX_SEND_DELAY + hold,
                         "label_exit_utc": dec + hold / 2, "dtb3_pct": rng.uniform(0.0, 2.0, n),
                         "spread_dec_usd": rng.uniform(0.2, 0.5, n), "price_dec": 1300.0 + rng.normal(0, 50, n),
                         "cost_model_version": f"{REV4}:test",
                         "vol_k": 1.0 if arm in V4.K_ONE_ARMS else rng.uniform(0.3, 0.6, n)})
    rows["session_day"] = H.session_day(rows["decision_utc"]).astype(str)
    for c in sr.FEATURES:
        rows[c] = rng.normal(size=n)
    for c in HR.STRUCTURAL_NAN:
        rows[c] = np.nan
    gross = rng.normal(0, 1.2, n)
    if edge_col is not None:
        x = sr.design(rows)[edge_col].to_numpy(float)
        gross = gross + edge * x
    rows["label_mid_r"] = gross
    rows["label_sim_r"] = gross - V4.cost_x(rows, night_share=1.0, k=V4.row_k(rows))
    return rows


def parity_report(pass_cols: set[str] | None = None) -> dict[str, Any]:
    ok = set(sr.FEATURES) if pass_cols is None else pass_cols
    tfs = sorted(set(V4.NATIVE_TF.values()))
    rep: dict[str, Any] = {"spec": HR.PARITY_SPEC, "brokers": {b: {tf: {c: {"pass": c in ok} for c in sr.FEATURES}
                                                                  for tf in tfs} for b in HR.PARITY_BROKERS}}
    rep["arms"] = {a: HR.arm_order(rep, a, tf) for a, tf in V4.NATIVE_TF.items()}
    return rep


def registry_rows(arms: tuple[str, ...] = V4.ARMS, status: str = "evaluated") -> list[dict[str, Any]]:
    return [{"trial": 7000 + i, "ts": f"2026-11-30T00:00:{i:02d}+00:00", "config_hash": f"{i:012x}",
             "family": V4.REGISTRY_FAMILY, "config": {"spec": V4.SPEC_VERSION, "arm": a}, "status": status}
            for i, a in enumerate(arms)]


# ---------------------------------------------------------------------------------------------- settings (§10)
def test_the_settings_block_holds_the_cards_frozen_constants_and_loads_from_settings_yaml():
    got = load_settings().research.self_retrain_v4
    assert got == CFG
    assert CFG.spec_version == "sr-v4" and CFG.oof_years == (2014, 2015, 2016, 2017)
    assert CFG.capacity == HR.CARD_C == {"Z1P": 6, "Z2P": 7, "Z9D": 6, "Z10D": 6, "Z5P": 6, "Z3D": 5, "S1B": 5,
                                         "S1A": 3, "RBR15": 2}
    assert CFG.embargo_days == {"Z5P": 1, "Z1P": 2, "S1A": 2, "Z9D": 3, "Z10D": 3, "Z3D": 3, "Z2P": 4, "S1B": 4,
                                "RBR15": 5}
    assert (CFG.lambda_rows, CFG.riley_per_param, CFG.clip_r) == (540.0, 430.0, 10.0)
    assert CFG.rho_u_day == {"1m": 0.25, "5m": 0.25, "15m": 0.447}
    assert (CFG.explore_p, CFG.alpha_harm, CFG.q_ebh, CFG.min_edge_r) == (0.10, 0.05, 0.10, 0.05)
    assert (CFG.boot, CFG.mean_block_days, CFG.seed) == (10_000, 5, 20261129)
    assert (CFG.vol_match_sessions, CFG.vol_match_atr_period, CFG.vol_match_k_one_arms) == (60, 14, ("RBR15",))
    assert CFG.harmful_costs == ("history", "live_median") and CFG.sensitivity_selected is False
    assert set(V4.ARMS) == set(CFG.capacity) and len(V4.ARMS) == 9 and not {"RB1H", "F1A"} & set(V4.ARMS)


@pytest.mark.parametrize("field, value", [
    ("capacity", {**HR.CARD_C, "Z1P": 7}), ("embargo_days", {**CFG.embargo_days, "RBR15": 4}),
    ("lambda_rows", 300.0), ("rho_u_day", {"1m": 0.2, "5m": 0.25, "15m": 0.447}), ("oof_years", (2015, 2016, 2017)),
    ("vol_match_sessions", 20), ("vol_match_k_one_arms", ()), ("harmful_costs", ("history",)),
    ("sensitivity_selected", True),
])
def test_a_model_defining_constant_other_than_the_card_fails_at_load(field, value):
    with pytest.raises(ValidationError):
        SelfRetrainV4Settings(**{field: value})


@pytest.mark.parametrize("field, loose, tight", [
    ("explore_p", 0.2, 0.05), ("alpha_harm", 0.01, 0.10), ("q_ebh", 0.2, 0.05), ("min_edge_r", 0.02, 0.10),
    ("min_fwd_days", 20, 45), ("min_fwd_kept", 50, 150), ("boot", 1000, 20_000),
])
def test_serving_and_promotion_thresholds_may_only_tighten(field, loose, tight):
    with pytest.raises(ValidationError):
        SelfRetrainV4Settings(**{field: loose})
    assert getattr(SelfRetrainV4Settings(**{field: tight}), field) == tight


# ---------------------------------------------------------------------------------------------- the learn seal (§2)
def test_a_row_decided_2017_12_29_whose_horizon_ends_2018_01_02_raises():
    r = synth(start="2017-12-29", end="2017-12-29", per_day=1)
    r["horizon_end_utc"] = pd.Timestamp("2018-01-02 01:00", tz=UTC)
    with pytest.raises(V4.LearnWindowBreach):
        V4.assert_learn(r)


@pytest.mark.parametrize("start", ["2018-01-03", "2009-12-29"])
def test_a_2018_row_and_a_row_before_2010_raise(start):
    with pytest.raises(V4.LearnWindowBreach):
        V4.assert_learn(synth(start=start, end=start, per_day=1))


def test_a_learn_row_passes_the_seal_and_the_seal_is_not_an_assert():
    V4.assert_learn(synth(start="2013-03-04", end="2013-03-08"))
    src = (ROOT / "goldbot" / "research" / "sr_v4.py").read_text()
    assert "\nassert " not in src and " assert " not in src.replace('"', "")


# ---------------------------------------------------------------------------------------------- K booked first (§9)
@pytest.mark.parametrize("ref", [None, "", "  "])
def test_a_fit_without_a_k_booked_ref_is_refused(ref):
    with pytest.raises(V4.KNotBooked, match="--k-booked"):
        V4.require_k_booked(ref, registry_rows(), ("Z9D",))


def test_k_booked_needs_a_registry_trial_row_of_sr_v4_for_every_arm_fitted():
    rows = registry_rows(("Z9D", "Z1P"))
    got = V4.require_k_booked("7000,7001", rows, ("Z9D", "Z1P"))
    assert set(got) == {"Z9D", "Z1P"} and got["Z9D"]["trial"] == 7000
    assert set(V4.require_k_booked(f"{rows[0]['config_hash']}", rows, ("Z9D",))) == {"Z9D"}
    with pytest.raises(V4.KNotBooked, match="Z1P"):
        V4.require_k_booked("7000", rows, ("Z9D", "Z1P"))                       # one arm not covered
    with pytest.raises(V4.KNotBooked):
        V4.require_k_booked("7000", registry_rows(("Z9D",), status="preregistered"), ("Z9D",))   # not a trial
    other = registry_rows(("Z9D",))
    other[0]["config"]["spec"] = "sr-v3"
    with pytest.raises(V4.KNotBooked):
        V4.require_k_booked("7000", other, ("Z9D",))


def test_the_cli_refuses_to_fit_without_k_booked(tmp_path):
    got = subprocess.run([sys.executable, str(ROOT / "scripts" / "research" / "sr_v4_train.py"), "fit",
                          "--rows-dir", str(tmp_path), "--bars", str(tmp_path), "--tiers", str(tmp_path / "t.csv")],
                         capture_output=True, text=True, cwd=ROOT)
    assert got.returncode != 0 and "--k-booked" in got.stderr


def test_the_cli_refuses_a_k_booked_ref_the_registry_does_not_hold_before_reading_any_row(tmp_path):
    reg = tmp_path / "registry.jsonl"
    reg.write_text("\n".join(json.dumps(r) for r in registry_rows(("Z9D",))))
    got = subprocess.run([sys.executable, str(ROOT / "scripts" / "research" / "sr_v4_train.py"), "fit",
                          "--rows-dir", str(tmp_path / "none"), "--bars", str(tmp_path), "--tiers",
                          str(tmp_path / "t.csv"), "--k-booked", "7000", "--registry", str(reg), "--arms", "Z9D,Z1P",
                          "--expected-sha", "s" * 64, "--live-costs", str(tmp_path / "live.json")],
                         capture_output=True, text=True, cwd=ROOT)
    assert got.returncode != 0 and "KNotBooked" in got.stderr and "Z1P" in got.stderr


# ---------------------------------------------------------------------------------------------- order, parity, tiers
def test_the_served_order_is_the_reports_arm_order_cut_to_the_frozen_count():
    assert V4.final_order(parity_report(), "S1A")["order"] == ["side", "tsmom_score", "dist_vwap48_atr"]
    rep = parity_report(set(sr.FEATURES) - {"dist_vwap48_atr"})
    got = V4.final_order(rep, "S1A")
    assert got["order"] == ["side", "tsmom_score", "rv_ratio"] and got["removed"] == ["dist_vwap48_atr"]


def test_a_report_whose_recorded_arm_order_differs_from_the_rule_is_refused():
    rep = parity_report()
    rep["arms"]["S1A"]["order"] = ["side", "rv_ratio", "er_30"]
    with pytest.raises(V4.ParityRefused):
        V4.final_order(rep, "S1A")
    rep = parity_report()
    rep["spec"] = "hr-parity-v1"
    with pytest.raises(ValueError):
        V4.final_order(rep, "S1A")


def test_rows_in_a_c_f_or_p_month_of_their_lookback_decision_or_horizon_are_dropped_and_counted():
    r = synth(start="2013-01-07", end="2013-06-28")
    tiers = {f"2013-{m:02d}": "A" for m in range(1, 13)} | {"2012-12": "A", "2012-11": "A", "2012-10": "A"}
    kept, counts = V4.drop_tiered(r, tiers | {"2013-04": "F"})
    months = pd.DatetimeIndex(kept["decision_utc"]).strftime("%Y-%m")
    assert "2013-04" not in set(months) and counts["dropped"] > 0 and counts["kept"] == len(kept)
    # the lookback (ENGINE_MINUTES, about 62 days) reaches April from May and early June: those go too
    assert not ((kept["decision_utc"] >= pd.Timestamp("2013-04-01", tz=UTC))
                & (kept["decision_utc"] < pd.Timestamp("2013-06-02", tz=UTC))).any()
    all_a, c0 = V4.drop_tiered(r, tiers)
    assert len(all_a) == len(r) and c0["dropped"] == 0


# ---------------------------------------------------------------------------------------------- cost(x) (§2)
def test_cost_x_is_spread_two_slippage_legs_commission_and_the_expected_swap_in_r():
    r = synth(start="2013-03-04", end="2013-03-04", per_day=1)
    r[["side", "stop_dist", "spread_dec_usd", "price_dec", "dtb3_pct", "max_hold_s"]] = [1.0, 2.0, 0.3, 1460.0, 1.26,
                                                                                          60.0]
    dc = V4.DecisionCost()
    assert V4.cost_x(r, night_share=1.0)[0] == pytest.approx((0.3 + 2 * 0.15 + 0.08) / 2.0)      # no night held
    r["max_hold_s"] = 3 * 86_400.0                       # Monday to Thursday: Monday 1, Tuesday 1, Wednesday triple 3
    nights = V4.full_hold_nights(r, dc)[0]
    per_night = 1460.0 * (1.26 + 0.74) / 36_500.0
    assert nights == 5
    assert V4.cost_x(r, night_share=0.5)[0] == pytest.approx((0.68 + 0.5 * nights * per_night) / 2.0)


def test_a_received_swap_is_never_credited():
    r = synth(start="2013-03-04", end="2013-03-04", per_day=1)
    r[["side", "dtb3_pct", "max_hold_s"]] = [-1.0, 3.0, 3 * 86_400.0]           # short receives at 3 % > 0.74 markup
    base = V4.cost_x(r.assign(max_hold_s=60.0), night_share=1.0)
    assert V4.cost_x(r, night_share=1.0)[0] == pytest.approx(base[0])


def test_cost_x_reads_no_label_or_realised_leg():
    r = synth(start="2013-03-04", end="2013-03-29")
    a = V4.cost_x(r, night_share=0.7)
    poked = r.assign(label_mid_r=99.0, label_sim_r=-99.0, label_exit_utc=r["horizon_end_utc"])
    for c in ("entry_price", "exit_price", "entry_charge_usd", "exit_charge_usd", "swap_usd"):
        poked[c] = 123.0
    assert np.array_equal(a, V4.cost_x(poked, night_share=0.7))
    with pytest.raises(ValueError):
        V4.cost_x(r.assign(spread_dec_usd=np.nan), night_share=0.7)


def test_the_decision_quote_is_the_last_bar_visible_at_the_decision_through_asof_join():
    ts = pd.date_range("2013-03-04 10:00", periods=5, freq="1min", tz=UTC)
    bars = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1),
                         "bid_close": [100.0, 101.0, 102.0, 103.0, 104.0], "ask_close": [100.2, 101.4, 102.6, 103.8,
                                                                                          105.0]})
    dec = pd.DatetimeIndex([ts[2] + pd.Timedelta(seconds=30), ts[3] + pd.Timedelta(minutes=1)])
    spread, mid = V4.decision_quotes(bars, dec)
    # 10:02:30 sees the bar closed at 10:02 (ts 10:01), not the one closing at 10:03; 10:04:00 sees the 10:04 close
    assert spread.tolist() == pytest.approx([0.4, 0.8]) and mid.tolist() == pytest.approx([101.2, 103.4])


PRIORS = {"prior_usd": 0.15, "commission_rt_per_oz": 0.08, "markup_pct": [0.74, 0.74], "server_tz": "NY+7"}


def test_the_cost_priors_must_match_the_rows_manifest():
    V4.DecisionCost().check_manifest({"cost_model": f"{REV4}:abc", "cost_priors": PRIORS})
    with pytest.raises(ValueError):
        V4.DecisionCost().check_manifest({"cost_model": f"{REV4}:abc", "cost_priors": PRIORS | {"prior_usd": 0.10}})


# ---------------------------------------------------------------------------------------------- card rev 4
@pytest.mark.parametrize("version", ["hr-r2-prior-v1:abc", "hr-r2-prior-v1", "other:1", ""])
def test_rows_of_a_pre_rev4_or_unknown_cost_model_are_refused(version):
    with pytest.raises(V4.RowsRefused):
        V4.check_cost_model(version)
    V4.check_cost_model(f"{REV4}:abc")


def test_while_history_rows_still_names_the_pre_rev4_cost_model_every_row_is_refused(monkeypatch):
    monkeypatch.setattr(HR, "COST_MODEL_VERSION", "hr-r2-prior-v1")
    with pytest.raises(V4.RowsRefused):
        V4.check_cost_model("hr-r2-prior-v1:abc")


def _meta(**kw: Any) -> dict[str, Any]:
    from goldbot.research.exploration_data import REPLAY_V2
    return {"sha256": "s" * 64, "feature_version": "f-1", "replay_version": REPLAY_V2, "cost_model": f"{REV4}:x"} | kw


@pytest.mark.parametrize("meta, file_sha, report, expected", [
    (_meta(), "s" * 64, {"feature_version": "f-1"}, "t" * 64),                 # manifest re-signed: not the pinned sha
    (_meta(sha256="t" * 64), "t" * 64, {"feature_version": "f-1"}, "s" * 64),
    (_meta(), "s" * 64, {"feature_version": "f-2"}, "s" * 64),                 # parity report of another version
    (_meta(replay_version="r1"), "s" * 64, {"feature_version": "f-1"}, "s" * 64),
    (_meta(cost_model="hr-r2-prior-v1:x"), "s" * 64, {"feature_version": "f-1"}, "s" * 64),
    (_meta(), "s" * 64, {"feature_version": "f-1"}, None),                     # no pinned sha
])
def test_rows_whose_sha_feature_version_replay_or_cost_model_is_not_the_pinned_build_are_refused(meta, file_sha,
                                                                                                    report, expected):
    with pytest.raises(V4.RowsRefused):
        V4.check_rows_provenance(meta, file_sha, report, expected_sha=expected)


def test_the_pinned_rev4_build_passes_the_provenance_check():
    V4.check_rows_provenance(_meta(), "s" * 64, {"feature_version": "f-1"}, expected_sha="s" * 64)


def test_k_is_one_for_atr_stop_arms():
    V4.check_vol_k(synth("RBR15", start="2013-03-04", end="2013-03-29"), "RBR15")
    with pytest.raises(V4.RowsRefused, match="ATR-stop"):
        V4.check_vol_k(synth("RBR15", start="2013-03-04", end="2013-03-29").assign(vol_k=0.5), "RBR15")


def test_literal_dollar_rows_of_a_stop_usd_arm_are_the_sensitivity_and_never_fitted():
    with pytest.raises(V4.RowsRefused, match="literal"):
        V4.check_vol_k(synth(start="2013-03-04", end="2013-03-29").assign(vol_k=1.0), "Z9D")
    with pytest.raises(V4.RowsRefused):
        V4.check_vol_k(synth(start="2013-03-04", end="2013-03-29").drop(columns=["vol_k"]), "Z9D")
    with pytest.raises(V4.RowsRefused):
        V4.check_vol_k(synth(start="2013-03-04", end="2013-03-29").assign(cost_model_version="hr-r2-prior-v1:x"),
                       "Z9D")


def test_slippage_and_commission_scale_by_k_and_the_spread_and_swap_do_not():
    r = synth(start="2013-03-04", end="2013-03-04", per_day=1)
    r[["side", "stop_dist", "spread_dec_usd", "price_dec", "dtb3_pct", "max_hold_s"]] = [1.0, 2.0, 0.3, 1460.0, 1.26,
                                                                                          3 * 86_400.0]
    swap = 5 * 1460.0 * (1.26 + 0.74) / 36_500.0
    assert V4.cost_x(r, night_share=1.0, k=0.4)[0] == pytest.approx((0.3 + 0.4 * (0.30 + 0.08) + swap) / 2.0)


def test_scaled_priors_give_live_cost_in_r():
    """A history candidate at k: stop = stop_usd·k and a quoted spread in proportion; its cost(x) in R equals the live
    candidate's (k = 1) on the same intraday hold: every dollar prior scales by the same k (rev 4 M1)."""
    live = synth(start="2013-03-04", end="2013-03-04", per_day=1)
    live[["stop_dist", "spread_dec_usd", "max_hold_s"]] = [4.5, 0.3, 600.0]
    k = 0.35
    hist = live.assign(stop_dist=4.5 * k, spread_dec_usd=0.3 * k)
    assert V4.cost_x(hist, night_share=1.0, k=k)[0] == pytest.approx(V4.cost_x(live, night_share=1.0, k=1.0)[0])
    # without the k on the priors the history cost in R would be 1/k times too dear
    assert V4.cost_x(hist, night_share=1.0, k=1.0)[0] > 2 * V4.cost_x(live, night_share=1.0, k=1.0)[0]


def test_the_live_median_cost_is_the_median_of_cost_x_at_k_one():
    live = synth(start="2013-03-04", end="2013-03-29")
    want = float(np.median(V4.cost_x(live, night_share=0.5, k=1.0)))
    assert V4.live_median_cost_r(live, night_share=0.5) == pytest.approx(want)


# ---------------------------------------------------------------------------------------------- weights, folds (§3-4)
def test_n_eff_is_min_of_sum_and_kish_uniqueness_over_the_day_design_effect():
    r = synth(start="2013-03-04", end="2013-06-28", per_day=3, hold_min=600.0)
    u = V4.uniqueness(r)
    m = pd.Series(u).groupby(r["session_day"].to_numpy()).sum().to_numpy()
    mbar = (m ** 2).sum() / m.sum()
    want = min(u.sum(), O.kish_n_eff(u)) / max(1.0, 1 + (mbar - 1) * 0.25)
    assert V4.n_eff(r, u, rho=0.25) == pytest.approx(want)
    assert V4.n_eff(r, u, rho=0.25) < len(r)


def test_a_folds_training_rows_end_before_the_first_test_decision_minus_the_embargo():
    r = synth("Z2P", start="2013-11-01", end="2014-01-31", hold_min=2 * 1440.0)
    mask = V4.train_mask(r, 2014, embargo_days=4)
    first = r.loc[pd.DatetimeIndex(r["decision_utc"]).year == 2014, "decision_utc"].min()
    assert (r.loc[mask, "horizon_end_utc"] < first - pd.Timedelta(days=4)).all()
    assert (pd.DatetimeIndex(r.loc[mask, "decision_utc"]).year < 2014).all()
    late = r[(pd.DatetimeIndex(r["decision_utc"]).year == 2013)
             & (r["horizon_end_utc"] >= first - pd.Timedelta(days=4))]
    assert len(late) and not mask[late.index].any()                     # purged
    assert mask.any()


def test_c_is_the_same_in_every_fold_and_in_the_served_fit():
    r = synth("S1A", start="2010-01-04", end="2017-12-15", per_day=1)
    wf = V4.walk_forward(r, "S1A", ["side", "tsmom_score", "dist_vwap48_atr"], CFG)
    assert sorted(wf.models) == [2014, 2015, 2016, 2017]
    assert all(m.features == ("side", "tsmom_score", "dist_vwap48_atr") for m in wf.models.values())
    v0 = V4.fit_v0(r, "S1A", ["side", "tsmom_score", "dist_vwap48_atr"], CFG)
    assert v0.offset.features == ("side", "tsmom_score", "dist_vwap48_atr") and v0.offset.lam0 == 540.0


def test_the_keep_rule_is_predicted_gross_minus_cost_above_zero_with_no_threshold_or_calibration_map():
    r = synth(start="2010-01-04", end="2017-12-15", per_day=1)
    wf = V4.walk_forward(r, "Z9D", ["side", "tsmom_score"], CFG)
    o = wf.oof
    assert np.array_equal(o["keep"].to_numpy(), (o["g_hat"] - o["cost_x"]).to_numpy() > 0)
    src = (ROOT / "goldbot" / "research" / "sr_v4.py").read_text()
    assert not {"isotonic", "platt", "calibration_map", "calibrate(", "quantile("} & {w for w in (
        "isotonic", "platt", "calibration_map", "calibrate(", "quantile(") if w in src.lower()}


# ---------------------------------------------------------------------------------------------- serving export (§6)
def test_the_served_export_scores_the_fits_gross_on_the_engine_vector():
    r = synth("Z2P", start="2010-01-04", end="2017-12-15", per_day=1, edge_col="ret_16", edge=0.3)
    order = list(V4.final_order(parity_report(), "Z2P")["order"])
    v0 = V4.fit_v0(r, "Z2P", order, CFG)
    want = v0.offset.predict_gross(sr.design(r)[order])
    for i in range(0, len(r), 997):
        feats = {c: r[c].iloc[i] for c in sr.FEATURES}
        x = sr.design_row(feats, int(r["side"].iloc[i]))
        assert sr_v3_serve.gross_row(v0.served, x) == pytest.approx(want[i], abs=1e-12)
        assert V4.gross_from_score(v0.served.score_row(x)) == pytest.approx(want[i], abs=1e-9)
    assert v0.served.inputs == sr.INPUTS


def test_the_export_refuses_every_candidate_under_the_sr_v2_tau_rule_so_a_mistaken_gate_fails_closed():
    r = synth(start="2010-01-04", end="2017-12-15", per_day=1)
    v0 = V4.fit_v0(r, "Z9D", ["side", "tsmom_score"], CFG)
    assert v0.served.tau == 1.0 and not v0.served.keep(sr.design(r)).any()


def test_the_v0_sha_covers_body_manifest_and_cost_version():
    r = synth(start="2010-01-04", end="2017-12-15", per_day=1)
    v0 = V4.fit_v0(r, "Z9D", ["side", "tsmom_score"], CFG)
    a = V4.v0_sha(v0.served, {"rows_sha256": "x"}, "hr-r2-prior-v1:a")
    assert a != V4.v0_sha(v0.served, {"rows_sha256": "y"}, "hr-r2-prior-v1:a")
    assert a != V4.v0_sha(v0.served, {"rows_sha256": "x"}, "hr-r2-prior-v1:b")
    assert a == V4.v0_sha(v0.served, {"rows_sha256": "x"}, "hr-r2-prior-v1:a") and len(a) == 64


# ---------------------------------------------------------------------------------------------- leak suite (§4)
@pytest.fixture(scope="module")
def z9d() -> pd.DataFrame:
    return synth(start="2010-01-04", end="2017-12-15", per_day=1)


def test_perturbing_every_label_decided_or_resolved_at_or_after_a_fold_start_leaves_its_scores_unchanged(z9d):
    assert V4.truncation_invariance(z9d, "Z9D", ["side", "tsmom_score"], CFG) == {y: True for y in CFG.oof_years}


def test_a_training_mask_that_reads_the_test_year_fails_the_truncation_check(z9d, monkeypatch):
    monkeypatch.setattr(V4, "train_mask", lambda rows, year, embargo_days: np.ones(len(rows), dtype=bool))
    assert not all(V4.truncation_invariance(z9d, "Z9D", ["side", "tsmom_score"], CFG).values())


def test_a_planted_oracle_canary_of_0_05_r_in_gross_is_recovered(z9d):
    got = V4.canary(z9d, "Z9D", ["side", "tsmom_score"], CFG)
    assert got["pass"] and got["recovered"] >= 0.5 * V4.CANARY_R


def test_labels_permuted_in_day_blocks_give_an_oof_auc_inside_one_half_plus_minus_four_se(z9d):
    got = V4.shuffle_auc(z9d, "Z9D", ["side", "tsmom_score"], CFG)
    assert got["pass"] and abs(got["auc"] - 0.5) <= 4 * got["se"]


def test_a_failing_leak_check_stops_the_fit_before_any_oof_statistic(z9d, monkeypatch):
    monkeypatch.setattr(V4, "canary", lambda *a, **k: {"pass": False, "recovered": 0.0})
    called: list[int] = []
    monkeypatch.setattr(V4, "history_verdict", lambda *a, **k: called.append(1))
    with pytest.raises(V4.LeakSuiteFailed):
        V4.fit_arm(z9d, "Z9D", ["side", "tsmom_score"], CFG, k_row={"trial": 1}, live_cost_r=0.08, boot=50)
    assert not called


# ---------------------------------------------------------------------------------------------- history read (§5)
def _oof(n_days: int, *, keep_share: float, net_kept: float, net_dropped: float, seed: int = 3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2014-01-01", periods=n_days).strftime("%Y-%m-%d")
    day = np.repeat(days, 4)
    keep = rng.random(len(day)) < keep_share
    gross = np.where(keep, net_kept, net_dropped) + 0.08 + rng.normal(0, 0.3, len(day))
    cost = np.full(len(day), 0.08)
    return pd.DataFrame({"session_day": day, "keep": keep, "gross": gross, "net": gross - cost, "cost_x": cost,
                         "g_hat": np.where(keep, 0.2, 0.0), "year": 2014})


@pytest.mark.parametrize("kw, verdict", [
    ({"keep_share": 0.4, "net_kept": -0.3, "net_dropped": 0.5}, "HARMFUL"),
    ({"keep_share": 0.01, "net_kept": 0.2, "net_dropped": -0.1}, "ABSTAIN"),
    ({"keep_share": 0.5, "net_kept": 0.25, "net_dropped": -0.25}, "SCREEN-POSITIVE"),
    ({"keep_share": 0.5, "net_kept": 0.0, "net_dropped": 0.0}, "NULL"),
])
def test_the_history_reading_rule_classifies_harmful_abstain_screen_positive_and_null(kw, verdict):
    got = V4.history_verdict(_oof(400, **kw), CFG, live_cost_r=0.08, boot=400)
    assert got["verdict"] == verdict
    assert got["served"] is (verdict != "HARMFUL")


def test_an_arm_is_harmful_when_delta_at_the_live_median_cost_has_an_upper_bound_below_zero():
    """Rev 4 M1: history costs (0.5 R) make the rejected candidates lose, so Δ at history costs is >= 0; at the live
    median cost (0.05 R) they win, so the filter rejects winners: HARMFUL."""
    o = _oof(400, keep_share=0.4, net_kept=0.0, net_dropped=0.0)
    o["gross"] = np.where(o["keep"], 0.6, 0.3) + np.random.default_rng(1).normal(0, 0.3, len(o))
    o["cost_x"] = 0.5
    o["net"] = o["gross"] - 0.5
    got = V4.history_verdict(o, CFG, live_cost_r=0.05, boot=400)
    assert got["delta_ub"] >= 0 and got["delta_live_ub"] < 0 and got["verdict"] == "HARMFUL"
    assert V4.history_verdict(o, CFG, live_cost_r=0.5, boot=400)["verdict"] != "HARMFUL"


@pytest.mark.parametrize("live", [None, float("nan"), -0.1])
def test_the_history_read_refuses_without_the_arms_live_median_cost(live):
    with pytest.raises(ValueError, match="live median"):
        V4.history_verdict(_oof(100, keep_share=0.5, net_kept=0.0, net_dropped=0.0), CFG, live_cost_r=live, boot=50)


def test_spread_in_r_is_reported_per_oof_year(z9d):
    d = V4.describe(V4.walk_forward(z9d, "Z9D", ["side", "tsmom_score"], CFG).oof)
    assert all(v["spread_r"] > 0 for v in d["years"].values())


def test_a_screen_positive_arm_is_recorded_untestable_for_confirm_never_read():
    got = V4.history_verdict(_oof(400, keep_share=0.5, net_kept=0.25, net_dropped=-0.25), CFG, live_cost_r=0.08,
                             boot=400)
    assert got["confirm"].startswith("UNTESTABLE") and V4.AMENDMENT in got["confirm"]


# ---------------------------------------------------------------------------------------------- Phase A registration
def _db(tmp_path: Path) -> Any:
    from goldbot.engine import exploration
    return exploration.ledger_db(str(tmp_path))


def test_a_registered_v0_is_a_shadow_sr_v4_row_the_scorer_serves_and_never_gates(tmp_path):
    from goldbot.engine import shadow_scoring
    r = synth(start="2010-01-04", end="2017-12-15", per_day=1)
    v0 = V4.fit_v0(r, "Z9D", ["side", "tsmom_score"], CFG)
    act = pd.Timestamp("2026-12-01", tz=UTC)
    v = V4.register_v0(_db(tmp_path), broker="icm", arm="Z9D", v0=v0, sha="a" * 64, feature_version="f-x",
                       verdict="NULL", parity_pass=True, activation=act, detail={"k_booked": 7000})
    got, problems = shadow_scoring.load_models(_db(tmp_path), "icm")
    assert problems == [] and [m.model_version for m in got["Z9D"]] == [v]
    m = got["Z9D"][0]
    assert m.spec_version == "sr-v4" and m.status == "shadow" and m.cutoff_ns == int(V4.SEAL.value)
    assert not shadow_scoring.may_gate(m.spec_version, m.oos_edge) and shadow_scoring.gating_models((m,)) == ()


@pytest.mark.parametrize("verdict, parity", [("HARMFUL", True), ("NULL", False)])
def test_a_harmful_arm_or_one_failing_parity_at_the_broker_is_never_registered(tmp_path, verdict, parity):
    r = synth(start="2010-01-04", end="2017-12-15", per_day=1)
    v0 = V4.fit_v0(r, "Z9D", ["side", "tsmom_score"], CFG)
    with pytest.raises(V4.NotServed):
        V4.register_v0(_db(tmp_path), broker="icm", arm="Z9D", v0=v0, sha="a" * 64, feature_version="f-x",
                       verdict=verdict, parity_pass=parity, activation=pd.Timestamp("2026-12-01", tz=UTC), detail={})


def test_a_v0_is_registered_under_the_feature_version_the_engine_stamps_on_its_vectors():
    from goldbot.research import feature_snapshots as fs
    from tests.research.test_history_rows import minutes
    m = minutes("2013-03-04", 20)
    snap = fs.decision_features(m, "15m", pd.Timestamp("2013-03-21 12:00", tz=UTC))
    assert snap is not None and V4.serving_feature_version() == snap.feature_version


def _script() -> Any:
    import importlib.util
    spec = importlib.util.spec_from_file_location("sr_v4_train", ROOT / "scripts" / "research" / "sr_v4_train.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_fit_then_register_end_to_end_through_the_loader_writes_no_label_and_serves_a_shadow_row(tmp_path, monkeypatch):
    """The driver on a synthetic store shaped like PR #542's (rows_native + manifest + parity.json): the loader, the
    order, tiers, decision quotes from the bars, the fit and its outputs; then Phase A registration at both brokers."""
    from goldbot.engine import shadow_scoring
    from goldbot.research import windows as W
    rows = synth(start="2010-01-04", end="2017-12-15", per_day=1).drop(columns=["spread_dec_usd", "price_dec"])
    rows = rows.rename(columns={"arm_id": "arm"})
    d = tmp_path / "rows"
    HR.write_rows(rows, d, name="rows_native", meta={"cost_model": f"{REV4}:t", "feature_version": "f-rows",
                                                     "cost_priors": {"prior_usd": 0.15, "commission_rt_per_oz": 0.08,
                                                                     "markup_pct": [0.74, 0.74], "server_tz": "NY+7"}})
    (d / "parity.json").write_text(json.dumps(parity_report() | {"feature_version": "f-rows"}))
    sha = json.loads((d / "rows_native.json").read_text())["sha256"]
    (tmp_path / "live.json").write_text(json.dumps({"Z9D": 0.08}))
    months = pd.period_range("2009-09", "2017-12", freq="M").astype(str)
    pd.DataFrame({"key": "XAUUSD", "month": months, "tier": "A"}).to_csv(tmp_path / "tiers.csv", index=False)
    ts = pd.date_range("2009-12-31", "2017-12-31", freq="30min", tz=UTC)
    bars = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1), "bid_close": 1300.0,
                         "ask_close": 1300.3})
    monkeypatch.setattr(W, "read_window_bars", lambda *a, **k: bars)
    reg = tmp_path / "registry.jsonl"
    reg.write_text("\n".join(json.dumps(r) for r in registry_rows(("Z9D",))))
    mod = _script()
    out = tmp_path / "fit"
    mod.main(["fit", "--k-booked", "7000", "--registry", str(reg), "--rows-dir", str(d), "--bars", str(tmp_path),
              "--tiers", str(tmp_path / "tiers.csv"), "--arms", "Z9D", "--out", str(out), "--expected-sha", sha,
              "--live-costs", str(tmp_path / "live.json")])
    rec = json.loads((out / "Z9D.json").read_text())
    assert rec["order"] == ["side", "tsmom_score", "dist_vwap48_atr", "rv_ratio", "er_30", "bb_z_20"]
    assert rec["leak_suite"]["pass"] and rec["k_row"]["trial"] == 7000 and rec["tiers"]["dropped"] == 0
    assert rec["verdict"]["live_cost_r"] == 0.08 and "delta_live_ub" in rec["verdict"]
    with pytest.raises(V4.RowsRefused):                                      # another pinned sha: refused
        mod.main(["fit", "--k-booked", "7000", "--registry", str(reg), "--rows-dir", str(d), "--bars", str(tmp_path),
                  "--tiers", str(tmp_path / "tiers.csv"), "--arms", "Z9D", "--out", str(out), "--expected-sha",
                  "0" * 64, "--live-costs", str(tmp_path / "live.json")])
    assert set(pd.read_parquet(out / "Z9D.oof.parquet").columns) == {"candidate_id", "year", "session_day", "g_hat",
                                                                      "cost_x", "keep"}
    mod.main(["register", "--fit-dir", str(out), "--state-dir", str(tmp_path / "state"),
              "--activation", "2026-12-01"])
    from goldbot.engine import exploration
    for broker in HR.PARITY_BROKERS:
        got, problems = shadow_scoring.load_models(exploration.ledger_db(str(tmp_path / "state")), broker)
        assert problems == [] and got["Z9D"][0].spec_version == "sr-v4"
        assert got["Z9D"][0].feature_versions == (V4.serving_feature_version(),)


def test_the_trainer_reads_its_rows_through_the_history_rows_loader():
    src = (ROOT / "scripts" / "research" / "sr_v4_train.py").read_text()
    assert "load_history_rows(" in src and 'names=("rows_native",)' in src
    assert epoch_ns(pd.DatetimeIndex([V4.SEAL]))[0] == int(HR.SEAL.value) and V4.LEARN_FROM == HR.LEARN_FROM
