"""box-learn-v1 Stage B (docs/research/prereg-2026-12-15-box-learn-v1.md, frozen 4e7a3261, errata to 767aabfe;
sections B1-B5, B6 entry, B7, 9, 10): fold purge, the 40 cap, stability selection, the decision mask, C_rand, the
seed gate before any OOF outcome, the verdict order, the leak legs and the read-once refusals. Synthetic data only."""
from __future__ import annotations

import dataclasses
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.research import box_learn_features as BF
from goldbot.research import box_learn_labels as BL
from goldbot.research import box_learn_model as BM
from goldbot.research import windows as WN

SMALL = BM.ModelSpec(stab_draws=4, stab_rounds=20, lgb_rounds=40, lgb_min_leaf=20, seeds=(0, 1), nn_max_epochs=4,
                     nn_patience=2, boot=200, n_min=10, year_min=5, rand_draws=20, kept_min=5, h_rows=40,
                     rule_min_folds=1, rule_min_seeds=1)
YEARS = (2003, 2004, 2005, 2010, 2011, 2012, 2013, 2014, 2015, 2016, 2017)


def synth(n: int = 60, *, tfs: tuple[str, ...] = ("15m", "4h"), seed: int = 0, signal: float = 0.0,
          years: tuple[int, ...] = YEARS) -> tuple[BM.Inputs, BM.Outcomes]:
    """n events per (tf, year): POOL features N(0, 1), a random decision mask, labels in ATR_T with an optional signal
    carried by the first pool column on the X_2R templates."""
    rng = np.random.default_rng(seed)
    rows = []
    for tf in tfs:
        for y in (y for y in years if y >= 2010 or tf in BM.LEARN_OLD_TFS):
            days = rng.integers(0, 360, n)
            for d in days:
                dec = pd.Timestamp(f"{y}-01-03", tz="UTC") + pd.Timedelta(days=int(d), hours=int(rng.integers(0, 20)))
                rows.append({"tf": tf, "decision_utc": dec, "side": int(rng.choice([-1, 1]))})
    ev = pd.DataFrame(rows)
    ev["event_id"] = [f"e{i}" for i in range(len(ev))]
    ev["horizon_end_utc"] = ev["decision_utc"] + pd.Timedelta(days=2)
    e = len(ev)
    x = pd.DataFrame(rng.normal(size=(e, len(BF.POOL))), columns=list(BF.POOL))
    mask = rng.random((e, BM.N_TPL)) < 0.6
    atr = rng.normal(-0.05, 1.0, (e, BM.N_TPL))
    sig = x[BF.POOL[0]].to_numpy()
    x2r = np.array([t[2] == "X_2R" for t in BM.TEMPLATES])
    atr[:, x2r] += signal * sig[:, None]
    filled = rng.random((e, BM.N_TPL)) < 0.9
    atr = np.where(filled, atr, 0.0)
    out = BM.Outcomes(atr=atr, r=np.clip(atr * 2, -10, 10), usd=atr * 10, stress_atr=atr - 0.02,
                      stress_r=np.clip(atr * 2 - 0.04, -10, 10), cost_r=np.full((e, BM.N_TPL), 0.1), filled=filled,
                      fill_y=rng.random((e, 2)) < 0.8, fill_known=np.ones((e, 2), bool),
                      aux=np.abs(rng.normal(size=(e, 6))), aux_known=np.ones((e, 6), bool))
    return BM.Inputs(events=BM.event_table(ev), X=x, mask=mask), out


# ------------------------------------------------------------------------------------------------ folds
def test_fold_purge_learn_old_kept_and_embargo_5_days() -> None:
    dec = pd.to_datetime(["2004-06-01", "2013-12-10", "2013-12-20", "2013-12-26", "2014-03-01", "2015-02-01"],
                         utc=True)
    end = pd.to_datetime(["2004-06-03", "2013-12-20", "2013-12-28", "2013-12-26T12:00", "2014-03-03",
                          "2015-02-03"], utc=True, format="ISO8601")
    ev = pd.DataFrame({"tf": "4h", "decision_utc": dec, "horizon_end_utc": end})
    got = BM.train_mask(ev, 2014, BM.FROZEN)
    # learn_old kept; horizon end on/after 2013-12-27 (fold start - 5 days) purged; the fold year and later never
    assert got.tolist() == [True, True, False, True, False, False]
    # 1d: 14 days, so a horizon ending 2013-12-20 (11 days before the fold) is purged too
    assert BM.train_mask(ev.assign(tf="1d"), 2014, BM.FROZEN).tolist() == [True, False, False, False, False, False]


def test_v2_folds_and_learn_old_for_4h_and_1d_only() -> None:
    assert BM.FROZEN.oof_years == (2012, 2013, 2014, 2015, 2016, 2017)
    ev = BM.event_table(pd.DataFrame({"event_id": ["a"], "tf": ["4h"], "side": [1],
                                      "decision_utc": pd.to_datetime(["2004-03-01"], utc=True),
                                      "horizon_end_utc": pd.to_datetime(["2004-03-05"], utc=True)}))
    BM.assert_fit_windows(ev)
    BM.assert_fit_windows(ev.assign(tf="1d"))
    for tf in ("15m", "1h"):
        with pytest.raises(BM.WindowRefused):
            BM.assert_fit_windows(ev.assign(tf=tf))


# ------------------------------------------------------------------------------------------------ loss weights (v2)
def test_cell_weights_equal_total_per_tf_and_half_for_synthetic() -> None:
    tf = np.array(["15m"] * 90 + ["4h"] * 10 + ["4h"] * 30)
    year = np.array([2010] * 45 + [2011] * 45 + [2010] * 4 + [2011] * 6 + [2010] * 20 + [2011] * 10)
    real = np.arange(130) < 100
    n = np.random.default_rng(0).integers(1, 180, 130)
    w = BM.cell_weights(tf, year, real, n, BM.FROZEN)
    tot = {t: (w * n)[tf == t].sum() for t in ("15m", "4h")}
    assert tot["15m"] == pytest.approx(tot["4h"])
    assert (w * n).sum() == pytest.approx(n.sum())                       # mean 1 over the cells
    assert np.ptp(w[(tf == "4h") & real]) == pytest.approx(0.0)          # real cells equal within a T
    for y in (2010, 2011):
        k = (tf == "4h") & (year == y)
        assert (w * n)[k & ~real].sum() == pytest.approx(0.5 * (w * n)[k & real].sum())
        assert np.ptp(w[k & ~real]) == pytest.approx(0.0)
    # synthetic rows of a year without a real row carry nothing
    w = BM.cell_weights(tf, np.where(real, 2010, 2012), real, n, BM.FROZEN)
    assert (w[~real] == 0).all()


def _with_synthetic(inputs: BM.Inputs, out: BM.Outcomes, noise: float = 0.01) -> tuple[BM.Inputs, BM.Outcomes]:
    """Every 4h row once more as a synthetic row, two hours later."""
    src = np.flatnonzero((inputs.events["tf"] == "4h").to_numpy())
    ev = inputs.events.iloc[src].copy()
    ev["event_id"] = "s-" + ev["event_id"]
    ev["synthetic"] = True
    for c in ("decision_utc", "horizon_end_utc"):
        ev[c] += pd.Timedelta(hours=2)
    x = inputs.X.iloc[src] + noise
    syn = BM.Inputs(events=BM.event_table(ev), X=x.reset_index(drop=True), mask=inputs.mask[src])
    return BM.concat([(inputs, out), (syn, out.with_rows(src))])


@pytest.mark.parametrize("learner", ["lightgbm", "nn"])
def test_synthetic_rows_enter_the_fit_and_nothing_else(learner: str) -> None:
    if learner == "nn":
        pytest.importorskip("torch")
    inputs, out = synth(30, signal=1.0)
    both, out_b = _with_synthetic(inputs, out)
    kw: dict[str, Any] = {"years": (2016,), "keep_train": True, "threads": 2}
    a = BM.walk_forward(inputs, out, SMALL, learner, **kw)
    b = BM.walk_forward(both, out_b, SMALL, learner, **kw)
    assert a.selected == b.selected                                      # selection saw the same real rows
    ids = both.events["event_id"].to_numpy()[b.frame["idx"].to_numpy(int)]
    assert not both.events["synthetic"].to_numpy()[b.frame["idx"].to_numpy(int)].any()
    assert set(ids) == set(inputs.events["event_id"].to_numpy()[a.frame["idx"].to_numpy(int)])
    fa = a.frame.assign(id=inputs.events["event_id"].to_numpy()[a.frame["idx"].to_numpy(int)]).set_index("id")
    fb = b.frame.assign(id=ids).set_index("id").loc[fa.index]
    assert (fa["cbest"] == fb["cbest"]).all() and np.allclose(fa["covered"], fb["covered"])
    assert not np.allclose(fa["best"].fillna(0), fb["best"].fillna(0))   # but the fit moved
    for tr, _, _ in b.train_choices.values():
        assert not both.events["synthetic"].to_numpy()[tr].any()
    # a synthetic row is purged by its own horizon
    late = both.events["synthetic"].to_numpy() & (both.events["horizon_end_utc"] >= pd.Timestamp("2015-12-27", tz="UTC"))
    assert not (BM.train_mask(both.events, 2016, SMALL) & late).any()


def test_selection_refuses_synthetic_rows() -> None:
    both, out = _with_synthetic(*synth(20))
    with pytest.raises(ValueError, match="real rows only"):
        BM.stability_select(both, out.take(np.arange(out.n)), SMALL, seed=1)


def test_fit_windows_refuse_test_old_and_confirm() -> None:
    ev = BM.event_table(pd.DataFrame({"event_id": ["a"], "tf": ["4h"], "side": [1],
                                      "decision_utc": pd.to_datetime(["2007-03-01"], utc=True),
                                      "horizon_end_utc": pd.to_datetime(["2007-03-05"], utc=True)}))
    with pytest.raises(BM.WindowRefused):
        BM.assert_fit_windows(ev)
    ev2 = ev.assign(decision_utc=pd.to_datetime(["2017-12-30"], utc=True),
                    horizon_end_utc=pd.to_datetime(["2018-01-03"], utc=True))
    with pytest.raises(BM.WindowRefused):
        BM.assert_fit_windows(ev2)


# ------------------------------------------------------------------------------------------------ inputs <= 40
def test_feature_cap_40() -> None:
    names = list(BF.POOL[:37])
    assert BM.model_inputs(names, "nn") == (*names, "side", "tf")
    assert len(BM.model_inputs(names, "lightgbm")) == 40
    with pytest.raises(ValueError):
        BM.model_inputs(list(BF.POOL[:38]), "lightgbm")
    with pytest.raises(ValueError):
        BM.model_inputs([*BF.POOL[:36], "not_a_pool_column"], "nn")


def test_stability_selection_at_most_37_and_drops_the_correlated_twin() -> None:
    inputs, out = synth(40, tfs=("4h",), signal=1.0)
    a, b = BF.POOL[0], BF.POOL[1]
    x = inputs.X.copy()
    x[b] = x[a] * 1.0001 + 1e-6 * np.arange(len(x))
    inputs = dataclasses.replace(inputs, X=x)
    tr = np.flatnonzero(BM.train_mask(inputs.events, 2014, SMALL))
    sel = BM.stability_select(inputs.take(tr), out.take(tr), SMALL, seed=1)
    assert len(sel.names) <= 37
    assert not (a in sel.names and b in sel.names)
    assert set(sel.names) <= set(BF.POOL)


# ------------------------------------------------------------------------------------------------ decision mask
def _cand(**kw: Any) -> dict[str, Any]:
    row = {"event_id": "e1", "tf": "15m", "decision_utc": pd.Timestamp("2012-03-05 10:00", tz="UTC"), "side": 1,
           "level": 100.0, "box_top": 100.0, "box_bottom": 98.0, "box_height": 2.0, "broken_k": 0,
           "box_tops": [100.0, 106.0], "box_bots": [98.0, 104.0], "close": 101.0, "atr_t": 1.0, "d_t_dist": 3.0,
           "htf_tops": [110.0], "htf_bots": [108.0], "swing_lo": [99.0, 97.0], "swing_hi": [103.0],
           "kz_price": [99.5, 105.0], "kz_lo": [99.4, 104.9], "kz_hi": [99.6, 105.1],
           "kz_strength_pct": [50.0, 85.0], "kz_role": [-1, 1]}
    row.update(kw)
    return row


def test_decision_mask_rules() -> None:
    spec = BL.LabelSpec(gbpusd=1.25, gbpusd_source="test")
    m = BM.decision_mask(pd.DataFrame([_cand()]), spec, SMALL)[0]

    def ok(e: str, s: str, x: str) -> bool:
        return bool(m[BM.TEMPLATES.index((e, s, x))])
    assert ok("E1m", "S_D", "X_2R")
    assert ok("E1m", "S_atr3", "X_2R")                            # S_atr3 = 3 ATR = D_T: allowed at <= D_T
    assert ok("E1m", "S_atr1", "X_next")                          # room (104-100)/1 = 4 R >= 1
    # X_next needs >= 1 R of room: next edge 101.2 is 1.2 R at S_atr1, 0.6 R at S_atr2
    near = BM.decision_mask(pd.DataFrame([_cand(box_tops=[100.0, 101.5], box_bots=[98.0, 101.2])]), spec, SMALL)[0]
    assert near[BM.TEMPLATES.index(("E1m", "S_atr1", "X_next"))]
    assert not near[BM.TEMPLATES.index(("E1m", "S_atr2", "X_next"))]
    # a D_T tighter than the stop: infeasible for serving (section B2)
    m2 = BM.decision_mask(pd.DataFrame([_cand(d_t_dist=0.5)]), spec, SMALL)[0]
    assert not m2[BM.TEMPLATES.index(("E1m", "S_atr1", "X_2R"))]
    # EK farther than 2 ATR from the close: EKm infeasible everywhere
    m3 = BM.decision_mask(pd.DataFrame([_cand(kz_price=[95.0, 105.0], kz_lo=[94.9, 104.9], kz_hi=[95.1, 105.1])]),
                          spec, SMALL)[0]
    assert not m3[[i for i, t in enumerate(BM.TEMPLATES) if t[0] == "EKm"]].any()
    # decision-time cost above 0.25 R: a tiny stop is infeasible
    m4 = BM.decision_mask(pd.DataFrame([_cand(atr_t=0.001, d_t_dist=0.003)]), spec, SMALL)[0]
    assert not m4[BM.TEMPLATES.index(("E1m", "S_atr1", "X_2R"))]
    # zero-height box: S_box and S_bh infeasible (errata 5)
    m5 = BM.decision_mask(pd.DataFrame([_cand(box_height=0.0, box_bottom=100.0)]), spec, SMALL)[0]
    assert not m5[[i for i, t in enumerate(BM.TEMPLATES) if t[1] in ("S_box", "S_bh1", "S_bh1.5")]].any()


# ------------------------------------------------------------------------------------------------ C_rand
def test_c_rand_draws_from_the_models_own_chosen_distribution_per_t_year() -> None:
    rng = np.random.default_rng(3)
    n = 4000
    frame = pd.DataFrame({"tf": np.where(np.arange(n) < n // 2, "15m", "4h"), "year": 2015,
                          "tpl": rng.choice([3, 7, 11], n, p=[0.5, 0.3, 0.2]), "kept": rng.random(n) < 0.3})
    frame.loc[frame["tf"] == "4h", "kept"] = rng.random(n // 2) < 0.7
    mask = np.ones((n, BM.N_TPL), bool)
    mask[:10, 7] = False
    take, tpl = BM.c_rand_draw(frame, mask, np.random.default_rng(0))
    for tf, q in (("15m", frame.loc[frame.tf == "15m", "kept"].mean()), ("4h", frame.loc[frame.tf == "4h", "kept"].mean())):
        sel = (frame["tf"] == tf).to_numpy()
        assert abs(take[sel].mean() - q) < 0.05
    kept_tpls = frame.loc[frame["kept"], "tpl"].value_counts(normalize=True)
    drawn = pd.Series(tpl[take]).value_counts(normalize=True)
    for t in (3, 7, 11):
        assert abs(drawn.get(t, 0.0) - kept_tpls.get(t, 0.0)) < 0.05
    assert set(np.unique(tpl[take])) <= {3, 7, 11}
    assert not (take[:10] & (tpl[:10] == 7)).any()               # never an infeasible template


# ------------------------------------------------------------------------------------------------ the gate
def _stats(**kw: Any) -> BM.CellStats:
    base: dict[str, Any] = dict(learner="lightgbm", tf="15m", n=5000, rows_per_year={"2014": 1200, "2015": 1200,
                                "2016": 1300, "2017": 1300}, coverage=0.95, keep_share=0.3, filled_kept_n=1200,
                                kept_atr=0.1, lo_kept_atr=0.02, ub_kept_atr=0.2, kept_r=0.12, lo_kept_r=0.03,
                                d_best=0.02, lo_d_best=0.01, d_rand=0.03, lo_d_rand=0.01, d_perm=0.02, lo_d_perm=0.005,
                                years_pos=4, stress_atr=0.05, nn_minus_gbm=None, seed_ok=True)
    base.update(kw)
    return BM.CellStats(**base)


def test_gate_order() -> None:
    assert BM.verdict(_stats()).verdict == "PASS"
    # NOT_READY first: too few candidates beats a HARMFUL bound
    assert BM.verdict(_stats(n=100, ub_kept_atr=-0.1)).verdict == "NOT_READY"
    assert BM.verdict(_stats(rows_per_year={"2014": 59, "2015": 2000, "2016": 2000, "2017": 2000})).verdict == "NOT_READY"
    assert BM.verdict(_stats(coverage=0.79)).verdict == "NOT_READY"
    assert BM.verdict(_stats(learner="nn", seed_ok=False, nn_minus_gbm=0.0)).verdict == "NOT_READY"
    # HARMFUL before ABSTAIN and PASS
    assert BM.verdict(_stats(ub_kept_atr=-0.01, lo_kept_atr=-0.2, kept_atr=-0.1)).verdict == "HARMFUL"
    assert BM.verdict(_stats(keep_share=0.04, ub_kept_atr=-0.01)).verdict == "ABSTAIN"
    assert BM.verdict(_stats(keep_share=0.04)).verdict == "ABSTAIN"
    # PASS needs every condition
    for bad in (dict(lo_kept_r=-0.01), dict(lo_kept_atr=-0.01), dict(lo_d_best=-0.01), dict(lo_d_rand=-0.01),
                dict(lo_d_perm=-0.01), dict(filled_kept_n=149), dict(years_pos=2), dict(stress_atr=-0.01)):
        assert BM.verdict(_stats(**bad)).verdict == "NULL", bad
    nn = _stats(learner="nn", nn_minus_gbm=-0.021)
    assert BM.verdict(nn).verdict == "NULL"
    assert BM.verdict(_stats(learner="nn", nn_minus_gbm=-0.02)).verdict == "PASS"
    # the NN fails only P5 and LightGBM passes P1-P4: LightGBM wins the cell
    assert BM.winner(BM.verdict(nn), BM.verdict(_stats())) == "lightgbm"
    assert BM.winner(BM.verdict(_stats(learner="nn", nn_minus_gbm=0.0)), BM.verdict(_stats())) == "nn"


def test_bounds_take_the_wider_of_iso_week_and_day() -> None:
    rng = np.random.default_rng(0)
    days = pd.date_range("2014-01-01", periods=400, freq="D", tz="UTC")
    d = np.repeat(days, 3)
    v = rng.normal(0.1, 1.0, len(d))
    weeks = BM.iso_week(pd.DatetimeIndex(d))
    dd = np.asarray(pd.DatetimeIndex(d).strftime("%Y-%m-%d"))
    lo, ub = BM.cluster_bounds(v, weeks, dd, SMALL)
    lo_w, ub_w = BM.cluster_bound(v, weeks, SMALL.mean_block_weeks, SMALL)
    lo_d, ub_d = BM.cluster_bound(v, dd, SMALL.mean_block_days, SMALL)
    assert lo is not None and ub is not None and lo_w is not None and lo_d is not None
    assert ub_w is not None and ub_d is not None
    assert lo == min(lo_w, lo_d) and ub == max(ub_w, ub_d)


# ------------------------------------------------------------------------------------------------ seed gate first
def test_walk_forward_reads_no_oof_outcome_and_score_needs_the_seed_gate() -> None:
    inputs, out = synth(30)
    dec = BM.walk_forward(inputs, out, SMALL, "lightgbm", years=(2016, 2017))
    oof = dec.frame["idx"].to_numpy()
    # expanding folds: 2016's OOF rows train the 2017 fold; the last OOF year is never a training row
    last = dec.frame.loc[dec.frame["year"] == 2017, "idx"].to_numpy()
    assert len(last) and not out.touched[last].any()               # fits read training rows only
    assert set(dec.frame.columns).isdisjoint({"v_model", "net", "atr"})
    nn_like = dataclasses.replace(dec, learner="nn")
    with pytest.raises(BM.SeedGateFirst):
        BM.score(nn_like, inputs, out, SMALL, seed_read=None)
    other = BM.seed_gate(dataclasses.replace(nn_like, frame=nn_like.frame.iloc[:5]), SMALL)
    with pytest.raises(BM.SeedGateFirst):
        BM.score(nn_like, inputs, out, SMALL, seed_read=other)
    assert not out.touched[last].any()
    sg = BM.seed_gate(nn_like, SMALL)                              # one seed: UNSTABLE, label-free
    assert not any(sg.passed.values())
    cells = BM.score(nn_like, inputs, out, SMALL, seed_read=sg)
    assert all(c.verdict == "NOT_READY" for c in cells.values())
    assert not out.touched[last].any()                             # an UNSTABLE NN never reads its OOF outcomes
    cells = BM.score(dec, inputs, out, SMALL, seed_read=None)       # LightGBM has no seed gate
    assert out.touched[oof].all()
    assert set(cells) == {"15m", "4h"}


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="torch (extra dl) not installed")
def test_nn_fit_deterministic_and_seed_gate_label_free() -> None:
    # never import torch here: the fits run in spawned workers (torch and LightGBM OpenMP cannot share a process)
    inputs, out = synth(25, tfs=("4h",))
    dec = BM.walk_forward(inputs, out, SMALL, "nn", years=(2017,))
    dec2 = BM.walk_forward(inputs, out, SMALL, "nn", years=(2017,))
    assert dec.sha() == dec2.sha()
    assert dec.seed_tpl.shape[1] == 2
    assert not out.touched[dec.frame["idx"].to_numpy()].any()      # one fold: its OOF rows never train
    sg = BM.seed_gate(dec, SMALL)
    assert set(sg.per_tf) == {"4h"}
    assert "torch" not in sys.modules
    assert len(BM.interaction_report(dec, inputs, SMALL, threads=2)["friedman_h"]) == 15
    assert not out.touched[dec.frame["idx"].to_numpy()].any()


# ------------------------------------------------------------------------------------------------ leak legs
def test_shuffle_leg_near_zero() -> None:
    inputs, out = synth(60, signal=0.8)
    leg = BM.shuffle_leg(inputs, out, SMALL, "lightgbm", years=(2015, 2016, 2017))
    assert leg["ok"], leg
    assert abs(leg["mean"]) <= SMALL.shuffle_se * leg["se"]


def test_planted_leak_caught() -> None:
    # 100 a T x year: at 60 equal weight per T (v2) misses it in half the seeds (z 1.8 on average, 2.8 unweighted); at
    # 100 both catch it in 8 of 8 seeds
    inputs, out = synth(100)
    leg = BM.planted_leg(inputs, out, SMALL, "lightgbm", years=(2015, 2016, 2017))
    assert leg["caught"], leg


def test_truncation_leg_bit_identical() -> None:
    inputs, out = synth(30)
    assert BM.truncation_leg(inputs, out, SMALL, "lightgbm", years=(2016,))


def test_fill_leg_catches_an_early_fill_and_a_mid_only_touch() -> None:
    spec = BL.LabelSpec(gbpusd=1.25, gbpusd_source="test")
    ts = pd.date_range("2012-03-05 10:00", periods=10, freq="1min", tz="UTC")
    rows = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1), "open": 101.0, "high": 101.1,
                         "low": 100.9, "close": 101.0})
    h = BL.half_spread(spec, 100.0, "london")
    rows.loc[3, "low"] = 100.0 - h - spec.tick - 1e-9                # ask through L by a tick: a real touch
    rows.loc[1, "low"] = 100.0 - 1e-9                                # mid reaches L, the ask does not
    cands = pd.DataFrame([{**_cand(), "decision_utc": pd.Timestamp("2012-03-05 10:00", tz="UTC")}])
    good = pd.DataFrame([{"event_id": "e1", "entry": "E1m", "status": "FILLED", "fill_row": 3, "level_px": 100.0}])
    assert BM.fill_leg(cands, good, rows, spec)["ok"]
    mid_only = good.assign(fill_row=1)
    assert not BM.fill_leg(cands, mid_only, rows, spec)["ok"]
    early = cands.assign(decision_utc=pd.Timestamp("2012-03-05 10:05", tz="UTC"))
    assert not BM.fill_leg(early, good, rows, spec)["ok"]


def test_prefix_leg() -> None:
    full = pd.DataFrame({"a": [1.0, 2.0, np.nan], "b": [0.5, 0.25, 1.0]}, index=["x", "y", "z"])
    assert BM.prefix_leg(full, lambda ids: full.loc[list(ids)])["ok"]
    bad = full.copy()
    bad.loc["y", "a"] = 2.0000001
    assert not BM.prefix_leg(full, lambda ids: bad.loc[list(ids)])["ok"]


# ------------------------------------------------------------------------------------------------ rules
def test_rules_depth_3_and_cap_40() -> None:
    inputs, out = synth(60, signal=1.0)
    dec = BM.walk_forward(inputs, out, SMALL, "lightgbm", years=(2016, 2017), keep_train=True)
    rules = BM.discover_rules(dec, inputs, out, SMALL)
    assert len(rules.rules) <= 40
    assert all(1 <= len(r.conditions) <= 3 for r in rules.rules)
    assert all(r.template in BM.TEMPLATES for r in rules.rules)


# ------------------------------------------------------------------------------------------------ K and read once
def _registry(cells: tuple[str, ...]) -> list[dict[str, Any]]:
    return [{"trial": 3474 + i, "status": "booked", "family": BM.FAMILY,
             "config": {"spec": BM.SPEC_ID, "cell": c, "card_sha256": BM.CARD_SHA256,
                        "pool": {"sha256": BM.POOL_SHA256}}} for i, c in enumerate(cells)]


def test_k_must_be_booked() -> None:
    with pytest.raises(BM.KNotBooked):
        BM.require_k_booked([], ("15m",))
    with pytest.raises(BM.KNotBooked):
        BM.require_k_booked(_registry(("nn/15m",)), ("15m",))           # LightGBM's cell is not booked
    assert len(BM.require_k_booked(_registry(("nn/15m", "lightgbm/15m")), ("15m",))) == 2


def test_history_read_refuses_without_a_booked_read(tmp_path: Path) -> None:
    inputs, out = synth(5, tfs=("4h",))
    ledger = tmp_path / "window_reads.jsonl"
    reg = _registry(("nn/4h", "lightgbm/4h", "rules"))
    key = BM.read_key(inputs, BM.FROZEN, family=BM.FAMILY_MODEL, window="learn", label_hash="x")
    with pytest.raises(BM.KNotBooked):
        BM.history_read(inputs, out, BM.FROZEN, registry_rows=[], ledger=ledger, booked_read=key, label_hash="x",
                        k_eff=7000, data_legs=BM.DataLegs(fill_ok=True, prefix_ok=True, upstream_ok=True))
    with pytest.raises(BM.SpecNotFrozen):
        BM.history_read(inputs, out, SMALL, registry_rows=reg, ledger=ledger, booked_read=key, label_hash="x",
                        k_eff=7000, data_legs=BM.DataLegs(fill_ok=True, prefix_ok=True, upstream_ok=True))
    with pytest.raises(WN.ReadNotBooked):
        BM.history_read(inputs, out, BM.FROZEN, registry_rows=reg, ledger=ledger, booked_read=key, label_hash="x",
                        k_eff=7000, data_legs=BM.DataLegs(fill_ok=True, prefix_ok=True, upstream_ok=True))
    assert not out.touched.any()
    WN.record_read_once(ledger, BM.FAMILY_MODEL, "learn", ref={"read_key": key})
    with pytest.raises(WN.AlreadyRead):
        WN.record_read_once(ledger, BM.FAMILY_MODEL, "learn", ref={"read_key": key})
    with pytest.raises(WN.ReadNotBooked):                              # the model key never opens the rules read
        WN.require_booked_read(ledger, BM.FAMILY_RULES, key)
    with pytest.raises(BM.LeakSuiteFailed):                            # data legs bind before any fit
        BM.history_read(inputs, out, BM.FROZEN, registry_rows=reg, ledger=ledger, booked_read=key, label_hash="x",
                        k_eff=7000, data_legs=BM.DataLegs(fill_ok=False, prefix_ok=True, upstream_ok=True))
    assert not out.touched.any()


def test_evaluator_read_refuses_unless_invoked_with_the_read_key(tmp_path: Path) -> None:
    ledger = tmp_path / "window_reads.jsonl"
    calls: list[int] = []

    def run() -> int:
        calls.append(1)
        return 1
    kw: dict[str, Any] = dict(family=BM.FAMILY_MODEL, expected_key="k1", ledger=ledger, learn_pass={"4h": "lightgbm"},
                              run=run)
    for bad in (dict(read_key=None), dict(read_key=""), dict(read_key="k2")):
        with pytest.raises(BM.EvaluatorRefused):
            BM.evaluator_read("test_old", **{**kw, **bad})
    with pytest.raises(BM.EvaluatorRefused):
        BM.evaluator_read("learn", read_key="k1", **kw)
    with pytest.raises(BM.EvaluatorRefused):
        BM.evaluator_read("test_old", read_key="k1", **{**kw, "learn_pass": {}})
    with pytest.raises(BM.EvaluatorRefused):
        BM.evaluator_read("test_old", read_key="k1", **{**kw, "family": "box_learn_v1/other"})
    assert not calls
    with pytest.raises(WN.ReadOutOfOrder):                       # no learn read / PASS in the ledger yet
        BM.evaluator_read("test_old", read_key="k1", **kw)
    WN.record_read_once(ledger, BM.FAMILY_MODEL, "learn", ref={"read_key": "learn-k"})
    WN.record_learn_pass(ledger, BM.FAMILY_MODEL, read_key="learn-k", cells={"4h": "lightgbm"})
    with pytest.raises(WN.ReadOutOfOrder):                       # the confirm veto comes first
        BM.evaluator_read("test_old", read_key="k1", **kw)
    assert BM.evaluator_read("confirm", read_key="k1", **kw) == 1
    assert BM.evaluator_read("test_old", read_key="k1", **kw) == 1
    with pytest.raises(WN.AlreadyRead):
        BM.evaluator_read("test_old", read_key="k1", **kw)
    assert calls == [1, 1]


def test_read_once_families_registered() -> None:
    for fam in (BM.FAMILY_MODEL, BM.FAMILY_RULES):
        assert WN.READ_ONCE_FAMILIES[fam] == frozenset({WN.Window.LEARN, WN.Window.TEST_OLD, WN.Window.CONFIRM})


def test_no_engine_or_order_path_imported() -> None:
    src = Path(BM.__file__).read_text() + Path(BM.__file__).with_name("box_learn_nn.py").read_text()
    imports = [ln for ln in src.splitlines() if ln.lstrip().startswith(("import ", "from "))]
    for bad in ("goldbot.engine", "goldbot.risk", "goldbot.ops", "MetaTrader5"):
        assert not any(bad in ln for ln in imports), bad


# ------------------------------------------------------------------------------------------------ quant rulings 2026-12-15
def test_ruling1_no_nan_share_filter_and_pooled_inputs() -> None:
    inputs, out = synth(60, tfs=("15m", "4h"), signal=1.5)
    x = inputs.X.copy()
    four = (inputs.events["tf"] == "4h").to_numpy()
    x.loc[four, BF.POOL[0]] = np.nan                          # the signal column: structurally NaN on 4h
    sparse = BF.POOL[1]
    x[sparse] = np.where(np.random.default_rng(1).random(len(x)) < 0.9, np.nan, x[sparse])   # 90 % NaN
    inputs = dataclasses.replace(inputs, X=x)
    tr = np.flatnonzero(BM.train_mask(inputs.events, 2014, SMALL))
    sel = BM.stability_select(inputs.take(tr), out.take(tr), SMALL, seed=1, threads=1)
    assert BF.POOL[0] in sel.names                              # selected on its 15m rows: no NaN-share drop
    # an all-NaN column is never dropped up front: it is ranked by frequency like every other
    x2 = inputs.X.copy()
    x2[BF.POOL[2]] = np.nan
    sel2 = BM.stability_select(dataclasses.replace(inputs, X=x2).take(tr), out.take(tr),
                               SMALL.model_copy(update={"n_select": 37}), seed=1, threads=1)
    assert BF.POOL[2] in sel2.ranked and len(sel2.ranked) == len(BF.POOL)
    # one pooled model over T, tf an input (section B1: 37 + side + tf)
    assert "tf" in BM.model_inputs(list(BF.POOL[:37]), "nn")


def test_ruling2_infeasible_template_never_selected_nor_scored() -> None:
    inputs, out = synth(40, tfs=("4h",))
    bad = [i for i, t in enumerate(BM.TEMPLATES) if t[1] in ("S_box", "S_bh1", "S_bh1.5")]
    zero = np.arange(len(inputs.mask)) % 2 == 0                # box height 0 on half the events
    mask = inputs.mask.copy()
    mask[np.ix_(zero, bad)] = False
    atr = out._a["atr"].copy()
    atr[np.ix_(zero, bad)] = 50.0                              # huge (unservable) labels where infeasible
    out2 = BM.Outcomes(**{**out._a, "atr": atr})
    inputs = dataclasses.replace(inputs, mask=mask)
    dec = BM.walk_forward(inputs, out2, SMALL, "lightgbm", years=(2016, 2017))
    fr = dec.frame
    rows = fr["idx"].to_numpy(int)
    chosen = fr["tpl"].to_numpy(int)
    assert not any(zero[r] and t in bad for r, t in zip(rows, chosen, strict=True))
    # C_best is the per-candidate policy value (section B5; quant pre-read fix 2): known values summed over the rows
    # where the template is feasible, divided by every row of the T (a fixed control that cannot trade scores 0)
    tr = np.flatnonzero(BM.train_mask(inputs.events, 2017, SMALL))
    v = BM._c_best_values(inputs.take(tr), out2.take(tr))
    j = bad[0]
    feas = mask[tr, j]
    assert np.isclose(v["4h"][j], np.where(feas, np.nan_to_num(atr[tr, j], nan=0.0), 0.0).sum() / len(tr))
    # the permutation control averages only the permuted decisions that exist for the row
    frame = pd.DataFrame({"tpl": [bad[0], BM.C_ALL], "kept": [True, True]})
    m = np.ones((2, BM.N_TPL), bool)
    m[1, bad[0]] = False
    o = out2.take(np.array([0, 1]))
    e_dec, _ = BM.perm_expectation(frame, o, m, np.array(["c", "c"]))
    assert np.isclose(e_dec[1], np.nan_to_num(o.atr[1, BM.C_ALL], nan=0.0))   # the infeasible decision left out


def test_ruling3_c5_mask_required_for_the_official_fit(tmp_path: Path) -> None:
    with pytest.raises(BM.C5Missing):
        BM.c5_failed(tmp_path / "c5-result.json", required=True)
    assert BM.c5_failed(tmp_path / "c5-result.json", required=False) == ()
    (tmp_path / "c5-result.json").write_text('{"failed": ["d1_ret_1", "not_a_column"]}')
    with pytest.raises(ValueError):
        BM.c5_failed(tmp_path / "c5-result.json", required=True)
    d = [c for c in BF.GROUPS["D"]][:2]
    (tmp_path / "c5-result.json").write_text(json.dumps({"failed": d}))
    assert BM.c5_failed(tmp_path / "c5-result.json", required=True) == tuple(d)
    allD = list(BF.GROUPS["D"])
    (tmp_path / "c5-result.json").write_text(json.dumps({"masked_D_columns": allD, "pool_sha256": BM.POOL_SHA256}))
    assert set(BM.c5_failed(tmp_path / "c5-result.json", required=True)) == set(allD)
    (tmp_path / "c5-result.json").write_text(json.dumps({"masked_D_columns": allD, "pool_sha256": "x"}))
    with pytest.raises(ValueError):
        BM.c5_failed(tmp_path / "c5-result.json", required=True)
    f = pd.DataFrame(np.ones((3, len(BF.POOL))), columns=list(BF.POOL))
    g = BM.apply_c5(f, d)
    assert g[d].isna().all().all() and g.drop(columns=d).notna().all().all()


# ------------------------------------------------------------------------------------------------ quant pre-read review
def test_fix1_c5_columns_never_selected() -> None:
    inputs, out = synth(60, tfs=("15m", "4h"))
    d = list(BF.GROUPS["D"])
    x = inputs.X.copy()
    sig = x[d[0]].to_numpy()
    atr = out._a["atr"].copy()
    atr += 2.0 * sig[:, None]                                   # a D column carries all the signal
    out = BM.Outcomes(**{**out._a, "atr": atr})
    # the D columns keep their values here: only the exclusion (not NaN) may keep them out
    inputs = BM.Inputs(events=inputs.events, X=x, mask=inputs.mask, excluded=tuple(d))
    tr = np.flatnonzero(BM.train_mask(inputs.events, 2015, SMALL))
    sel = BM.stability_select(inputs.take(tr), out.take(tr), SMALL, seed=1, threads=1)
    assert not set(sel.names) & set(d)
    assert not set(sel.ranked) & set(d)
    dec = BM.walk_forward(inputs, out, SMALL, "lightgbm", years=(2015,))
    assert not set(dec.selected[2015]) & set(d)


def test_fix2_c_best_sparse_template_cannot_win_by_noise() -> None:
    n = 200
    ev = BM.event_table(pd.DataFrame({"event_id": [f"e{i}" for i in range(n)], "tf": "1h", "side": 1,
                                      "decision_utc": pd.date_range("2011-01-03", periods=n, freq="D", tz="UTC"),
                                      "horizon_end_utc": pd.date_range("2011-01-04", periods=n, freq="D", tz="UTC")}))
    mask = np.zeros((n, BM.N_TPL), bool)
    atr = np.zeros((n, BM.N_TPL))
    mask[:, 10] = True
    atr[:, 10] = 0.1                                            # feasible everywhere, +0.1 each
    mask[:2, 20] = True
    atr[:2, 20] = 5.0                                           # feasible on two rows only, lucky
    atr[2:, 20] = np.nan
    z = np.zeros((n, BM.N_TPL), bool)
    out = BM.Outcomes(atr=atr, r=atr, usd=atr, stress_atr=atr, stress_r=atr, cost_r=atr, filled=mask,
                      fill_y=np.zeros((n, 2), bool), fill_known=z[:, :2], aux=np.zeros((n, 6)), aux_known=z[:, :6])
    inp = BM.Inputs(events=ev, X=pd.DataFrame(np.zeros((n, len(BF.POOL))), columns=list(BF.POOL)), mask=mask)
    assert BM._c_best(inp, out.take(np.arange(n)))["1h"] == 10


def test_fix3_shap_interactions_on_2000_training_rows() -> None:
    pytest.importorskip("shap")
    inputs, out = synth(40, signal=1.0)
    dec = BM.walk_forward(inputs, out, SMALL, "lightgbm", years=(2017,))
    rep = BM.interaction_report(dec, inputs, SMALL, threads=1)
    assert rep["shap_rows"] == min(SMALL.h_rows, int(BM.train_mask(inputs.events, 2017, SMALL).sum()))
    assert rep["shap_interaction"] and all(np.isfinite(v) for v in rep["shap_interaction"].values())


def test_fix4_friedman_h_uses_each_rows_feasible_templates() -> None:
    x = np.array([[0.0], [1.0], [2.0]])
    m = np.zeros((3, 3), bool)
    m[:, 0] = True

    def f(z: np.ndarray, mz: np.ndarray) -> np.ndarray:
        v = np.column_stack([z[:, 0], np.full(len(z), 100.0), np.full(len(z), 100.0)])
        return BM.feasible_max(v, mz)
    assert np.allclose(f(x, m), [0.0, 1.0, 2.0])                 # 100 on infeasible templates never counts
    h = BM.friedman_h(f, np.column_stack([x[:, 0], x[:, 0] ** 2]), [0, 1], masks=m, chunk=2)
    assert set(h) == {(0, 1)}


def test_read_order_learn_pass_then_the_confirm_veto_then_test_old(tmp_path: Path) -> None:
    led = tmp_path / "window_reads.jsonl"
    for fam in (BM.FAMILY_MODEL, BM.FAMILY_RULES):
        assert WN.READ_ORDER[fam] == (WN.Window.LEARN, WN.Window.CONFIRM, WN.Window.TEST_OLD)
        with pytest.raises(WN.ReadOutOfOrder):
            WN.record_read_once(led, fam, "confirm", ref={"read_key": "k"})
        with pytest.raises(WN.ReadOutOfOrder):
            WN.record_read_once(led, fam, "test_old", ref={"read_key": "k"})      # no learn read
        WN.record_read_once(led, fam, "learn", ref={"read_key": "k"})
        with pytest.raises(WN.ReadOutOfOrder):
            WN.record_read_once(led, fam, "confirm", ref={"read_key": "k"})       # learn read, no PASS
        WN.record_learn_pass(led, fam, read_key="k", cells={"4h": "lightgbm"})
        with pytest.raises(WN.ReadOutOfOrder):
            WN.record_read_once(led, fam, "test_old", ref={"read_key": "k"})      # the confirm veto first
        WN.record_read_once(led, fam, "confirm", ref={"read_key": "k"})
        WN.record_read_once(led, fam, "test_old", ref={"read_key": "k"})
        with pytest.raises(WN.AlreadyRead):
            WN.record_read_once(led, fam, "test_old", ref={"read_key": "k"})


def test_fix6_history_read_records_the_errata_commit() -> None:
    assert BM.CARD_ERRATA == "45c77e76"
    assert BM.HistoryRead.model_fields["card_errata"].default == "45c77e76"
    assert BM.CARD_SHA256 == "02581f0ed46aac9033883a8f591873c3b2fc0c490b6f852349164ca9b881f758"


def test_every_trained_timeframe_has_every_per_timeframe_constant_and_a_horizon_no_shorter_than_its_hold():
    from goldbot.research import box_learn_candidates as BC
    from goldbot.research import box_learn_features as BF
    from goldbot.research import box_learn_labels as BL
    from goldbot.research import box_learn_model as BM
    assert BM.PRIMARY_TFS == BF.PRIMARY_TFS == BC.PRIMARY_TFS == ("15m", "1h", "4h", "1d")
    for d in (BM.TF_CODE, BC.HOLD_BARS, BC.DISASTER_ATR, BL.MAX_LOSS_GBP):
        assert set(d) == set(BM.PRIMARY_TFS)
    assert not set(BC.PRIMARY_TFS) & set(BC.SECONDARY_TFS)
    assert BL.MAX_LOSS_GBP["1d"] <= BL.DAY_LIMIT_DEMO_GBP
    # ten daily bars span two weekends: the fallback horizon counts calendar days, 14 for 10 bars
    assert BC.HOLD_BARS["1d"] * BM._tf_minutes("1d") == 14 * 24 * 60
