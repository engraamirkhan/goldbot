"""dp-v1's refit encoder `seq1-emb-v3` and its stability run gate (card docs/research/prereg-2026-11-29-deep-policy.md
§2.1, §11 CKA_MIN; the seq1-emb-v3 amendment and quant's sign-off ruling on it).

Why: seq1-emb-v2 failed its stability bar (5-seed mean linear CKA 0.690 against CKA_MIN 0.85), so no head may read its
PCs. v3 is v2 with **2 dims per view (6 in all)**; everything else (trunk, pretext, corpus, folds, embargo, seeds, PCA)
is v2's and is run through `seq1_emb_v2`'s machinery with `SPEC`. v2's spec stays in `seq1_emb_v2` for provenance.

The run gate (`stability`), on the fold's own pca_views draw (100k decisions' three views, `build_corpus`):
- (a) mean pairwise linear CKA >= CKA_MIN and (b) every pair >= CKA_PAIR_MIN, on the frozen sample `views[:20_000]`;
- (c) PC span, the signed statistic: per seed pair the MEAN canonical correlation between the two seeds' own PC1-4
  scores (and again PC1-2), then the mean over pairs, >= CANCORR_MIN; each seed's PCs are fit on its own codes of the
  sample, and a flat (missing) dimension counts as correlation 0. The min-of-min is a diagnostic, never a bar;
- (d) matched PCs: in every pair, |corr| of PC1 with PC1 and of PC2 with PC2 >= PC_CORR_MIN (a PC's sign is
  arbitrary across seeds);
- (e) gold only: mean pairwise CKA on the sample's XAUUSD rows (the per-row instrument tag) >= CKA_MIN;
- (f) mean pairwise CKA on the stride sample `views[::STAB_SAMPLE_STRIDE]` of the same draw >= CKA_MIN;
- information, per seed, never averaged: v0 every seed's validation loss <= VAL_LOSS_MAX_V0 and < the validation
  trailing-range baseline; a fold every seed's validation loss <= VAL_RATIO_MAX_FOLD x the fold's validation fit-mean
  baseline and < its trailing-range baseline. The out-of-fold loss never gates.
Non-finite codes fail every code leg (a failed record, never a crash). v0's `views[:20_000]` of the PCA_VIEWS draw must
hash to STAB_SAMPLE_V0 (the frozen sample v2's 0.690 was read on) before any v3 fit. v0 fits the card's five seeds; an
OOF fold its first FOLD_SEED_COUNT (3). The bars are the module constants below (amendment §5 names) and nowhere else;
a record of another spec, whose bars differ, whose values fail, or whose seeds and shas are not the fold's is refused
(`stability_refusal`, read by `dp_v1_train.load_fold`). A failed gate is terminal (amendment §4 kill rule): the
trainer and `load_fold` refuse a fit dir holding any `fold-*/stability-failed.json`, and nothing removes it.
"""
from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np

from goldbot.base import FrozenRecord
from goldbot.research import seq1_emb_v2 as V2
from goldbot.research import seq1_embed as E

SPEC_ID = "seq1-emb-v3"
DIM = 2
N_Z = DIM * len(V2.VIEWS)
SPEC = E.EmbedSpec(spec_id=SPEC_ID, base=V2.BASE, dim=DIM, pretext=V2.SPEC.pretext)
FOLD_SEED_COUNT = 3                       # an OOF fold fits the card's first three seeds; v0 all five

# ---------------------------------------------------------------------------------------------- the frozen bars
CKA_MIN = 0.85                            # (a), (e) gold only, (f) stride: mean pairwise linear CKA (card §11)
CKA_PAIR_MIN = 0.80                       # (b): every seed pair
CANCORR_MIN = 0.85                        # (c): mean over pairs of the mean canonical correlation, PC1-4 and PC1-2
PC_CORR_MIN = 0.90                        # (d): |corr| PC1-PC1 and PC2-PC2, every pair
VAL_LOSS_MAX_V0 = 0.894                   # information, v0: every seed's validation pretext loss
VAL_RATIO_MAX_FOLD = 0.890                # information, folds: every seed's loss / the fold's fit-mean baseline
BAR_CONSTANTS = frozenset({"CKA_MIN", "CKA_PAIR_MIN", "CANCORR_MIN", "PC_CORR_MIN", "VAL_LOSS_MAX_V0",
                           "VAL_RATIO_MAX_FOLD"})
PC_SPANS: tuple[int, ...] = (4, 2)
PC_MATCHED: tuple[int, ...] = (1, 2)
CC_RTOL = 1e-8                            # a basis direction below this share of the largest singular value is flat
PCA_VIEWS = 100_000                       # the pca_views draw a recorded fit reads (the frozen sample's draw)
STABILITY_N = 20_000                      # the frozen sample: views[:20_000] of the pca_views draw
STAB_SAMPLE_STRIDE = 5                    # (f): views[::5] of the same draw
STAB_SAMPLE_V0 = "c9f3de86b216e4329b1ba48505772b7ca8235964d1a381415121f06f94e797ad"   # sha256 of v0's views[:20_000]
GOLD = V2.GOLD

Op = Literal[">=", "<=", "<"]
_COMMON: dict[str, tuple[Op, float]] = {
    "cka_mean": (">=", CKA_MIN), "cka_pair_min": (">=", CKA_PAIR_MIN),
    "pc1_4_span_cc_mean": (">=", CANCORR_MIN), "pc1_2_span_cc_mean": (">=", CANCORR_MIN),
    "pc1_match_corr_min": (">=", PC_CORR_MIN), "pc2_match_corr_min": (">=", PC_CORR_MIN),
    "gold_cka_mean": (">=", CKA_MIN), "stride_cka_mean": (">=", CKA_MIN),
    "val_over_trailing_range_max": ("<", 1.0)}
BARS_V0: dict[str, tuple[Op, float]] = {**_COMMON, "val_loss_max": ("<=", VAL_LOSS_MAX_V0)}
BARS_FOLD: dict[str, tuple[Op, float]] = {**_COMMON, "val_over_fit_mean_max": ("<=", VAL_RATIO_MAX_FOLD)}


def bars_for(fold: str) -> dict[str, tuple[Op, float]]:
    """The frozen bars of a fold: v0's information leg is the absolute VAL_LOSS_MAX_V0, a fold's the ratio."""
    return dict(BARS_V0 if fold == "v0" else BARS_FOLD)


def _passes(op: str, value: float, bar: float) -> bool:
    if not isinstance(value, (int, float)) or not np.isfinite(value):
        return False
    return bool(value >= bar if op == ">=" else value <= bar if op == "<=" else value < bar)


# ---------------------------------------------------------------------------------------------- seeds
def fold_seeds(fold: str, spec: E.EmbedSpec = SPEC) -> list[int]:
    """v0: all the card's seeds; an OOF fold: the first FOLD_SEED_COUNT (each feeds the fold's stability record)."""
    seeds = list(spec.base.seeds)
    return seeds if fold == "v0" else seeds[:FOLD_SEED_COUNT]


def check_seed_count(fold: str, seeds: Sequence[int]) -> None:
    """Raise SystemExit before any fit unless v0 has the card's five seeds and a fold FOLD_SEED_COUNT."""
    want = len(V2.SPEC.base.seeds) if fold == "v0" else FOLD_SEED_COUNT
    if len(seeds) != want:
        raise SystemExit(f"refused: seq1-emb-v3 fold {fold} fits {want} seeds (the card's), not {len(seeds)} "
                         f"{list(seeds)}: the stability record needs every one")


def check_manifest_seeds(seeds: Sequence[int], fold: str) -> None:
    """Raise `run_manifest.ManifestError` unless `seeds` are the card's: all five for v0, the first three for a
    fold. The manifest records the seeds; it never chooses them."""
    from goldbot.research import run_manifest as RM
    if tuple(SPEC.base.seeds) != RM.CARD_SEEDS[SPEC_ID]:
        raise RM.ManifestError("run_manifest.CARD_SEEDS and seq1_emb_v3.SPEC disagree on the card's seeds")
    RM.check_seeds(SPEC_ID, f"seq1-emb-v3:{fold}", seeds, fold=fold != "v0")


# ---------------------------------------------------------------------------------------------- samples
def views_sha256(X: np.ndarray) -> str:
    """sha256 of a view sample as a .npy file (`np.save` of the float32 C-order array: header with dtype and shape,
    then the bytes), the form STAB_SAMPLE_V0 was taken in (checked against the regenerated v0 draw, 2026-12-02)."""
    buf = io.BytesIO()
    np.save(buf, np.ascontiguousarray(X, dtype=np.float32))
    return hashlib.sha256(buf.getvalue()).hexdigest()


def views_sha256_raw(X: np.ndarray) -> str:
    """sha256 of the float32 C-order bytes alone (no .npy header): recorded as a diagnostic beside `views_sha256`."""
    return hashlib.sha256(np.ascontiguousarray(X, dtype=np.float32).tobytes()).hexdigest()


def failed_gates(fit_dir: Path | str) -> list[Path]:
    """Every `fold-*/stability-failed.json` under a fit dir: any one closes the route (amendment §4 kill rule)."""
    return sorted(Path(fit_dir).expanduser().glob("fold-*/stability-failed.json"))


def spec_matches(spec: E.EmbedSpec) -> bool:
    """True when `spec` is seq1-emb-v3's SPEC, up to the thread count (which a fit may lower under load, ADR 0113 C1;
    it never changes the network)."""
    base = spec.base.model_copy(update={"threads": SPEC.base.threads})
    return spec.model_copy(update={"base": base}) == SPEC


def samples(views: np.ndarray, cells: np.ndarray | None) -> dict[str, Any]:
    """The two stability samples of a pca_views draw: the frozen head views[:STABILITY_N] (with its gold mask) and
    the stride views[::STAB_SAMPLE_STRIDE], each with its sha256."""
    head, stride = views[:STABILITY_N], views[::STAB_SAMPLE_STRIDE]
    if cells is None or len(cells) != len(views):
        raise ValueError("the view sample carries a per-row instrument tag (build_corpus views_cell); none given")
    gold = np.array([str(c).split(":")[0] == GOLD for c in cells[:STABILITY_N]], dtype=bool)
    return {"head": head, "stride": stride, "gold": gold, "head_sha256": views_sha256(head),
            "stride_sha256": views_sha256(stride), "head_sha256_raw_bytes": views_sha256_raw(head)}


def check_frozen_sample(head_sha256: str) -> None:
    """Raise SystemExit unless v0's regenerated views[:20_000] is the frozen sample (STAB_SAMPLE_V0)."""
    if head_sha256 != STAB_SAMPLE_V0:
        raise SystemExit(f"refused: v0's regenerated views[:{STABILITY_N}] hash {head_sha256[:12]}, not the frozen "
                         f"stability sample {STAB_SAMPLE_V0[:12]} (STAB_SAMPLE_V0): the corpus draw changed; no fit")


# ---------------------------------------------------------------------------------------------- the bars, computed
def _centred(a: np.ndarray) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    return x - x.mean(axis=0)


def _basis(x: np.ndarray) -> np.ndarray:
    """An orthonormal basis of the centred columns' span, truncated at CC_RTOL x the largest singular value (an
    exactly flat or collinear column adds no direction)."""
    u, s, _ = np.linalg.svd(_centred(x), full_matrices=False)
    keep = s > CC_RTOL * s[0] if len(s) and s[0] > 0 else np.zeros(len(s), dtype=bool)
    return u[:, keep]


def canonical_correlations(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """min(columns of a, columns of b) canonical correlations (descending) between the column spans of `a` and `b`
    on the same rows: the singular values of Ua' Ub over the truncated bases (`_basis`); a dimension either span
    lacks (a flat column) counts as correlation 0."""
    k = min(np.shape(a)[1], np.shape(b)[1])
    ua, ub = _basis(a), _basis(b)
    cc = np.linalg.svd(ua.T @ ub, compute_uv=False) if ua.shape[1] and ub.shape[1] else np.zeros(0)
    out = np.zeros(k)
    out[:min(k, len(cc))] = np.clip(cc[:k], 0.0, 1.0)
    return out


def pc_scores(z: np.ndarray, k: int) -> np.ndarray:
    """The first k principal-component scores of codes z (n, d), from their covariance (eigh), largest first."""
    c = _centred(z)
    ev, vec = np.linalg.eigh(c.T @ c / max(len(c) - 1, 1))
    return c @ vec[:, np.argsort(ev)[::-1][:k]]


def pc_span_cc(a: np.ndarray, b: np.ndarray, k: int) -> float:
    """The mean canonical correlation between two seeds' own PC1..k scores (leg c's per-pair statistic): 1 = the same
    k-dim subspace."""
    return float(canonical_correlations(pc_scores(a, k), pc_scores(b, k)).mean())


def pc_span_cc_min(a: np.ndarray, b: np.ndarray, k: int) -> float:
    """The smallest of those canonical correlations (a diagnostic only, never a bar)."""
    return float(canonical_correlations(pc_scores(a, k), pc_scores(b, k)).min())


def matched_pc_corr(a: np.ndarray, b: np.ndarray, j: int) -> float:
    """|corr| of seed a's PC j with seed b's PC j (sign-free)."""
    pa, pb = pc_scores(a, j)[:, j - 1], pc_scores(b, j)[:, j - 1]
    sa, sb = pa.std(), pb.std()
    return float(abs(np.corrcoef(pa, pb)[0, 1])) if sa > 0 and sb > 0 else 0.0


class StabilityRecord(FrozenRecord):
    """One fold's stability run gate: the frozen bars, the values, pass per bar, and what they were read on."""
    spec_id: str = SPEC_ID
    fold: str
    seeds: tuple[int, ...]
    artifact_sha256: tuple[str, ...]
    sample: str = f"views[:{STABILITY_N}] and views[::{STAB_SAMPLE_STRIDE}] of the fold's pca_views draw"
    sample_sha256: str
    stride_sha256: str
    n_views: int                                          # the pca_views draw's size (PCA_VIEWS for a recorded fit)
    n_rows: int
    n_stride: int
    n_gold: int
    pairwise_cka: tuple[float, ...]
    val_losses: tuple[float, ...]
    baselines_validation: dict[str, float]
    values: dict[str, float]
    bars: dict[str, tuple[Op, float]]
    passed: dict[str, bool]
    all_pass: bool
    diagnostics: dict[str, Any]                           # non-gating: min-of-min span cc, codes_finite
    code_sha: str
    code_dirty: bool


def _pairs(n: int) -> list[tuple[int, int]]:
    return [(i, j) for i in range(n) for j in range(i + 1, n)]


def information(fold: str, val_losses: Sequence[float], baselines: Mapping[str, float]) -> dict[str, float]:
    """The information leg's values, the worst seed (never an average): every seed's loss over the validation
    trailing-range baseline, and v0's largest loss or a fold's largest loss over the fit-mean baseline."""
    loss = np.asarray(val_losses, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = {"val_over_trailing_range_max": float(np.max(loss / float(baselines["trailing_range"])))}
        if fold == "v0":
            out["val_loss_max"] = float(np.max(loss))
        else:
            out["val_over_fit_mean_max"] = float(np.max(loss / float(baselines["fit_mean"])))
    return out


def stability(embs: Sequence[np.ndarray], *, embs_stride: Sequence[np.ndarray], gold: np.ndarray,
              val_losses: Sequence[float], baselines: Mapping[str, float], seeds: Sequence[int],
              shas: Sequence[str], fold: str, n_views: int, sample_sha256: str, stride_sha256: str,
              code_sha: str, code_dirty: bool) -> StabilityRecord:
    """Every bar of `bars_for(fold)` on the seeds' codes of the frozen sample (`embs`, one (n, N_Z) per seed, same
    rows) and of the stride sample (`embs_stride`): CKA legs are means over pairs (and the pair minimum), leg (c) the
    mean over pairs of the per-pair mean canonical correlation, leg (d) the worst pair, the information leg the worst
    seed. Non-finite codes fail every code leg (NaN values). Reads codes and pretext losses only."""
    if len(embs) < 2 or len(embs_stride) != len(embs):
        raise ValueError(f"stability needs at least 2 seeds' codes on both samples, got {len(embs)} and "
                         f"{len(embs_stride)}")
    if len({len(e) for e in embs}) != 1 or len({len(e) for e in embs_stride}) != 1:
        raise ValueError("stability: every seed's codes must cover the same rows")
    g = np.asarray(gold, dtype=bool)
    if len(g) != len(embs[0]):
        raise ValueError("stability: the gold mask must cover the sample's rows")
    pr = _pairs(len(embs))
    nan = float("nan")
    finite = all(bool(np.isfinite(e).all()) for e in (*embs, *embs_stride))
    values: dict[str, float] = {}
    diagnostics: dict[str, Any] = {"codes_finite": finite}
    cka: list[float] = []
    if finite:
        cka = [E.linear_cka(embs[i], embs[j]) for i, j in pr]
        values.update({"cka_mean": float(np.mean(cka)), "cka_pair_min": float(np.min(cka))})
        for k in PC_SPANS:
            values[f"pc1_{k}_span_cc_mean"] = float(np.mean([pc_span_cc(embs[i], embs[j], k) for i, j in pr]))
            diagnostics[f"pc1_{k}_span_cc_min_min"] = min(pc_span_cc_min(embs[i], embs[j], k) for i, j in pr)
        for j_ in PC_MATCHED:
            values[f"pc{j_}_match_corr_min"] = min(matched_pc_corr(embs[i], embs[j], j_) for i, j in pr)
        values["gold_cka_mean"] = (float(np.mean([E.linear_cka(embs[i][g], embs[j][g]) for i, j in pr]))
                                   if g.sum() > N_Z else nan)
        values["stride_cka_mean"] = float(np.mean([E.linear_cka(embs_stride[i], embs_stride[j]) for i, j in pr]))
    else:                                                 # never a PCA of non-finite codes: every code leg fails
        values.update({k: nan for k in ("cka_mean", "cka_pair_min", "gold_cka_mean", "stride_cka_mean",
                                        *(f"pc1_{k}_span_cc_mean" for k in PC_SPANS),
                                        *(f"pc{j}_match_corr_min" for j in PC_MATCHED))})
    values.update(information(fold, val_losses, baselines))
    bars = bars_for(fold)
    passed = {k: _passes(op, values[k], bar) for k, (op, bar) in bars.items()}
    return StabilityRecord(fold=fold, seeds=tuple(int(s) for s in seeds), artifact_sha256=tuple(shas),
                           sample_sha256=sample_sha256, stride_sha256=stride_sha256, n_views=int(n_views),
                           n_rows=len(embs[0]), n_stride=len(embs_stride[0]), n_gold=int(g.sum()),
                           pairwise_cka=tuple(cka), val_losses=tuple(float(x) for x in val_losses),
                           baselines_validation={k: float(baselines[k]) for k in ("fit_mean", "trailing_range")},
                           values=values, bars=bars, passed=passed, all_pass=all(passed.values()),
                           diagnostics=diagnostics, code_sha=code_sha, code_dirty=code_dirty)


def stability_refusal(rec: Mapping[str, Any] | None, *, fold: str, seeds: Sequence[int],
                      shas: Sequence[str]) -> str | None:
    """Why a fold's stability record does not admit its encoder, or None. Refused: no record; a record of another
    spec; bars other than `bars_for(fold)`; seeds or artifact shas other than the fold's; information values that do
    not follow from the recorded per-seed losses and baselines; v0 read on a sample other than STAB_SAMPLE_V0; any
    value failing its bar (re-checked here: a recorded `passed` flag is never trusted on its own)."""
    if not isinstance(rec, Mapping):
        return "the stability record is missing (an encoder without a passing stability run gate is never read)"
    if rec.get("spec_id") != SPEC_ID:
        return f"the record is not seq1-emb-v3's (spec_id {rec.get('spec_id')!r})"
    want = json.loads(json.dumps(bars_for(fold)))
    if rec.get("bars") != want:
        return f"the record's bars {rec.get('bars')} are not the frozen bars {want}"
    if list(rec.get("seeds") or []) != list(seeds):
        return f"the record's seeds {rec.get('seeds')} are not the fold's {list(seeds)}"
    if list(rec.get("artifact_sha256") or []) != list(shas):
        return "the record's artifact shas are not the fold's encoders"
    if fold == "v0" and rec.get("sample_sha256") != STAB_SAMPLE_V0:
        return f"v0's record was read on sample {str(rec.get('sample_sha256'))[:12]}, not STAB_SAMPLE_V0"
    values = rec.get("values") or {}
    try:
        info = information(fold, rec["val_losses"], rec["baselines_validation"])
    except (KeyError, TypeError, ValueError):
        return "the record carries no per-seed validation losses and baselines"
    if len(rec["val_losses"]) != len(seeds):
        return "the record's validation losses do not cover every seed"
    for k, v in info.items():
        if not (isinstance(values.get(k), (int, float)) and np.isclose(values[k], v, rtol=0, atol=1e-12)):
            return f"the record's {k} {values.get(k)} does not follow from its per-seed losses ({v})"
    failed = [f"{k} {values.get(k)} (bar {op} {bar})" for k, (op, bar) in bars_for(fold).items()
              if not _passes(op, values.get(k), bar)]           # type: ignore[arg-type]
    if failed:
        return "stability bars failed: " + ", ".join(failed)
    return None


__all__ = ["BARS_FOLD", "BARS_V0", "BAR_CONSTANTS", "CANCORR_MIN", "CC_RTOL", "CKA_MIN", "CKA_PAIR_MIN", "DIM",
           "FOLD_SEED_COUNT", "N_Z", "PCA_VIEWS", "PC_CORR_MIN", "PC_MATCHED", "PC_SPANS", "SPEC", "SPEC_ID",
           "STABILITY_N", "STAB_SAMPLE_STRIDE", "STAB_SAMPLE_V0", "VAL_LOSS_MAX_V0", "VAL_RATIO_MAX_FOLD",
           "StabilityRecord", "bars_for", "canonical_correlations", "check_frozen_sample", "check_manifest_seeds",
           "check_seed_count", "failed_gates", "fold_seeds", "information", "matched_pc_corr", "pc_scores",
           "pc_span_cc", "pc_span_cc_min", "samples", "spec_matches", "stability", "stability_refusal",
           "views_sha256", "views_sha256_raw"]
