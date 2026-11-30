"""sr-v4 per-arm filter trainer (goldbot/research/sr_v4.py; docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md
rev 4/5, its 2026-11-29 confirm-untestable amendment and the quant's rulings on PR #555). Synthetic rows only: no
history-replay label is read here."""
from __future__ import annotations

import json
import math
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
BUILD = "hr-r2-vm-v2"                       # ruling 8 on #555: the rows lane's rev-4/5 cost_model_version
DC = V4.DecisionCost(s_ref={"1m": 0.55, "5m": 0.55, "15m": 0.55}, s_ref_sha256="e" * 64,
                     l_ref={"1m": 1.4, "5m": 3.1, "15m": 5.2}, l_ref_sha256="f" * 64)
TWO = ["side", "tsmom_score"]


# ---------------------------------------------------------------------------------------------- fixtures
def synth(arm: str = "Z9D", *, start: str = "2010-01-04", end: str = "2017-12-20", per_day: int = 2, seed: int = 7,
          edge_col: str | None = None, edge: float = 0.0, hold_min: float = 60.0) -> pd.DataFrame:
    """Rows shaped like `history_rows.load_history_rows` output plus the decision quotes: weekday decisions, gross ~
    N(0, 1.2) R (plus `edge` x the standardised `edge_col`), native net = gross − the row's realised cost with the
    paid spread, features N(0, 1)."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(start, end, tz=UTC)
    dec = pd.DatetimeIndex(np.concatenate([d + pd.to_timedelta(rng.integers(8 * 60, 18 * 60, per_day), unit="min")
                                           for d in days])).sort_values()
    n = len(dec)
    hold = pd.to_timedelta(np.full(n, hold_min * 60.0), unit="s")
    spread = rng.uniform(0.2, 0.5, n)
    rows = pd.DataFrame({"candidate_id": [f"{arm}:{i}" for i in range(n)], "arm_id": arm, "tf": V4.NATIVE_TF[arm],
                         "native": True, "side": rng.choice([-1.0, 1.0], n), "decision_utc": dec,
                         "stop_dist": rng.uniform(1.5, 4.0, n), "target_dist": 3.0, "max_hold_s": hold_min * 60.0,
                         "horizon_end_utc": dec + sr.MAX_SEND_DELAY + hold,
                         "label_exit_utc": dec + hold / 2, "dtb3_pct": rng.uniform(0.0, 2.0, n),
                         "spread_dec_usd": spread, "spread_s60_usd": 0.35,
                         "spread_paid_usd": spread + rng.uniform(0.0, 0.1, n),
                         "price_dec": 1300.0 + rng.normal(0, 50, n), "cost_model_version": f"{BUILD}:test",
                         "vol_k": rng.uniform(0.3, 0.6, n)})                   # k for every arm (ruling (2))
    rows["session_day"] = H.session_day(rows["decision_utc"]).astype(str)
    for c in sr.FEATURES:
        rows[c] = rng.normal(size=n)
    for c in HR.STRUCTURAL_NAN:
        rows[c] = np.nan
    gross = rng.normal(0, 1.2, n)
    if edge_col is not None:
        gross = gross + edge * sr.design(rows)[edge_col].to_numpy(float)
    rows["label_mid_r"] = gross
    rows["label_sim_r"] = gross - V4.cost_x(rows, night_share=1.0, dc=DC, k=V4.row_k(rows),
                                            spread_usd=rows["spread_paid_usd"].to_numpy(float))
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


@pytest.fixture(scope="module")
def z9d() -> pd.DataFrame:
    return synth(start="2010-01-04", end="2017-12-15", per_day=1)


# ---------------------------------------------------------------------------------------------- settings (§10)
def test_the_settings_block_holds_the_cards_frozen_constants_and_loads_from_settings_yaml():
    got = load_settings().research.self_retrain_v4
    assert got == CFG
    assert CFG.spec_version == "sr-v4" and CFG.oof_years == (2014, 2015, 2016, 2017)
    assert CFG.capacity == {"Z2P": 7, "Z9D": 6, "Z10D": 6, "Z5P": 6, "Z3D": 5, "S1B": 5, "S1A": 3, "RBR15": 2}
    assert all(HR.CARD_C[a] == c for a, c in CFG.capacity.items())          # history_rows' c, Z1P dropped here
    assert CFG.embargo_days == {"Z5P": 1, "S1A": 2, "Z9D": 3, "Z10D": 3, "Z3D": 3, "Z2P": 4, "S1B": 4, "RBR15": 5}
    assert (CFG.lambda_rows, CFG.riley_per_param, CFG.clip_r) == (540.0, 430.0, 10.0)
    assert CFG.rho_u_day == {"1m": 0.25, "5m": 0.25, "15m": 0.447}
    assert (CFG.explore_p, CFG.alpha_harm, CFG.q_ebh, CFG.min_edge_r) == (0.10, 0.05, 0.10, 0.05)
    assert (CFG.boot, CFG.mean_block_days, CFG.seed) == (10_000, 5, 20261129)
    assert (CFG.vol_match_sessions, CFG.vol_match_atr_period, CFG.vol_match_structural_stop_arms) == (60, 14,
                                                                                                    ("RBR15",))
    assert CFG.harmful_costs == ("history", "live_median") and CFG.sensitivity_selected is False
    # Z1P dropped at 0 K (quant ruling (1) on #542): K 8, e-BH family 8
    assert set(V4.ARMS) == set(CFG.capacity) == set(V4.NATIVE_TF) and len(V4.ARMS) == 8
    assert not {"RB1H", "F1A", "Z1P"} & set(V4.ARMS)


@pytest.mark.parametrize("field, value", [
    ("capacity", {**CFG.capacity, "Z2P": 8}), ("capacity", {**CFG.capacity, "Z1P": 6}), ("embargo_days", {**CFG.embargo_days, "RBR15": 4}),
    ("lambda_rows", 300.0), ("rho_u_day", {"1m": 0.2, "5m": 0.25, "15m": 0.447}), ("oof_years", (2015, 2016, 2017)),
    ("vol_match_sessions", 20), ("vol_match_structural_stop_arms", ()), ("harmful_costs", ("history",)),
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
                          str(tmp_path / "t.csv"), "--k-booked", "7000", "--registry", str(reg), "--arms", "Z9D,Z2P",
                          "--expected-sha", "s" * 64, "--live-costs", str(tmp_path / "live.json"),
                          "--live-costs-sha", "l" * 64, "--volmatch", str(tmp_path / "vm.json")],
                         capture_output=True, text=True, cwd=ROOT)
    assert got.returncode != 0 and "KNotBooked" in got.stderr and "Z2P" in got.stderr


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


def test_tier_months_are_session_months_not_utc_dates():
    """Code review LOW 3 on #555: a horizon ending after 21:00 UTC on 30 April sits in the 1 May session, so a May F
    drops it; one ending at 13:00 stays in April (the r11 tiers key on session months, as feature_store)."""
    r = synth(start="2013-04-30", end="2013-04-30", per_day=2)
    r["decision_utc"] = pd.to_datetime(["2013-04-30 20:30", "2013-04-30 12:00"], utc=True)
    r["horizon_end_utc"] = r["decision_utc"] + pd.Timedelta(minutes=61)
    tiers = {f"2013-{m:02d}": "A" for m in range(1, 13)} | {"2012-12": "A", "2013-05": "F"}
    kept, counts = V4.drop_tiered(r, tiers)
    assert counts["dropped"] == 1 and kept["decision_utc"].tolist() == [pd.Timestamp("2013-04-30 12:00", tz=UTC)]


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
    a = V4.history_cost_x(r, night_share=0.7, dc=DC)
    poked = r.assign(label_mid_r=99.0, label_sim_r=-99.0, label_exit_utc=r["horizon_end_utc"], spread_paid_usd=9.0)
    for c in ("entry_price", "exit_price", "entry_charge_usd", "exit_charge_usd", "swap_usd"):
        poked[c] = 123.0
    assert np.array_equal(a, V4.history_cost_x(poked, night_share=0.7, dc=DC))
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


def test_a_quote_older_than_five_minutes_at_the_decision_is_refused():
    """Ruling 1 on #555: a Sunday-open decision never takes Friday's last quote."""
    ts = pd.DatetimeIndex(["2013-03-08 20:58", "2013-03-10 22:01"], tz=UTC)
    bars = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1), "bid_close": [100.0, 101.0],
                         "ask_close": [100.3, 101.5]})
    dec = pd.DatetimeIndex(["2013-03-10 22:00", "2013-03-10 22:06", "2013-03-10 22:08"], tz=UTC)
    spread, mid = V4.decision_quotes(bars, dec)
    assert math.isnan(spread[0]) and math.isnan(mid[0])                     # Friday's quote: 2 days old
    assert spread[1] == pytest.approx(0.5)                                  # 4 min old: taken
    assert math.isnan(spread[2])                                            # 6 min old: refused


PRIORS = {"prior_usd": 0.15, "commission_rt_per_oz": 0.08, "markup_pct": [0.74, 0.74], "server_tz": "NY+7"}


def test_the_cost_priors_s_ref_and_l_ref_must_come_from_the_rows_manifest():
    meta = {"cost_model": f"{BUILD}:abc", "cost_priors": PRIORS, "s_ref": {"1m": 0.5, "5m": 0.5, "15m": 0.6},
            "s_ref_sha256": "e" * 64, "l_ref": {"1m": 1.4, "5m": 3.1, "15m": 5.2}, "l_ref_sha256": "f" * 64}
    got = V4.DecisionCost.from_manifest(meta)
    assert got.s_ref == {"1m": 0.5, "5m": 0.5, "15m": 0.6} and got.l_ref_sha256 == "f" * 64
    with pytest.raises(ValueError):
        V4.DecisionCost.from_manifest(meta | {"cost_priors": PRIORS | {"prior_usd": 0.10}})
    with pytest.raises(V4.RowsRefused):
        V4.DecisionCost.from_manifest(meta | {"s_ref": {"1m": 0.5}})
    for drop in ("s_ref_sha256", "l_ref", "l_ref_sha256"):                 # k's reference is pinned like s_REF
        with pytest.raises(V4.RowsRefused):
            V4.DecisionCost.from_manifest({k: v for k, v in meta.items() if k != drop})


# ---------------------------------------------------------------------------------------------- the pinned build
@pytest.mark.parametrize("version", ["hr-r2-prior-v1:abc", "hr-r2-prior-v1", "hr-r2-prior-v1-rev4:x",
                                     "hr-r2-vm-v2x:a", "hr-r2-vm-v2-rc:a", "other:1", ""])
def test_the_cost_model_must_be_exactly_the_allowed_build(version):
    """Ruling 8 on #555: the token before ":" is compared exactly, never by prefix."""
    with pytest.raises(V4.RowsRefused):
        V4.check_cost_model(version)
    V4.check_cost_model(f"{BUILD}:abc")
    V4.check_cost_model(BUILD)


def _meta(**kw: Any) -> dict[str, Any]:
    from goldbot.research.exploration_data import REPLAY_V2
    return {"sha256": "s" * 64, "feature_version": "f-1", "replay_version": REPLAY_V2, "cost_model": f"{BUILD}:x"} | kw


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


def test_the_pinned_build_passes_the_provenance_check():
    V4.check_rows_provenance(_meta(), "s" * 64, {"feature_version": "f-1"}, expected_sha="s" * 64)


def test_structural_stop_arm_carries_k_for_its_costs_and_an_all_one_build_is_refused():
    """Ruling (2) on #542: RBR15's box stop is not multiplied, but its costs and band are, so its rows carry k != 1; an
    all-k = 1 RBR15 build (the pre-ruling one, or the literal-$ sensitivity) is refused like any other arm's."""
    rbr = synth("RBR15", start="2013-03-04", end="2013-03-29")
    assert (rbr["vol_k"] != 1.0).all()
    V4.check_vol_k(rbr, "RBR15")
    with pytest.raises(V4.RowsRefused, match="literal"):
        V4.check_vol_k(rbr.assign(vol_k=1.0), "RBR15")
    assert "RBR15" in V4.STRUCTURAL_STOP_ARMS


def test_literal_dollar_rows_of_a_stop_usd_arm_are_the_sensitivity_and_never_fitted():
    r = synth(start="2013-03-04", end="2013-03-29")
    with pytest.raises(V4.RowsRefused, match="literal"):
        V4.check_vol_k(r.assign(vol_k=1.0), "Z9D")
    with pytest.raises(V4.RowsRefused):
        V4.check_vol_k(r.drop(columns=["vol_k"]), "Z9D")
    with pytest.raises(V4.RowsRefused):
        V4.check_vol_k(r.assign(cost_model_version="hr-r2-prior-v1:x"), "Z9D")
    with pytest.raises(V4.RowsRefused, match="rev 5"):
        V4.check_vol_k(r.drop(columns=["spread_paid_usd"]), "Z9D")


def test_slippage_and_commission_scale_by_k_and_the_swap_does_not():
    r = synth(start="2013-03-04", end="2013-03-04", per_day=1)
    r[["side", "stop_dist", "spread_dec_usd", "price_dec", "dtb3_pct", "max_hold_s"]] = [1.0, 2.0, 0.3, 1460.0, 1.26,
                                                                                          3 * 86_400.0]
    swap = 5 * 1460.0 * (1.26 + 0.74) / 36_500.0
    assert V4.cost_x(r, night_share=1.0, k=0.4)[0] == pytest.approx((0.3 + 0.4 * (0.30 + 0.08) + swap) / 2.0)


def test_scaled_priors_give_live_cost_in_r():
    """A history candidate at k: stop = stop_usd·k; with rev 5's spread term (k·s_REF at a median-spread decision),
    its cost(x) in R equals the live candidate's (k = 1, quoted spread s_REF) on the same intraday hold."""
    live = synth(start="2013-03-04", end="2013-03-04", per_day=1)
    live = live.assign(stop_dist=4.5, spread_dec_usd=0.55, max_hold_s=600.0, tf="5m")
    k = 0.35
    hist = live.assign(stop_dist=4.5 * k, vol_k=k, spread_dec_usd=0.9, spread_s60_usd=0.9)   # Dukascopy's own level
    assert V4.history_cost_x(hist, night_share=1.0, dc=DC)[0] == pytest.approx(
        V4.live_cost_x(live, night_share=1.0, slip_ub95_usd=0.15, dc=DC)[0])


def test_history_spread_term_is_volatility_matched():
    """Rev 5 (B1 on #555): with 2010-17 quoted spreads 3x the live ratio, the median history spread term in R per
    stop_usd arm is within ±25 % of the live median spread in R (decision-time quantities only)."""
    rng = np.random.default_rng(5)
    for arm, stop_usd in (("Z2P", 3.0), ("Z9D", 4.5)):
        h = synth(arm, start="2013-03-04", end="2013-06-28")
        k = h["vol_k"].to_numpy(float)
        s60 = 3.0 * k * 0.55                                              # history spread level, 3x live per ATR
        h = h.assign(stop_dist=stop_usd * k, spread_s60_usd=s60, spread_dec_usd=s60 * rng.lognormal(0, 0.3, len(h)))
        live_spread_r = np.median(0.55 * rng.lognormal(0, 0.3, 500) / stop_usd)
        hist_r = np.median(V4.spread_term_usd(h, DC) / h["stop_dist"].to_numpy(float))
        native_r = np.median(h["spread_dec_usd"].to_numpy(float) / h["stop_dist"].to_numpy(float))
        assert abs(hist_r / live_spread_r - 1) <= 0.25 and native_r > 2.5 * live_spread_r


def test_net_eq_differs_from_label_sim_r_only_by_the_spread_swap():
    """Card rev 5 (quant C1 on #555): net_eq = label_sim_r + spread_paid_R · (1 − k·s_REF/S60), the PAID spread
    rescaled, on rows where the paid and the quoted spreads differ."""
    r = synth(start="2013-03-04", end="2013-03-29")
    r["spread_paid_usd"] = r["spread_dec_usd"] * np.random.default_rng(9).uniform(0.6, 2.5, len(r))
    assert not np.allclose(r["spread_paid_usd"], r["spread_dec_usd"])
    paid_r = r["spread_paid_usd"] / r["stop_dist"]
    scale = r["vol_k"] * 0.55 / r["spread_s60_usd"]
    want = r["label_sim_r"] + paid_r * (1 - scale)
    got = V4.net_eq(r, DC)
    assert np.allclose(got, want.to_numpy(), rtol=0, atol=1e-12)
    swapped = r["label_sim_r"] + (r["spread_paid_usd"] - V4.spread_term_usd(r, DC)) / r["stop_dist"]
    assert not np.allclose(got, swapped.to_numpy())                         # never the decision-quote swap
    # where the paid spread is already at the live scale (k·s_REF = S60), net_eq is the native net
    at_scale = r.assign(spread_s60_usd=r["vol_k"] * 0.55)
    assert np.allclose(V4.net_eq(at_scale, DC), r["label_sim_r"].to_numpy(), rtol=0, atol=1e-12)


def test_net_eq_accepts_a_slightly_negative_paid_spread_and_refuses_a_non_finite_one():
    """F1 on #542: spread_paid_usd is the label path's residual against mid, slightly negative when the bid/ask path
    exits at another minute; any finite value is accepted, never clipped."""
    r = synth(start="2013-03-04", end="2013-03-08")
    r.loc[r.index[0], "spread_paid_usd"] = -0.02
    got = V4.net_eq(r, DC)
    scale = r["vol_k"].iloc[0] * 0.55 / r["spread_s60_usd"].iloc[0]
    assert got[0] == pytest.approx(r["label_sim_r"].iloc[0] + (-0.02 / r["stop_dist"].iloc[0]) * (1 - scale))
    for bad in (np.nan, np.inf):
        with pytest.raises(V4.RowsRefused):
            V4.net_eq(r.assign(spread_paid_usd=bad), DC)


def test_live_cost_uses_the_larger_of_the_prior_and_the_measured_ub95_at_k_one():
    r = synth(start="2013-03-04", end="2013-03-29").assign(vol_k=0.3)
    measured_low = V4.live_cost_x(r, night_share=0.5, slip_ub95_usd=0.05, dc=DC)
    prior = V4.cost_x(r, night_share=0.5, dc=DC, k=1.0)
    assert np.array_equal(measured_low, prior)                              # never below the r2 prior, k ignored
    high = V4.live_cost_x(r, night_share=0.5, slip_ub95_usd=0.40, dc=DC)
    assert np.allclose(high - prior, 2 * (0.40 - 0.15) / r["stop_dist"].to_numpy(float))


def test_live_costs_json_is_pinned_and_decision_time_only(tmp_path):
    """Ruling 8: computed from the decision-time columns of live candidates in 2026-10-01..11-06 at k = 1 with v0's
    night_share; sha-pinned; anything else refused."""
    live = synth(start="2013-03-04", end="2013-03-29")
    live["decision_utc"] = pd.date_range("2026-10-02 10:00", periods=len(live), freq="30min", tz=UTC)
    doc = V4.live_costs_record({"Z9D": live}, night_share={"Z9D": 0.4}, slip_ub95_usd={"Z9D": 0.1}, dc=DC)
    assert doc["arms"]["Z9D"]["slip_ub95_usd"] == 0.15 and doc["k"] == 1.0
    assert set(doc["columns"]) <= V4.LIVE_COST_COLUMNS and not {"label_mid_r", "label_sim_r"} & set(doc["columns"])
    p = tmp_path / "live.json"
    p.write_text(json.dumps(doc))
    sha = HR._sha256(p)
    got = V4.check_live_costs(doc, file_sha256=sha, expected_sha=sha, night_share={"Z9D": 0.4}, arms=("Z9D",))
    assert got["Z9D"] == pytest.approx(doc["arms"]["Z9D"]["median_cost_r"])
    bad: list[tuple[dict[str, Any], dict[str, Any]]] = [({}, {"expected_sha": "0" * 64}), ({"window": ["2026-09-01", "2026-11-06"]}, {}), ({"k": 0.5}, {}),
           ({"columns": [*doc["columns"], "label_sim_r"]}, {}), ({}, {"night_share": {"Z9D": 0.41}}),
           ({"arms": {"Z9D": doc["arms"]["Z9D"] | {"slip_ub95_usd": 0.1}}}, {}), ({"arms": {}}, {})]
    for edit, kw in bad:
        args: dict[str, Any] = {"file_sha256": sha, "expected_sha": sha, "night_share": {"Z9D": 0.4}, "arms": ("Z9D",)} | kw
        with pytest.raises(V4.RowsRefused):
            V4.check_live_costs(doc | edit, **args)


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
    three = ["side", "tsmom_score", "dist_vwap48_atr"]
    wf = V4.walk_forward(r, "S1A", three, CFG, DC)
    assert sorted(wf.models) == [2014, 2015, 2016, 2017]
    assert all(m.features == tuple(three) for m in wf.models.values())
    v0 = V4.fit_v0(r, "S1A", three, CFG, DC)
    assert v0.offset.features == tuple(three) and v0.offset.lam0 == 540.0


def test_the_keep_rule_is_predicted_gross_minus_cost_above_zero_with_no_threshold_or_calibration_map(z9d):
    o = V4.walk_forward(z9d, "Z9D", TWO, CFG, DC).oof
    assert np.array_equal(o["keep"].to_numpy(), (o["g_hat"] - o["cost_x"]).to_numpy() > 0)
    src = (ROOT / "goldbot" / "research" / "sr_v4.py").read_text().lower()
    assert not [w for w in ("isotonic", "platt", "calibration_map", "calibrate(", "quantile(") if w in src]


def test_section_5_reads_use_net_eq_and_report_the_native_net(z9d):
    o = V4.walk_forward(z9d, "Z9D", TWO, CFG, DC).oof
    rows = z9d.set_index("candidate_id").loc[o["candidate_id"]]
    assert np.allclose(o["net"], V4.net_eq(rows.reset_index(), DC)) and np.allclose(o["net_native"],
                                                                                     rows["label_sim_r"])
    d = V4.describe(o)
    assert all(v["spread_paid_r"] > 0 and v["spread_term_r"] > 0 and "s_native" in v for v in d["years"].values())


# ---------------------------------------------------------------------------------------------- serving export (§6)
def test_the_served_export_scores_the_fits_gross_on_the_engine_vector():
    r = synth("Z2P", start="2010-01-04", end="2017-12-15", per_day=1, edge_col="ret_16", edge=0.3)
    order = list(V4.final_order(parity_report(), "Z2P")["order"])
    v0 = V4.fit_v0(r, "Z2P", order, CFG, DC)
    want = v0.offset.predict_gross(sr.design(r)[order])
    for i in range(0, len(r), 997):
        feats = {c: r[c].iloc[i] for c in sr.FEATURES}
        x = sr.design_row(feats, int(r["side"].iloc[i]))
        assert sr_v3_serve.gross_row(v0.served, x) == pytest.approx(want[i], abs=1e-12)
        assert V4.gross_from_score(v0.served.score_row(x)) == pytest.approx(want[i], abs=1e-9)
    assert v0.served.inputs == sr.INPUTS


def test_the_export_keeps_nothing_under_the_sr_v2_rule_even_at_a_saturated_score(z9d):
    """Trading-safety LOW on #555: σ(ĝ) rounds to exactly 1.0 above ĝ ≈ 37, so tau is 2.0, above any sigmoid."""
    v0 = V4.fit_v0(z9d, "Z9D", TWO, CFG, DC)
    assert v0.served.tau == V4.SERVE_TAU == 2.0 and not v0.served.keep(sr.design(z9d)).any()
    huge = v0.served.model_copy(update={"intercept": 60.0})
    x = sr.design_row({c: z9d[c].iloc[0] for c in sr.FEATURES}, 1)
    assert huge.score_row(x) == 1.0 and not huge.score_row(x) >= huge.tau


def test_the_v0_sha_covers_body_manifest_and_cost_version(z9d):
    v0 = V4.fit_v0(z9d, "Z9D", TWO, CFG, DC)
    a = V4.v0_sha(v0.served, {"rows_sha256": "x"}, f"{BUILD}:a")
    assert a != V4.v0_sha(v0.served, {"rows_sha256": "y"}, f"{BUILD}:a")
    assert a != V4.v0_sha(v0.served, {"rows_sha256": "x"}, f"{BUILD}:b")
    assert a == V4.v0_sha(v0.served, {"rows_sha256": "x"}, f"{BUILD}:a") and len(a) == 64


# ---------------------------------------------------------------------------------------------- leak suite (§4)
def test_perturbing_every_label_decided_or_resolved_at_or_after_a_fold_start_leaves_its_scores_unchanged(z9d):
    assert V4.truncation_invariance(z9d, "Z9D", TWO, CFG, DC) == {y: True for y in CFG.oof_years}


def test_a_training_mask_that_reads_the_test_year_fails_the_truncation_check(z9d, monkeypatch):
    monkeypatch.setattr(V4, "train_mask", lambda rows, year, embargo_days: np.ones(len(rows), dtype=bool))
    assert not all(V4.truncation_invariance(z9d, "Z9D", TWO, CFG, DC).values())


def test_a_planted_oracle_canary_of_0_05_r_in_gross_is_recovered_and_its_expected_shrinkage_recorded(z9d):
    got = V4.canary(z9d, "Z9D", TWO, CFG, DC)
    assert got["pass"] and got["recovered"] >= 0.5 * V4.CANARY_R
    assert got["expected"] == pytest.approx(V4.CANARY_R * got["fold_n_eff"] / (got["fold_n_eff"] + 540.0))


def test_labels_permuted_in_day_blocks_give_an_oof_auc_inside_one_half_plus_minus_four_se(z9d):
    got = V4.shuffle_auc(z9d, "Z9D", TWO, CFG, DC)
    assert got["pass"] and abs(got["auc"] - 0.5) <= 4 * got["se"] and got["min_detectable_auc"] == 4 * got["se"]


@pytest.mark.parametrize("arm", V4.ARMS)
def test_the_planted_leak_at_one_and_a_half_mde_is_caught_on_every_arm(arm):
    """Quant ruling (b) on #555: sized per arm at max(0.52, 0.5 + 1.5·MDE), MDE = 4·SE at its OOF n, the shuffle leg
    catches it on every arm (no pass-through); the card's 0.52 is run and reported, detectable or not."""
    rows = synth(arm, start="2010-01-04", end="2017-12-15", per_day=1, seed=21)
    got = V4.planted_leak(rows, arm, TWO, CFG, DC)
    mde = got["min_detectable_auc"]
    assert got["sized"]["target"] == pytest.approx(max(0.52, 0.5 + 1.5 * mde))
    assert got["sized"]["caught"] and got["pass"]
    assert got["card_0_52"]["target"] == 0.52 and got["card_0_52"]["detectable"] is (0.02 > mde)


def test_a_planted_leak_the_shuffle_misses_fails_the_leg(z9d, monkeypatch):
    monkeypatch.setattr(V4, "SHUFFLE_SE", 1e6)                              # a blind detector
    got = V4.planted_leak(z9d, "Z9D", TWO, CFG, DC)
    assert not got["sized"]["caught"] and not got["pass"]


def test_at_a_large_n_the_cards_0_52_leak_is_detectable_and_caught():
    big = synth(start="2010-01-04", end="2017-12-15", per_day=30, seed=11)
    got = V4.planted_leak(big, "Z9D", TWO, CFG, DC)
    assert got["min_detectable_auc"] < 0.02 / 1.5 and got["sized"]["target"] == 0.52
    assert got["card_0_52"]["detectable"] and got["card_0_52"]["caught"] and got["pass"]


def _shift_frames(rows: pd.DataFrame, *, plus: str = "noise", minus: str = "noise", stale: bool = False,
                  seed: int = 3) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Synthetic ±1-bar feature frames. tsmom_score is the column that changes: "noise" a fresh draw (the next or
    previous bar's value), "leak" side·gross (the future seen), "same" the decision bar's own value. The +1 frame's
    bars become available one bar after the decision (`stale`: one row at the decision itself), the −1 frame's one
    bar before."""
    rng = np.random.default_rng(seed)
    step = pd.Timedelta(minutes=5)
    dec = pd.DatetimeIndex(rows["decision_utc"])
    out = []
    for kind, shift in ((plus, step), (minus, -step)):
        f = rows[["candidate_id", *sr.FEATURES]].copy()
        f["available_utc_max"] = dec + shift
        if kind == "noise":
            f["tsmom_score"] = rng.normal(size=len(rows))
        elif kind == "leak":
            f["tsmom_score"] = (rows["side"] * rows["label_mid_r"]).to_numpy(float)
        out.append(f)
    if stale:
        out[0].loc[out[0].index[0], "available_utc_max"] = dec[0]
    return out[0], out[1]


def test_plus_one_bar_moves_scores_and_its_features_postdate_the_decision(z9d):
    """Quant ruling (a) on #555: +1 bar is a harness control (the scores read the next bar's features and those
    features postdate the decision); its AUC change is reported only."""
    got = V4.feature_shift(z9d, *_shift_frames(z9d), "Z9D", TWO, CFG, DC)
    assert got["plus_ok"] and got["plus_moved_share"] >= 0.99 and got["plus_features_postdate_decision"]
    assert "auc_plus_change" in got and got["binding"].startswith("exact truncation") and got["pass"]
    same = V4.feature_shift(z9d, *_shift_frames(z9d, plus="same"), "Z9D", TWO, CFG, DC)
    assert not same["plus_ok"] and same["plus_moved_share"] == 0.0 and not same["pass"]
    stale = V4.feature_shift(z9d, *_shift_frames(z9d, stale=True), "Z9D", TWO, CFG, DC)
    assert not stale["plus_features_postdate_decision"] and not stale["pass"]


def test_minus_one_bar_may_lower_auc_but_never_raise_it_beyond_4se(z9d):
    """Quant ruling (a): one-sided. Stale features that predict worse pass; a −1 frame that sees the future fails."""
    edge = synth(start="2010-01-04", end="2017-12-15", per_day=1, edge_col="tsmom_score", edge=0.8, seed=13)
    drop = V4.feature_shift(edge, *_shift_frames(edge), "Z9D", TWO, CFG, DC)
    assert drop["auc_minus"] < drop["auc_base"] - 4 * drop["se"] and drop["minus_ok"] and drop["pass"]
    rise = V4.feature_shift(z9d, *_shift_frames(z9d, minus="leak"), "Z9D", TWO, CFG, DC)
    assert rise["auc_minus"] - rise["auc_base"] > 4 * rise["se"] and not rise["minus_ok"] and not rise["pass"]


def test_the_leak_suite_fails_without_the_shift_frames_and_stops_the_fit_before_any_oof_statistic(z9d, monkeypatch):
    called: list[int] = []
    monkeypatch.setattr(V4, "history_verdict", lambda *a, **k: called.append(1))
    with pytest.raises(V4.LeakSuiteFailed, match="feature"):
        V4.fit_arm(z9d, "Z9D", TWO, CFG, k_row={"trial": 1}, live_cost_r=0.08, dc=DC, shift=None, boot=50)
    monkeypatch.setattr(V4, "canary", lambda *a, **k: {"pass": False, "recovered": 0.0})
    with pytest.raises(V4.LeakSuiteFailed):
        V4.fit_arm(z9d, "Z9D", TWO, CFG, k_row={"trial": 1}, live_cost_r=0.08, dc=DC, shift=_shift_frames(z9d),
                   boot=50)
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


def test_live_cost_harmful_leg_uses_the_live_keep():
    """Ruling 6 on #555: keep_live = 1[ĝ − c_live > 0], net_live = gross − c_live. Half the candidates have ĝ −0.1:
    rejected at the live cost 0.05 although they win there (gross 0.4): HARMFUL. Their history keep is irrelevant."""
    rng = np.random.default_rng(2)
    o = _oof(400, keep_share=0.5, net_kept=0.0, net_dropped=0.0)
    low = rng.random(len(o)) < 0.5
    o["g_hat"] = np.where(low, -0.1, 0.3)
    o["gross"] = np.where(low, 0.4, 0.1) + rng.normal(0, 0.2, len(o))
    o["cost_x"], o["net"] = 0.5, o["gross"] - 0.5
    o["keep"] = False                                                       # history keeps nothing
    got = V4.history_verdict(o, CFG, live_cost_r=0.05, boot=400)
    keep_live = (o["g_hat"] - 0.05 > 0).to_numpy()
    want = float(((keep_live.astype(float) - 1) * O.clip_r(o["gross"] - 0.05)).mean())
    assert got["delta_live"] == pytest.approx(want) and got["keep_share_live"] == pytest.approx(keep_live.mean())
    assert got["delta_live_ub"] < 0 and got["verdict"] == "HARMFUL"
    o["g_hat"] = 0.3                                                        # the live filter keeps them: not harmful
    assert V4.history_verdict(o, CFG, live_cost_r=0.05, boot=400)["delta_live"] == pytest.approx(0.0)


@pytest.mark.parametrize("live", [None, float("nan"), -0.1])
def test_the_history_read_refuses_without_the_arms_live_median_cost(live):
    with pytest.raises(ValueError, match="live median"):
        V4.history_verdict(_oof(100, keep_share=0.5, net_kept=0.0, net_dropped=0.0), CFG, live_cost_r=live, boot=50)


def test_a_screen_positive_arm_is_recorded_untestable_for_confirm_never_read():
    got = V4.history_verdict(_oof(400, keep_share=0.5, net_kept=0.25, net_dropped=-0.25), CFG, live_cost_r=0.08,
                             boot=400)
    assert got["confirm"].startswith("UNTESTABLE") and V4.AMENDMENT in got["confirm"]


# ---------------------------------------------------------------------------------------------- Phase A registration
def _db(tmp_path: Path) -> Any:
    from goldbot.engine import exploration
    return exploration.ledger_db(str(tmp_path))


def _oracle(rows_sha: str = "r" * 64, rows_fv: str = "f-rows", **kw: Any) -> dict[str, Any]:
    """The shared oracle contract (F2 on #542)."""
    tf_ok = {"pass": True, "n": 2000, "max_abs_diff": 0.0, "mask_differs": 0}
    return {"rows_sha256": rows_sha, "rows_feature_version": rows_fv, "feature_version": V4.serving_feature_version(),
            "timeframes": {tf: dict(tf_ok) for tf in ("1m", "5m", "15m")}} | kw


def _register(tmp_path: Path, v0: V4.V0, **kw: Any) -> str:
    args: dict[str, Any] = {"broker": "icm", "arm": "Z9D", "v0": v0, "sha": "a" * 64, "feature_version": "f-x",
                            "verdict": "NULL", "parity_pass": True, "oracle": _oracle(), "rows_sha": "r" * 64, "rows_feature_version": "f-rows",
                            "activation": pd.Timestamp("2026-12-01", tz=UTC), "detail": {}} | kw
    return V4.register_v0(_db(tmp_path), **args)


def test_a_registered_v0_is_a_shadow_sr_v4_row_the_scorer_serves_and_never_gates(tmp_path, z9d):
    from goldbot.engine import shadow_scoring
    v = _register(tmp_path, V4.fit_v0(z9d, "Z9D", TWO, CFG, DC))
    got, problems = shadow_scoring.load_models(_db(tmp_path), "icm")
    assert problems == [] and [m.model_version for m in got["Z9D"]] == [v] and V4.registered(_db(tmp_path), v)
    m = got["Z9D"][0]
    assert m.spec_version == "sr-v4" and m.status == "shadow" and m.cutoff_ns == int(V4.SEAL.value)
    assert not shadow_scoring.may_gate(m.spec_version, m.oos_edge) and shadow_scoring.gating_models((m,)) == ()


@pytest.mark.parametrize("verdict, parity", [("HARMFUL", True), ("NULL", False)])
def test_a_harmful_arm_or_one_failing_parity_at_the_broker_is_never_registered(tmp_path, z9d, verdict, parity):
    with pytest.raises(V4.NotServed):
        _register(tmp_path, V4.fit_v0(z9d, "Z9D", TWO, CFG, DC), verdict=verdict, parity_pass=parity)


@pytest.mark.parametrize("oracle", [
    {}, _oracle(rows_sha="x" * 64), _oracle(rows_fv="f-other"), _oracle(feature_version="f-rows"),
    _oracle(timeframes={"1m": {"pass": True}, "5m": {"pass": False}}), _oracle(timeframes={"1m": {"pass": True}}),
    {k: v for k, v in _oracle().items() if k != "timeframes"} | {"5m": {"pass": True}},   # the old flat layout
])
def test_register_refuses_without_an_oracle_record_for_these_rows_and_this_feature_version(tmp_path, z9d, oracle):
    with pytest.raises(V4.NotServed):
        _register(tmp_path, V4.fit_v0(z9d, "Z9D", TWO, CFG, DC), oracle=oracle)
    assert not V4.registered(_db(tmp_path), V4.model_version_of("icm", "Z9D", "a" * 64))


def test_check_oracle_accepts_the_shared_contract_fixture():
    for tf in ("1m", "5m", "15m"):
        V4.check_oracle(_oracle(), rows_sha="r" * 64, rows_feature_version="f-rows", tf=tf)


def test_check_oracle_accepts_the_committed_record():
    """F2 on #542: the committed docs/research/history-replay/oracle-2026-11-29.json, once #542's rebuild writes the
    shared contract, is accepted for its own rows at every timeframe it records."""
    rec = json.loads((ROOT / "docs" / "research" / "history-replay" / "oracle-2026-11-29.json").read_text())
    if "rows_feature_version" not in rec or rec.get("feature_version") != V4.serving_feature_version():
        pytest.skip("the committed oracle record predates the shared contract (#542 rebuild pending)")
    for tf in rec["timeframes"]:
        V4.check_oracle(rec, rows_sha=rec["rows_sha256"], rows_feature_version=rec["rows_feature_version"], tf=tf)


def test_a_v0_is_registered_under_the_feature_version_the_engine_stamps_on_its_vectors():
    from goldbot.research import feature_snapshots as fs
    from tests.research.test_history_rows import minutes
    m = minutes("2013-03-04", 20)
    snap = fs.decision_features(m, "15m", pd.Timestamp("2013-03-21 12:00", tz=UTC))
    assert snap is not None and V4.serving_feature_version() == snap.feature_version


def test_drift_reads_an_sr_v4_model_against_its_live_era_not_a_silent_empty_reference(tmp_path, z9d, monkeypatch):
    """Code review LOW 1 on #555: no candidate on the host precedes an sr-v4 cutoff (2018), so the reference is the
    model's first LIVE_REF_DAYS of live candidates; with too few, `reference` is "none" and the note says so."""
    from goldbot.config import load_settings
    from goldbot.research import drift
    _register(tmp_path, V4.fit_v0(z9d, "Z9D", TWO, CFG, DC))
    act = pd.Timestamp("2026-12-01", tz=UTC)
    rng = np.random.default_rng(4)
    ns = (act + pd.to_timedelta(rng.uniform(0, 60, 400), unit="D")).as_unit("ns")
    live = pd.DataFrame({"decision_ns": np.asarray(epoch_ns(pd.DatetimeIndex(ns))), "side": 1.0,
                         **{c: rng.normal(size=400) for c in sr.FEATURES}})
    monkeypatch.setattr(drift, "_sr_rows", lambda *a, **k: live)
    s = load_settings().drift
    with _db(tmp_path).connection() as con:
        got = next(iter(drift.self_retrain_drift(con, s).values()))
    assert got["reference"] == "live_era" and got["n_ref"] > 0 and got["n_live"] > 0 and got["psi"]
    assert "first 28 days after activation" in got["notes"][0]
    monkeypatch.setattr(drift, "_sr_rows", lambda *a, **k: live.iloc[:5])
    with _db(tmp_path).connection() as con:
        thin = next(iter(drift.self_retrain_drift(con, s).values()))
    assert thin["reference"] == "none" and any("PSI not computed" in n for n in thin["notes"])


def _script() -> Any:
    import importlib.util
    spec = importlib.util.spec_from_file_location("sr_v4_train", ROOT / "scripts" / "research" / "sr_v4_train.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_fit_then_register_end_to_end_through_the_loader_writes_no_label_and_serves_a_shadow_row(tmp_path, monkeypatch,
                                                                                                capsys):
    """The driver on a synthetic store shaped like PR #542's (rows_native + manifest + parity.json): the loader, the
    order, tiers, decision quotes from the bars, the pinned live costs, the leak suite with its shift frames, the fit
    and its outputs; then Phase A registration at both brokers, twice (the rerun skips what is registered)."""
    from goldbot.engine import exploration, shadow_scoring
    from goldbot.research import windows as W
    rows = synth(start="2010-01-04", end="2017-12-15", per_day=1).drop(columns=["spread_dec_usd", "price_dec"])
    assert HR.COST_MODEL_VERSION == BUILD                    # the #542 build stamps it
    d = tmp_path / "rows"
    HR.write_rows(rows.rename(columns={"arm_id": "arm"}), d, name="rows_native",
                  meta={"cost_model": f"{BUILD}:t", "feature_version": "f-rows", "cost_priors": PRIORS,
                        "s_ref": DC.s_ref, "s_ref_sha256": DC.s_ref_sha256, "l_ref": DC.l_ref,
                        "l_ref_sha256": DC.l_ref_sha256})
    (d / "parity.json").write_text(json.dumps(parity_report() | {"feature_version": "f-rows"}))
    sha = json.loads((d / "rows_native.json").read_text())["sha256"]
    live = synth(start="2013-03-04", end="2013-03-29")
    live["decision_utc"] = pd.date_range("2026-10-02 10:00", periods=len(live), freq="30min", tz=UTC)
    ns = V4.night_share_of(V4.v0_rows(rows), DC)
    (tmp_path / "live.json").write_text(json.dumps(V4.live_costs_record({"Z9D": live}, night_share={"Z9D": ns},
                                                                        slip_ub95_usd={"Z9D": 0.2}, dc=DC)))
    live_sha = HR._sha256(tmp_path / "live.json")
    months = pd.period_range("2009-09", "2017-12", freq="M").astype(str)
    pd.DataFrame({"key": "XAUUSD", "month": months, "tier": "A"}).to_csv(tmp_path / "tiers.csv", index=False)
    ts = pd.DatetimeIndex(rows["decision_utc"]).floor("min") - pd.Timedelta(minutes=1)   # one quote per decision
    bars = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1), "bid_close": 1300.0,
                         "ask_close": 1300.3})
    monkeypatch.setattr(W, "read_window_bars", lambda *a, **k: bars)
    reg = tmp_path / "registry.jsonl"
    reg.write_text("\n".join(json.dumps(r) for r in registry_rows(("Z9D",))))
    (tmp_path / "volmatch.json").write_text(json.dumps({"arms": {a: {"pass": True} for a in HR.CARD_C}}))
    mod = _script()
    monkeypatch.setattr(mod, "shift_frames", lambda minutes, r, tf, n, seed: _shift_frames(r))
    out = tmp_path / "fit"
    fit_args = ["fit", "--k-booked", "7000", "--registry", str(reg), "--rows-dir", str(d), "--bars", str(tmp_path),
                "--tiers", str(tmp_path / "tiers.csv"), "--arms", "Z9D", "--out", str(out), "--expected-sha", sha,
                "--live-costs", str(tmp_path / "live.json"), "--live-costs-sha", live_sha,
                "--volmatch", str(tmp_path / "volmatch.json")]
    mod.main(fit_args)
    rec = json.loads((out / "Z9D.json").read_text())
    assert rec["order"] == ["side", "tsmom_score", "dist_vwap48_atr", "rv_ratio", "er_30", "bb_z_20"]
    assert rec["leak_suite"]["pass"] and rec["k_row"]["trial"] == 7000 and rec["tiers"]["dropped"] == 0
    assert rec["unquoted_dropped"] == 0 and rec["rows_sha256"] == sha
    assert rec["verdict"]["live_cost_r"] > 0 and "delta_live_ub" in rec["verdict"]
    assert set(pd.read_parquet(out / "Z9D.oof.parquet").columns) == {"candidate_id", "year", "session_day", "g_hat",
                                                                      "cost_x", "keep"}
    for i, bad in ((fit_args.index("--expected-sha") + 1, "0" * 64), (fit_args.index("--live-costs-sha") + 1, "0" * 64)):
        with pytest.raises(V4.RowsRefused):                                  # another pinned sha: refused
            mod.main([*fit_args[:i], bad, *fit_args[i + 1:]])
    (tmp_path / "oracle.json").write_text(json.dumps(_oracle(rows_sha=sha)))
    reg_args = ["register", "--fit-dir", str(out), "--state-dir", str(tmp_path / "state"), "--activation",
                "2026-12-01", "--oracle", str(tmp_path / "oracle.json")]
    mod.main(reg_args)
    mod.main(reg_args)                                                       # a rerun skips, never aborts
    assert capsys.readouterr().out.count("already registered, skipped") == 2
    for broker in HR.PARITY_BROKERS:
        got, problems = shadow_scoring.load_models(exploration.ledger_db(str(tmp_path / "state")), broker)
        assert problems == [] and got["Z9D"][0].spec_version == "sr-v4"
        assert got["Z9D"][0].feature_versions == (V4.serving_feature_version(),)


def _minutes_with_breaks(start: str, days: float) -> pd.DataFrame:
    """Weekday 1m bid/ask bars with the 21:00-22:00 UTC daily break and the weekend (Friday 21:00 to Sunday 22:00)
    left out, visible at their close."""
    from tests.research.test_history_rows import minutes
    m = minutes(start, days)
    return m[pd.DatetimeIndex(m["ts_utc"]).hour != 21].reset_index(drop=True)


@pytest.mark.parametrize("tf, after_break, after_weekend", [
    ("1m", "2013-03-13 22:01", "2013-03-17 22:01"), ("5m", "2013-03-13 22:05", "2013-03-17 22:05")])
def test_the_plus_one_bar_frame_skips_the_daily_break_and_the_weekend_through_the_real_shift_frames(tf, after_break,
                                                                                                    after_weekend):
    """Code re-check MEDIUM on #555: a 21:00 decision (the last bar before the daily break, and Friday's close) shifts to
    the first bar after the gap, so its +1 features postdate the decision; decision + one bar would land inside the gap
    where no newer bar exists. A frame that does not postdate the decision still fails."""
    m = _minutes_with_breaks("2013-02-25", 25)
    dec = pd.DatetimeIndex(["2013-03-13 21:00", "2013-03-15 21:00", "2013-03-14 14:00"], tz=UTC)
    rows = pd.DataFrame({"candidate_id": ["wed", "fri", "mid"], "decision_utc": dec})
    plus, minus = _script().shift_frames(m, rows, tf, n=10, seed=1)
    avail = plus.set_index("candidate_id")["available_utc_max"]
    assert pd.Timestamp(avail["wed"]) == pd.Timestamp(after_break, tz=UTC)
    assert pd.Timestamp(avail["fri"]) == pd.Timestamp(after_weekend, tz=UTC)
    assert pd.Timestamp(avail["mid"]) == dec[2] + pd.Timedelta(tf)
    assert V4.features_postdate(plus, rows) and plus[list(sr.FEATURES[:5])].notna().any().any()
    before = minus.set_index("candidate_id")["available_utc_max"]
    assert all(pd.Timestamp(before[c]) < d for c, d in zip(rows["candidate_id"], dec, strict=True))
    # the old rule (decision + one bar) lands in the gap: no newer bar, the frame would fail the arm
    naive = HR.engine_rows(m, tf, pd.DatetimeIndex([dec[0] + pd.Timedelta(tf)]))
    assert pd.Timestamp(naive["available_utc_max"].iloc[0]) == dec[0]
    stale = plus.assign(available_utc_max=plus["available_utc_max"].where(plus["candidate_id"] != "wed", dec[0]))
    assert not V4.features_postdate(stale, rows)


def test_the_trainer_reads_its_rows_through_the_history_rows_loader():
    src = (ROOT / "scripts" / "research" / "sr_v4_train.py").read_text()
    assert "load_history_rows(" in src and 'expected_sha={"rows_native": a.expected_sha}' in src
    assert epoch_ns(pd.DatetimeIndex([V4.SEAL]))[0] == int(HR.SEAL.value) and V4.LEARN_FROM == HR.LEARN_FROM
