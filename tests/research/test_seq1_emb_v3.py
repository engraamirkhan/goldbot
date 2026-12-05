"""dp-v1's refit encoder `seq1-emb-v3` (seq1-emb-v2 failed its stability bar: 5-seed CKA 0.690 against 0.85): the
spec is v2's with 2 dims per view, the frozen stability bars, their computation on synthetic codes, the frozen view
sample, the seeds per fold and the stability record a fold must carry. No market data and no torch."""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.research import run_manifest as RM
from goldbot.research import seq1_emb_v2 as V2
from goldbot.research import seq1_emb_v3 as V3
from tests.research.test_seq1_emb_v2 import _minutes

ROOT = Path(__file__).resolve().parents[2]
SEEDS = list(V3.SPEC.base.seeds)
BASE = {"fit_mean": 1.0, "trailing_range": 1.1}


def _codes(n: int = 3_000, k: int = 6, seed: int = 0) -> np.ndarray:
    """Codes with distinct variances per axis (so the PCs are well separated)."""
    rng = np.random.default_rng(seed)
    return rng.normal(size=(n, k)) * np.array([5.0, 3.0, 2.0, 1.2, 0.6, 0.3])[:k]


def _shas(n: int) -> list[str]:
    return [f"{i}" * 64 for i in range(n)]


def _record(embs: list[np.ndarray], *, stride: list[np.ndarray] | None = None, gold: np.ndarray | None = None,
            losses: list[float] | None = None, fold: str = "v0", base: dict | None = None) -> V3.StabilityRecord:
    n = len(embs)
    return V3.stability(embs, embs_stride=stride if stride is not None else [e[::5] for e in embs],
                        gold=np.arange(len(embs[0])) < 500 if gold is None else gold,
                        val_losses=losses or [0.85] * n, baselines=base or BASE, seeds=SEEDS[:n], shas=_shas(n),
                        fold=fold, n_views=V3.PCA_VIEWS, sample_sha256=V3.STAB_SAMPLE_V0, stride_sha256="t" * 64,
                        code_sha="c" * 40,
                        code_dirty=False)


def _dump(rec: V3.StabilityRecord) -> dict:
    return dict(json.loads(rec.model_dump_json()))


# ---------------------------------------------------------------------------------------------- the spec
def test_v3_is_v2_with_two_dims_per_view_and_v2_stays_intact():
    assert V3.SPEC_ID == V3.SPEC.spec_id == "seq1-emb-v3"
    assert V3.DIM == V3.SPEC.dim == 2 and V3.N_Z == 6 == V3.DIM * len(V2.VIEWS)
    assert V3.SPEC.base == V2.SPEC.base and V3.SPEC.pretext == V2.SPEC.pretext
    assert V3.SPEC.model_dump(exclude={"spec_id", "dim"}) == V2.SPEC.model_dump(exclude={"spec_id", "dim"})
    assert V2.SPEC_ID == V2.SPEC.spec_id == "seq1-emb-v2" and V2.DIM == V2.SPEC.dim == 8 and V2.N_Z == 24
    names, shapes = V2.layout(V3.SPEC)
    assert dict(zip(names, shapes, strict=True))["bottleneck.weight"] == (2, V3.SPEC.base.hidden)


def test_stability_constants_frozen():
    """The amendment §5 names: CKA_MIN (legs a, e, f), CKA_PAIR_MIN (b), CANCORR_MIN (c), PC_CORR_MIN (d)."""
    assert (V3.CKA_MIN, V3.CKA_PAIR_MIN, V3.CANCORR_MIN, V3.PC_CORR_MIN, V3.VAL_LOSS_MAX_V0,
            V3.VAL_RATIO_MAX_FOLD) == (0.85, 0.80, 0.85, 0.90, 0.894, 0.890)
    assert V3.PC_SPANS == (4, 2) and V3.PC_MATCHED == (1, 2) and V3.STABILITY_N == 20_000
    assert V3.STAB_SAMPLE_STRIDE == 5 and V3.PCA_VIEWS == 100_000
    assert V3.STAB_SAMPLE_V0 == "c9f3de86b216e4329b1ba48505772b7ca8235964d1a381415121f06f94e797ad"
    common = {"cka_mean": (">=", 0.85), "cka_pair_min": (">=", 0.80), "pc1_4_span_cc_mean": (">=", 0.85),
              "pc1_2_span_cc_mean": (">=", 0.85), "pc1_match_corr_min": (">=", 0.90),
              "pc2_match_corr_min": (">=", 0.90), "gold_cka_mean": (">=", 0.85), "stride_cka_mean": (">=", 0.85),
              "val_over_trailing_range_max": ("<", 1.0)}
    assert V3.bars_for("v0") == {**common, "val_loss_max": ("<=", 0.894)}
    assert V3.bars_for("2014") == {**common, "val_over_fit_mean_max": ("<=", 0.890)}


BAR_LITERALS = {0.85, 0.894, 0.89}
GATED_FILES = ("goldbot/research/seq1_emb_v3.py", "goldbot/research/seq1_emb_v2.py", "goldbot/research/dp_v1_train.py",
               "scripts/research/train_seq1_emb_v2.py")


def test_no_bar_literal_outside_the_frozen_constants():
    """The bars live once, in seq1_emb_v3's module constants: no other float literal 0.85 / 0.894 / 0.890 in the
    encoder, the trainer or the heads' loader (the trainer's old `"min_bar": 0.85` is gone)."""
    for rel in GATED_FILES:
        tree = ast.parse((ROOT / rel).read_text())
        frozen: set[int] = set()
        if rel.endswith("seq1_emb_v3.py"):
            for node in tree.body:
                if isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) and t.id in V3.BAR_CONSTANTS
                                                        for t in node.targets):
                    frozen |= {id(c) for c in ast.walk(node)}
        hits = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, float)
                and n.value in BAR_LITERALS and id(n) not in frozen]
        assert not hits, f"{rel}: bar literal on line(s) {hits}"


def test_seeds_per_fold_v0_the_cards_five_folds_the_first_three():
    assert RM.CARD_SEEDS[V3.SPEC_ID] == tuple(SEEDS) == RM.CARD_SEEDS[V2.SPEC_ID]
    assert V3.fold_seeds("v0") == SEEDS and V3.fold_seeds("2014") == SEEDS[:3] == SEEDS[:V3.FOLD_SEED_COUNT]
    V3.check_manifest_seeds(SEEDS, "v0")
    V3.check_manifest_seeds(SEEDS[:3], "2016")
    for bad, fold in ((SEEDS[:1], "2014"), (SEEDS, "2014"), (SEEDS[:3], "v0"), (SEEDS[::-1], "v0")):
        with pytest.raises(RM.ManifestError, match="seeds"):
            V3.check_manifest_seeds(bad, fold)
    assert V2.fold_seeds("2014") == SEEDS[:1]                        # v2's record stays as it was fitted
    with pytest.raises(SystemExit, match="5 seeds"):
        V3.check_seed_count("v0", SEEDS[:3])
    with pytest.raises(SystemExit, match="3 seeds"):
        V3.check_seed_count("2015", SEEDS[:1])
    V3.check_seed_count("v0", SEEDS)
    V3.check_seed_count("2015", SEEDS[:3])


# ---------------------------------------------------------------------------------------------- the samples
def test_stability_sample_reproduces_frozen_sha(tmp_path):
    """v0's regenerated views[:20_000] must hash to STAB_SAMPLE_V0 before any fit; a mismatch refuses. The stride
    sample is views[::5] of the same draw and the gold mask comes from the per-row instrument tag."""
    rng = np.random.default_rng(1)
    views = rng.normal(size=(25_000, 3, 2, 4)).astype(np.float32)
    cells = np.array(["XAUUSD:1h"] * 9_000 + ["EURUSD:5m"] * 16_000, dtype=object)
    s = V3.samples(views, cells)
    assert s["head"].shape[0] == 20_000 and s["stride"].shape[0] == 5_000
    np.testing.assert_array_equal(s["stride"], views[::5])
    assert int(s["gold"].sum()) == 9_000 and len(s["gold"]) == 20_000
    assert s["head_sha256"] == V3.views_sha256(views[:20_000]) != s["stride_sha256"]
    np.save(tmp_path / "head.npy", views[:20_000])                    # the sha is the .npy file's
    assert s["head_sha256"] == hashlib.sha256((tmp_path / "head.npy").read_bytes()).hexdigest()
    with pytest.raises(SystemExit, match="frozen"):
        V3.check_frozen_sample(s["head_sha256"])
    V3.check_frozen_sample(V3.STAB_SAMPLE_V0)
    with pytest.raises(ValueError, match="instrument tag"):
        V3.samples(views, None)
    one = views.copy()
    one[19_999, 0, 0, 0] += 1e-3                                      # one value inside the head changes the sha
    assert V3.views_sha256(one[:20_000]) != s["head_sha256"]


def test_the_view_sample_carries_a_per_row_instrument_tag(tmp_path):
    """build_corpus's pca_views come with views_cell, aligned row for row (gold first, in member order)."""
    raw = tmp_path / "raw"
    (raw / V2.HISTDATA_DIR / "EURUSD").mkdir(parents=True)
    _minutes("2011-01-03", 150, seed=1).to_parquet(V2.minute_files(V2.GOLD, raw, 2011))
    _minutes("2011-01-03", 150, seed=2).to_parquet(V2.minute_files("EURUSD", raw, 2011))
    months = {f"2011-{m:02d}": "A" for m in range(1, 13)}
    _, _, out = V2.build_corpus(raw, tiers={V2.GOLD: months, "EURUSD": months}, cutoff=pd.Timestamp("2018-01-01",
                                tz="UTC"), n=4_000, members=(V2.GOLD, "EURUSD"), tfs=("1h", "1d"), years=[2011],
                                pca_views=600)
    views, cells = out["views"], out["views_cell"]
    assert len(views) == len(cells) > 100
    inst = np.array([c.split(":")[0] for c in cells])
    assert set(inst) == {V2.GOLD, "EURUSD"} and set(c.split(":")[1] for c in cells) <= {"1h", "1d"}
    first_fx = int(np.argmax(inst == "EURUSD"))
    assert (inst[:first_fx] == V2.GOLD).all() and (inst[first_fx:] == "EURUSD").all()


# ---------------------------------------------------------------------------------------------- the bars, computed
def test_canonical_correlations_of_pc_spans_are_one_for_a_rotated_span_and_low_for_an_unrelated_one():
    z = _codes()
    rng = np.random.default_rng(5)
    mix = rng.normal(size=(6, 6))                                     # an invertible linear map of the same codes
    np.testing.assert_allclose(V3.canonical_correlations(z, z @ mix), np.ones(6), atol=1e-9)
    other = rng.normal(size=z.shape)
    assert V3.canonical_correlations(z, other).max() < 0.15
    half = np.column_stack([z[:, 0], rng.normal(size=len(z))])        # one direction shared, one not
    cc = V3.canonical_correlations(z[:, :2], half)
    assert cc[0] == pytest.approx(1.0, abs=1e-9) and cc[1] < 0.15
    # PC spans: a seed whose codes are a rotation of the other's has the same PC1-4 and PC1-2 spans
    rot, _ = np.linalg.qr(rng.normal(size=(6, 6)))
    assert V3.pc_span_cc(z, z @ rot, 4) == pytest.approx(1.0, abs=1e-9)
    assert V3.pc_span_cc(z, z @ rot, 2) == pytest.approx(1.0, abs=1e-9)
    # swapping PC2 and PC3's variances keeps the PC1-4 span and breaks the PC1-2 span
    swapped = z[:, [0, 2, 1, 3, 4, 5]] * np.array([1, 3 / 2, 2 / 3, 1, 1, 1])
    assert V3.pc_span_cc(z, swapped, 4) > 0.999
    assert V3.pc_span_cc(z, swapped, 2) < 0.6                         # one of two directions shared: mean ~0.5


def test_matched_pc_correlation_is_sign_free_and_catches_a_pc_swap_inside_the_same_span():
    z = _codes()
    flip = z * np.array([-1, -1, 1, 1, 1, 1])                         # a PC's sign is arbitrary across seeds
    assert V3.matched_pc_corr(z, flip, 1) == pytest.approx(1.0, abs=1e-9)
    assert V3.matched_pc_corr(z, flip, 2) == pytest.approx(1.0, abs=1e-9)
    swap = z[:, [1, 0, 2, 3, 4, 5]] * np.array([5 / 3, 3 / 5, 1, 1, 1, 1])   # PC1 and PC2 trade places
    assert V3.pc_span_cc(z, swap, 2) > 0.99                           # the span bar alone would pass it
    assert V3.matched_pc_corr(z, swap, 1) < 0.1 and V3.matched_pc_corr(z, swap, 2) < 0.1


def _partial(z: np.ndarray, rho: float, seed: int) -> np.ndarray:
    """z with its 4th PC direction replaced by rho * itself + noise, so that one canonical correlation of the PC1-4
    spans is about rho and the other three stay 1."""
    rng = np.random.default_rng(seed)
    out = z.copy()
    out[:, 3] = rho * z[:, 3] + np.sqrt(1 - rho ** 2) * z[:, 3].std() * rng.normal(size=len(z))
    return out


def test_pc_span_leg_is_mean_over_pairs_of_mean_canonical_correlation():
    """Leg (c) is the signed statistic: per pair the mean canonical correlation of the two seeds' own PC spans, then
    the mean over pairs. One pair whose smallest correlation is about 0.6 does not fail it; min-of-min is a
    diagnostic only."""
    z = _codes()
    w = _partial(z, 0.6, seed=11)
    cc = V3.canonical_correlations(V3.pc_scores(z, 4), V3.pc_scores(w, 4))
    assert cc.min() == pytest.approx(0.6, abs=0.05) and cc.mean() >= 0.85
    assert V3.pc_span_cc(z, w, 4) == pytest.approx(float(cc.mean()))
    rec = _record([z, z.copy(), w])
    pairs = [V3.pc_span_cc(a, b, 4) for a, b in ((z, z), (z, w), (z, w))]
    assert rec.values["pc1_4_span_cc_mean"] == pytest.approx(float(np.mean(pairs)))
    assert rec.passed["pc1_4_span_cc_mean"] and rec.all_pass
    assert rec.diagnostics["pc1_4_span_cc_min_min"] == pytest.approx(0.6, abs=0.05)
    assert "pc1_4_span_cc_min_min" not in rec.bars and "pc1_4_span_cc_min_min" not in rec.values


def test_flat_code_dimensions_count_as_zero_correlation():
    """A rank-2 code padded with exactly flat columns cannot pass the PC1-4 span leg: a missing dimension counts as
    canonical correlation 0, never as whatever an orthogonalised zero column happens to give."""
    rng = np.random.default_rng(13)
    z = np.zeros((2_000, 6))
    z[:, :2] = rng.normal(size=(2_000, 2)) * np.array([3.0, 1.0])
    cc = V3.canonical_correlations(z, z.copy())
    assert len(cc) == 6 and cc[:2] == pytest.approx([1.0, 1.0]) and (cc[2:] == 0).all()
    assert V3.pc_span_cc(z, z.copy(), 4) == pytest.approx(0.5)
    assert V3.pc_span_cc(z, z.copy(), 2) == pytest.approx(1.0)
    rec = _record([z, z.copy()])
    assert not rec.passed["pc1_4_span_cc_mean"] and not rec.all_pass


def test_non_finite_codes_fail_the_gate_instead_of_crashing():
    z = _codes()
    bad = z.copy()
    bad[7, 2] = np.nan
    rec = _record([z, bad])
    assert not rec.all_pass and rec.diagnostics["codes_finite"] is False
    for k in ("cka_mean", "pc1_4_span_cc_mean", "pc1_match_corr_min", "gold_cka_mean"):
        assert not rec.passed[k] and not np.isfinite(rec.values[k])
    rec = _record([z, z.copy()], stride=[z[::5], np.full_like(z[::5], np.inf)])
    assert not rec.passed["stride_cka_mean"] and rec.diagnostics["codes_finite"] is False
    json.loads(rec.model_dump_json())                                 # writable as stability-failed.json


def test_a_record_of_another_spec_is_refused():
    z = _codes()
    ok = _dump(_record([z] * 3, fold="2015"))
    kw: dict[str, Any] = {"fold": "2015", "seeds": SEEDS[:3], "shas": _shas(3)}
    assert V3.stability_refusal(ok, **kw) is None
    ok["spec_id"] = "seq1-emb-v2"
    assert "seq1-emb-v3" in str(V3.stability_refusal(ok, **kw))


def test_identical_seeds_pass_every_bar_and_the_record_states_bars_values_and_shas():
    z = _codes()
    for fold, n in (("v0", 5), ("2015", 3)):
        rec = _record([z] * n, fold=fold)
        assert rec.all_pass and all(rec.passed.values()) and set(rec.passed) == set(V3.bars_for(fold))
        assert rec.values["cka_mean"] == pytest.approx(1.0) and rec.values["stride_cka_mean"] == pytest.approx(1.0)
        assert rec.bars == V3.bars_for(fold) and rec.seeds == tuple(SEEDS[:n]) and len(rec.artifact_sha256) == n
        assert rec.n_rows == len(z) and rec.n_stride == len(z[::5]) and len(rec.pairwise_cka) == n * (n - 1) // 2
        assert rec.val_losses == (0.85,) * n and rec.baselines_validation == BASE and rec.n_views == V3.PCA_VIEWS
        assert rec.spec_id == V3.SPEC_ID and set(rec.diagnostics) >= {"pc1_4_span_cc_min_min", "pc1_2_span_cc_min_min"}
        assert V3.stability_refusal(_dump(rec), fold=fold, seeds=SEEDS[:n], shas=_shas(n)) is None
    assert _record([z] * 5).values["val_loss_max"] == pytest.approx(0.85)
    assert _record([z] * 3, fold="2015").values["val_over_fit_mean_max"] == pytest.approx(0.85)


def test_each_bar_fails_on_its_own():
    z = _codes()
    rng = np.random.default_rng(9)
    noisy = z + rng.normal(size=z.shape) * 6.0                        # mean and pair CKA fall
    rec = _record([z, z.copy(), noisy])
    assert not rec.passed["cka_pair_min"] and not rec.passed["cka_mean"] and not rec.all_pass
    swap = z[:, [1, 0, 2, 3, 4, 5]] * np.array([5 / 3, 3 / 5, 1, 1, 1, 1])
    rec = _record([z, swap])
    assert rec.passed["pc1_2_span_cc_mean"] and not rec.passed["pc1_match_corr_min"]
    assert not rec.passed["pc2_match_corr_min"]
    rec = _record([z, z.copy(), swap])                                # one pair is enough: never averaged
    assert not rec.passed["pc1_match_corr_min"] and rec.values["pc1_match_corr_min"] < 0.1
    gold = np.zeros(len(z), bool)
    gold[:200] = True                                                 # the seeds disagree on gold rows only
    g = z.copy()
    g[gold] = rng.normal(size=(200, 6))
    rec = _record([z, g], gold=gold)
    assert rec.n_gold == 200 and rec.passed["cka_mean"] and not rec.passed["gold_cka_mean"]
    far = rng.normal(size=(600, 6))                                   # (f): the stride sample disagrees
    rec = _record([z, z.copy()], stride=[far, rng.normal(size=(600, 6))])
    assert rec.passed["cka_mean"] and not rec.passed["stride_cka_mean"]


def test_the_information_leg_holds_for_every_seed():
    z = _codes()
    rec = _record([z] * 5, losses=[0.85, 0.85, 0.8941, 0.85, 0.85])  # v0: one seed above 0.894
    assert not rec.passed["val_loss_max"] and rec.values["val_loss_max"] == pytest.approx(0.8941)
    assert _record([z] * 5, losses=[0.85] * 4 + [V3.VAL_LOSS_MAX_V0]).passed["val_loss_max"]   # at the bar
    rec = _record([z] * 5, losses=[0.85] * 5, base={"fit_mean": 1.0, "trailing_range": 0.85})
    assert not rec.passed["val_over_trailing_range_max"]              # equal to trailing range fails (strict)
    rec = _record([z] * 3, fold="2016", losses=[0.80, 0.80, 0.8901], base={"fit_mean": 1.0, "trailing_range": 1.1})
    assert not rec.passed["val_over_fit_mean_max"] and "val_loss_max" not in rec.values
    assert _record([z] * 3, fold="2016", losses=[0.80, 0.80, 0.89]).passed["val_over_fit_mean_max"]
    rec = _record([z] * 3, fold="2016", losses=[0.95, 0.95, 0.95], base={"fit_mean": 1.1, "trailing_range": 1.2})
    assert rec.all_pass                                               # a fold reads the ratio, not 0.894


def test_a_record_with_another_bar_a_false_value_or_other_shas_is_refused():
    z = _codes()
    shas = _shas(2)
    kw: dict[str, Any] = {"fold": "2015", "seeds": SEEDS[:2], "shas": shas}
    ok = _dump(_record([z, z.copy()], fold="2015"))
    assert V3.stability_refusal(ok, **kw) is None
    assert "missing" in str(V3.stability_refusal(None, **kw))
    loose = json.loads(json.dumps(ok))
    loose["bars"]["cka_mean"] = [">=", 0.6]
    assert "bars" in str(V3.stability_refusal(loose, **kw))
    assert "bars" in str(V3.stability_refusal(ok, fold="v0", seeds=SEEDS[:2], shas=shas))
    lie = json.loads(json.dumps(ok))
    lie["values"]["cka_mean"] = 0.69                                  # a passed flag is never trusted on its own
    assert "cka_mean" in str(V3.stability_refusal(lie, **kw))
    assert "artifact" in str(V3.stability_refusal(ok, fold="2015", seeds=SEEDS[:2], shas=["9" * 64, "1" * 64]))
    assert "seeds" in str(V3.stability_refusal(ok, fold="2015", seeds=SEEDS[1:3], shas=shas))
    nan = json.loads(json.dumps(ok))
    nan["values"]["cka_mean"] = None
    assert V3.stability_refusal(nan, **kw) is not None
    hidden = json.loads(json.dumps(ok))
    hidden["val_losses"][1] = 3.0                                     # values must follow from the per-seed losses
    assert "follow" in str(V3.stability_refusal(hidden, **kw))
    v0 = _dump(_record([z] * 5))
    assert V3.stability_refusal(v0, fold="v0", seeds=SEEDS, shas=_shas(5)) is None
    v0["sample_sha256"] = "f" * 64
    assert "STAB_SAMPLE_V0" in str(V3.stability_refusal(v0, fold="v0", seeds=SEEDS, shas=_shas(5)))


def test_stability_needs_two_seeds_and_the_same_rows():
    z = _codes()
    with pytest.raises(ValueError, match="2 seeds"):
        _record([z])
    with pytest.raises(ValueError, match="rows"):
        _record([z, z[:-1]])
