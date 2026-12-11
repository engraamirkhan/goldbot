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
BOOKED = [{"trial": 901, "ts": "2026-12-11T00:00:00Z", "config_hash": "abc", "status": "booked",
           "config": {"spec": "geo-v1"}}]
FAST = G.SPEC.model_copy(update={"n_trees": 40, "boot": 400})


def _rows(per_year: int = 220, *, seed: int = 0, signal: float = 0.6, years: range = range(2010, 2018),
          atr_d0: float = 0.5) -> pd.DataFrame:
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
        eps = rng.normal(0, 0.05, (n, 8))
        net = np.empty((n, 8))
        net[:, 0] = -0.04
        for j in range(1, 8):
            net[:, j] = -0.05 + signal * (x if j <= 4 else -x)
        f[GL.NET_COLS] = net + eps
        frames.append(f)
    return pd.concat(frames, ignore_index=True)


def _oof(n: int, days: int, *, d1: float, d2: float, keep: float = 0.5, covered: float = 1.0,
         seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    day = np.array([f"2015-01-{1 + i % days:02d}" for i in range(n)])
    v_model = rng.normal(0.0, 0.05, n)
    kept = np.arange(n) < round(keep * n)
    return pd.DataFrame({"event_key": [f"e{i}" for i in range(n)], "day": day, "kept": kept,
                         "covered": np.arange(n) < round(covered * n), "v_model": v_model,
                         "v_g0": v_model - d1 + rng.normal(0, 0.01, n), "v_random": v_model - d2 + rng.normal(0, 0.01, n)})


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
    assert G.gate(_oof(199, 20, d1=0.05, d2=0.05), FAST).verdict == "NOT_READY"
    assert G.gate(_oof(200, 20, d1=0.05, d2=0.05), FAST).verdict == "PASS"
    assert G.gate(_oof(400, 19, d1=0.05, d2=0.05), FAST).verdict == "NOT_READY"


def test_coverage_0_79_blocks_0_80_passes():
    assert G.gate(_oof(200, 20, d1=0.05, d2=0.05, covered=0.79), FAST).verdict == "NOT_READY"
    assert G.gate(_oof(200, 20, d1=0.05, d2=0.05, covered=0.80), FAST).verdict == "PASS"


def test_the_gate_counts_one_event_once():
    oof = _oof(300, 25, d1=0.05, d2=0.05)
    dup = pd.concat([oof, oof.iloc[:150]], ignore_index=True)
    assert G.gate(dup, FAST).n == 300
    assert G.gate(oof.assign(event_key="same"), FAST).verdict == "NOT_READY"


# ------------------------------------------------------------------------------------------------ K, fit, leaks
def test_fit_refused_without_k_booked():
    rows = _rows(60, years=range(2014, 2015))
    for refs, reg in ((None, BOOKED), ("", BOOKED), ("777", BOOKED),
                      ("901", [{**BOOKED[0], "config": {"spec": "sr-v4", "arm": "Z9D"}}]),
                      ("901", [{**BOOKED[0], "status": PREREGISTERED}])):
        with pytest.raises(G.KNotBooked):
            G.fit(rows, FAST, k_refs=refs, registry_rows=reg)
    with pytest.raises(G.KNotBooked):
        G.walk_forward(rows, FAST, k_refs=None, registry_rows=BOOKED)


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
    real = G.walk_forward(rows, FAST, k_refs="901", registry_rows=BOOKED)
    shuf = G.walk_forward(G.shuffled_labels(rows, seed=7), FAST, k_refs="901", registry_rows=BOOKED)
    r, s = G.info_delta(real, seed=3), G.info_delta(shuf, seed=3)
    assert r["mean"] - 4 * r["se"] > 0 and r["choice_mean"] - 4 * r["choice_se"] > 0
    assert not G.shuffle_ok(r)
    assert s["choice_se"] > 0                                       # the choice leg is never vacuous
    assert G.shuffle_ok(s)


def test_a_synthetic_oof_with_signal_passes_the_gate_and_its_shuffle_does_not():
    rows = _rows(220)
    real = G.gate(G.walk_forward(rows, FAST, k_refs="901", registry_rows=BOOKED), FAST)
    assert real.verdict == "PASS" and real.n >= 200 and real.coverage == 1.0
    shuf = G.gate(G.walk_forward(G.shuffled_labels(rows, seed=7), FAST, k_refs="901", registry_rows=BOOKED), FAST)
    assert shuf.verdict != "PASS"


def test_oof_folds_are_2014_to_2017_and_purged():
    rows = _rows(60)
    oof = G.walk_forward(rows, FAST, k_refs="901", registry_rows=BOOKED)
    assert sorted(oof["year"].unique()) == [2014, 2015, 2016, 2017]
    assert len(oof) == int((pd.DatetimeIndex(rows["decision_utc"]).year >= 2014).sum())


def test_rows_outside_learn_are_refused_before_any_fit():
    late = _rows(30, years=range(2018, 2019))
    with pytest.raises(Exception, match="learn|holdout|2018"):
        G.walk_forward(pd.concat([_rows(30, years=range(2014, 2015)), late]), FAST, k_refs="901",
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
