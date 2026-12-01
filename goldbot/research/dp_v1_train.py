"""dp-v1's E1 entry and S1 size heads trainer (card docs/research/prereg-2026-11-29-deep-policy.md rev 2: §2.2, §2.3,
§3, §4 step 2c, §5, §10, §11; ADR 0113 C1). The driver is scripts/research/dp_v1_train.py.

What the card fixes and where it lives here:
- **K first** (§5 "K booking", §10 "K 2, booked at fit"): "the two rows (`dp-v1:E1`, `dp-v1:S1`, rule_ref this file)
  are written before any OOF statistic". `require_k_booked` refuses a fit (`KNotBooked`) unless the named registry
  rows include a trial (`registry.is_trial`) with config `K_CONFIG[head]` and rule_ref `PREREG` for BOTH heads.
  `record_heads` checks the booked rows again, so no library caller can record a head without them. This module
  never writes the registry: the evaluator books the rows on the brain after `check_budget`.
- **Learn only** (§5 Windows): "decisions **and horizon ends** in 2010-01-01..2017-12-31 23:59 UTC. A raising
  `WindowBreach` fires for any row at or after 2018-01-01 or before 2010-01-01"; and (§2.1, §7, quant change 4)
  "2018-01..2026-09 always raises". `assert_learn` raises `DpWindowBreach` (never `assert`) naming the window hit
  (confirm, the holdout, after the holdout); `holdout_guard.refuse` runs behind it. The design file a rebuild reads is
  checked again on load.
- **Offsets** (§2.2, Q3): "ĝ_v4,arm is the sr-v4 ridge of the same fold, cross-fitted on training rows over 5 inner
  day-block folds with the same purge. OOF scoring uses the fold's full-training v4 fit." `v4_offsets` calls
  `sr_v4.train_mask` and `sr_v4.fit` (read, never changed): a training row's offset comes from a v4 fit that did not
  see its inner block nor any row whose label overlaps it (purged on horizon end, embargoed by the arm's sr-v4
  embargo); a test row's from the fold's full-training fit.
- **Columns** (§3 "Columns (frozen)", §11 `COLS_E1`, `COLS_S1`): E1 "intercept, PC1, side·PC1, PC2, side·PC2"; S1
  "intercept, PC1..PC4". 5 columns each including the intercept (charge A, ρ 0.268, Q2).
- **Model** (§2.2, §2.3): "a closed-form ridge with λ = 540 effective rows, uniqueness weights normalised to
  Σw = n_eff, and the gross r2 label clipped at ±10 R" (`fit_ridge`, the algebra of `objective.fit_offset` with an
  offset term: weighted standardisation, intercept unpenalised). E1 fits clip(gross) − ĝ_v4,cf on its 4 columns. S1
  fits "log((gross − ĝ_v4,cross-fitted)² + 0.01)" on PC1..PC4: "the residual comes from the cross-fitted v4 offset,
  **never from E1's output** (Q4)". `fit_s1` never receives E1. σ_ref "is the 25th percentile of σ̂ on the training
  fold"; f = clamp(σ_ref/σ̂, F_MIN, 1), and a non-finite f is 1 (§7 ladder, "S1, or a non-finite f": f = 1).
- **Uniqueness and n_eff** (§3): "u is the López de Prado uniqueness over [decision, horizon end), with concurrency
  counted across all 9 arms"; n_eff = min(Σu, Kish(u)) / [1 + (m̄ − 1)·ρ] at ρ = `RHO` (charge A), via `sr_v4.n_eff`.
- **Folds** (§5): expanding yearly OOF 2014-17 as sr-v4 §4; each fold's PCs come from that fold's own encoder and PCA
  (`load_fold`), which must record the cutoff y-01-01 minus the 97.6 d fold embargo (`FOLD_EMBARGO`,
  `seq1_emb_v2.fold_embargo`): "the fold-2014 encoder's corpus holds no bar inside the fold embargo (raises)". v0 is
  fit on all of 2010-17 with the served v0 encoder (cutoff 2018-01-01).
- **Artifact** (ADR 0106 §7, ADR 0109): `DpHeadsArtifact` carries its own content sha256 and the encoder and PCA
  shas; `record_heads` writes the design (no market data leaves the Mac: the design lives under the caller's data
  root, ADR 0048) and records the run through `run_manifest.fit_and_record` with the builder `build`, so
  `run_manifest.rebuild` reproduces the bytes exactly.

Not here: the §5 leak suite on dp scores, the §6 history read (bootstrap, verdicts, GBT comparator) and serving
(exit_policy.DpHeads); this module scores OOF candidates without writing a label.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.data import holdout_guard
from goldbot.data.timeutil import utc_index
from goldbot.research import history_rows as HR
from goldbot.research import model_quality as MQ
from goldbot.research import objective as O
from goldbot.research import run_manifest as RM
from goldbot.research import seq1_emb_v2 as V
from goldbot.research import seq1_embed as E
from goldbot.research import sr_v4 as V4
from goldbot.research.registry import is_trial
from goldbot.research.seq1_np import NpEncoder, load_pca
from goldbot.risk import sizing

# ---------------------------------------------------------------------------------------------- §11 frozen constants
SPEC_VERSION = "dp-v1"
ENCODER_SPEC = V.SPEC_ID                           # "seq1-emb-v2"
PREREG = "docs/research/prereg-2026-11-29-deep-policy.md"
HEADS: tuple[str, ...] = ("E1", "S1")
K_CONFIG: dict[str, dict[str, str]] = {h: {"spec": SPEC_VERSION, "head": h} for h in HEADS}   # §5: dp-v1:E1, dp-v1:S1
COLS_E1: tuple[str, ...] = ("pc1", "side_pc1", "pc2", "side_pc2")    # + the intercept: 5 columns (§3, Q2 charge A)
COLS_S1: tuple[str, ...] = ("pc1", "pc2", "pc3", "pc4")              # + the intercept: 5 columns
N_COLUMNS = 5                                      # §3: "5 columns including the intercept"
PCS: tuple[str, ...] = ("pc1", "pc2", "pc3", "pc4")
LAMBDA_ROWS = 540.0                                # §11 LAMBDA_ROWS
RILEY_PER_PARAM = 430                              # §11 RILEY_PER_PARAM (reported per fold, §3 rule)
RHO = 0.268                                        # §11 CHARGE A: Σu-weighted D-12-xt binding, floored at 0.25
F_MIN = sizing.SIZE_SCALE_MIN                      # §11 F_MIN 0.25 (the gate clamps with the same constant)
SIGMA_REF_Q = 0.25                                 # §11 SIGMA_REF_Q
S1_EPS = 0.01                                      # §2.3: log((gross − ĝ_v4,cf)² + 0.01)
INNER_FOLDS = 5                                    # §2.2: "5 inner day-block folds with the same purge"
OOF_YEARS: tuple[int, ...] = (2014, 2015, 2016, 2017)
SEED = 20261129                                    # §11 SEED (the manifest's seed list is fixed by its key)
FOLD_EMBARGO = pd.Timedelta(days=97, hours=14, minutes=24)   # §2.1 max(1d view span + 5 d hold, xl-v1 2H) = 97.6 d
LEARN_FROM = HR.LEARN_FROM                         # 2010-01-01
SEAL = HR.SEAL                                     # 2018-01-01: confirm starts here
SEALED_UNTIL = holdout_guard.HOLDOUT_END           # 2026-10-01: 2018-01..2026-09 always raises
BUILDER = "goldbot.research.dp_v1_train:build"
MODEL = "dp-v1:heads"
FAMILY: MQ.ModelFamily = "A"                       # card §1 aims: family A (encoder) heads
DESIGN_COLUMNS: tuple[str, ...] = ("candidate_id", "arm", "session_day", "decision_utc", "horizon_end_utc", "side",
                                   "gross", "g_v4", *PCS)
FROZEN: dict[str, Any] = {"lambda_rows": LAMBDA_ROWS, "rho": RHO, "f_min": F_MIN, "sigma_ref_q": SIGMA_REF_Q,
                          "s1_eps": S1_EPS, "cols_e1": list(COLS_E1), "cols_s1": list(COLS_S1),
                          "clip_r": O.CLIP_R, "inner_folds": INNER_FOLDS}

Fold = str                                         # "2014".."2017" or "v0"


class KNotBooked(V4.KNotBooked):
    """A head fit asked for without both dp-v1 K rows booked in the registry (card §5, §10)."""


class DpWindowBreach(HR.WindowBreach):
    """A row reaching outside learn 2010-01-01..2017-12-31, including any in 2018-01..2026-09 (card §5, §2.1)."""


class EncoderRefused(ValueError):
    """A fold encoder whose fit dir does not prove the fold's cutoff, embargo, seed or shas (card §2.1, §5)."""


# ---------------------------------------------------------------------------------------------- K booked first
def require_k_booked(refs: str | None, registry_rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """{head: booked row} for E1 and S1 from `refs` (comma-separated trial numbers, config hashes or timestamps of
    registry rows). Each named row must be a trial (not a pre-registration, withdrawal or verdict) whose config is
    `K_CONFIG[head]` and whose rule_ref is this card; a head without one refuses the whole fit (KNotBooked)."""
    if refs is None or not refs.strip():
        raise KNotBooked("dp-v1: a head fit needs --k-booked naming the dp-v1:E1 and dp-v1:S1 registry rows (card §5, "
                         "§10: K 2 is booked on the brain after check_budget, before any OOF statistic); none given")
    want = [r.strip() for r in refs.split(",") if r.strip()]
    out: dict[str, dict[str, Any]] = {}
    for row in registry_rows:
        named = any(ref in (str(row.get("trial")), str(row.get("config_hash")), str(row.get("ts"))) for ref in want)
        cfg = row.get("config") or {}
        head = cfg.get("head")
        if (named and is_trial(dict(row)) and head in K_CONFIG and dict(cfg) == K_CONFIG[head]
                and row.get("rule_ref") == PREREG):
            out[str(head)] = dict(row)
    missing = [h for h in HEADS if h not in out]
    if missing:
        raise KNotBooked(f"dp-v1: no booked trial row among --k-booked {refs!r} for {', '.join(missing)} (each needs "
                         f"config {{'spec': 'dp-v1', 'head': <head>}}, rule_ref {PREREG}, a trial status): refused "
                         "before any row is read")
    return out


def k_refs(booked: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """The booked rows as recorded in the artifact and manifest: '<head>:<trial>:<config_hash>'."""
    for h in HEADS:
        row = booked.get(h)
        if row is None or not is_trial(dict(row)) or dict(row.get("config") or {}) != K_CONFIG[h] \
                or row.get("rule_ref") != PREREG:
            raise KNotBooked(f"dp-v1: the {h} K row is not booked (card §10); nothing is recorded")
    return [f"{h}:{booked[h].get('trial')}:{booked[h].get('config_hash')}" for h in HEADS]


# ---------------------------------------------------------------------------------------------- the seal
def _window_name(t: pd.Timestamp) -> str:
    if t < LEARN_FROM:
        return "before learn (test_old and earlier)"
    if t < holdout_guard.HOLDOUT_START:
        return "confirm 2018-01..2025-09"
    if t < SEALED_UNTIL:
        return "the holdout 2025-10..2026-09"
    return "after the holdout (learning versions only, never this trainer)"


def assert_learn(rows: pd.DataFrame, *, what: str = "dp-v1 rows") -> None:
    """Every row decided in [2010-01-01, 2018-01-01) with its horizon end (and label exit, when present) before
    2018-01-01; anything else raises DpWindowBreach naming the window it reached, then the holdout guard."""
    if not len(rows):
        return
    for col in ("decision_utc", "horizon_end_utc", "label_exit_utc"):
        if col not in rows.columns:
            if col == "label_exit_utc":
                continue
            raise DpWindowBreach(f"{what} without {col}: the learn seal cannot be checked")
        t = pd.DatetimeIndex(pd.to_datetime(rows[col], utc=True))
        if bool(np.asarray(t.isna()).any()):
            raise DpWindowBreach(f"{what}: {col} unknown on some row: the learn seal cannot be checked")
        bad = np.asarray(t >= SEAL)
        if col == "decision_utc":
            bad |= np.asarray(t < LEARN_FROM)
        if bad.any():
            first = t[bad].min()
            raise DpWindowBreach(f"{what}: {int(bad.sum())} row(s) with {col} outside learn 2010-01-01..2017-12-31, "
                                 f"first {first} in {_window_name(first)} (2018-01..2026-09 always raises): refused")
        holdout_guard.refuse(t, what=f"{what} {col}")


# ---------------------------------------------------------------------------------------------- fold encoders
def fold_name(fold: int | None) -> Fold:
    return "v0" if fold is None else str(int(fold))


def load_fold(fit_dir: Path | str, fold: Fold) -> NpEncoder:
    """The fold's encoder + PCA (torch-free) from the seq1-emb-v2 fit dir (`<fit_dir>/fold-<fold>/`), refused
    (EncoderRefused) unless its summary records the fold's cutoff (y-01-01 − 97.6 d; v0 2018-01-01) and the 97.6 d
    embargo, the card's first seed, the artifact's and the PCA's sha, and no label read."""
    d = Path(fit_dir).expanduser() / f"fold-{fold}"
    try:
        summary = json.loads((d / "summary.json").read_text())
        manifest = json.loads((d / "manifest.json").read_text())
    except (OSError, ValueError) as exc:
        raise EncoderRefused(f"fold {fold}: no readable summary/manifest in {d} ({exc}); has the fit finished?") \
            from exc
    oof = None if fold == "v0" else int(fold)
    if oof is not None and oof not in OOF_YEARS:
        raise EncoderRefused(f"fold {fold} is not an OOF year {OOF_YEARS} or v0")
    want_cut = V.fold_cutoff(oof)
    got_cut = pd.Timestamp(summary.get("cutoff"))
    if got_cut != want_cut:
        raise EncoderRefused(f"fold {fold}: the encoder's corpus cutoff {got_cut} is not {want_cut} (y-01-01 − the "
                             f"{FOLD_EMBARGO} fold embargo): a test decision's views may hold a pretext target")
    if pd.Timedelta(summary.get("embargo")) != FOLD_EMBARGO:
        raise EncoderRefused(f"fold {fold}: embargo {summary.get('embargo')} is not {FOLD_EMBARGO}")
    seed = RM.CARD_SEEDS[ENCODER_SPEC][0]
    if list(summary.get("seeds", [])[:1]) != [seed]:
        raise EncoderRefused(f"fold {fold}: the served seed {summary.get('seeds')} is not the card's first {seed}")
    if manifest.get("labels_read") != 0:
        raise EncoderRefused(f"fold {fold}: the encoder manifest does not record labels_read 0")
    art = E.load((d / f"encoder-seed{seed}.json").read_text())
    pca = load_pca((d / "pca.json").read_text())
    if art.seed != seed or art.sha256 != summary["artifact_sha256"][0] or art.sha256 not in manifest["artifact_sha256"]:
        raise EncoderRefused(f"fold {fold}: encoder {art.sha256[:12]} is not the summary's and manifest's")
    if pca.sha256 != (summary.get("pca") or {}).get("sha256") or pca.sha256 != manifest.get("pca_sha256"):
        raise EncoderRefused(f"fold {fold}: PCA {pca.sha256[:12]} is not the summary's and manifest's")
    if pca.n_components < len(PCS):
        raise EncoderRefused(f"fold {fold}: the PCA has {pca.n_components} components, the heads read {len(PCS)}")
    return NpEncoder.from_artifact(art, pca)


VALID = V.S.CHANNELS.index("valid")


def views(prep: Mapping[str, V.Prepared], native: str, decision_utc: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    """(X (n, 3, C, 64), full (n,)): `seq1_emb_v2.view_inputs`, and full only when every view is 64 valid bars,
    the rule serving applies (`dp_serve.DpServe.pcs`: "a short (zero-padded) view is never served"), so the heads
    train on exactly the population they will score."""
    X, ok = V.view_inputs(prep, native, decision_utc)
    return X, ok & X[:, :, VALID, :].all(axis=(1, 2)).astype(bool)


def pcs_frame(enc: NpEncoder, X: np.ndarray, full: np.ndarray, candidate_id: Sequence[str] | np.ndarray, *,
              chunk: int = 20_000) -> pd.DataFrame:
    """PC1..PC4 per candidate with full views (indexed by candidate_id); others are left out (counted by callers)."""
    idx = np.flatnonzero(full)
    out = np.empty((len(idx), len(PCS)))
    for a in range(0, len(idx), chunk):
        sl = idx[a:a + chunk]
        out[a:a + len(sl)] = enc.pcs(X[sl])[:, :len(PCS)]
    return pd.DataFrame(out, columns=list(PCS), index=pd.Index(np.asarray(candidate_id)[idx], name="candidate_id"))


# ---------------------------------------------------------------------------------------------- offsets
def inner_blocks(rows: pd.DataFrame, k: int = INNER_FOLDS) -> np.ndarray:
    """Per row its inner block 0..k-1: the rows' session days, sorted, cut into k contiguous runs."""
    days = rows["session_day"].astype(str).to_numpy()
    uniq = np.unique(days)
    block_of = {d: i for i, part in enumerate(np.array_split(uniq, min(k, len(uniq)))) for d in part}
    return np.array([block_of[d] for d in days], dtype=np.int64)


def inner_train_mask(rows: pd.DataFrame, block: np.ndarray, b: int, embargo_days: int) -> np.ndarray:
    """Rows a v4 fit for inner block `b` may read: outside the block, and purged on either side: horizon end before
    the block's first decision minus the embargo, or decided at or after its last horizon end plus the embargo."""
    dec = utc_index(rows["decision_utc"])
    end = utc_index(rows["horizon_end_utc"])
    inb = block == b
    lo = dec[inb].min()
    hi = end[inb].max()
    emb = pd.Timedelta(days=int(embargo_days))
    return np.asarray(~inb & ((end < lo - emb) | (dec >= hi + emb)))


def v4_offsets(train: pd.DataFrame, test: pd.DataFrame | None, arm: str, order: Sequence[str],
               cfg: V4.SelfRetrainV4Settings = V4.CARD) -> tuple[np.ndarray, np.ndarray | None]:
    """(ĝ_v4 cross-fitted on `train`, ĝ_v4 of the full-training fit on `test`): card §2.2, Q3."""
    tf = V4.NATIVE_TF[arm]
    block = inner_blocks(train)
    g = np.full(len(train), np.nan)
    for b in np.unique(block):
        m = inner_train_mask(train, block, int(b), cfg.embargo_days[arm])
        fit_rows = train[m]
        if not len(fit_rows):
            raise ValueError(f"{arm}: inner block {b} leaves no v4 training rows after the purge")
        g[block == b] = V4.fit(fit_rows, order, cfg, tf).predict_gross(V4.design(train[block == b], order))
    gt = None
    if test is not None:
        gt = V4.fit(train, order, cfg, tf).predict_gross(V4.design(test, order)) if len(test) else np.zeros(0)
    return g, gt


def fold_rows(rows: pd.DataFrame, arm: str, fold: int | None,
              cfg: V4.SelfRetrainV4Settings = V4.CARD) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(train, test) of one arm: sr-v4's purged, embargoed walk-forward (`sr_v4.train_mask`) for an OOF year, or
    v0's every row whose horizon ends before 2018 (`sr_v4.v0_rows`) with no test rows."""
    if fold is None:
        return V4.v0_rows(rows).reset_index(drop=True), rows.iloc[:0]
    m = V4.train_mask(rows, fold, cfg.embargo_days[arm])
    test = np.asarray(utc_index(rows["decision_utc"]).year == fold)
    return rows[m].reset_index(drop=True), rows[test].reset_index(drop=True)


def _frame(r: pd.DataFrame, arm: str, g: np.ndarray, pcs: pd.DataFrame) -> pd.DataFrame:
    p = pcs.reindex(r["candidate_id"].astype(str).to_numpy())
    out = pd.DataFrame({"candidate_id": r["candidate_id"].astype(str).to_numpy(), "arm": arm,
                        "session_day": r["session_day"].astype(str).to_numpy(),
                        "decision_utc": utc_index(r["decision_utc"]), "horizon_end_utc": utc_index(r["horizon_end_utc"]),
                        "side": r["side"].to_numpy(float), "gross": r[V4.GROSS].to_numpy(float), "g_v4": g})
    for c in PCS:
        out[c] = p[c].to_numpy(float)
    return out


@dataclass(frozen=True)
class Design:
    """One fold's head design: training rows (cross-fitted ĝ_v4) and test rows (full-fit ĝ_v4, decision-time cost),
    with the rows left out for lack of full views counted per arm."""
    fold: Fold
    train: pd.DataFrame
    test: pd.DataFrame
    no_views: dict[str, int]


def head_design(rows_by_arm: Mapping[str, pd.DataFrame], orders: Mapping[str, Sequence[str]],
                pcs_by_arm: Mapping[str, pd.DataFrame], *, fold: int | None, dc: V4.DecisionCost,
                cfg: V4.SelfRetrainV4Settings = V4.CARD) -> Design:
    """The pooled design of one fold. Per arm: its learn rows (sealed by `assert_learn`), sr-v4's fold split, the
    cross-fitted offsets on the training rows and the full-fit offsets and history cost(x) on the test rows; then the
    fold encoder's PCs. Offsets are fit on every training row of the arm (the v4 population); a row without full
    views is then left out of the heads (counted), as serving would score it with no PCs."""
    trains, tests, no_views = [], [], {}
    for arm, rows in rows_by_arm.items():
        assert_learn(rows, what=f"dp-v1 {arm} rows")
        train, test = fold_rows(rows, arm, fold, cfg)
        g_tr, g_te = v4_offsets(train, test if len(test) else None, arm, orders[arm], cfg)
        pcs = pcs_by_arm[arm]
        tr = _frame(train, arm, g_tr, pcs)
        has = np.asarray(pd.Index(train["candidate_id"].astype(str)).isin(pcs.index.astype(str)))
        n_drop = int((~has).sum())
        trains.append(tr[has])
        if len(test):
            te = _frame(test, arm, np.asarray(g_te), pcs)
            te["cost_x"] = V4.history_cost_x(test, night_share=V4.night_share_of(train, dc), dc=dc)
            te["year"] = int(fold) if fold is not None else 0
            has_t = np.asarray(pd.Index(test["candidate_id"].astype(str)).isin(pcs.index.astype(str)))
            n_drop += int((~has_t).sum())
            tests.append(te[has_t])
        no_views[arm] = n_drop
    train_df = pd.concat(trains, ignore_index=True).sort_values(["decision_utc", "candidate_id"], kind="stable")
    test_df = (pd.concat(tests, ignore_index=True).sort_values(["decision_utc", "candidate_id"], kind="stable")
               if tests else pd.DataFrame(columns=[*DESIGN_COLUMNS, "cost_x", "year"]))
    return Design(fold=fold_name(fold), train=train_df.reset_index(drop=True)[list(DESIGN_COLUMNS)],
                  test=test_df.reset_index(drop=True), no_views=no_views)


# ---------------------------------------------------------------------------------------------- the heads
class LinearHead(FrozenRecord):
    """A ridge head on standardised columns: intercept + ((x − center) / scale) · coef."""
    head: Literal["E1", "S1"]
    columns: tuple[str, ...]
    center: tuple[float, ...]
    scale: tuple[float, ...]
    coef: tuple[float, ...]
    intercept: float

    def predict(self, X: np.ndarray) -> np.ndarray:
        M = np.asarray(X, dtype=float)
        return self.intercept + ((M - np.asarray(self.center)) / np.asarray(self.scale)) @ np.asarray(self.coef)


def fit_ridge(X: np.ndarray, y: np.ndarray, weights: np.ndarray, *, offset: np.ndarray | None = None,
              lam0: float = LAMBDA_ROWS, design_effect: float = 1.0) -> tuple[np.ndarray, np.ndarray, np.ndarray,
                                                                                float]:
    """`objective.fit_offset`'s algebra with an offset: minimise Σ w̃ (y − offset − b − zβ)² + λ0 ||β||², w̃ the
    weights normalised to Σw̃ = Kish / design effect (= n_eff), z the columns standardised with w̃, b unpenalised.
    Returns (center, scale, coef, intercept). A non-finite input or solution raises."""
    M = np.asarray(X, dtype=float)
    t = np.asarray(y, dtype=float) - (0.0 if offset is None else np.asarray(offset, dtype=float))
    w = np.asarray(weights, dtype=float)
    if not (len(M) == len(t) == len(w)) or not len(t):
        raise ValueError("fit_ridge: X, y and weights need the same, non-zero length")
    if not (np.isfinite(M).all() and np.isfinite(t).all() and np.isfinite(w).all()):
        raise ValueError("fit_ridge: columns, target and weights must be finite")
    wn = O.normalise_weights(w, design_effect)
    sw = float(wn.sum())
    center = (wn @ M) / sw
    sd = np.sqrt((wn @ (M - center) ** 2) / sw)
    scale = np.where(sd > 0, sd, 1.0)
    Z = np.column_stack([np.ones(len(M)), (M - center) / scale])
    A = Z.T @ (Z * wn[:, None])
    A[1:, 1:] += lam0 * np.eye(Z.shape[1] - 1)
    theta = np.linalg.solve(A, Z.T @ (wn * t))
    if not np.isfinite(theta).all():
        raise ValueError("fit_ridge: the solution is not finite")
    return center, scale, theta[1:], float(theta[0])


def _head(head: Literal["E1", "S1"], cols: tuple[str, ...], fit: tuple[np.ndarray, np.ndarray, np.ndarray, float]
          ) -> LinearHead:
    c, s, b, a = fit
    return LinearHead(head=head, columns=cols, center=tuple(float(x) for x in c), scale=tuple(float(x) for x in s),
                      coef=tuple(float(x) for x in b), intercept=float(a))


def e1_columns(d: pd.DataFrame) -> np.ndarray:
    """PC1, side·PC1, PC2, side·PC2 (COLS_E1)."""
    side = d["side"].to_numpy(float)
    p1, p2 = d["pc1"].to_numpy(float), d["pc2"].to_numpy(float)
    return np.column_stack([p1, side * p1, p2, side * p2])


def s1_columns(d: pd.DataFrame) -> np.ndarray:
    return d[list(COLS_S1)].to_numpy(float)


def s1_target(d: pd.DataFrame) -> np.ndarray:
    """log((clip(gross) − ĝ_v4,cross-fitted)² + 0.01): the v4 residual, never E1's (Q4)."""
    e = O.clip_r(d["gross"].to_numpy(float)) - d["g_v4"].to_numpy(float)
    return np.log(e * e + S1_EPS)


def weights(d: pd.DataFrame) -> tuple[np.ndarray, float, float]:
    """(uniqueness u pooled across every arm, n_eff at charge A, design effect Kish(u) / n_eff)."""
    u = V4.uniqueness(d)
    ne = V4.n_eff(d, u, rho=RHO)
    return u, ne, (max(1.0, O.kish_n_eff(u) / ne) if ne > 0 else 1.0)


def fit_e1(d: pd.DataFrame, u: np.ndarray, deff: float) -> LinearHead:
    """E1: clip(gross) = ĝ_v4,cf + b + γᵀu(x) (ĝ_v4 the offset; 5 columns with b)."""
    return _head("E1", COLS_E1, fit_ridge(e1_columns(d), O.clip_r(d["gross"].to_numpy(float)), u,
                                          offset=d["g_v4"].to_numpy(float), design_effect=deff))


def fit_s1(d: pd.DataFrame, u: np.ndarray, deff: float) -> LinearHead:
    """S1: log σ̂²(x) = a + δᵀ PC1..4 on the v4 residual (`s1_target`). It never receives E1."""
    return _head("S1", COLS_S1, fit_ridge(s1_columns(d), s1_target(d), u, design_effect=deff))


def riley_columns(n_eff: float) -> float:
    """The house Riley allowance (1 − 430/n)·(n + 540)/430 at n = n_eff (card §3), reported per fold."""
    n = float(n_eff)
    return (1.0 - RILEY_PER_PARAM / n) * (n + LAMBDA_ROWS) / RILEY_PER_PARAM if n > 0 else 0.0


class DpHeadsArtifact(FrozenRecord):
    """One fold's E1 and S1 heads (card §2.2, §2.3), bound to the encoder and PCA whose PCs they read, the design file
    they were fit on and the booked K rows. `sha256` is the content hash of every other field."""
    spec_id: Literal["dp-v1"] = "dp-v1"                # = SPEC_VERSION
    encoder_spec: Literal["seq1-emb-v2"] = "seq1-emb-v2"   # = ENCODER_SPEC
    prereg: str = PREREG
    fold: str
    encoder_sha256: str
    pca_sha256: str
    design_sha256: str
    k_rows: tuple[str, ...]
    e1: LinearHead
    s1: LinearHead
    sigma_ref: float
    f_min: float = F_MIN
    lambda_rows: float = LAMBDA_ROWS
    rho: float = RHO
    n_train: int
    n_eff: float
    design_effect: float
    sha256: str = ""

    def compute_sha256(self) -> str:
        body = self.model_dump(mode="json", exclude={"sha256"})
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()

    def gross(self, d: pd.DataFrame) -> np.ndarray:
        """ĝ(x) = ĝ_v4 + b + γᵀu(x)."""
        return d["g_v4"].to_numpy(float) + self.e1.predict(e1_columns(d))

    def keep(self, d: pd.DataFrame) -> np.ndarray:
        """§2.2: keep iff ĝ(x) − cost(x) > 0, cost(x) at decision time; no threshold, no calibration map."""
        return O.keep_rule(self.gross(d), d["cost_x"].to_numpy(float))

    def sigma(self, d: pd.DataFrame) -> np.ndarray:
        return np.sqrt(np.exp(self.s1.predict(s1_columns(d))))

    def size_scale(self, d: pd.DataFrame) -> np.ndarray:
        """f = clamp(σ_ref / σ̂, F_MIN, 1); a non-finite f is 1 (the §7 ladder's S1 fallback)."""
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            f = self.sigma_ref / self.sigma(d)
        return np.where(np.isfinite(f), np.clip(f, self.f_min, 1.0), 1.0)


def load_artifact(raw: str | bytes) -> DpHeadsArtifact:
    art = DpHeadsArtifact.model_validate_json(raw)
    if art.compute_sha256() != art.sha256:
        raise ValueError("dp-v1 heads artifact sha mismatch")
    return art


def fit_heads(train: pd.DataFrame, *, fold: Fold, encoder_sha256: str, pca_sha256: str, design_sha256: str,
              k_rows: Sequence[str]) -> DpHeadsArtifact:
    """E1 and S1 on one fold's training design (each from the cross-fitted offsets alone), σ_ref the 25th percentile
    of σ̂ on the same rows."""
    missing = set(DESIGN_COLUMNS) - set(train.columns)
    if missing:
        raise ValueError(f"dp-v1 design without {sorted(missing)}")
    assert_learn(train, what="dp-v1 head design")
    u, ne, deff = weights(train)
    e1 = fit_e1(train, u, deff)
    s1 = fit_s1(train, u, deff)
    sig = np.sqrt(np.exp(s1.predict(s1_columns(train))))
    art = DpHeadsArtifact(fold=fold, encoder_sha256=encoder_sha256, pca_sha256=pca_sha256,
                          design_sha256=design_sha256, k_rows=tuple(k_rows), e1=e1, s1=s1,
                          sigma_ref=float(np.quantile(sig, SIGMA_REF_Q)), n_train=len(train), n_eff=float(ne),
                          design_effect=float(deff))
    return art.model_copy(update={"sha256": art.compute_sha256()})


def score(art: DpHeadsArtifact, test: pd.DataFrame) -> pd.DataFrame:
    """OOF scores of the test rows, label-free: ĝ_v4, ĝ, cost(x), both keeps, σ̂ and f."""
    out = test[["candidate_id", "arm", "year", "session_day"]].copy()
    out["g_v4"] = test["g_v4"].to_numpy(float)
    out["g_dp"] = art.gross(test)
    out["cost_x"] = test["cost_x"].to_numpy(float)
    out["keep_v4"] = O.keep_rule(out["g_v4"].to_numpy(), out["cost_x"].to_numpy())
    out["keep_dp"] = art.keep(test)
    out["sigma"] = art.sigma(test)
    out["size_scale"] = art.size_scale(test)
    return out.reset_index(drop=True)


# ---------------------------------------------------------------------------------------------- build and record
def _settings(fold: Fold, encoder_sha256: str, pca_sha256: str, k_rows: Sequence[str]) -> dict[str, Any]:
    return {"spec": SPEC_VERSION, "prereg": PREREG, "fold": fold, "encoder_sha256": encoder_sha256,
            "pca_sha256": pca_sha256, "k_rows": list(k_rows), "frozen": dict(FROZEN)}


def build(spec: RM.BuildSpec) -> bytes:
    """The run_manifest builder: the heads from the one design file and the settings; a settings block whose frozen
    constants are not this module's (a new SPEC_VERSION) is refused."""
    s = spec.settings
    if s.get("spec") != SPEC_VERSION or s.get("frozen") != json.loads(json.dumps(FROZEN)):
        raise ValueError("dp-v1 build: the settings' frozen constants are not this module's (a change is a new spec)")
    if len(spec.data_files) != 1:
        raise ValueError("dp-v1 build reads exactly one design file")
    path = Path(next(iter(spec.data_files.values())))
    d = pd.read_parquet(path)
    art = fit_heads(d, fold=str(s["fold"]), encoder_sha256=str(s["encoder_sha256"]), pca_sha256=str(s["pca_sha256"]),
                    design_sha256=RM.file_sha256(path), k_rows=[str(x) for x in s["k_rows"]])
    return art.model_dump_json().encode()


def manifest_key(fold: Fold) -> str:
    return f"{SPEC_VERSION}:heads|fold:{fold}"


def record_heads(design: Design, *, encoder_sha256: str, pca_sha256: str, booked: Mapping[str, Mapping[str, Any]],
                 data_root: Path | str, data_version: str, root: Path | str, results: Mapping[str, Any] | None = None,
                 repo: Path | str = RM.ROOT) -> tuple[DpHeadsArtifact, RM.RunManifest]:
    """Write the fold's training design under `data_root` (content-addressed parquet) and fit and record the heads
    through `build`, so `run_manifest.rebuild` reproduces the bytes. Refused without both K rows booked."""
    refs = k_refs(booked)                         # K first (card §10): nothing is written without both rows
    train = design.train
    assert_learn(train, what="dp-v1 head design")
    if not len(train):
        raise ValueError(f"dp-v1 fold {design.fold}: no training rows")
    data_root = Path(data_root)
    data_root.mkdir(parents=True, exist_ok=True)
    tmp = data_root / f"dp-v1-heads-{design.fold}.tmp.parquet"
    train.to_parquet(tmp, index=False)
    f = tmp.replace(data_root / f"dp-v1-heads-{design.fold}-{RM.file_sha256(tmp)[:16]}.parquet")
    key = manifest_key(design.fold)
    end = pd.Timestamp(train["decision_utc"].max())
    raw, m = RM.fit_and_record(BUILDER, model=MODEL, family=FAMILY, data_version=data_version, data_root=data_root,
                               data_files=[f.name], settings=_settings(design.fold, encoder_sha256, pca_sha256, refs),
                               manifest_key=key, served="seed0", seeds=MQ.seed_list(key, 1), train_end=end,
                               scaler_fit_end=end, label_end_max=pd.Timestamp(train["horizon_end_utc"].max()),
                               fold_keys=[] if design.fold == "v0" else [design.fold], results=results,
                               spec_id=SPEC_VERSION, root=root, repo=repo)
    return load_artifact(raw), m


__all__ = ["BUILDER", "COLS_E1", "COLS_S1", "DESIGN_COLUMNS", "F_MIN", "FOLD_EMBARGO", "FROZEN", "HEADS", "INNER_FOLDS",
           "K_CONFIG", "LAMBDA_ROWS", "N_COLUMNS", "OOF_YEARS", "PCS", "PREREG", "RHO", "RILEY_PER_PARAM", "S1_EPS",
           "SIGMA_REF_Q", "SPEC_VERSION", "Design", "DpHeadsArtifact", "DpWindowBreach", "EncoderRefused",
           "KNotBooked", "LinearHead", "assert_learn", "build", "e1_columns", "fit_e1", "fit_heads", "fit_ridge",
           "fit_s1", "fold_name", "fold_rows", "head_design", "inner_blocks", "inner_train_mask", "k_refs",
           "load_artifact", "load_fold", "manifest_key", "pcs_frame", "record_heads", "require_k_booked",
           "riley_columns", "s1_columns", "s1_target", "score", "v4_offsets", "views", "weights"]
