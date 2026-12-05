"""dp-v1's E1 entry and S1 size heads trainer (card docs/research/prereg-2026-11-29-deep-policy.md rev 2: §2.2, §2.3,
§3, §4 step 2c, §5, §10, §11, and its 2026-12-01 erratum F1-F6; ADR 0113 C1). The driver is
scripts/research/dp_v1_train.py.

What the card fixes and where it lives here:
- **K first** (§5 "K booking", §10 "K 2, booked at fit"): "the two rows (`dp-v1:E1`, `dp-v1:S1`, rule_ref this file)
  are written before any OOF statistic". `require_k_booked` refuses a fit (`KNotBooked`) unless --k-booked names,
  by timestamp or config hash only, a trial row (`registry.is_trial`) per head with config `K_CONFIG[head]`, family
  `REGISTRY_FAMILY`, a budget_quarter and rule_ref `PREREG`, and no withdrawal row names it. `record_heads` checks the
  booked rows again (`k_refs`), so no library caller can record a head without them, and records the registry file's
  sha256, row count and latest ts (`read_registry`). This module never writes the registry: the evaluator books the
  rows on the brain after `check_budget`.
- **Learn only** (§5 Windows): "decisions **and horizon ends** in 2010-01-01..2017-12-31 23:59 UTC. A raising
  `WindowBreach` fires for any row at or after 2018-01-01 or before 2010-01-01"; and (§2.1, §7, quant change 4)
  "2018-01..2026-09 always raises". `assert_learn` raises `DpWindowBreach` (never `assert`) naming the window hit
  (confirm, the holdout, after the holdout); `holdout_guard.refuse` runs behind it. The design file a rebuild reads is
  checked again on load.
- **Offsets** (§2.2, Q3): "ĝ_v4,arm is the sr-v4 ridge of the same fold, cross-fitted on training rows over 5 inner
  day-block folds with the same purge. OOF scoring uses the fold's full-training v4 fit." `v4_offsets` calls
  `sr_v4.train_mask` and `sr_v4.fit` (read, never changed): a training row's offset comes from a v4 fit that did not
  see its inner block nor any row whose label comes within the arm's sr-v4 embargo of a block row
  (`inner_train_mask`); a test row's from the fold's full-training fit. Erratum F2: "Cross-fit seed s ∈ {0..4}: the
  training session days are cut into 20 contiguous runs, and run r goes to inner block π_s(r) mod 5, where π_s is
  drawn with seed 20261129 + s. s = 0 is the 5 contiguous blocks. The same purge applies ... These are robustness
  refits: 0 K, never recorded as artifacts" (`inner_blocks(seed=)`; `record_heads` refuses s != 0).
- **Columns** (§3 "Columns (frozen)", §11 `COLS_E1`, `COLS_S1`): E1 "intercept, PC1, side·PC1, PC2, side·PC2"; S1
  "intercept, PC1..PC4". Erratum F1c (quant ruling 2026-12-01): "Each fold f (OOF 2014-2017 and v0), and every later
  learning version, fits each head with c_f = min(5, floor((1 − 430/n)(n + 540)/430)) columns including the
  intercept ... The columns are the first c_f of the frozen order ... c_f < 1 refuses the fold (`CapacityRefused`).
  The count is recomputed from the design at fit time and again at rebuild." `columns_for` is that rule;
  `fit_heads`, `record_heads` (every fold, v0 included) and `build` (which refuses a recorded count its design file
  does not give) all derive c_f from the design's own pooled n_eff. "A 1-column E1 is ĝ_v4 + b. A 1-column S1 is
  constant, so f ≡ 1."
- **Model** (§2.2, §2.3): "a closed-form ridge with λ = 540 effective rows, uniqueness weights normalised to
  Σw = n_eff, and the gross r2 label clipped at ±10 R" (`fit_ridge`, the algebra of `objective.fit_offset` with an
  offset term: weighted standardisation, intercept unpenalised). E1 fits clip(gross) − ĝ_v4,cf. S1 fits
  log(e² + 0.01) with, by erratum F5, "the residual is clip(gross) − ĝ_v4,cf, ±10 R, in the offset's units": "the
  residual comes from the cross-fitted v4 offset, **never from E1's output** (Q4)". `fit_s1` never receives E1.
  σ_ref "is the 25th percentile of σ̂ on the training fold"; f = clamp(σ_ref/σ̂, F_MIN, 1), and a non-finite f is 1
  (§7 ladder, "S1, or a non-finite f": f = 1). The λ argument of `fit_e1` / `fit_s1` / `fit_heads` is the §6 ±10 %
  sensitivity hook; `build` always fits at `LAMBDA_ROWS`, so a sensitivity fit is never recorded.
- **Uniqueness and n_eff** (§3): u is the López de Prado uniqueness over [decision, horizon end), with concurrency
  counted across every sr-v4 arm pooled (`sr_v4.ARMS`, 8: Z1P dropped at 0 K by sr-v4 rev 6; erratum F6);
  n_eff = min(Σu, Kish(u)) / [1 + (m̄ − 1)·ρ] at ρ = `RHO` (charge A), via `sr_v4.n_eff`.
- **Folds** (§5): expanding yearly OOF 2014-17 as sr-v4 §4; each fold's PCs come from that fold's own encoder and PCA
  (`load_fold`), which must record the cutoff y-01-01 minus the 97.6 d fold embargo (`FOLD_EMBARGO`,
  `seq1_emb_v2.fold_embargo`): "the fold-2014 encoder's corpus holds no bar inside the fold embargo (raises)". v0 is
  fit on all of 2010-17 with the served v0 encoder (cutoff 2018-01-01). Since the seq1-emb-v3 amendment `load_fold`
  also refuses a fold whose summary lacks a passing stability record at `seq1_emb_v3`'s frozen bars
  (`seq1_emb_v3.stability_refusal`): seq1-emb-v2's encoders (5-seed CKA 0.690) are never read.
- **Views** (erratum F3): "E1 and S1 reads (§6 and §8) are on candidates with full views. Candidates without them are
  DP fallback (V4 only), counted per arm and year": `Design.no_views` and the label-free `Design.fallback` frame.
- **Artifact** (ADR 0106 §7, ADR 0109): `DpHeadsArtifact` carries its own content sha256 and the encoder and PCA
  shas; `record_heads` writes the design (no market data leaves the Mac: the design lives under the caller's data
  root, ADR 0048) and records the run through `run_manifest.fit_and_record` with the builder `build`, so
  `run_manifest.rebuild` reproduces the bytes exactly. The §11 constants are module constants (`FROZEN`; `build`
  refuses any other value: erratum F6).

Not here: the §5 leak suite on dp scores, the §6 history read (bootstrap, verdicts, GBT comparator) and serving
(exit_policy.DpHeads); this module scores OOF candidates without writing a label.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import NormalDist
from typing import Any, Literal

import numpy as np
import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.data import holdout_guard
from goldbot.data.timeutil import epoch_ns, utc_index
from goldbot.research import history_rows as HR
from goldbot.research import model_quality as MQ
from goldbot.research import objective as O
from goldbot.research import run_manifest as RM
from goldbot.research import seq1_emb_v2 as V
from goldbot.research import seq1_emb_v3 as V3
from goldbot.research import seq1_embed as E
from goldbot.research import sr_v4 as V4
from goldbot.research.registry import WITHDRAWN, is_trial, refers_to
from goldbot.research.seq1_np import NpEncoder, load_pca
from goldbot.risk import sizing

# ---------------------------------------------------------------------------------------------- §11 frozen constants
SPEC_VERSION = "dp-v1"
ENCODER_SPEC = V3.SPEC_ID                          # "seq1-emb-v3" (the refit; v2 failed its stability bar)
PREREG = "docs/research/prereg-2026-11-29-deep-policy.md"
REGISTRY_FAMILY = "deep_policy_v1"                 # erratum F4: the K rows' registry family
HEADS: tuple[str, ...] = ("E1", "S1")
K_CONFIG: dict[str, dict[str, str]] = {h: {"spec": SPEC_VERSION, "head": h} for h in HEADS}   # §5: dp-v1:E1, dp-v1:S1
COLS_E1: tuple[str, ...] = ("pc1", "side_pc1", "pc2", "side_pc2")    # the frozen order, after the intercept (§3)
COLS_S1: tuple[str, ...] = ("pc1", "pc2", "pc3", "pc4")
MAX_COLUMNS = 5                                    # §3 / erratum F1c: c_f = min(5, floor(Riley(n_eff)))
MAX_COLUMNS_CPRIME = 7                             # erratum F1c: "C′ learning versions use the same rule capped at 7"
COLUMNS_RULE = ("per fold: c_f = min(5, floor((1 - 430/n)(n + 540)/430)) columns incl. the intercept, n the fold's "
                "pooled charge-A n_eff; the first c_f of the frozen order; c_f < 1 refuses (erratum F1c)")
PCS: tuple[str, ...] = ("pc1", "pc2", "pc3", "pc4")
LAMBDA_ROWS = 540.0                                # §11 LAMBDA_ROWS
RILEY_PER_PARAM = 430                              # §11 RILEY_PER_PARAM (§3 rule; erratum F1)
RHO = 0.268                                        # §11 CHARGE A: Σu-weighted D-12-xt binding, floored at 0.25
F_MIN = sizing.SIZE_SCALE_MIN                      # §11 F_MIN 0.25 (the gate clamps with the same constant)
SIGMA_REF_Q = 0.25                                 # §11 SIGMA_REF_Q
S1_EPS = 0.01                                      # §2.3: log((clip(gross) − ĝ_v4,cf)² + 0.01)
INNER_FOLDS = 5                                    # §2.2: "5 inner day-block folds with the same purge"
INNER_RUNS = 20                                    # erratum F2: 20 contiguous runs for a cross-fit seed s > 0
OOF_YEARS: tuple[int, ...] = (2014, 2015, 2016, 2017)
SEED = 20261129                                    # §11 SEED; erratum F2 π_s is drawn with SEED + s
POWER_Z = NormalDist().inv_cdf(0.95) + NormalDist().inv_cdf(0.80)   # §6 power: one-sided α 0.05, 80 % power
POWER_SIGMA_R = 1.2                                # §6: σ 1.2 R per candidate
POWER_DISAGREE = 0.2                               # §6: E1 disagreement share 0.2
POWER_SD_S1_R = 0.42                               # §6: S1 sd 0.42 R
FOLD_EMBARGO = pd.Timedelta(days=97, hours=14, minutes=24)   # §2.1 max(1d view span + 5 d hold, xl-v1 2H) = 97.6 d
VIEW_WARMUP_END = pd.Timestamp("2010-04-06", tz="UTC")       # learn's first 64-session 1d view (+ ATR warm-up)
LEARN_FROM = HR.LEARN_FROM                         # 2010-01-01
SEAL = HR.SEAL                                     # 2018-01-01: confirm starts here
SEALED_UNTIL = holdout_guard.HOLDOUT_END           # 2026-10-01: 2018-01..2026-09 always raises
BUILDER = "goldbot.research.dp_v1_train:build"
MODEL = "dp-v1:heads"
FAMILY: MQ.ModelFamily = "A"                       # card §1 aims: family A (encoder) heads
DESIGN_COLUMNS: tuple[str, ...] = ("candidate_id", "arm", "session_day", "decision_utc", "horizon_end_utc", "side",
                                   "gross", "g_v4", *PCS)
CAPACITY_COLUMNS: tuple[str, ...] = ("candidate_id", "arm", "arm_id", "tf", "decision_utc", "horizon_end_utc",
                                     "session_day", "spread_dec_usd")   # what the label-free count may read
FROZEN: dict[str, Any] = {"lambda_rows": LAMBDA_ROWS, "rho": RHO, "f_min": F_MIN, "sigma_ref_q": SIGMA_REF_Q,
                          "s1_eps": S1_EPS, "cols_e1": list(COLS_E1), "cols_s1": list(COLS_S1),
                          "head_columns": COLUMNS_RULE, "clip_r": O.CLIP_R, "inner_folds": INNER_FOLDS}

Fold = str                                         # "2014".."2017" or "v0"


class KNotBooked(V4.KNotBooked):
    """A head fit asked for without both dp-v1 K rows booked in the registry (card §5, §10; erratum F4)."""


class DpWindowBreach(HR.WindowBreach):
    """A row reaching outside learn 2010-01-01..2017-12-31, including any in 2018-01..2026-09 (card §5, §2.1)."""


class EncoderRefused(ValueError):
    """A fold encoder whose fit dir does not prove the fold's cutoff, embargo, seed or shas (card §2.1, §5)."""


class CapacityRefused(ValueError):
    """A fold whose pooled training n_eff allows no column (c_f < 1), or a column count its design does not give
    (card §3; erratum F1c)."""


def columns_for(n_eff: float, *, cap: int = MAX_COLUMNS) -> int:
    """Erratum F1c: c_f = min(cap, floor((1 − 430/n)(n + 540)/430)) columns including the intercept at the fold's
    pooled charge-A n_eff; c_f < 1 raises CapacityRefused."""
    c = min(cap, int(np.floor(riley_columns(n_eff))))
    if c < 1:
        raise CapacityRefused(f"dp-v1: pooled training n_eff {float(n_eff):.1f} allows {c} columns (Riley, card §3; "
                              "erratum F1c: c_f < 1 refuses the fold)")
    return c


def mde(n_eff: float) -> dict[str, float]:
    """§6's MDEs (80 % power, one-sided α 0.05) restated at `n_eff` (erratum F1c reading rule (v))."""
    n = max(float(n_eff), 1e-12)
    return {"mde_e1": POWER_Z * POWER_SIGMA_R * float(np.sqrt(POWER_DISAGREE)) / float(np.sqrt(n)),
            "mde_s1": POWER_Z * POWER_SD_S1_R / float(np.sqrt(n))}


# ---------------------------------------------------------------------------------------------- K booked first
def read_registry(path: Path | str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """({path, sha256, rows, max_ts}, rows) of the trial registry JSONL the fit checks K against (erratum F4)."""
    p = Path(path)
    if not p.is_file():
        raise KNotBooked(f"dp-v1: registry {p} not found: the booked K rows cannot be checked (refused)")
    rows = [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
    ts = [str(r["ts"]) for r in rows if r.get("ts")]
    max_ts = max(ts, key=lambda t: pd.Timestamp(t)) if ts else None
    return {"path": str(p), "sha256": RM.file_sha256(p), "rows": len(rows), "max_ts": max_ts}, rows


def _booked_ok(row: Mapping[str, Any], head: str) -> bool:
    return (is_trial(dict(row)) and dict(row.get("config") or {}) == K_CONFIG[head]
            and row.get("rule_ref") == PREREG and row.get("family") == REGISTRY_FAMILY
            and bool(row.get("budget_quarter")))


def require_k_booked(refs: str | None, registry_rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """{head: booked row} for E1 and S1 from `refs` (comma-separated timestamps or config hashes of registry rows; a
    trial number, which a registry merge renumbers, names nothing). Each named row must be a trial (not a
    pre-registration, withdrawal or verdict) with config `K_CONFIG[head]`, family `REGISTRY_FAMILY`, a budget_quarter
    and rule_ref this card, and no withdrawal row may name it; a head without one refuses the whole fit."""
    if refs is None or not refs.strip():
        raise KNotBooked("dp-v1: a head fit needs --k-booked naming the dp-v1:E1 and dp-v1:S1 registry rows by ts or "
                         "config_hash (card §5, §10: K 2 is booked on the brain after check_budget, before any OOF "
                         "statistic); none given")
    want = [r.strip() for r in refs.split(",") if r.strip()]
    out: dict[str, dict[str, Any]] = {}
    for row in registry_rows:
        named = any(ref in (str(row.get("config_hash")), str(row.get("ts"))) for ref in want)
        head = (row.get("config") or {}).get("head")
        if named and head in K_CONFIG and _booked_ok(row, str(head)):
            out[str(head)] = dict(row)
    missing = [h for h in HEADS if h not in out]
    if missing:
        raise KNotBooked(f"dp-v1: no booked trial row among --k-booked {refs!r} for {', '.join(missing)} (each needs "
                         f"config {{'spec': 'dp-v1', 'head': <head>}}, family {REGISTRY_FAMILY}, a budget_quarter, "
                         f"rule_ref {PREREG}, a trial status, named by ts or config_hash): refused before any row is "
                         "read")
    for h, row in out.items():
        for w in registry_rows:
            if w.get("status") == WITHDRAWN and refers_to(w.get("withdraws"), dict(row)):
                raise KNotBooked(f"dp-v1: the {h} K row {row.get('ts')} is withdrawn by {w.get('ts')}: refused")
    return out


def k_refs(booked: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """The booked rows as recorded in the artifact and manifest: '<head>:<ts>:<config_hash>'."""
    for h in HEADS:
        row = booked.get(h)
        if row is None or not _booked_ok(row, h):
            raise KNotBooked(f"dp-v1: the {h} K row is not booked (card §10, erratum F4); nothing is recorded")
    return [f"{h}:{booked[h].get('ts')}:{booked[h].get('config_hash')}" for h in HEADS]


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
    """The fold's encoder + PCA (torch-free) from the seq1-emb-v3 fit dir (`<fit_dir>/fold-<fold>/`), refused
    (EncoderRefused) unless its summary records the fold's cutoff (y-01-01 − 97.6 d; v0 2018-01-01) and the 97.6 d
    embargo, the card's first seed, the artifact's and the PCA's sha, and no label read; and a stability record whose
    bars equal seq1_emb_v3's frozen constants and all pass, over the fold's seeds and encoders
    (`seq1_emb_v3.stability_refusal`). A missing record is refused: seq1-emb-v2's v0 (CKA 0.690) never loads. Also
    refused: any `fold-*/stability-failed.json` under the fit dir (a failed gate is terminal, amendment §4); an
    encoder whose spec is not seq1-emb-v3's (`seq1_emb_v3.spec_matches`); a record whose per-seed validation losses
    are not the summary's `loss_in_sample_validation_per_seed` or whose first is not the served artifact's val_loss;
    sample shas other than the ones `stability-sample.json` recorded before the fit."""
    failed = V3.failed_gates(fit_dir)
    if failed:
        raise EncoderRefused(f"fold {fold}: {failed[0]} exists: a seq1-emb-v3 stability gate failed and the route is "
                             "closed (amendment §4 kill rule)")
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
    why = V3.stability_refusal(summary.get("stability"), fold=fold, seeds=V3.fold_seeds(fold),
                               shas=summary.get("artifact_sha256") or [])
    if why is not None:
        raise EncoderRefused(f"fold {fold}: {why} (seq1-emb-v3 stability run gate): refused")
    try:                                                 # amendment A5: the record binds the sample recorded pre-fit
        smp = json.loads((d / "stability-sample.json").read_text())
    except (OSError, ValueError):
        smp = {}
    rec = summary["stability"]
    if (smp.get("sample_sha256"), smp.get("stride_sha256")) != (rec.get("sample_sha256"), rec.get("stride_sha256")):
        raise EncoderRefused(f"fold {fold}: the stability record's sample shas are not the ones stability-sample.json "
                             "recorded before the fit (or it is missing)")
    if manifest.get("labels_read") != 0:
        raise EncoderRefused(f"fold {fold}: the encoder manifest does not record labels_read 0")
    art = E.load((d / f"encoder-seed{seed}.json").read_text())
    pca = load_pca((d / "pca.json").read_text())
    if art.seed != seed or art.sha256 != summary["artifact_sha256"][0] or art.sha256 not in manifest["artifact_sha256"]:
        raise EncoderRefused(f"fold {fold}: encoder {art.sha256[:12]} is not the summary's and manifest's")
    if not V3.spec_matches(art.spec):
        raise EncoderRefused(f"fold {fold}: the encoder's spec {art.spec.spec_id} (dim {art.spec.dim}) is not "
                             f"{V3.SPEC_ID}'s (dim {V3.DIM})")
    rec_losses = list(summary["stability"].get("val_losses") or [])
    if rec_losses != list(summary.get("loss_in_sample_validation_per_seed") or []):
        raise EncoderRefused(f"fold {fold}: the stability record's validation losses {rec_losses} are not the "
                             "summary's loss_in_sample_validation_per_seed (per seed, in seed order)")
    if rec_losses[0] != art.val_loss:
        raise EncoderRefused(f"fold {fold}: the record's served-seed val_loss {rec_losses[0]} is not the served "
                             f"artifact's {art.val_loss}")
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
def inner_blocks(rows: pd.DataFrame, k: int = INNER_FOLDS, *, seed: int = 0) -> np.ndarray:
    """Per row its inner block 0..k-1. Seed 0: the rows' session days, sorted, cut into k contiguous runs. Seed s > 0
    (erratum F2): the days cut into 20 contiguous runs, run r in block π_s(r) mod k, π_s a permutation drawn with
    SEED + s (each block gets 20 / k whole runs)."""
    days = rows["session_day"].astype(str).to_numpy()
    uniq = np.unique(days)
    if seed == 0:
        block_of = {d: i for i, part in enumerate(np.array_split(uniq, min(k, len(uniq)))) for d in part}
    else:
        perm = np.random.default_rng(SEED + int(seed)).permutation(INNER_RUNS)
        block_of = {d: int(perm[r]) % k for r, part in enumerate(np.array_split(uniq, INNER_RUNS)) for d in part}
    return np.array([block_of[d] for d in days], dtype=np.int64)


def inner_train_mask(rows: pd.DataFrame, block: np.ndarray, b: int, embargo_days: int) -> np.ndarray:
    """Rows a v4 fit for inner block `b` may read: outside the block, and no row whose [decision, horizon end]
    reaches within the embargo of a block row's [decision, horizon end] (horizon end at or after that decision minus
    the embargo, and decided before that horizon end plus the embargo). For a contiguous block this is sr-v4's purge
    on both sides; a block of several runs is purged around each run."""
    dec = epoch_ns(utc_index(rows["decision_utc"]))
    end = epoch_ns(utc_index(rows["horizon_end_utc"]))
    inb = np.asarray(block == b)
    emb = pd.Timedelta(days=int(embargo_days)).value
    lo, hi = dec[inb] - emb, end[inb] + emb
    order = np.argsort(lo, kind="stable")
    lo, hi = lo[order], np.maximum.accumulate(hi[order])
    start = np.concatenate(([True], lo[1:] > hi[:-1]))          # merge the block rows' reach into disjoint spans
    seg_lo = lo[start]
    seg_hi = np.append(hi[np.flatnonzero(start)[1:] - 1], hi[-1])
    k = np.searchsorted(seg_lo, end, side="right") - 1          # the last span starting at or before the row's end
    touches = (k >= 0) & (dec < seg_hi[np.clip(k, 0, None)])
    return np.asarray(~inb & ~touches)


def v4_offsets(train: pd.DataFrame, test: pd.DataFrame | None, arm: str, order: Sequence[str],
               cfg: V4.SelfRetrainV4Settings = V4.CARD, *, seed: int = 0) -> tuple[np.ndarray, np.ndarray | None]:
    """(ĝ_v4 cross-fitted on `train` at cross-fit seed `seed`, ĝ_v4 of the full-training fit on `test`): §2.2, Q3."""
    tf = V4.NATIVE_TF[arm]
    block = inner_blocks(train, seed=seed)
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


FALLBACK_COLUMNS: tuple[str, ...] = ("candidate_id", "arm", "year", "session_day", "g_v4", "cost_x", "keep_v4")


@dataclass(frozen=True)
class Design:
    """One fold's head design at cross-fit seed `seed`: training rows (cross-fitted ĝ_v4) and test rows (full-fit
    ĝ_v4, decision-time cost) with full views; `fallback` the test rows without (V4 only, label-free); `no_views`
    per arm {"train", "test", "pre_2010_04"} (the last: decided before VIEW_WARMUP_END, train or test)."""
    fold: Fold
    train: pd.DataFrame
    test: pd.DataFrame
    fallback: pd.DataFrame
    no_views: dict[str, dict[str, int]]
    seed: int = 0


def head_design(rows_by_arm: Mapping[str, pd.DataFrame], orders: Mapping[str, Sequence[str]],
                pcs_by_arm: Mapping[str, pd.DataFrame], *, fold: int | None, dc: V4.DecisionCost,
                cfg: V4.SelfRetrainV4Settings = V4.CARD, seed: int = 0) -> Design:
    """The pooled design of one fold. Per arm: its learn rows (sealed by `assert_learn`), sr-v4's fold split, the
    cross-fitted offsets on the training rows and the full-fit offsets and history cost(x) on the test rows; then the
    fold encoder's PCs. Offsets are fit on every training row of the arm (the v4 population); a row without full
    views is then left out of the heads and counted (erratum F3: DP fallback, V4 only)."""
    trains, tests, fallbacks, no_views = [], [], [], {}
    for arm, rows in rows_by_arm.items():
        assert_learn(rows, what=f"dp-v1 {arm} rows")
        train, test = fold_rows(rows, arm, fold, cfg)
        g_tr, g_te = v4_offsets(train, test if len(test) else None, arm, orders[arm], cfg, seed=seed)
        pcs = pcs_by_arm[arm]
        idx = pcs.index.astype(str)
        tr = _frame(train, arm, g_tr, pcs)
        has = np.asarray(pd.Index(train["candidate_id"].astype(str)).isin(idx))
        trains.append(tr[has])
        early = int((~has & np.asarray(utc_index(train["decision_utc"]) < VIEW_WARMUP_END)).sum())
        n_test = 0
        if len(test):
            te = _frame(test, arm, np.asarray(g_te), pcs)
            te["cost_x"] = V4.history_cost_x(test, night_share=V4.night_share_of(train, dc), dc=dc)
            te["year"] = int(fold) if fold is not None else 0
            has_t = np.asarray(pd.Index(test["candidate_id"].astype(str)).isin(idx))
            tests.append(te[has_t])
            fb = te[~has_t].assign(keep_v4=O.keep_rule(te.loc[~has_t, "g_v4"].to_numpy(float),
                                                       te.loc[~has_t, "cost_x"].to_numpy(float)))
            fallbacks.append(fb[list(FALLBACK_COLUMNS)])
            n_test = int((~has_t).sum())
            early += int((~has_t & np.asarray(utc_index(test["decision_utc"]) < VIEW_WARMUP_END)).sum())
        no_views[arm] = {"train": int((~has).sum()), "test": n_test, "pre_2010_04": early}
    train_df = pd.concat(trains, ignore_index=True).sort_values(["decision_utc", "candidate_id"], kind="stable")
    test_df = (pd.concat(tests, ignore_index=True).sort_values(["decision_utc", "candidate_id"], kind="stable")
               if tests else pd.DataFrame(columns=[*DESIGN_COLUMNS, "cost_x", "year"]))
    fb_df = (pd.concat(fallbacks, ignore_index=True) if fallbacks else pd.DataFrame(columns=list(FALLBACK_COLUMNS)))
    return Design(fold=fold_name(fold), train=train_df.reset_index(drop=True)[list(DESIGN_COLUMNS)],
                  test=test_df.reset_index(drop=True), fallback=fb_df.reset_index(drop=True), no_views=no_views,
                  seed=int(seed))


# ---------------------------------------------------------------------------------------------- capacity (label-free)
def label_free(rows: pd.DataFrame) -> pd.DataFrame:
    """`rows` without any label_* or gross column (erratum F1a: dropped first)."""
    return rows.drop(columns=[c for c in rows.columns if str(c).startswith("label") or c == "gross"])


def capacity(rows_by_arm: Mapping[str, pd.DataFrame], full_by_arm: Mapping[str, np.ndarray]) -> dict[str, Any]:
    """Each fold's pooled training n_eff, Riley allowance and c_f (erratum F1c) from timestamps, session days and
    the full-view mask only (erratum F1a), and the pooled OOF test-row n_eff with §6's MDEs restated at it (reading
    rule (v)). A frame that still holds a label column is refused."""
    for arm, r in rows_by_arm.items():
        held = [c for c in r.columns if str(c).startswith("label") or c == "gross"]
        if held:
            raise ValueError(f"dp-v1 capacity is label-free: {arm} rows still hold {held} (use label_free first)")
    cols = ["decision_utc", "horizon_end_utc", "session_day"]

    def pooled(parts: list[pd.DataFrame]) -> tuple[int, float]:
        d = pd.concat(parts, ignore_index=True).sort_values("decision_utc", kind="stable").reset_index(drop=True)
        d["session_day"] = d["session_day"].astype(str)
        return len(d), (weights(d)[1] if len(d) else 0.0)

    folds: dict[str, Any] = {}
    tests: list[pd.DataFrame] = []
    for fold in (*OOF_YEARS, None):
        parts = []
        for arm, r in rows_by_arm.items():
            assert_learn(r, what=f"dp-v1 capacity {arm} rows")
            train, test = fold_rows(r.assign(_full=np.asarray(full_by_arm[arm], dtype=bool)), arm, fold)
            parts.append(train.loc[train["_full"], cols])
            if len(test):
                tests.append(test.loc[test["_full"], cols])
        n, ne = pooled(parts)
        riley = riley_columns(ne)
        c = min(MAX_COLUMNS, int(np.floor(riley)))
        folds[fold_name(fold)] = {"n_train": n, "n_eff": ne, "riley": riley, "riley_floor": int(np.floor(riley)),
                                  "c_f": c, "refused": c < 1}
    n_test, ne_test = pooled(tests)
    return {"folds": folds, "oof_test": {"n_test": n_test, "n_eff": ne_test, **mde(ne_test),
                                         "min_delta_e": 0.02, "min_delta_s": 0.015},
            "rule": COLUMNS_RULE}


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
        M = np.asarray(X, dtype=float)[:, :len(self.columns)]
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
    """PC1, side·PC1, PC2, side·PC2: COLS_E1 in its frozen order (a head reads its first len(columns))."""
    side = d["side"].to_numpy(float)
    p1, p2 = d["pc1"].to_numpy(float), d["pc2"].to_numpy(float)
    return np.column_stack([p1, side * p1, p2, side * p2])


def s1_columns(d: pd.DataFrame) -> np.ndarray:
    return d[list(COLS_S1)].to_numpy(float)


def s1_target(d: pd.DataFrame) -> np.ndarray:
    """log(e² + 0.01), e = clip(gross) − ĝ_v4,cf (±10 R, in the offset's units; erratum F5): never E1's (Q4)."""
    e = O.clip_r(d["gross"].to_numpy(float)) - d["g_v4"].to_numpy(float)
    return np.log(e * e + S1_EPS)


def clip_audit(gross: np.ndarray | pd.Series) -> dict[str, Any]:
    """How much the ±CLIP_R clip moved the fold's gross labels (erratum F5 report)."""
    g = np.asarray(gross, dtype=float)
    hi, lo = int((g > O.CLIP_R).sum()), int((g < -O.CLIP_R).sum())
    return {"n": len(g), "clipped_high": hi, "clipped_low": lo, "share": (hi + lo) / len(g) if len(g) else 0.0,
            "max_abs": float(np.abs(g).max()) if len(g) else 0.0, "clip_r": O.CLIP_R}


def weights(d: pd.DataFrame) -> tuple[np.ndarray, float, float]:
    """(uniqueness u pooled across every arm, n_eff at charge A, design effect Kish(u) / n_eff)."""
    u = V4.uniqueness(d)
    ne = V4.n_eff(d, u, rho=RHO)
    return u, ne, (max(1.0, O.kish_n_eff(u) / ne) if ne > 0 else 1.0)


def fit_e1(d: pd.DataFrame, u: np.ndarray, deff: float, *, columns: int,
           lam0: float = LAMBDA_ROWS) -> LinearHead:
    """E1: clip(gross) = ĝ_v4,cf + b + γᵀu(x) (ĝ_v4 the offset; `columns` with b, the first of COLS_E1)."""
    cols = COLS_E1[:columns - 1]
    return _head("E1", cols, fit_ridge(e1_columns(d)[:, :len(cols)], O.clip_r(d["gross"].to_numpy(float)), u,
                                       offset=d["g_v4"].to_numpy(float), lam0=lam0, design_effect=deff))


def fit_s1(d: pd.DataFrame, u: np.ndarray, deff: float, *, columns: int,
           lam0: float = LAMBDA_ROWS) -> LinearHead:
    """S1: log σ̂²(x) = a + δᵀ PCs on the v4 residual (`s1_target`; `columns` with a). It never receives E1."""
    cols = COLS_S1[:columns - 1]
    return _head("S1", cols, fit_ridge(s1_columns(d)[:, :len(cols)], s1_target(d), u, lam0=lam0,
                                       design_effect=deff))


def riley_columns(n_eff: float) -> float:
    """The house Riley allowance (1 − 430/n)·(n + 540)/430 at n = n_eff (card §3)."""
    n = float(n_eff)
    return (1.0 - RILEY_PER_PARAM / n) * (n + LAMBDA_ROWS) / RILEY_PER_PARAM if n > 0 else 0.0


class DpHeadsArtifact(FrozenRecord):
    """One fold's E1 and S1 heads (card §2.2, §2.3), bound to the encoder and PCA whose PCs they read, the design file
    they were fit on and the booked K rows. `sha256` is the content hash of every other field."""
    spec_id: Literal["dp-v1"] = "dp-v1"                # = SPEC_VERSION
    encoder_spec: Literal["seq1-emb-v3"] = "seq1-emb-v3"   # = ENCODER_SPEC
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
    head_columns: int                                  # c_f of this fold, intercept included (erratum F1c)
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
              k_rows: Sequence[str], lam0: float = LAMBDA_ROWS, columns: int | None = None) -> DpHeadsArtifact:
    """E1 and S1 on one fold's training design (each from the cross-fitted offsets alone) with c_f =
    `columns_for(n_eff)` of that design (erratum F1c), σ_ref the 25th percentile of σ̂ on the same rows. `columns`
    may only lower c_f (a test of the 1-column case); more than the design allows raises CapacityRefused. `lam0` other
    than LAMBDA_ROWS is the §6 sensitivity fit only (`build` never passes it)."""
    missing = set(DESIGN_COLUMNS) - set(train.columns)
    if missing:
        raise ValueError(f"dp-v1 design without {sorted(missing)}")
    assert_learn(train, what="dp-v1 head design")
    u, ne, deff = weights(train)
    try:
        allowed = columns_for(ne)
    except CapacityRefused as exc:
        raise CapacityRefused(f"dp-v1 fold {fold}: {exc}") from None
    c = allowed if columns is None else int(columns)
    if not 1 <= c <= allowed:
        raise CapacityRefused(f"dp-v1 fold {fold}: {c} columns asked, the design's n_eff {ne:.1f} allows {allowed}")
    e1 = fit_e1(train, u, deff, columns=c, lam0=lam0)
    s1 = fit_s1(train, u, deff, columns=c, lam0=lam0)
    sig = np.sqrt(np.exp(s1.predict(s1_columns(train))))
    art = DpHeadsArtifact(fold=fold, encoder_sha256=encoder_sha256, pca_sha256=pca_sha256,
                          design_sha256=design_sha256, k_rows=tuple(k_rows), e1=e1, s1=s1,
                          sigma_ref=float(np.quantile(sig, SIGMA_REF_Q)), lambda_rows=float(lam0),
                          head_columns=c, n_train=len(train), n_eff=float(ne), design_effect=float(deff))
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
def _settings(fold: Fold, encoder_sha256: str, pca_sha256: str, k_rows: Sequence[str],
              head_columns: int) -> dict[str, Any]:
    return {"spec": SPEC_VERSION, "prereg": PREREG, "fold": fold, "encoder_sha256": encoder_sha256,
            "pca_sha256": pca_sha256, "k_rows": list(k_rows), "head_columns": int(head_columns),
            "frozen": dict(FROZEN)}


def build(spec: RM.BuildSpec) -> bytes:
    """The run_manifest builder: the heads from the one design file and the settings; a settings block whose frozen
    constants are not this module's (a new SPEC_VERSION) is refused, and so is a recorded c_f the design file's own
    pooled n_eff does not give (erratum F1c: "recomputed from the design at fit time and again at rebuild")."""
    s = spec.settings
    if s.get("spec") != SPEC_VERSION or s.get("frozen") != json.loads(json.dumps(FROZEN)):
        raise ValueError("dp-v1 build: the settings' frozen constants are not this module's (a change is a new spec)")
    if len(spec.data_files) != 1:
        raise ValueError("dp-v1 build reads exactly one design file")
    path = Path(next(iter(spec.data_files.values())))
    d = pd.read_parquet(path)
    assert_learn(d, what="dp-v1 head design")
    try:
        c = columns_for(weights(d)[1])
    except CapacityRefused as exc:
        raise CapacityRefused(f"dp-v1 build: head_columns {s.get('head_columns')} recorded, but {exc}") from None
    if s.get("head_columns") != c:
        raise CapacityRefused(f"dp-v1 build: head_columns {s.get('head_columns')} recorded, the design file's n_eff "
                              f"gives {c} (erratum F1c): refused")
    art = fit_heads(d, fold=str(s["fold"]), columns=c, encoder_sha256=str(s["encoder_sha256"]), pca_sha256=str(s["pca_sha256"]),
                    design_sha256=RM.file_sha256(path), k_rows=[str(x) for x in s["k_rows"]])
    return art.model_dump_json().encode()


def manifest_key(fold: Fold) -> str:
    return f"{SPEC_VERSION}:heads|fold:{fold}"


def record_heads(design: Design, *, encoder_sha256: str, pca_sha256: str, booked: Mapping[str, Mapping[str, Any]],
                 registry: Mapping[str, Any], v4: Mapping[str, Any], data_root: Path | str, data_version: str,
                 root: Path | str, results: Mapping[str, Any] | None = None,
                 repo: Path | str = RM.ROOT) -> tuple[DpHeadsArtifact, RM.RunManifest]:
    """Write the fold's training design under `data_root` (content-addressed parquet) and fit and record the heads
    through `build`, so `run_manifest.rebuild` reproduces the bytes. Refused, before anything is written, without both
    K rows booked, for a cross-fit seed other than 0, or on a fold (v0 included) whose c_f < 1.

    `v4` = {"orders": {arm: the sr-v4 column order its offsets were fit with}, "report_sha256": the sha256 of the
    sr-v4 parity report the orders came from}: recorded in the manifest results (`v4_orders`, `v4_report_sha256`) so
    the control each fold was fitted against can be audited. Audit only: not a build setting, so a rebuild is
    unaffected."""
    refs = k_refs(booked)                         # K first (card §10): nothing is written without both rows
    orders = {str(a): [str(c) for c in o] for a, o in dict(v4.get("orders") or {}).items()}
    missing = sorted(set(design.train["arm"].astype(str)) - set(orders))
    if missing:
        raise ValueError(f"dp-v1 fold {design.fold}: no recorded sr-v4 order for {missing}")
    sha = str(v4.get("report_sha256") or "")
    if len(sha) != 64 or any(ch not in "0123456789abcdef" for ch in sha):
        raise ValueError(f"dp-v1 fold {design.fold}: the sr-v4 report sha256 {sha!r} is not a sha256 hex digest")
    if design.seed != 0:
        raise ValueError(f"dp-v1: a cross-fit seed {design.seed} design is a robustness refit (erratum F2): never "
                         "recorded")
    train = design.train
    assert_learn(train, what="dp-v1 head design")
    if not len(train):
        raise ValueError(f"dp-v1 fold {design.fold}: no training rows")
    _, ne, deff = weights(train)
    try:
        c = columns_for(ne)
    except CapacityRefused as exc:
        raise CapacityRefused(f"dp-v1 fold {design.fold}: {exc}") from None
    data_root = Path(data_root)
    data_root.mkdir(parents=True, exist_ok=True)
    tmp = data_root / f"dp-v1-heads-{design.fold}.tmp.parquet"
    train.to_parquet(tmp, index=False)
    f = tmp.replace(data_root / f"dp-v1-heads-{design.fold}-{RM.file_sha256(tmp)[:16]}.parquet")
    key = manifest_key(design.fold)
    end = pd.Timestamp(train["decision_utc"].max())
    res = {**dict(results or {}), "registry": dict(registry), "clip_audit": clip_audit(train["gross"]),
           "n_eff": ne, "design_effect": deff, "riley_columns": riley_columns(ne), "c_f": c,
           "no_views": design.no_views, "v4_orders": orders, "v4_report_sha256": sha}
    raw, m = RM.fit_and_record(BUILDER, model=MODEL, family=FAMILY, data_version=data_version, data_root=data_root,
                               data_files=[f.name], settings=_settings(design.fold, encoder_sha256, pca_sha256, refs, c),
                               manifest_key=key, served="seed0", seeds=MQ.seed_list(key, 1), train_end=end,
                               scaler_fit_end=end, label_end_max=pd.Timestamp(train["horizon_end_utc"].max()),
                               fold_keys=[] if design.fold == "v0" else [design.fold], results=res,
                               spec_id=SPEC_VERSION, root=root, repo=repo)
    return load_artifact(raw), m


__all__ = ["BUILDER", "CAPACITY_COLUMNS", "COLS_E1", "COLS_S1", "DESIGN_COLUMNS", "FALLBACK_COLUMNS", "F_MIN",
           "COLUMNS_RULE", "FOLD_EMBARGO", "FROZEN", "HEADS", "INNER_FOLDS", "MAX_COLUMNS",
           "MAX_COLUMNS_CPRIME", "POWER_Z", "INNER_RUNS", "K_CONFIG", "LAMBDA_ROWS",
           "OOF_YEARS", "PCS", "PREREG", "REGISTRY_FAMILY", "RHO", "RILEY_PER_PARAM", "S1_EPS", "SIGMA_REF_Q",
           "SPEC_VERSION", "VIEW_WARMUP_END", "CapacityRefused", "Design", "DpHeadsArtifact", "DpWindowBreach",
           "EncoderRefused", "KNotBooked", "LinearHead", "assert_learn", "build", "capacity", "clip_audit",
           "columns_for", "e1_columns", "mde", "fit_e1", "fit_heads", "fit_ridge", "fit_s1",
           "fold_name", "fold_rows", "head_design", "inner_blocks", "inner_train_mask", "k_refs", "label_free",
           "load_artifact", "load_fold", "manifest_key", "pcs_frame", "read_registry", "record_heads",
           "require_k_booked", "riley_columns", "s1_columns", "s1_target", "score", "v4_offsets", "views", "weights"]
