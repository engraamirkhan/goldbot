"""geo-v1 trainer and gate (architecture plan 2026-12-11 §2, §3, §5, §6). Synthetic rows only: no history row, no
fit on the real 2014-17 out-of-fold window and no K booking happen in a test (K is booked on the brain after the
quant review)."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from goldbot.research import geo_labels as GL
from goldbot.research import geo_v1 as G
from goldbot.research import self_retrain as sr
from goldbot.research import windows as WN
from goldbot.research.registry import PREREGISTERED

ROOT = Path(__file__).resolve().parents[2]
FAST = G.SPEC.model_copy(update={"n_trees": 40, "boot": 400})
BOOKED = [{"trial": 901, "ts": "2026-12-11T00:00:00Z", "config_hash": "abc", "status": "booked",
           "config": {"spec": "geo-v1", "spec_sha": G.spec_sha(FAST)}}]


def _rows(per_year: int = 220, *, seed: int = 0, signal: float = 0.6, years: range = range(2010, 2018),
          atr_d0: float = 0.5, noise: float = 0.05) -> pd.DataFrame:
    """Candidates whose best template depends on one market column (`adx14`): G0 loses a little, the 1.0-ATR targets
    win when adx14 > 0 and the 1.5-ATR ones when adx14 < 0. Low noise, so the q20 head keeps strong signals."""
    rng = np.random.default_rng(seed)
    frames = []
    for y in years:
        days = pd.bdate_range(f"{y}-01-05", f"{y}-12-15", tz="UTC")
        dec = days[np.sort(rng.integers(0, len(days), per_year))] + pd.Timedelta(hours=10)
        n = len(dec)
        f = pd.DataFrame(rng.normal(0, 1, (n, len(sr.FEATURES))), columns=list(sr.FEATURES))
        x = f["adx14"].to_numpy()
        f["decision_utc"] = dec
        f["candidate_id"] = [f"{y}-{i}" for i in range(n)]
        f["side"] = rng.choice([-1, 1], n)
        f["arm"] = rng.choice(["Z9D", "Z3D"], n)
        f["tf"] = "5m"
        f["max_hold_s"] = 3600
        f["horizon_end_utc"] = dec + pd.Timedelta(seconds=3660)
        f["entry_price"] = 1500.0
        f["stop_dist"] = 2.0
        f["target_dist"] = 4.0
        f["atr14_pct"] = atr_d0 * 2.0 / 1500.0
        eps = rng.normal(0, noise, (n, 8))
        net = np.empty((n, 8))
        net[:, 0] = -0.04
        for j in range(1, 8):
            net[:, j] = -0.05 + signal * (x if j <= 4 else -x)
        f[GL.NET_COLS] = net + eps
        frames.append(f)
    return pd.concat(frames, ignore_index=True)


def _oof(n: int, days: int, *, d1: float, d2: float, keep: float = 0.5, covered: float = 1.0, info: float = 0.1,
         seed: int = 1, years: tuple[int, ...] = (2014, 2015, 2016, 2017)) -> pd.DataFrame:
    """An OOF frame: every template feasible, one arm, candidates dealt round-robin over `years`; candidate i's
    template g_i is `info` better than its others (the model chose g_i), V_G0 and V_random sit d1 and d2 below V_model
    (f = 1)."""
    rng = np.random.default_rng(seed)
    a = rng.normal(0.0, 0.05, n)
    g = rng.integers(1, 8, n)
    net = np.repeat(a[:, None], 8, axis=1)
    net[np.arange(n), g] += info
    kept = np.arange(n) < round(keep * n)
    v_model = np.where(kept, net[np.arange(n), g], 0.0)
    out = pd.DataFrame({"event_key": [f"e{i}" for i in range(n)], "day": [f"day{i % days:03d}" for i in range(n)],
                        "year": [years[i % len(years)] for i in range(n)], "arm": "Z9D", "kept": kept, "covered": (np.arange(n) < round(covered * n)).astype(float),
                        "tpl": g, "f": 1.0, "feasible_key": "1" * 8, "v_model": v_model, "v_model_sized": v_model,
                        "v_g0": v_model - d1 + rng.normal(0, 0.01, n), "v_random": v_model - d2 + rng.normal(0, 0.01, n)})
    out[GL.NET_COLS] = net
    return out


# ------------------------------------------------------------------------------------------------ design and mask
def test_columns_including_action_never_exceed_40():
    rows = _rows(30, years=range(2014, 2015))
    X = G.design(rows, G.market_columns(rows))
    assert X.shape[1] == 40 and list(X.columns[-4:]) == ["side", "arm", "tf", "tpl"]
    assert len(X) == 8 * len(rows)
    wide = tuple(c for c in sr.FEATURES[:37])
    with pytest.raises(ValueError, match="40"):
        G.design(rows, wide)


def test_market_columns_are_chosen_by_coverage_never_by_label():
    rows = _rows(30, years=range(2014, 2015))
    rows.loc[:, "jump_z"] = np.nan
    rows.loc[:20, "vol_tercile"] = np.nan
    cols = G.market_columns(rows)
    assert len(cols) == 36 and "jump_z" not in cols and "vol_tercile" not in cols
    shuffled = rows.assign(**{c: rows[c].sample(frac=1.0, random_state=3).to_numpy() for c in GL.NET_COLS})
    assert G.market_columns(shuffled) == cols


def test_feasible_mask_drops_stops_wider_than_template0():
    """Reading 1: "stop never widened": at the minimum lot, a template is feasible only when its stop is at most the
    arm's own (d0); G0 always is, a missing ATR makes every G template infeasible."""
    rows = _rows(3, years=range(2014, 2015), atr_d0=1.0)          # 1.0 ATR = d0, 1.5 ATR = 1.5 d0
    m = G.feasible(rows)
    assert m.shape == (len(rows), 8)
    assert m[:, :5].all() and not m[:, 5:].any()
    m2 = G.feasible(rows.assign(atr14_pct=np.nan))
    assert m2[:, 0].all() and not m2[:, 1:].any()


# ------------------------------------------------------------------------------------------------ the gate
def test_pass_needs_both_comparators_lo95_above_zero():
    assert G.gate(_oof(400, 25, d1=0.05, d2=0.05), FAST).verdict == "PASS"
    only_g0 = G.gate(_oof(400, 25, d1=0.05, d2=0.0), FAST)
    assert (only_g0.lo95_vs_g0 or 0.0) > 0 and only_g0.verdict == "NULL"
    only_random = G.gate(_oof(400, 25, d1=0.0, d2=0.05), FAST)
    assert (only_random.lo95_vs_random or 0.0) > 0 and only_random.verdict == "NULL"


def test_keep_share_below_0_10_is_abstain_not_pass():
    r = G.gate(_oof(400, 25, d1=0.05, d2=0.05, keep=0.0975), FAST)
    assert r.keep_share < 0.10 and (r.lo95_vs_g0 or 0.0) > 0 and r.verdict == "ABSTAIN"
    assert G.gate(_oof(400, 25, d1=0.05, d2=0.05, keep=0.10), FAST).verdict == "PASS"


def test_ub95_below_zero_against_template0_is_harmful():
    assert G.gate(_oof(400, 25, d1=-0.05, d2=0.05), FAST).verdict == "HARMFUL"


def test_n_199_is_not_ready_200_is():
    """n >= 200 clears the n reason; the per-year floor (60 x 4 years) makes 240 the effective minimum."""
    r199, r200 = G.gate(_oof(199, 20, d1=0.05, d2=0.05), FAST), G.gate(_oof(200, 20, d1=0.05, d2=0.05), FAST)
    assert r199.verdict == "NOT_READY" and any(w.startswith("n 199") for w in r199.not_ready)
    assert not any(w.startswith("n ") for w in r200.not_ready) and r200.verdict == "NOT_READY"
    assert G.gate(_oof(240, 20, d1=0.05, d2=0.05), FAST).verdict == "PASS"
    assert G.gate(_oof(400, 19, d1=0.05, d2=0.05), FAST).verdict == "NOT_READY"


def test_coverage_0_79_blocks_0_80_passes():
    assert G.gate(_oof(240, 20, d1=0.05, d2=0.05, covered=0.79), FAST).verdict == "NOT_READY"
    assert G.gate(_oof(240, 20, d1=0.05, d2=0.05, covered=0.80), FAST).verdict == "PASS"


def test_the_gate_counts_one_event_once():
    oof = _oof(300, 25, d1=0.05, d2=0.05)
    dup = pd.concat([oof, oof.iloc[:150]], ignore_index=True)
    assert G.gate(dup, FAST).n == 300
    assert G.gate(oof.assign(event_key="same"), FAST).verdict == "NOT_READY"


def test_rows_of_one_event_are_averaged_not_first_kept():
    oof = _oof(4, 2, d1=0.0, d2=0.0).assign(event_key=["a", "a", "b", "b"], day=["d1", "d1", "d2", "d2"],
                                            v_g0=[0.0, 0.0, 0.0, 0.0], v_model=[0.1, 0.3, 0.0, 0.2])
    ev = G.per_event(oof)
    assert list(ev["event_key"]) == ["a", "b"]
    np.testing.assert_allclose(ev["d1"], [0.2, 0.1])


def test_skip_90pct_random_on_losing_book_is_not_pass():
    """Quant HIGH 1: an information-free model that skips 90 % at random on a losing book beats G0 and the random
    twin by skipping alone; Δ3 against its own decisions permuted within the feasibility class stays at 0."""
    rng = np.random.default_rng(5)
    n = 1000
    net = -0.05 + rng.normal(0, 0.1, (n, 8))
    tpl = rng.integers(0, 8, n)
    kept = rng.permutation(n) < 100
    v_model = np.where(kept, net[np.arange(n), tpl], 0.0)
    oof = pd.DataFrame({"event_key": [f"e{i}" for i in range(n)], "day": [f"day{i % 25:03d}" for i in range(n)],
                        "year": 2014 + np.arange(n) % 4, "arm": "Z9D", "kept": kept, "covered": 1.0, "tpl": tpl, "f": 1.0, "feasible_key": "1" * 8,
                        "v_model": v_model, "v_model_sized": v_model, "v_g0": net[:, 0],
                        "v_random": net[np.arange(n), rng.integers(0, 8, n)]})
    oof[GL.NET_COLS] = net
    r = G.gate(oof, FAST)
    assert (r.lo95_vs_g0 or 0) > 0 and (r.lo95_vs_random or 0) > 0 and r.keep_share >= 0.10   # the old PASS
    assert not (r.lo95_vs_perm or 0) > 0 and r.verdict == "NULL"


def test_pass_is_decided_at_f_1_and_the_sized_value_is_reported_apart():
    oof = _oof(400, 25, d1=0.05, d2=0.05)
    sized = oof.assign(v_model_sized=oof["v_model"] * 0.25 - 1.0, f=0.25)
    a, b = G.gate(oof, FAST), G.gate(sized, FAST)
    assert a.verdict == b.verdict == "PASS" and a.lo95_vs_g0 == b.lo95_vs_g0
    assert b.delta_vs_g0_sized < a.delta_vs_g0_sized


def test_a_year_with_fewer_than_60_events_is_not_ready():
    good = _oof(300, 25, d1=0.05, d2=0.05, years=(2015, 2016, 2017))
    thin = _oof(59, 20, d1=0.05, d2=0.05, seed=2, years=(2014,)).assign(event_key=lambda d: "t" + d["event_key"])
    r = G.gate(pd.concat([good, thin], ignore_index=True), FAST)
    assert r.verdict == "NOT_READY" and r.rows_per_year == {"2014": 59, "2015": 100, "2016": 100, "2017": 100}
    ok = _oof(60, 20, d1=0.05, d2=0.05, seed=2, years=(2014,)).assign(event_key=lambda d: "t" + d["event_key"])
    assert G.gate(pd.concat([good, ok], ignore_index=True), FAST).verdict == "PASS"


def test_a_missing_oof_year_is_not_ready():
    """Quant ruling: every year of spec.oof_years must be present with >= 60 events (effective minimum 240)."""
    r = G.gate(_oof(600, 25, d1=0.05, d2=0.05, years=(2014, 2015, 2016)), FAST)
    assert r.verdict == "NOT_READY" and any("2017" in w for w in r.not_ready)
    assert r.rows_per_year == {"2014": 200, "2015": 200, "2016": 200, "2017": 0}


def test_skipping_one_losing_arm_earns_no_delta3():
    """Quant re-review 3: the permutation is within (arm, feasibility class), so a model that only skips the losing
    arm (G0 elsewhere) gets Δ3 = 0 and is not PASS, though it beats G0 and the random twin."""
    rng = np.random.default_rng(11)
    n = 1200
    arm = np.where(np.arange(n) % 2 == 0, "LOSE", "OK")
    net = np.where(arm[:, None] == "LOSE", -0.2, 0.0) + rng.normal(0, 0.05, (n, 8))
    tpl = np.zeros(n, dtype=int)
    kept = arm == "OK"
    v_model = np.where(kept, net[np.arange(n), tpl], 0.0)
    oof = pd.DataFrame({"event_key": [f"e{i}" for i in range(n)], "day": [f"day{i % 30:03d}" for i in range(n)],
                        "year": 2014 + (np.arange(n) // 2) % 4, "arm": arm, "kept": kept, "covered": 1.0, "tpl": tpl,
                        "f": 1.0, "feasible_key": "1" * 8, "v_model": v_model, "v_model_sized": v_model,
                        "v_g0": net[:, 0], "v_random": net[np.arange(n), rng.integers(0, 8, n)]})
    oof[GL.NET_COLS] = net
    r = G.gate(oof, FAST)
    assert (r.lo95_vs_g0 or 0) > 0 and (r.lo95_vs_random or 0) > 0
    assert abs(r.delta_vs_perm) < 1e-12 and r.verdict == "NULL"
    one = oof.iloc[:1]
    e_dec, e_cho = G.perm_expectation(one)
    assert e_dec[0] == one["v_model"].iloc[0] and e_cho[0] == one[GL.NET_COLS].to_numpy()[0, one["tpl"].iloc[0]]


def test_harmful_needs_ub95_below_minus_bound_eps():
    """Quant card 1: HARMFUL mirrors PASS: a ub95 of Δ1 that is negative only by float round-off is not harm."""
    oof = _oof(400, 25, d1=0.0, d2=0.05)
    oof["v_g0"] = oof["v_model"] + 1e-15
    r = G.gate(oof, FAST)
    assert r.ub95_vs_g0 is not None and -G.BOUND_EPS < r.ub95_vs_g0 < 0
    assert r.verdict == "NULL"
    assert G.gate(_oof(400, 25, d1=-0.05, d2=0.05), FAST).verdict == "HARMFUL"


def test_skip_reads_the_chosen_templates_q20():
    """Quant card 2: the chosen template (argmax mean) is skipped on its own q20 < 0, even when another template's
    q20 is positive."""
    ok = np.ones((2, 8), dtype=bool)
    mean = np.full((2, 8), -1.0)
    mean[:, 1] = 0.3
    q20 = np.full((2, 8), -0.5)
    q20[0, 1], q20[0, 2] = -0.1, 0.2          # chosen G1 has q20 < 0, G2 has q20 > 0: skip
    q20[1, 1] = 0.05                          # chosen G1 has q20 >= 0: keep
    q80 = q20 + 0.4
    d = G.choose(mean, q20, q80, ok, sigma_ref=0.4, spec=FAST)
    assert list(d["tpl"]) == [1, 1] and list(d["skip"]) == [True, False]


def test_the_gate_reports_the_model_value_against_skip_all():
    """Quant card 3: V_model per event at f = 1 with its day-block bounds against 0 R; reported, never the verdict."""
    oof = _oof(400, 25, d1=0.05, d2=0.05)
    r = G.gate(oof, FAST)
    assert r.v_model_mean == pytest.approx(float(oof["v_model"].mean()))
    assert r.lo95_model is not None and r.ub95_model is not None and r.lo95_model <= r.ub95_model
    assert r.verdict == "PASS" and (r.lo95_model or 0) < r.v_model_mean * 16 < (r.ub95_model or 0)     # day sums: 16 events a day
    losing = oof.assign(v_model=oof["v_model"] - 1.0, v_g0=oof["v_g0"] - 1.0, v_random=oof["v_random"] - 1.0)
    lr = G.gate(losing, FAST)
    assert (lr.ub95_model or 0) < 0
    assert (lr.lo95_vs_g0, lr.ub95_vs_g0, lr.lo95_vs_random) == pytest.approx((r.lo95_vs_g0, r.ub95_vs_g0,
                                                                               r.lo95_vs_random))


def test_editing_the_module_changes_spec_sha(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Quant card 4: K and the read bind the spec AND the code: spec_sha covers the bytes of geo_v1.py and
    geo_labels.py, and read_key carries it."""
    files: list[Path] = []
    for src in G.CODE_FILES:
        dst = tmp_path / Path(src).name
        dst.write_bytes(Path(src).read_bytes())
        files.append(dst)
    monkeypatch.setattr(G, "CODE_FILES", tuple(str(f) for f in files))
    rows = _rows(10, years=range(2014, 2015))
    before, key_before = G.spec_sha(FAST), G.read_key(FAST, rows)
    for f in files:
        f.write_bytes(f.read_bytes() + b"\n# edited\n")
        after = G.spec_sha(FAST)
        assert after != before and G.read_key(FAST, rows) != key_before
        before, key_before = after, G.read_key(FAST, rows)
    assert {Path(f).name for f in G.CODE_FILES} == {"geo_v1.py", "geo_labels.py"}


# ------------------------------------------------------------------------------------------------ K, fit, leaks
def test_fit_refused_without_k_booked():
    rows = _rows(60, years=range(2014, 2015))
    for refs, reg in ((None, BOOKED), ("", BOOKED), ("777", BOOKED),
                      ("901", [{**BOOKED[0], "config": {"spec": "sr-v4", "arm": "Z9D"}}]),
                      ("901", [{**BOOKED[0], "status": PREREGISTERED}])):
        with pytest.raises(G.KNotBooked):
            G.fit(rows, FAST, k_refs=refs, registry_rows=reg)
    with pytest.raises(G.KNotBooked):
        G._walk_forward(rows, FAST, k_refs=None, registry_rows=BOOKED)


def test_another_specs_k_row_is_refused():
    """Quant HIGH 3: a geo-v1 K row books one spec (its sha); a fit or read under another spec is refused."""
    rows = _rows(60, years=range(2014, 2015))
    other = FAST.model_copy(update={"n_trees": 41})
    for reg in (BOOKED, [{**BOOKED[0], "config": {"spec": "geo-v1"}}]):
        with pytest.raises(G.KNotBooked):
            G.fit(rows, other, k_refs="901", registry_rows=reg)
        with pytest.raises(G.KNotBooked):
            G._walk_forward(rows, other, k_refs="901", registry_rows=reg)


def test_the_walk_forward_and_fold_are_not_public():
    assert not hasattr(G, "walk_forward") and not hasattr(G, "fold")


def test_fit_refuses_a_test_old_row():
    """Quant re-review 1: test_old 2006-02..2009 is a read-once window; a row decided before learn is never fitted."""
    learn = _rows(60, years=range(2014, 2015))
    old = learn.iloc[:5].assign(decision_utc=pd.Timestamp("2008-06-03 10:00", tz="UTC"),
                                horizon_end_utc=pd.Timestamp("2008-06-03 11:01", tz="UTC"))
    with pytest.raises(Exception, match="before learn|test_old"):
        G.fit(pd.concat([learn, old], ignore_index=True), FAST, k_refs="901", registry_rows=BOOKED)


def test_fit_refuses_the_confirm_window_until_demo_start():
    """Quant MED 4: 2018-01-01 up to the demo start 2026-10-26 is never fitted (confirm and holdout)."""
    learn = _rows(60, years=range(2014, 2015))
    for y in ("2019-03-04", "2026-10-23"):
        late = learn.iloc[:5].assign(decision_utc=pd.Timestamp(y + " 10:00", tz="UTC"),
                                     horizon_end_utc=pd.Timestamp(y + " 11:01", tz="UTC"))
        with pytest.raises(Exception, match="confirm|holdout"):
            G.fit(pd.concat([learn, late], ignore_index=True), FAST, k_refs="901", registry_rows=BOOKED)
    straddle = learn.iloc[:5].assign(decision_utc=pd.Timestamp("2017-12-31 23:30", tz="UTC"),
                                     horizon_end_utc=pd.Timestamp("2018-01-01 00:31", tz="UTC"))
    with pytest.raises(Exception, match="confirm"):
        G.fit(pd.concat([learn, straddle], ignore_index=True), FAST, k_refs="901", registry_rows=BOOKED)
    demo = learn.assign(decision_utc=pd.Timestamp("2026-10-27 10:00", tz="UTC"),
                        horizon_end_utc=pd.Timestamp("2026-10-27 11:01", tz="UTC"))
    G.fit(pd.concat([learn, demo], ignore_index=True), FAST, k_refs="901", registry_rows=BOOKED)


def test_coverage_is_the_mean_non_null_share_of_the_market_columns():
    rows = _rows(4, years=range(2014, 2015))
    market = G.market_columns(rows)
    rows.loc[0, list(market[:18])] = np.nan
    np.testing.assert_allclose(G.coverage_share(rows, market), [0.5, 1.0, 1.0, 1.0])


def test_a_fit_is_rebuilt_bit_identical_from_rows_spec_and_seed():
    rows = _rows(80, years=range(2013, 2015))
    a = G.fit(rows, FAST, k_refs="901", registry_rows=BOOKED)
    b = G.fit(rows, FAST, k_refs="901", registry_rows=BOOKED)
    assert a.sha256 == b.sha256 == a.compute_sha256()
    assert len(a.columns) == 40 and a.live is False
    assert set(a.heads) == {"mean", "q20", "q80"}                  # no mfe/mae columns: the auxiliary heads are skipped


def test_decisions_only_choose_feasible_templates_and_only_scale_down():
    rows = _rows(80, years=range(2013, 2015), atr_d0=1.0)
    m = G.fit(rows, FAST, k_refs="901", registry_rows=BOOKED)
    d = G.decide(m, rows, FAST)
    ok = G.feasible(rows)
    assert ok[np.arange(len(rows)), d["tpl"].to_numpy()].all()
    assert d["f"].between(0.25, 1.0).all()


def test_a_fine_tune_appends_trees_to_the_parent():
    rows = _rows(80, years=range(2013, 2015))
    parent = G.fit(rows, FAST, k_refs="901", registry_rows=BOOKED)
    child = G.fit(rows, FAST, k_refs="901", registry_rows=BOOKED, init=parent)
    n = G.n_trees(parent)
    assert {h: G.n_trees(child)[h] - n[h] for h in n} == dict.fromkeys(n, FAST.ft_trees)
    assert child.parent_sha == parent.sha256 and child.columns == parent.columns


def test_shuffled_labels_give_delta_near_zero():
    """Leak control (§5): with the labels permuted across candidates the model's assignment of templates is worth no
    more than the same decisions dealt at random among candidates of the same feasibility (info Δ ≈ 0), while the
    planted signal gives a clearly positive info Δ."""
    rows = _rows(220)
    real = G._walk_forward(rows, FAST, k_refs="901", registry_rows=BOOKED)
    shuf = G._walk_forward(G.shuffled_labels(rows, seed=7), FAST, k_refs="901", registry_rows=BOOKED)
    r, s = G.info_delta(real), G.info_delta(shuf)
    assert r["mean"] - 4 * r["se"] > 0 and r["choice_mean"] - 4 * r["choice_se"] > 0
    assert not G.shuffle_ok(r)
    assert s["choice_se"] > 0                                       # the choice leg is never vacuous
    assert G.shuffle_ok(s)


def test_a_synthetic_oof_with_signal_passes_the_gate_and_its_shuffle_does_not():
    rows = _rows(220)
    real = G.gate(G._walk_forward(rows, FAST, k_refs="901", registry_rows=BOOKED), FAST)
    assert real.verdict == "PASS" and real.n >= 200 and real.coverage == 1.0
    shuf = G.gate(G._walk_forward(G.shuffled_labels(rows, seed=7), FAST, k_refs="901", registry_rows=BOOKED), FAST)
    assert shuf.verdict != "PASS"


def test_oof_folds_are_2014_to_2017_and_purged():
    rows = _rows(60)
    oof = G._walk_forward(rows, FAST, k_refs="901", registry_rows=BOOKED)
    assert sorted(oof["year"].unique()) == [2014, 2015, 2016, 2017]
    assert len(oof) == int((pd.DatetimeIndex(rows["decision_utc"]).year >= 2014).sum())


def test_rows_outside_learn_are_refused_before_any_fit():
    late = _rows(30, years=range(2018, 2019))
    with pytest.raises(Exception, match="learn|holdout|2018"):
        G._walk_forward(pd.concat([_rows(30, years=range(2014, 2015)), late]), FAST, k_refs="901",
                       registry_rows=BOOKED)


def test_the_history_read_is_refused_unless_booked(tmp_path: Path):
    rows = _rows(30, years=range(2014, 2015))
    with pytest.raises(WN.ReadNotBooked):
        G.history_read(rows, FAST, k_refs="901", registry_rows=BOOKED, ledger=tmp_path / "reads.jsonl",
                       booked_read="nope")
    key = G.read_key(FAST, rows)
    (tmp_path / "reads.jsonl").write_text(json.dumps({"family": "geo-v1", "window": "learn",
                                                      "ref": {"read_key": "other"}}) + "\n")
    with pytest.raises(WN.ReadNotBooked):
        G.history_read(rows, FAST, k_refs="901", registry_rows=BOOKED, ledger=tmp_path / "reads.jsonl",
                       booked_read=key)


def test_the_leak_suite_passes_clean_rows_and_catches_a_planted_leak():
    read = G.leak_suite(_rows(120), FAST, k_refs="901", registry_rows=BOOKED)
    assert read.shuffle_ok and read.truncation_ok and read.planted_caught and read.passed
    assert read.planted_delta > 0


def test_the_planted_leak_is_caught_when_the_model_keeps_nothing():
    """Quant HIGH 2: with realistic noise q20 < 0 almost everywhere (keep ≈ 0); the planted leg reads the template
    choice, so the leak is still caught and the suite does not fail after the read is booked."""
    rows = _rows(120, noise=1.0, signal=0.0)
    oof = G._walk_forward(rows, FAST, k_refs="901", registry_rows=BOOKED)
    assert oof["kept"].mean() < 0.02
    read = G.leak_suite(rows, FAST, k_refs="901", registry_rows=BOOKED)
    assert read.planted_caught and read.planted_keep_share < 0.02 and read.passed


def test_geo_v1_has_a_read_once_learn_registration():
    assert WN.READ_ONCE_FAMILIES["geo-v1"] == frozenset({WN.Window.LEARN})
    assert G.FAMILY == "geo-v1"


def test_a_loosened_spec_is_refused():
    with pytest.raises(ValueError):
        G.checked(G.SPEC.model_copy(update={"n_min": 50}))
    with pytest.raises(ValueError):
        G.checked(G.SPEC.model_copy(update={"f_max": 1.5}))


def test_module_imports_no_engine_or_risk():
    """geo_v1 and geo_labels import nothing from engine, risk, execution, ops, api or telegram (direct imports). The
    reused history modules (history_rows, sr_v4) load goldbot.risk constants transitively; the closure still holds no
    engine, execution or ops module."""
    for mod in ("geo_v1", "geo_labels"):
        tree = ast.parse((ROOT / f"goldbot/research/{mod}.py").read_text())
        names = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        names |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        assert not any(m.startswith(("goldbot.engine", "goldbot.execution", "goldbot.risk", "goldbot.ops",
                                     "goldbot.api", "goldbot.telegram")) for m in names), mod
    import subprocess
    import sys
    code = ("import sys, goldbot.research.geo_v1\n"
            "print(','.join(m for m in sys.modules if m.startswith(('goldbot.engine', 'goldbot.execution', "
            "'goldbot.ops'))))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, timeout=300)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip() == ""
