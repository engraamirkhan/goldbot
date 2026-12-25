"""box-learn-v2 Stage B: fit and read (docs/research/prereg-2026-12-24-box-learn-v2.md; quant ruling
docs/research/ruling-2026-12-24-box-learn-rounds.md, which wins; the v1 card prereg-2026-12-15-box-learn-v1.md and its
errata where both are silent: "section B..." below is that card's). Research only: nothing here imports the engine, the
RiskGate or an order path, sizes a trade or books K.

Order of a round's learn read (`history_read`), each step refusing before the next:
1. K booked: one row per configuration x learner x T and the combination table (`k_cells`), card and pool sha on each.
2. The spec is the frozen one (`FROZEN`); every row lies in learn 2010-17, or learn_old 2003-05 for 4h and 1d, with its
   label horizon before 2018 (`assert_fit_windows`; test_old, confirm and the holdout are refused).
3. The read id (`read_key`) is started in the read ledger under `box_learn_v2/model` and the round.
4. The leak suite binds (`leak_suite`), per configuration and learner: the data legs, the shuffle leg (labels permuted
   within T x feasibility, info delta inside +-4 SE), the planted leg (caught) and fold truncation (bit-identical
   decisions). It gives booleans only.
5. The walk-forward (`walk_forward`): expanding yearly folds 2012-17, purged by each row's own label horizon plus the
   embargo (5 days, 14 at 1d). In each fold, on real training rows only: stability selection to 37 pool columns, the
   scaler, C_best and early stopping. Then LightGBM (37 + side + tf + template id = 40) and the NN (37 + side + tf = 39,
   5 seeds) on a loss with equal total weight per T (`cell_weights`); C1 adds the synthetic rows to that loss.
   Decisions: the argmax over the decision-feasible templates of the predicted net in ATR_T, taken iff > 0.
6. The decisions are saved (a failure is fatal), then the round's `scoring` ledger row spends the look.
7. `score_round`: the NN's seed gate (label-free), the cells against C_best, C_rand and C_perm, the keep test of C1 and
   the round's best candidate (`nominee`). Development scores, never a PASS. Repeatable from the saved decisions.
8. The combination table (`combination_table`), training rows only, descriptive.
test_old and confirm (the nominee's, once each) are never read here: `evaluator_read` is the evaluator's entry point.

Interpretations [i] (the card does not fix them; quant to confirm, none changes a gate):
- Decision-time feasibility uses the reference entry price known at decision (E1m: the broken edge L; EKm: the zone
  price; E0: the decision close) and the decision minute's session factor; cost in R = round trip / stop distance.
  A NO_NEXT_BOX event keeps X_next (the hold alone). A chosen template whose realised label is not OK (NO_RETEST,
  NO_BAR, a gap through the stop at the fill) is a non-fill worth 0.
- The model is fitted on the four primary T pooled (tf an input, errata 2), read per T.
- Stability-selection fits use `stab_rounds` (100) trees of the LightGBM form; |rho| is Spearman, pairwise complete.
- Feasibility class (C_perm, shuffle): T x side x the per-axis feasible pattern (entries 3, stops 10, exits 6).
- Clusters: the ISO-week bootstrap uses a mean block of 4 weeks (20 sessions), the day bootstrap 20 days; the wider of
  the two one-sided bounds is used, at 95 % and, reported beside it, at 1 - 0.05 / every cell of the line scored so far.
- The keep test is run per learner; C1 can be nominated only for a learner whose keep test held.
- Coverage: per OOF candidate, the non-missing share of the fold's selected columns, the columns structurally missing
  at that T (all-missing on its training rows) excluded.
- Seed gate: the mean over the 10 seed pairs of each statistic; the choice compared includes skip.
- Leak legs refit the NN with its first seed only (a leak shows in any seed).
- Rules: a leaf rule of a depth-3 surrogate tree with thresholds snapped to training deciles; a missing value fails a
  condition; LightGBM rules (NN UNSTABLE) need >= 3 of 6 folds only (one deterministic fit per fold, no seeds).
  SHAP main effects from LightGBM's own TreeSHAP (`pred_contrib`); the `shap` package is not in uv.lock, so pairwise
  interaction is Friedman's H (NN, 2,000 rows) only. Both are reported, neither decides.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import warnings
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import Field

from goldbot.base import FrozenRecord
from goldbot.data import holdout_guard
from goldbot.data.calendar import DEFAULT_SESSIONS
from goldbot.data.daily import session_date
from goldbot.data.timeutil import epoch_ns, utc_index
from goldbot.research import box_learn_candidates as BC
from goldbot.research import box_learn_features as BF
from goldbot.research import box_learn_labels as BL
from goldbot.research import box_learn_nn as NN
from goldbot.research import box_learn_synth as BS
from goldbot.research import windows as WN
from goldbot.research.autodisc.stats import stationary_bootstrap_indices
from goldbot.research.metrics import deflated_sharpe
from goldbot.research.registry import is_trial

try:
    import lightgbm as lgb
except ImportError:  # pragma: no cover
    lgb = None  # type: ignore[assignment]

SPEC_ID = "box-learn-v2"
FAMILY = "box_learn_v2"
FAMILY_MODEL = "box_learn_v2/model"
CONFIGS: tuple[str, ...] = ("C0", "C1")      # round 2: real rows only; real + synthetic rows (card section 5)
CARD = "docs/research/prereg-2026-12-24-box-learn-v2.md"
CARD_SHA256 = "9729495bdb723750c7a6ea1ddf1eb4d4152bce7411a4634f27b8bbc25e56f8a0"  # the v2 card's sha256, frozen 2026-12-24
POOL_SHA256 = "ecb2795a3ff3d4bc5582b27f403f0d9ffc97c9bb188931d0512c8af6398ace80"     # box_learn_features.py, round 2
C5_POOL_SHA256 = "e44f3187904023833c9be844d63335be505e1e4c07dae64b999c7086bf9483ab"  # the pool C5 ruled on (v1): the
#                                              same 97 columns; group D is out at every T
PRIMARY_TFS: tuple[str, ...] = ("15m", "1h", "4h", "1d")
TF_CODE = {"15m": 0, "1h": 1, "4h": 2, "1d": 3}
LEARNERS: tuple[str, ...] = ("nn", "lightgbm")
TEMPLATES: tuple[tuple[str, str, str], ...] = BL.TEMPLATES
N_TPL = len(TEMPLATES)
TPL_E = np.array([BL.SERVABLE_ENTRIES.index(t[0]) for t in TEMPLATES])
TPL_S = np.array([BL.SERVABLE_STOPS.index(t[1]) for t in TEMPLATES])
TPL_X = np.array([BL.EXITS.index(t[2]) for t in TEMPLATES])
C_ALL = TEMPLATES.index(("E1m", "S_D", "X_next"))           # the owner's take-all rule (section B5)
FIT_SPANS = ((pd.Timestamp("2003-01-01", tz="UTC"), pd.Timestamp("2006-01-01", tz="UTC")),
             (pd.Timestamp("2010-01-01", tz="UTC"), pd.Timestamp("2018-01-01", tz="UTC")))
SEAL = pd.Timestamp("2018-01-01", tz="UTC")
LEARN_OLD_TFS: tuple[str, ...] = ("4h", "1d")               # v2 ruling section 3: 2003-05 intraday bars fail quality
BOUND_EPS = 1e-12
# a learn read is a development score, never a PASS (ruling 2026-12-24 section 2)
Verdict = Literal["QUALIFIES", "NOT_QUALIFIED", "NOT_READY", "REPORT_ONLY"]
NOMINABLE: tuple[str, ...] = ("15m", "1h", "4h")             # 1d is trained and reported alone (section 7)
FINAL_SPANS = {WN.Window.CONFIRM.value: (pd.Timestamp("2018-01-01", tz="UTC"), pd.Timestamp("2025-10-01", tz="UTC")),
               WN.Window.TEST_OLD.value: (pd.Timestamp("2008-02-01", tz="UTC"), pd.Timestamp("2010-01-01", tz="UTC"))}


class KNotBooked(RuntimeError):
    """A fit or read without its booked K row."""


class SpecNotFrozen(RuntimeError):
    """A read with a spec other than the card's frozen one."""


class WindowRefused(RuntimeError):
    """A row outside learn_old / learn, or a label horizon at or after 2018-01-01."""


class LeakSuiteFailed(RuntimeError):
    """A leak leg failed: no OOF statistic is computed."""


class SeedGateFirst(PermissionError):
    """An NN OOF outcome asked for before the seed-stability gate ran on the same decisions."""


class EvaluatorRefused(PermissionError):
    """The test_old / confirm entry point was not explicitly invoked with its read key."""


class ModelSpec(FrozenRecord):
    """Every constant of the fit and the read (v1 card sections B1-B5, B7 and errata 2, 13, 15; v2 card sections 3-8)."""
    round_no: int = 2
    configs: tuple[str, ...] = CONFIGS
    cells_scored: int = 16                      # every cell of the line scored up to this round (Bonferroni, reported)
    synth_shifts_h: dict[str, tuple[int, ...]] = Field(default_factory=lambda: dict(BS.SHIFTS_H))
    oof_years: tuple[int, ...] = (2012, 2013, 2014, 2015, 2016, 2017)
    embargo_days: int = Field(5, ge=0)
    embargo_1d_days: int = Field(14, ge=0)      # v2: the 1d hold is 14 calendar days
    synth_weight: float = Field(0.5, ge=0.0)    # v2: the synthetic rows of a T x year against its real rows
    n_select: int = Field(37, ge=1, le=37)
    stab_draws: int = Field(50, ge=1)
    stab_min_freq: float = 0.6
    stab_rounds: int = Field(100, ge=1)
    rho_max: float = 0.9
    lgb_rounds: int = 300
    lgb_lr: float = 0.03
    lgb_leaves: int = 15
    lgb_min_leaf: int = 3600                    # v2: 20 events x 180 templates (quant review 2026-12-24)
    nn_hidden: int = 64
    nn_dropout: float = 0.2
    nn_wd: float = 1e-3
    nn_lr: float = 1e-3
    nn_batch: int = 256
    nn_max_epochs: int = 200
    nn_patience: int = 10
    nn_huber_delta: float = 1.0
    nn_d_l2: float = 1e-2
    nn_aux_weight: float = 0.1
    seeds: tuple[int, ...] = (0, 1, 2, 3, 4)
    seed_spearman: float = 0.80
    seed_agreement: float = 0.60
    seed_jaccard: float = 0.50
    boot: int = 2000
    boot_seed: int = 20261215
    mean_block_days: int = 20
    mean_block_weeks: int = 4
    alpha: float = 0.05
    futility_alpha: float = 0.10
    keep_alpha: float = 0.20
    keep_other_max: float = 0.02
    n_min: int = 400
    year_min: int = 60
    coverage_min: float = 0.80
    kept_min: int = 150
    years_pos_min: int = 4
    stress: float = 1.5
    cost_r_max: float = 0.25
    room_r_min: float = 1.0
    rand_draws: int = 100
    shuffle_se: float = 4.0
    planted_z: float = 1.645
    k_eff_extra: int = 39
    rule_cap: int = 40
    rule_depth: int = 3
    rule_min_folds: int = 3
    rule_min_seeds: int = 3
    h_rows: int = 2000
    h_top: int = 6


FROZEN = ModelSpec()


# ------------------------------------------------------------------------------------------------ data
def iso_week(dec: pd.DatetimeIndex) -> np.ndarray:
    iso = dec.isocalendar()
    return np.asarray([f"{int(y):04d}-W{int(w):02d}" for y, w in zip(iso["year"], iso["week"], strict=True)])


def event_table(ev: pd.DataFrame) -> pd.DataFrame:
    """The label-free event frame: event_id, tf, side, decision_utc, horizon_end_utc plus year, ISO week and session
    day (the two cluster keys) and the window."""
    out = ev.reset_index(drop=True).copy()
    dec = utc_index(out["decision_utc"])
    out["decision_utc"] = dec
    out["horizon_end_utc"] = utc_index(out["horizon_end_utc"])
    out["year"] = np.asarray(dec.year, dtype=int)
    out["week"] = iso_week(dec)
    out["day"] = np.asarray(session_date(dec).strftime("%Y-%m-%d"))
    out["side"] = out["side"].astype(int)
    out["tf"] = out["tf"].astype(str)
    out["synthetic"] = out["synthetic"].astype(bool) if "synthetic" in out.columns else False
    return out


def real_rows(events: pd.DataFrame) -> np.ndarray:
    """True per real row (v2 card section 6): the only rows that select, scale, stop early, score or bootstrap."""
    if "synthetic" not in events.columns:
        return np.ones(len(events), dtype=bool)
    return ~events["synthetic"].to_numpy(bool)


@dataclasses.dataclass(frozen=True)
class Inputs:
    """Label-free: events, the POOL features (positional) and the decision-time feasibility mask (E, 180)."""
    events: pd.DataFrame
    X: pd.DataFrame
    mask: np.ndarray
    excluded: tuple[str, ...] = ()          # C5-masked group-D columns: out of the pool before selection

    def __post_init__(self) -> None:
        if not (len(self.events) == len(self.X) == len(self.mask)):
            raise ValueError("events, X and mask must align")
        if self.mask.shape[1:] != (N_TPL,):
            raise ValueError(f"mask must be (E, {N_TPL})")

    def take(self, idx: np.ndarray) -> Inputs:
        return Inputs(events=self.events.iloc[idx].reset_index(drop=True), X=self.X.iloc[idx].reset_index(drop=True),
                      mask=self.mask[idx], excluded=self.excluded)


@dataclasses.dataclass(frozen=True)
class OutcomeView:
    atr: np.ndarray            # (n, 180) net ATR_T, unclipped; NO_RETEST 0; NaN unknown
    r: np.ndarray              # own R, clipped +-10; NO_RETEST 0
    usd: np.ndarray            # net $/oz = net $ at 0.01 lot
    stress_atr: np.ndarray     # net at 1.5x cost, ATR_T
    stress_r: np.ndarray
    cost_r: np.ndarray
    filled: np.ndarray         # bool: the label is OK (a fill)
    fill_y: np.ndarray         # (n, 2) E1m / EKm retest
    fill_known: np.ndarray
    aux: np.ndarray            # (n, 6) MAE/MFE ATR_T of E1m / EKm / E0
    aux_known: np.ndarray


FIELDS = tuple(f.name for f in dataclasses.fields(OutcomeView))


class Outcomes:
    """The labels. `take` returns rows and marks them touched: the walk-forward takes training rows only, `score`
    takes the OOF rows after the seed gate (tested)."""

    def __init__(self, **arrays: np.ndarray) -> None:
        missing = set(FIELDS) - set(arrays)
        if missing:
            raise ValueError(f"outcomes lack {sorted(missing)}")
        self._a = {k: np.asarray(arrays[k]) for k in FIELDS}
        self.n = len(self._a["atr"])
        self.touched = np.zeros(self.n, dtype=bool)

    def take(self, idx: np.ndarray) -> OutcomeView:
        idx = np.asarray(idx, dtype=np.int64)
        self.touched[idx] = True
        return OutcomeView(**{k: v[idx] for k, v in self._a.items()})

    def permuted(self, perm: np.ndarray) -> Outcomes:
        return Outcomes(**{k: v[perm] for k, v in self._a.items()})

    def with_rows(self, idx: np.ndarray) -> Outcomes:
        return Outcomes(**{k: v[idx] for k, v in self._a.items()})


def assert_fit_windows(events: pd.DataFrame) -> None:
    """Every row decided in learn_old [2003, 2006) or learn [2010, 2018) with its horizon before 2018-01-01."""
    if not len(events):
        return
    holdout_guard.refuse(events, what="box-learn rows", col="decision_utc")
    dec = utc_index(events["decision_utc"])
    ok = np.zeros(len(dec), dtype=bool)
    for lo, hi in FIT_SPANS:
        ok |= np.asarray((dec >= lo) & (dec < hi))
    if not ok.all():
        raise WindowRefused(f"{int((~ok).sum())} box-learn row(s) outside learn_old/learn, first "
                            f"{dec[~ok].min()}: test_old and confirm are read only by the evaluator (section B6)")
    old = np.asarray(dec < FIT_SPANS[1][0]) & ~events["tf"].astype(str).isin(LEARN_OLD_TFS).to_numpy()
    if old.any():
        raise WindowRefused(f"{int(old.sum())} row(s) of learn_old outside {LEARN_OLD_TFS} (v2 ruling section 3)")
    end = utc_index(events["horizon_end_utc"])
    if bool(np.asarray(end.isna() | (end >= SEAL)).any()):
        raise WindowRefused("a box-learn label horizon unknown or at/after 2018-01-01 (assert_sealed)")


def train_mask(events: pd.DataFrame, year: int, spec: ModelSpec) -> np.ndarray:
    """Training rows of OOF year `year` (section B4, errata 13): decided before the year and purged, the row's own label
    horizon (entry window + hold) ending before the fold start minus its T's embargo (v2: 5 days, 14 at 1d).
    learn_old rows are kept; synthetic rows are purged like any other."""
    start = pd.Timestamp(f"{year}-01-01", tz="UTC")
    dec = utc_index(events["decision_utc"])
    end = utc_index(events["horizon_end_utc"])
    days = np.where(events["tf"].astype(str) == "1d", spec.embargo_1d_days, spec.embargo_days)
    return np.asarray(dec < start) & ~np.asarray(end.isna()) & (epoch_ns(end) < start.value - days.astype(np.int64) * 86_400 * 10**9)


def cell_weights(tf: np.ndarray, year: np.ndarray, real: np.ndarray, cells: np.ndarray, spec: ModelSpec) -> np.ndarray:
    """The loss weight of each row's cells in one fit (v2 card sections 5-6). `cells`: the row's (feasible, labelled)
    templates. Real cells weigh the same within a T; the synthetic cells of a T x year weigh `synth_weight` x its real
    cells together, spread equally (none where it has no real cell); every T then carries the same total. The mean
    over all cells is 1, so the learning rates and penalties keep their v1 scale."""
    tf, n = np.asarray(tf), np.asarray(cells, dtype=float)
    w = np.where(real, 1.0, 0.0)
    for t in np.unique(tf[~real]):
        for y in np.unique(year[(tf == t) & ~real]):
            sel = (tf == t) & (year == y)
            syn = n[sel & ~real].sum()
            if syn > 0:
                w[sel & ~real] = spec.synth_weight * n[sel & real].sum() / syn
    live = [t for t in np.unique(tf) if (w * n)[tf == t].sum() > 0]
    for t in live:
        sel = tf == t
        w[sel] *= n.sum() / (len(live) * (w * n)[sel].sum())
    return w


# ------------------------------------------------------------------------------------------------ decision mask
def decision_mask(cands: pd.DataFrame, spec: BL.LabelSpec, ms: ModelSpec = FROZEN) -> np.ndarray:
    """(E, 180) label-free feasibility at decision (section B2, A2 set (a); errata 5, 14; [i] in the docstring): the
    stop beyond the reference entry and not beyond D_T; its risk at the lot within the arm's max_loss and the demo day
    limit at the frozen GBPUSD; decision-time cost <= 0.25 R; X_next / X_htf >= 1 R of room; a missing level NA."""
    dec = utc_index(cands["decision_utc"])
    sess = np.asarray(DEFAULT_SESSIONS.session_label(dec)).astype(str)
    out = np.zeros((len(cands), N_TPL), dtype=bool)
    for i, row in enumerate(cands.to_dict("records")):
        tf, side = str(row["tf"]), int(row["side"])
        refs: list[float] = [float(row["level"]), float("nan"), float(row["close"])]
        zp, st = BL.ek_level(row, spec)
        if st == BL.FILLED:
            refs[1] = zp
        d_t = float(row["d_t_dist"])
        cap = min(spec.max_loss_gbp[tf], spec.day_limit_demo_gbp) if spec.gbpusd else float("nan")
        f = BL.factor(spec, sess[i])
        h = float(row["box_height"])
        for e, ref in enumerate(refs):
            if not np.isfinite(ref):
                continue
            stops = BL.stop_levels(row, ref, spec)
            exits = BL.exit_levels(row, ref, spec)
            for s, sname in enumerate(BL.SERVABLE_STOPS):
                sp = stops[sname]
                if not np.isfinite(sp):
                    continue
                d = side * (ref - sp)
                if not d > 0 or BL.beyond_dt(sname, d, d_t):
                    continue
                if sname in ("S_box", *BL.STOP_BH) and not h > 0:
                    continue
                gbp = d * spec.lot * spec.contract_oz / spec.gbpusd if spec.gbpusd else float("nan")
                if not gbp <= cap:
                    continue
                if spec.rt_bp * 1e-4 * ref * f / d > ms.cost_r_max:
                    continue
                for x, xname in enumerate(BL.EXITS):
                    if xname in ("X_2R", "X_run"):
                        ok = True
                    else:
                        tp = exits[xname]
                        if not np.isfinite(tp):
                            ok = xname == "X_next"                  # NO_NEXT_BOX: the hold alone
                        elif xname in ("X_next", "X_htf"):
                            ok = side * (tp - ref) / d >= ms.room_r_min
                        else:
                            ok = side * (tp - ref) > 0
                    out[i, (e * len(BL.SERVABLE_STOPS) + s) * len(BL.EXITS) + x] = ok
    return out


def feas_class(inputs: Inputs, *, with_side: bool = True) -> np.ndarray:
    """T (x side) x the per-axis feasible pattern of the mask ([i])."""
    m = inputs.mask
    ent = np.stack([m[:, TPL_E == k].any(1) for k in range(3)], 1)
    stp = np.stack([m[:, TPL_S == k].any(1) for k in range(10)], 1)
    ext = np.stack([m[:, TPL_X == k].any(1) for k in range(6)], 1)
    bits = np.concatenate([ent, stp, ext], 1).astype(int)
    code = bits @ (1 << np.arange(bits.shape[1]))
    tf = inputs.events["tf"].astype(str).to_numpy()
    side = inputs.events["side"].astype(int).to_numpy()
    return np.asarray([f"{t}|{s if with_side else 0}|{c}" for t, s, c in zip(tf, side, code, strict=True)])


# ------------------------------------------------------------------------------------------------ loading
def _tf_minutes(tf: str) -> int:
    """Minutes per bar for the fallback label horizon; 1d counts calendar time (5 bars a week), so a purge based on it
    never ends before the hold does."""
    return {"15m": 15, "1h": 60, "4h": 240, "1d": 2016}[tf]


def load_window(stage_dir: Path, tfs: Sequence[str], features: Mapping[str, pd.DataFrame], spec: BL.LabelSpec,
                ms: ModelSpec = FROZEN) -> tuple[Inputs, Outcomes, dict[str, Any]]:
    """Inputs and Outcomes of one Stage A window directory (candidates_<tf>, entries, labels) and the POOL features
    per T (indexed by event_id or carrying it). Events with a TRUNCATED servable entry are dropped (counted)."""
    import pyarrow.parquet as pq
    cands = pd.concat([pd.read_parquet(stage_dir / f"candidates_{tf}.parquet") for tf in tfs], ignore_index=True)
    ent = pd.read_parquet(stage_dir / "entries.parquet")
    ent = ent[ent["tf"].isin(list(tfs))]
    serv = ent[ent["entry"].isin(BL.SERVABLE_ENTRIES)]
    trunc = set(serv.loc[serv["status"] == BL.TRUNCATED, "event_id"])
    ids = pd.Index(cands["event_id"])
    keep = ~ids.isin(list(trunc)) & ids.isin(list(ent["event_id"].unique()))
    cands = cands[keep].reset_index(drop=True)
    ids = pd.Index(cands["event_id"])
    dl = ent.groupby("event_id")["exit_deadline_utc"].max()
    span = pd.to_timedelta([(spec.entry_ttl_bars + spec.hold_bars[t]) * _tf_minutes(t) for t in cands["tf"]],
                           unit="min")
    fallback = utc_index(cands["decision_utc"]) + span
    got = utc_index(dl.reindex(ids))
    hz = pd.DatetimeIndex(np.where(got.isna() | (got < fallback), fallback, got)).tz_convert("UTC") \
        if len(ids) else fallback
    ev = event_table(pd.DataFrame({"event_id": cands["event_id"], "tf": cands["tf"], "side": cands["side"],
                                   "decision_utc": cands["decision_utc"], "horizon_end_utc": hz}))
    ev["atr_t"] = cands["atr_t"].to_numpy(float)
    feats = []
    for tf in tfs:
        f = features[tf]
        if "event_id" in f.columns:
            f = f.set_index("event_id")
        feats.append(f.reindex(columns=list(BF.POOL)))
    fx = pd.concat(feats).reindex(ids)
    x = fx.reset_index(drop=True).astype(np.float64)
    mask = decision_mask(cands, spec, ms)
    # labels: servable entries and stops only
    tab = pq.read_table(stage_dir / "labels.parquet",
                        columns=["event_id", "entry", "stop", "exit", "status", "stop_dist", "cost_usd", "net_usd",
                                 "net_atr", "net_r"],
                        filters=[("entry", "in", list(BL.SERVABLE_ENTRIES)), ("stop", "in", list(BL.SERVABLE_STOPS)),
                                 ("event_id", "in", list(ids))])
    lab = tab.to_pandas()
    row = ids.get_indexer(lab["event_id"])
    lab = lab[row >= 0]
    row = row[row >= 0]
    t = ((pd.Index(BL.SERVABLE_ENTRIES).get_indexer(lab["entry"]) * len(BL.SERVABLE_STOPS)
          + pd.Index(BL.SERVABLE_STOPS).get_indexer(lab["stop"])) * len(BL.EXITS)
         + pd.Index(BL.EXITS).get_indexer(lab["exit"]))
    e = len(ids)
    st = lab["status"].to_numpy()
    okv, nr = st == BL.OK, st == BL.NO_RETEST
    a_t = ev["atr_t"].to_numpy(float)[row]
    d = lab["stop_dist"].to_numpy(float)
    net, cost = lab["net_usd"].to_numpy(float), lab["cost_usd"].to_numpy(float)
    arrays: dict[str, np.ndarray] = {}

    def put(val: np.ndarray, dtype: Any = np.float64) -> np.ndarray:
        a = np.full((e, N_TPL), np.nan, dtype=dtype)
        v = np.where(okv, val, np.where(nr, 0.0, np.nan))
        a[row, t] = v
        return a
    with np.errstate(all="ignore"):
        arrays["atr"] = put(lab["net_atr"].to_numpy(float))
        arrays["r"] = put(lab["net_r"].to_numpy(float))
        arrays["usd"] = put(net)
        sx = net - (ms.stress - 1.0) * cost
        arrays["stress_atr"] = put(sx / a_t)
        arrays["stress_r"] = put(np.clip(sx / d, -spec.clip_r, spec.clip_r))
        arrays["cost_r"] = put(cost / d)
    filled = np.zeros((e, N_TPL), dtype=bool)
    filled[row, t] = okv
    arrays["filled"] = filled
    es = serv.set_index(["event_id", "entry"])
    fy, fk = np.zeros((e, 2), bool), np.zeros((e, 2), bool)
    aux, ak = np.full((e, 6), np.nan), np.zeros((e, 6), bool)
    atr_e = ev["atr_t"].to_numpy(float)
    for j, name in enumerate(BL.SERVABLE_ENTRIES):
        sub = es.xs(name, level="entry").reindex(ids)
        stt = sub["status"].to_numpy()
        fil = stt == BL.FILLED
        if j < 2:
            fy[:, j] = fil
            fk[:, j] = fil | (stt == BL.NO_RETEST)
        with np.errstate(all="ignore"):
            aux[:, 2 * j] = np.where(fil, np.abs(sub["mae_usd"].to_numpy(float)) / atr_e, np.nan)
            aux[:, 2 * j + 1] = np.where(fil, sub["mfe_usd"].to_numpy(float) / atr_e, np.nan)
        ak[:, 2 * j] = ak[:, 2 * j + 1] = fil
    arrays.update(fill_y=fy, fill_known=fk, aux=aux, aux_known=ak)
    info = {"events": int(e), "dropped_truncated": int(len(trunc)), "label_rows": int(len(lab))}
    return Inputs(events=ev, X=x, mask=mask), Outcomes(**arrays), info


def concat(parts: Sequence[tuple[Inputs, Outcomes]]) -> tuple[Inputs, Outcomes]:
    ev = pd.concat([p[0].events for p in parts], ignore_index=True)
    x = pd.concat([p[0].X for p in parts], ignore_index=True)
    m = np.concatenate([p[0].mask for p in parts])
    arrays = {k: np.concatenate([p[1]._a[k] for p in parts]) for k in FIELDS}
    order = np.argsort(epoch_ns(utc_index(ev["decision_utc"])), kind="stable")
    exc = tuple(dict.fromkeys(c for p in parts for c in p[0].excluded))
    inp = Inputs(events=ev, X=x, mask=m, excluded=exc).take(order)
    return inp, Outcomes(**{k: v[order] for k, v in arrays.items()})


# ------------------------------------------------------------------------------------------------ C5 mask
class C5Missing(FileNotFoundError):
    """The official fit needs the binding C5 parity result (quant ruling 3)."""


C5_RESULT = Path.home() / "tmp" / "box-learn" / "parity" / "c5-result.json"


def c5_failed(path: Path | str = C5_RESULT, *, required: bool) -> tuple[str, ...]:
    """The group-D columns failing C5 (quant ruling 3; card L264: NaN at every T), from the binding rerun's result:
    `{"failed": [...]}` or a `box_learn_features.pool_parity` report. Absent: C5Missing when `required` (the
    official fit), else none (the smoke only). A listed name outside group D is refused."""
    p = Path(path)
    if not p.exists():
        if required:
            raise C5Missing(f"box-learn: no C5 result at {p}; the official fit is refused until it exists")
        return ()
    rep = json.loads(p.read_text())
    if "pool_sha256" in rep and rep["pool_sha256"] != C5_POOL_SHA256:
        raise ValueError(f"C5 result is for pool {str(rep['pool_sha256'])[:12]}, not {C5_POOL_SHA256[:12]}")
    if "masked_D_columns" in rep:                       # the binding rerun's format (errata rev 5b item 20)
        failed = tuple(rep["masked_D_columns"])
    elif "failed" in rep:
        failed = tuple(rep["failed"])
    else:
        failed = BF.parity_failures(rep)
    bad = [c for c in failed if c not in BF.GROUPS["D"]]
    if bad:
        raise ValueError(f"C5 result lists columns outside group D: {bad}")
    return tuple(c for c in BF.POOL if c in failed)


def apply_c5(features: pd.DataFrame, failed: Sequence[str]) -> pd.DataFrame:
    """The failing columns NaN at every T (`box_learn_features.mask_parity`)."""
    return BF.mask_parity(features, failed)


# quant review 2026-12-24, question 1: also NaN at one T. tier1_event_2h is missing on every 2003-05 row and on almost no
# 2010-17 row, a marker of the era (at 4h it stays, disclosed in the card)
MASKED_AT: dict[str, tuple[str, ...]] = {"1d": ("tier1_event_2h",)}


def mask_at(features: pd.DataFrame, tf: str) -> pd.DataFrame:
    """The columns masked at T alone, NaN."""
    return features.assign(**{c: np.nan for c in MASKED_AT.get(tf, ())})


# ------------------------------------------------------------------------------------------------ selection
def model_inputs(names: Sequence[str], learner: str) -> tuple[str, ...]:
    """The model's input names (section B1): NN 37 + side + tf = 39; LightGBM + template_id = 40. Refused above 40
    or outside the pool (`box_learn_features.assert_model_inputs`, `model.check_feature_cap`)."""
    extra = ("side", "tf") if learner == "nn" else ("side", "tf", "template_id")
    out = (*names, *extra)
    BF.assert_model_inputs(out)
    return out


class Selection(FrozenRecord):
    names: tuple[str, ...]
    freq: dict[str, float]
    ranked: tuple[str, ...] = ()           # every pool column, by selection frequency (none dropped up front)


def _stack(x: np.ndarray, side: np.ndarray, tf: np.ndarray, mask: np.ndarray, y: np.ndarray | None = None
           ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None]:
    """(event x feasible template) rows for LightGBM: [x, side, tf, template_id] (float32), with labels when given
    (rows with an unknown label dropped)."""
    ok = mask & np.isfinite(y) if y is not None else mask
    ei, ti = np.nonzero(ok)
    feats = np.column_stack([x[ei], side[ei], tf[ei], ti]).astype(np.float32)
    return feats, ei, ti, (y[ei, ti] if y is not None else None)


def _lgb_params(spec: ModelSpec, seed: int, threads: int) -> dict[str, Any]:
    return {"objective": "regression", "learning_rate": spec.lgb_lr, "num_leaves": spec.lgb_leaves,
            "min_data_in_leaf": spec.lgb_min_leaf, "seed": seed, "deterministic": True, "force_col_wise": True,
            "num_threads": threads, "verbose": -1}


def _lgb_fit(x: np.ndarray, side: np.ndarray, tf: np.ndarray, mask: np.ndarray, y: np.ndarray, spec: ModelSpec,
             rounds: int, seed: int, threads: int, names: Sequence[str], *, year: np.ndarray, real: np.ndarray) -> Any:
    feats, ei, _, lab = _stack(x, side, tf, mask, y)
    w = cell_weights(tf, year, real, np.bincount(ei, minlength=len(x)), spec)[ei]
    ds = lgb.Dataset(feats, label=lab, weight=w, feature_name=[*names, "side", "tf", "template_id"],
                     categorical_feature=["template_id"], free_raw_data=True)
    return lgb.train(_lgb_params(spec, seed, threads), ds, num_boost_round=rounds)


def _spearman_abs(x: pd.DataFrame) -> pd.DataFrame:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return x.corr(method="spearman", min_periods=30).abs()


def _stab_gain(args: tuple[str, np.ndarray, dict[str, Any], int, int, list[str]]) -> np.ndarray:
    """One stability-selection draw (in a spawned worker): the LightGBM gain of every pool column on `rows`."""
    d, rows, spec_d, seed, threads, pool = args
    a = {k: np.load(Path(d) / f"{k}.npy", mmap_mode="r") for k in ("x", "side", "tf", "mask", "y", "year")}
    spec = ModelSpec(**spec_d)
    bst = _lgb_fit(np.asarray(a["x"][rows]), np.asarray(a["side"][rows]), np.asarray(a["tf"][rows]),
                   np.asarray(a["mask"][rows]), np.asarray(a["y"][rows]), spec, spec.stab_rounds, seed, threads, pool,
                   year=np.asarray(a["year"][rows]), real=np.ones(len(rows), dtype=bool))
    return np.asarray(bst.feature_importance(importance_type="gain"), dtype=float)[:len(pool)]


def stability_select(inputs: Inputs, out: OutcomeView, spec: ModelSpec, seed: int, threads: int = 8) -> Selection:
    """Section B1 on training rows only: `stab_draws` ISO-week-blocked half-subsamples; a column reaching the
    LightGBM-gain top `n_select` in >= 60 % of them is kept, the rest filled by frequency; of a pair with |rho| > 0.9
    (pairwise complete) the less frequent one goes. Draws run in parallel spawned workers (one thread each; the draws
    are fixed in the parent, so the result does not depend on the worker count)."""
    import tempfile
    from concurrent.futures import ProcessPoolExecutor
    from multiprocessing import get_context
    if not real_rows(inputs.events).all():
        raise ValueError("feature selection reads real rows only (v2 card section 6)")
    pool = [c for c in BF.POOL if c not in set(inputs.excluded)]      # quant pre-read fix 1: C5 columns out first
    x = inputs.X[pool].to_numpy(np.float64)
    side = inputs.events["side"].to_numpy(float)
    tf = inputs.events["tf"].map(TF_CODE).to_numpy(float)
    weeks = inputs.events["week"].to_numpy()
    uw = np.unique(weeks)
    rng = np.random.default_rng(seed)
    hits = np.zeros(len(pool))
    draws = [np.flatnonzero(np.isin(weeks, rng.choice(uw, size=max(1, len(uw) // 2), replace=False)))
             for _ in range(spec.stab_draws)]
    with tempfile.TemporaryDirectory(prefix="box-learn-stab-") as d:
        for k, v in (("x", x), ("side", side), ("tf", tf), ("mask", inputs.mask), ("y", out.atr),
                     ("year", inputs.events["year"].to_numpy(int))):
            np.save(Path(d) / f"{k}.npy", v)
        jobs = [(d, rows, spec.model_dump(), seed, 1, pool) for rows in draws]
        if threads > 1 and len(jobs) > 1:
            with ProcessPoolExecutor(max_workers=min(threads, len(jobs)), mp_context=get_context("spawn")) as ex:
                gains = list(ex.map(_stab_gain, jobs))
        else:
            gains = [_stab_gain(j) for j in jobs]
    for gain in gains:                       # quant ruling 1: no column is dropped for its NaN share
        top = np.argsort(-gain, kind="stable")[:spec.n_select]
        hits[top[gain[top] > 0]] += 1
    freq = hits / spec.stab_draws
    order = sorted(range(len(pool)), key=lambda i: (-freq[i], i))
    names_o = [pool[i] for i in order]
    rho = _spearman_abs(inputs.X[names_o]).to_numpy(float)
    pos = {n: j for j, n in enumerate(names_o)}
    kept: list[str] = []
    for i in order:
        n = pool[i]
        r = rho[pos[n], [pos[k] for k in kept]] if kept else np.zeros(0)
        if (np.nan_to_num(r, nan=0.0) > spec.rho_max).any():
            continue
        kept.append(n)
        if len(kept) == spec.n_select:
            break
    return Selection(names=tuple(kept), freq={pool[i]: float(freq[i]) for i in range(len(pool)) if freq[i] > 0},
                     ranked=tuple(pool[i] for i in order))


_SELECTIONS: dict[str, Selection] = {}


def _selection(itr: Inputs, otr: OutcomeView, spec: ModelSpec, seed: int, threads: int) -> Selection:
    """`stability_select`, memoised on the exact training rows (event ids, features, mask, labels), the spec and
    the seed: both learners, the planted leg and the truncation leg see the same training rows of a fold and so the
    same selection; any change of rows or labels (the shuffle leg) selects afresh."""
    h = hashlib.sha256(spec.model_dump_json().encode())
    h.update(str(seed).encode())
    h.update("\n".join(itr.events["event_id"].astype(str)).encode())
    h.update(",".join(itr.excluded).encode())
    for a in (itr.X.to_numpy(np.float64), itr.mask, otr.atr):
        h.update(np.ascontiguousarray(a).tobytes())
    key = h.hexdigest()
    if key not in _SELECTIONS:
        _SELECTIONS[key] = stability_select(itr, otr, spec, seed=seed, threads=threads)
    return _SELECTIONS[key]


# ------------------------------------------------------------------------------------------------ walk-forward
@dataclasses.dataclass(frozen=True)
class Decisions:
    """OOF decisions only (no label): per event idx, tf, side, year, week, day, class, tpl (-1 none feasible), best
    (predicted ATR_T), kept, the fold's C_best template and coverage; per-seed tpl / best / kept."""
    learner: str
    frame: pd.DataFrame
    seed_tpl: np.ndarray
    seed_best: np.ndarray
    seed_kept: np.ndarray
    selected: dict[int, tuple[str, ...]]
    train_choices: dict[tuple[int, int], tuple[np.ndarray, np.ndarray, np.ndarray]]
    pred: dict[int, np.ndarray] = dataclasses.field(default_factory=dict)
    models: dict[int, Any] = dataclasses.field(default_factory=dict)       # not in sha: the fold models

    def sha(self) -> str:
        h = hashlib.sha256(self.learner.encode())
        h.update(pd.util.hash_pandas_object(self.frame, index=False).to_numpy().tobytes())
        for a in (self.seed_tpl, self.seed_best, self.seed_kept):
            h.update(np.ascontiguousarray(a).tobytes())
        return h.hexdigest()


def choose(pred: np.ndarray, mask: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Argmax of the predicted ATR_T over the feasible templates; taken iff > 0 (section B3)."""
    v = np.where(mask, pred, -np.inf)
    tpl = np.argmax(v, axis=1)
    best = v[np.arange(len(v)), tpl]
    none = ~mask.any(1)
    tpl = np.where(none, -1, tpl)
    best = np.where(none, np.nan, best)
    return tpl, best, np.where(none, False, best > 0)


def _c_best_values(inputs: Inputs, out: OutcomeView) -> dict[str, np.ndarray]:
    """Per T, each fixed template's per-candidate policy value on training rows (section B5; quant pre-read fix 2):
    its known ATR_T summed over the rows where it is feasible, divided by every row of the T, the quantity `_val`
    scores out of sample (a fixed control that cannot trade on a row scores a no-trade, 0)."""
    res: dict[str, np.ndarray] = {}
    val = np.where(inputs.mask & np.isfinite(out.atr), np.nan_to_num(out.atr, nan=0.0), 0.0)
    for tf in inputs.events["tf"].unique():
        sel = (inputs.events["tf"] == tf).to_numpy()
        res[str(tf)] = val[sel].sum(0) / max(1, int(sel.sum()))
    return res


def _c_best(inputs: Inputs, out: OutcomeView) -> dict[str, int]:
    """C_best per T on training rows: the fixed template with the best per-candidate policy value."""
    return {tf: int(np.argmax(v)) for tf, v in _c_best_values(inputs, out).items()}


def _coverage(x_te: pd.DataFrame, x_tr: pd.DataFrame, tf_te: np.ndarray, tf_tr: np.ndarray,
              names: Sequence[str]) -> np.ndarray:
    cov = np.zeros(len(x_te))
    for tf in np.unique(tf_te):
        live = [n for n in names if x_tr.loc[tf_tr == tf, n].notna().any()]
        sel = tf_te == tf
        cov[sel] = x_te.loc[sel, live].notna().mean(axis=1).to_numpy() if live else 0.0
    return cov


def _fold(inputs: Inputs, outcomes: Outcomes, spec: ModelSpec, learner: str, year: int, seeds: Sequence[int],
          threads: int, planted: np.ndarray | None, keep_train: bool, synthetic: bool) -> dict[str, Any] | None:
    ev = inputs.events
    real = real_rows(ev)
    pool_tr = train_mask(ev, year, spec)
    tr = np.flatnonzero(pool_tr & real)                 # selection, scaler, C_best, coverage, early stopping, rules
    fit = np.flatnonzero(pool_tr) if synthetic else tr  # the loss: the same rows plus the purged synthetic ones
    te = np.flatnonzero((ev["year"].to_numpy() == year) & real)
    if not len(tr) or not len(te):
        return None
    if np.intersect1d(fit, te).size:                            # pragma: no cover - train_mask cuts at the year
        raise RuntimeError(f"fold {year}: a test row is in its own training rows")
    itr = inputs.take(tr)
    otr = outcomes.take(tr)
    ofit = otr if len(fit) == len(tr) else outcomes.take(fit)
    yr = ev["year"].to_numpy(int)
    sel = _selection(itr, otr, spec, spec.boot_seed + year, threads)
    names = list(sel.names)
    model_inputs(names, learner)
    x_all = inputs.X[names].copy()
    if planted is not None:                                   # the planted leg: the last selected column carries it
        x_all[names[-1]] = planted
    side = ev["side"].to_numpy(float)
    tf = ev["tf"].map(TF_CODE).to_numpy(float)
    xa = x_all.to_numpy(np.float64)
    preds: list[np.ndarray] = []
    preds_tr: list[np.ndarray] = []
    if learner == "lightgbm":
        bst = _lgb_fit(xa[fit], side[fit], tf[fit], inputs.mask[fit], ofit.atr, spec, spec.lgb_rounds, spec.boot_seed,
                       threads, names, year=yr[fit], real=real[fit])
        for rows, store in ((te, preds), (tr, preds_tr) if keep_train else (np.zeros(0, int), [])):
            if not len(rows):
                continue
            feats, ei, ti, _ = _stack(xa[rows], side[rows], tf[rows], inputs.mask[rows])
            p = np.full((len(rows), N_TPL), -np.inf)
            if len(feats):
                p[ei, ti] = bst.predict(feats, num_threads=threads)
            store.append(p)
        seed_list: Sequence[int] = (spec.boot_seed,)
        models: Any = bst
    else:
        sc = NN.scaler(xa[tr])
        val_y = year - 1
        inner = np.flatnonzero(train_mask(ev.iloc[fit], val_y, spec))
        val = np.flatnonzero((yr[fit] == val_y) & real[fit])
        if not len(inner) or not len(val):
            inner, val = np.arange(len(fit)), np.zeros(0, dtype=int)

        def batch(local: np.ndarray) -> NN.Batch:
            rows = fit[local]
            cells = (inputs.mask[rows] & np.isfinite(ofit.atr[local])).sum(1)
            return NN.Batch(x=NN.design(xa[rows], side[rows], tf[rows], sc), y=ofit.atr[local],
                            m=inputs.mask[rows], fill_y=ofit.fill_y[local], fill_k=ofit.fill_known[local],
                            aux=ofit.aux[local], aux_k=ofit.aux_known[local],
                            w=cell_weights(tf[rows], yr[rows], real[rows], cells, spec))
        btr = batch(inner)
        bva = batch(val) if len(val) else None
        xte = NN.design(xa[te], side[te], tf[te], sc)
        xtr = NN.design(xa[tr], side[tr], tf[tr], sc) if keep_train else None
        models = NN.fit_many(btr, bva, spec, seeds, threads=threads)
        for fitted in models:
            preds.append(fitted.predict(xte, spec))
            if xtr is not None:
                preds_tr.append(fitted.predict(xtr, spec))
        seed_list = tuple(int(s) for s in seeds)
        models = (sc, models)
    mask_te = inputs.mask[te]
    per = [choose(p, mask_te) for p in preds]
    mean_pred = np.mean(np.stack(preds), axis=0) if len(preds) > 1 else preds[0]
    tpl, best, kept = choose(mean_pred, mask_te)
    tf_s = ev["tf"].to_numpy()
    cb = _c_best(itr, otr)
    frame = pd.DataFrame({"idx": te, "tf": tf_s[te], "side": ev["side"].to_numpy()[te], "year": year,
                          "week": ev["week"].to_numpy()[te], "day": ev["day"].to_numpy()[te], "tpl": tpl,
                          "best": best, "kept": kept, "cbest": [cb.get(str(t), -1) for t in tf_s[te]],
                          "covered": _coverage(inputs.X.iloc[te][names].reset_index(drop=True),
                                               inputs.X.iloc[tr][names].reset_index(drop=True), tf_s[te], tf_s[tr],
                                               names)})
    train_choices: dict[tuple[int, int], tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    for s, p in zip(seed_list, preds_tr, strict=False):
        ct, _, ck = choose(p, inputs.mask[tr])
        train_choices[(year, s)] = (tr, ct, ck)
    return {"frame": frame, "seed_tpl": np.stack([c[0] for c in per], 1), "seed_best": np.stack([c[1] for c in per], 1),
            "seed_kept": np.stack([c[2] for c in per], 1), "names": tuple(names), "train_choices": train_choices,
            "pred": mean_pred, "models": models}


def walk_forward(inputs: Inputs, outcomes: Outcomes, spec: ModelSpec, learner: str, *,
                 years: Sequence[int] | None = None, seeds: Sequence[int] | None = None, threads: int = 8,
                 planted: np.ndarray | None = None, keep_train: bool = False, synthetic: bool = True,
                 log: Callable[[str], None] | None = None) -> Decisions:
    """The OOF decisions over `years` (default the card's 2012-17), fold by fold (`_fold`). Touches the outcomes of
    training rows only. `synthetic` False: the synthetic rows are left out of the loss too (C0)."""
    if learner not in LEARNERS:
        raise ValueError(f"learner {learner!r} not in {LEARNERS}")
    if learner == "lightgbm" and lgb is None:  # pragma: no cover
        raise RuntimeError("lightgbm is not installed")
    seeds = tuple(spec.seeds if seeds is None else seeds)
    parts = []
    for y in (spec.oof_years if years is None else years):
        f = _fold(inputs, outcomes, spec, learner, int(y), seeds, threads, planted, keep_train, synthetic)
        if f is not None:
            parts.append((int(y), f))
            if log:
                log(f"{learner} fold {y}: {len(f['frame'])} OOF events, {len(f['names'])} columns")
    if not parts:
        empty = pd.DataFrame(columns=["idx", "tf", "side", "year", "week", "day", "tpl", "best", "kept", "cbest",
                                      "covered"])
        z = np.zeros((0, 1))
        return Decisions(learner, empty, z.astype(int), z, z.astype(bool), {}, {})
    return Decisions(learner=learner, frame=pd.concat([p["frame"] for _, p in parts], ignore_index=True),
                     seed_tpl=np.concatenate([p["seed_tpl"] for _, p in parts]),
                     seed_best=np.concatenate([p["seed_best"] for _, p in parts]),
                     seed_kept=np.concatenate([p["seed_kept"] for _, p in parts]),
                     selected={y: p["names"] for y, p in parts},
                     train_choices={k: v for _, p in parts for k, v in p["train_choices"].items()},
                     pred={y: p["pred"] for y, p in parts}, models={y: p["models"] for y, p in parts})


# ------------------------------------------------------------------------------------------------ seed gate
class SeedGateRead(FrozenRecord):
    decisions_sha: str
    per_tf: dict[str, dict[str, float]]
    passed: dict[str, bool]
    live: Literal[False] = False


def seed_gate(dec: Decisions, spec: ModelSpec) -> SeedGateRead:
    """Section B3, label-free, before any OOF outcome: per T, across the seeds, the mean pairwise Spearman of the best
    value >= 0.80, chosen-template agreement (skip included) >= 0.60 and kept-set Jaccard >= 0.50. Fewer than two
    seeds: UNSTABLE."""
    from scipy.stats import spearmanr
    per: dict[str, dict[str, float]] = {}
    passed: dict[str, bool] = {}
    s = dec.seed_tpl.shape[1] if dec.seed_tpl.ndim == 2 else 0
    for tf in sorted(dec.frame["tf"].astype(str).unique()):
        sel = (dec.frame["tf"].astype(str) == tf).to_numpy()
        if s < 2 or not sel.any():
            per[tf] = {"spearman": float("nan"), "agreement": float("nan"), "jaccard": float("nan"), "seeds": float(s)}
            passed[tf] = False
            continue
        b, k = dec.seed_best[sel], dec.seed_kept[sel]
        ch = np.where(k, dec.seed_tpl[sel], -1)
        sp, ag, ja = [], [], []
        fin = np.isfinite(b).all(1)
        for i in range(s):
            for j in range(i + 1, s):
                r = spearmanr(b[fin, i], b[fin, j]).statistic if fin.sum() > 2 else float("nan")
                sp.append(float(r))
                ag.append(float((ch[:, i] == ch[:, j]).mean()))
                u = (k[:, i] | k[:, j]).sum()
                ja.append(float((k[:, i] & k[:, j]).sum() / u) if u else 1.0)
        m = {"spearman": float(np.nanmean(sp)) if np.isfinite(sp).any() else float("nan"),
             "agreement": float(np.mean(ag)), "jaccard": float(np.mean(ja)), "seeds": float(s)}
        per[tf] = m
        passed[tf] = bool(m["spearman"] >= spec.seed_spearman and m["agreement"] >= spec.seed_agreement
                          and m["jaccard"] >= spec.seed_jaccard)
    return SeedGateRead(decisions_sha=dec.sha(), per_tf=per, passed=passed)


# ------------------------------------------------------------------------------------------------ controls
def c_rand_draw(frame: pd.DataFrame, mask: np.ndarray, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    """One C_rand draw (section B5, quant rev 4 finding 4): per T x year, take with the model's keep share; the
    template drawn from the model's own OOF chosen-template distribution (kept choices) in that T x year, restricted
    to the event's feasible templates; none feasible in its support: skip."""
    n = len(frame)
    take = np.zeros(n, dtype=bool)
    tpl = np.full(n, -1, dtype=int)
    key = frame["tf"].astype(str) + "|" + frame["year"].astype(str)
    kept = frame["kept"].to_numpy(bool)
    tp = frame["tpl"].to_numpy(int)
    for k in key.unique():
        rows = np.flatnonzero((key == k).to_numpy())
        q = kept[rows].mean() if len(rows) else 0.0
        counts = np.bincount(tp[rows][kept[rows] & (tp[rows] >= 0)], minlength=N_TPL).astype(float)
        if counts.sum() == 0:
            continue
        u = rng.random(len(rows)) < q
        for j, i in enumerate(rows):
            if not u[j]:
                continue
            w = counts * mask[i]
            tot = w.sum()
            if tot <= 0:
                continue
            tpl[i] = int(rng.choice(N_TPL, p=w / tot))
            take[i] = True
    return take, tpl


def _val(out: OutcomeView, mask: np.ndarray, tpl: np.ndarray) -> np.ndarray:
    """The realised ATR_T of template `tpl` per row; infeasible, none or unknown: 0 (no trade / no fill)."""
    i = np.arange(len(tpl))
    t = np.clip(tpl, 0, N_TPL - 1)
    v = np.nan_to_num(out.atr[i, t], nan=0.0)
    return np.where((tpl >= 0) & mask[i, t], v, 0.0)


def perm_expectation(frame: pd.DataFrame, out: OutcomeView, mask: np.ndarray, cls: np.ndarray
                     ) -> tuple[np.ndarray, np.ndarray]:
    """C_perm (exact): per row, E over a uniform permutation of the decisions within its class of the row's value
    under them, over the permuted decisions that exist for the row (quant ruling 2: an infeasible template is left
    out, never scored); (decisions with skip, the choice alone never skipping). None exists: 0 (no trade)."""
    tp = frame["tpl"].to_numpy(int)
    kept = frame["kept"].to_numpy(bool)
    val = np.nan_to_num(out.atr, nan=0.0)
    dec, cho = np.zeros(len(frame)), np.zeros(len(frame))
    for c in np.unique(cls):
        idx = np.flatnonzero(cls == c)
        ok = tp[idx] >= 0
        c_all = np.bincount(tp[idx][ok], minlength=N_TPL).astype(float)
        c_kept = np.bincount(tp[idx][ok & kept[idx]], minlength=N_TPL).astype(float)
        m = mask[idx].astype(float)
        den = m @ c_all
        with np.errstate(all="ignore"):
            dec[idx] = np.where(den > 0, (val[idx] * m) @ c_kept / den, 0.0)
            cho[idx] = np.where(den > 0, (val[idx] * m) @ c_all / den, 0.0)
    return dec, cho


def cluster_bound(values: np.ndarray, keys: np.ndarray, block: float, spec: ModelSpec, alpha: float | None = None
                  ) -> tuple[float | None, float | None]:
    """One-sided (lo, ub) at 1 - alpha of the mean of `values` (a ratio of cluster sums to cluster counts), from the
    stationary bootstrap over the clusters `keys` in time order (mean block `block` clusters)."""
    a = spec.alpha if alpha is None else alpha
    v = np.asarray(values, dtype=float)
    k = np.asarray(keys).astype(str)
    uk, inv = np.unique(k, return_inverse=True)
    if len(v) < 2 or len(uk) < 2:
        return None, None
    s = np.bincount(inv, weights=v, minlength=len(uk))
    c = np.bincount(inv, minlength=len(uk)).astype(float)
    idx = stationary_bootstrap_indices(len(uk), spec.boot, float(block), spec.boot_seed)
    with np.errstate(all="ignore"):
        means = s[idx].sum(1) / c[idx].sum(1)
    means = means[np.isfinite(means)]
    return float(np.quantile(means, a)), float(np.quantile(means, 1 - a))


def cluster_bounds(values: np.ndarray, weeks: np.ndarray, days: np.ndarray, spec: ModelSpec,
                   alpha: float | None = None) -> tuple[float | None, float | None]:
    """Section B5: the ISO-week bound (mean block `mean_block_weeks`) and the day bound (`mean_block_days`), the
    wider of the two."""
    lw, uw = cluster_bound(values, weeks, spec.mean_block_weeks, spec, alpha)
    ld, ud = cluster_bound(values, days, spec.mean_block_days, spec, alpha)
    if lw is None or ld is None or uw is None or ud is None:
        return None, None
    return min(lw, ld), max(uw, ud)


def week_se(values: np.ndarray, weeks: np.ndarray) -> float:
    k = np.asarray(weeks).astype(str)
    uk, inv = np.unique(k, return_inverse=True)
    if len(uk) < 2:
        return 0.0
    s = np.bincount(inv, weights=np.asarray(values, float), minlength=len(uk))
    return float(math.sqrt(len(uk)) * s.std(ddof=1) / len(values))


# ------------------------------------------------------------------------------------------------ the gate
class CellStats(FrozenRecord):
    config: str = "C0"
    learner: str
    tf: str
    n: int
    rows_per_year: dict[str, int]
    coverage: float
    keep_share: float
    filled_kept_n: int
    kept_atr: float | None             # per filled kept trade, ATR_T
    lo_kept_atr: float | None
    ub90_kept_atr: float | None        # the futility rule's one-sided 90 % bound (section 4)
    kept_r: float | None               # own R, clipped +-10
    lo_kept_r: float | None
    d_best: float                      # per candidate, ATR_T
    lo_d_best: float | None
    d_rand: float
    lo_d_rand: float | None
    d_perm: float
    lo_d_perm: float | None
    years_pos: int
    stress_atr: float | None           # per filled kept trade at 1.5x cost
    seed_ok: bool
    win_rate: float | None = None               # share of filled kept trades with net > 0
    breakeven_win_rate: float | None = None     # mean net loss / (mean net win + mean net loss)
    lo_bonferroni: dict[str, float | None] = Field(default_factory=dict)   # the bounds at alpha / cells_scored
    v_model: float = 0.0               # reported: per candidate, no-fill = 0
    v_all: float = 0.0
    v_best: float = 0.0
    v_rand: float = 0.0
    net_usd_per_trade: float | None = None
    cost_r: float | None = None
    mix: dict[str, dict[str, int]] = Field(default_factory=dict)
    dsr: float | None = None
    k_eff: int | None = None
    verdict: Verdict | None = None
    failed: tuple[str, ...] = ()
    live: Literal[False] = False


def _pos(b: float | None) -> bool:
    return b is not None and b > BOUND_EPS


def verdict(c: CellStats, spec: ModelSpec = FROZEN) -> CellStats:
    """Whether a cell may be nominated (ruling 2026-12-24 section 4, point 3), a development score and never a PASS:
    REPORT_ONLY at 1d, NOT_READY on too few rows, coverage or an unstable NN, else every condition or NOT_QUALIFIED."""
    if c.tf not in NOMINABLE:
        return c.model_copy(update={"verdict": "REPORT_ONLY", "failed": ()})
    nr = [w for w, bad in (
        (f"n {c.n} < {spec.n_min}", c.n < spec.n_min),
        (f"coverage {c.coverage:.3f} < {spec.coverage_min}", c.coverage < spec.coverage_min),
        ("seed gate failed (UNSTABLE)", not c.seed_ok),
        *((f"year {y}: {k} < {spec.year_min}", k < spec.year_min) for y, k in c.rows_per_year.items())) if bad]
    if nr:
        return c.model_copy(update={"verdict": "NOT_READY", "failed": tuple(nr)})
    checks = {"net": _pos(c.kept_r) and _pos(c.kept_atr),
              "controls": _pos(c.lo_d_best) and _pos(c.lo_d_rand) and _pos(c.lo_d_perm),
              "trades": c.filled_kept_n >= spec.kept_min, "years": c.years_pos >= spec.years_pos_min,
              "stress": _pos(c.stress_atr)}
    failed = tuple(k for k, ok in checks.items() if not ok)
    return c.model_copy(update={"verdict": "QUALIFIES" if not failed else "NOT_QUALIFIED", "failed": failed})


class KeepTest(FrozenRecord):
    """C1 against C0 of one learner on the same events (ruling 2026-12-24 section 6)."""
    kept: bool
    diff_4h: float
    lo80_4h: float | None
    years_pos: int
    other: dict[str, float]            # the paired difference at every other T; 1d decides nothing
    live: Literal[False] = False


def keep_test(c0: Decisions, c1: Decisions, inputs: Inputs, outcomes: Outcomes, spec: ModelSpec, *,
              tfs: Sequence[str] = PRIMARY_TFS) -> KeepTest:
    """`tfs`: the T whose outcomes may be read (an UNSTABLE NN cell's never are)."""
    if not c0.frame[["idx", "tf"]].equals(c1.frame[["idx", "tf"]]):
        raise ValueError("the keep test pairs the same out-of-fold events")
    use = c0.frame["tf"].astype(str).isin(tfs).to_numpy()
    fr = c0.frame[use]
    idx = fr["idx"].to_numpy(int)
    d = policy_value(c1, inputs, outcomes, use) - policy_value(c0, inputs, outcomes, use)
    tf, yr = fr["tf"].astype(str).to_numpy(), fr["year"].to_numpy(int)
    by = {str(t): float(d[tf == t].mean()) for t in np.unique(tf)}
    f = tf == "4h"
    ev = inputs.events.iloc[idx[f]]
    lo = cluster_bounds(d[f], ev["week"].to_numpy(), ev["day"].to_numpy(), spec, spec.keep_alpha)[0]
    ypos = sum(1 for y in spec.oof_years if (f & (yr == y)).any() and d[f & (yr == y)].mean() > 0)
    ok = (by.get("4h", 0.0) > 0 and ypos >= spec.years_pos_min and _pos(lo)
          and all(by.get(t, 0.0) >= -spec.keep_other_max for t in ("15m", "1h")))
    return KeepTest(kept=bool(ok), diff_4h=by.get("4h", 0.0), lo80_4h=lo, years_pos=int(ypos),
                    other={t: v for t, v in by.items() if t != "4h"})


class Nominee(FrozenRecord):
    config: str
    learner: str
    tfs: tuple[str, ...]
    mean_v: float                      # the mean per-candidate net in ATR over its qualifying T
    live: Literal[False] = False


def nominee(cells: Mapping[str, Mapping[str, CellStats]], keep: Mapping[str, KeepTest | None]) -> Nominee | None:
    """The round's best candidate for the line's one nomination (section 4, point 3): one learner, one configuration
    and its qualifying T, the highest mean per-candidate net in ATR across them. C1 only where its keep test held."""
    best: Nominee | None = None
    for name, by_tf in cells.items():
        config, learner = name.split("/")
        k = keep.get(learner)
        if config != "C0" and not (k is not None and k.kept):
            continue
        tfs = tuple(t for t in NOMINABLE if t in by_tf and by_tf[t].verdict == "QUALIFIES")
        if not tfs:
            continue
        v = float(np.mean([by_tf[t].v_model for t in tfs]))
        if best is None or v > best.mean_v:
            best = Nominee(config=config, learner=learner, tfs=tfs, mean_v=v)
    return best


def _mix(frame: pd.DataFrame) -> dict[str, dict[str, int]]:
    t = frame.loc[frame["kept"].astype(bool), "tpl"].to_numpy(int)
    out: dict[str, dict[str, int]] = {"entry": {}, "stop": {}, "exit": {}}
    for ax, names, arr in (("entry", BL.SERVABLE_ENTRIES, TPL_E), ("stop", BL.SERVABLE_STOPS, TPL_S),
                           ("exit", BL.EXITS, TPL_X)):
        for k, c in zip(*np.unique(arr[t], return_counts=True), strict=True):
            out[ax][names[int(k)]] = int(c)
    return out


def _dsr(x: np.ndarray, k_eff: int | None) -> float | None:
    if k_eff is None or len(x) < 3 or not np.std(x) > 0:
        return None
    from scipy.stats import kurtosis, skew
    sr = float(np.mean(x) / np.std(x, ddof=1))
    return deflated_sharpe(sr, int(k_eff), len(x), float(skew(x)), float(kurtosis(x, fisher=False)), 1.0 / len(x))


def policy_value(dec: Decisions, inputs: Inputs, outcomes: Outcomes, use: np.ndarray) -> np.ndarray:
    """The realised net in ATR_T of the out-of-fold candidates `use` under `dec`, a skip or no fill 0."""
    fr = dec.frame[use]
    idx = fr["idx"].to_numpy(int)
    v = _val(outcomes.take(idx), inputs.mask[idx], fr["tpl"].to_numpy(int))
    return np.where(fr["kept"].to_numpy(bool), v, 0.0)


def _win_rates(net: np.ndarray) -> tuple[float | None, float | None]:
    """The win rate and the one at which these wins and losses net to 0; both on net results, costs inside."""
    if not len(net):
        return None, None
    win, loss = net[net > 0], -net[net <= 0]
    w, x = float(win.mean()) if len(win) else 0.0, float(loss.mean()) if len(loss) else 0.0
    return float(len(win) / len(net)), (x / (w + x) if w + x > 0 else None)


def score(dec: Decisions, inputs: Inputs, outcomes: Outcomes, spec: ModelSpec, *, seed_read: SeedGateRead | None,
          config: str = "C0", k_eff: int | None = None) -> dict[str, CellStats]:
    """Per T, the CellStats and verdict of `dec`. An NN read needs the seed gate run on these very decisions
    (`SeedGateFirst`); an UNSTABLE NN cell is NOT_READY and its OOF outcomes are never taken."""
    if dec.learner == "nn":
        if seed_read is None or seed_read.decisions_sha != dec.sha():
            raise SeedGateFirst("box-learn-v2: the NN's OOF outcomes are read only after the seed-stability gate on "
                                "the same decisions (section B3)")
    cls = np.asarray(feas_class(inputs.take(dec.frame["idx"].to_numpy(int)))) if len(dec.frame) else np.array([])
    cells: dict[str, CellStats] = {}
    rng = np.random.default_rng(spec.boot_seed)
    tight = spec.alpha / spec.cells_scored
    for tf in sorted(dec.frame["tf"].astype(str).unique()):
        sel = (dec.frame["tf"].astype(str) == tf).to_numpy()
        fr = dec.frame[sel].reset_index(drop=True)
        counts = fr.groupby("year").size()
        per_year = {str(y): int(counts.get(y, 0)) for y in spec.oof_years}
        cov = float(fr["covered"].mean()) if len(fr) else 0.0
        keep = float(fr["kept"].mean()) if len(fr) else 0.0
        seed_ok = True if dec.learner != "nn" else bool(seed_read and seed_read.passed.get(tf, False))
        if not seed_ok:
            cells[tf] = verdict(CellStats(config=config, learner=dec.learner, tf=tf, n=len(fr), rows_per_year=per_year,
                                          coverage=cov, keep_share=keep, filled_kept_n=0, kept_atr=None,
                                          lo_kept_atr=None, ub90_kept_atr=None, kept_r=None, lo_kept_r=None, d_best=0.0,
                                          lo_d_best=None, d_rand=0.0, lo_d_rand=None, d_perm=0.0, lo_d_perm=None,
                                          years_pos=0, stress_atr=None, seed_ok=False), spec)
            continue
        idx = fr["idx"].to_numpy(int)
        out = outcomes.take(idx)                        # the OOF outcomes: after the seed gate only
        mask = inputs.mask[idx]
        tp, kept = fr["tpl"].to_numpy(int), fr["kept"].to_numpy(bool)
        v = np.where(kept, _val(out, mask, tp), 0.0)
        v_best = _val(out, mask, fr["cbest"].to_numpy(int))
        v_all = _val(out, mask, np.full(len(fr), C_ALL))
        v_rand = np.zeros(len(fr))
        for _ in range(spec.rand_draws):
            take, rt = c_rand_draw(fr, mask, rng)
            v_rand += np.where(take, _val(out, mask, rt), 0.0)
        v_rand /= spec.rand_draws
        e_dec, _ = perm_expectation(fr, out, mask, cls[sel])
        i = np.arange(len(fr))
        t = np.clip(tp, 0, N_TPL - 1)
        fk = kept & (tp >= 0) & out.filled[i, t] & mask[i, t]
        wk, dy = fr["week"].to_numpy(), fr["day"].to_numpy()
        ka, kr = out.atr[i, t][fk], out.r[i, t][fk]

        def lo(x: np.ndarray, a: float, rows: np.ndarray, wk: np.ndarray = wk, dy: np.ndarray = dy) -> float | None:
            return cluster_bounds(x, wk[rows], dy[rows], spec, a)[0] if rows.sum() > 1 else None
        every = np.ones(len(fr), dtype=bool)
        ub90 = cluster_bounds(ka, wk[fk], dy[fk], spec, spec.futility_alpha)[1] if fk.sum() > 1 else None
        diffs = {"d_best": v - v_best, "d_rand": v - v_rand, "d_perm": v - e_dec}
        wide: dict[str, Any] = {**{k: float(x.mean()) for k, x in diffs.items()},
                                **{f"lo_{k}": lo(x, spec.alpha, every) for k, x in diffs.items()}}
        yr = fr["year"].to_numpy()
        ypos = sum(1 for y in spec.oof_years if (fk & (yr == y)).any() and float(out.atr[i, t][fk & (yr == y)].mean()) > 0)
        wr, be = _win_rates(ka)
        cs = CellStats(config=config, learner=dec.learner, tf=tf, n=len(fr), rows_per_year=per_year, coverage=cov,
                       keep_share=keep, filled_kept_n=int(fk.sum()), kept_atr=float(ka.mean()) if len(ka) else None,
                       lo_kept_atr=lo(ka, spec.alpha, fk), ub90_kept_atr=ub90,
                       kept_r=float(kr.mean()) if len(kr) else None, lo_kept_r=lo(kr, spec.alpha, fk),
                       **wide, years_pos=int(ypos),
                       stress_atr=float(out.stress_atr[i, t][fk].mean()) if fk.any() else None, seed_ok=True,
                       win_rate=wr, breakeven_win_rate=be,
                       lo_bonferroni={"kept_atr": lo(ka, tight, fk), "kept_r": lo(kr, tight, fk),
                                      **{k: lo(x, tight, every) for k, x in diffs.items()}},
                       v_model=float(v.mean()), v_all=float(v_all.mean()), v_best=float(v_best.mean()),
                       v_rand=float(v_rand.mean()),
                       net_usd_per_trade=float(out.usd[i, t][fk].mean()) if fk.any() else None,
                       cost_r=float(np.nanmean(out.cost_r[i, t][fk])) if fk.any() else None, mix=_mix(fr),
                       dsr=_dsr(ka, k_eff), k_eff=k_eff)
        cells[tf] = verdict(cs, spec)
    return cells


# ------------------------------------------------------------------------------------------------ leak suite
def _info(dec: Decisions, inputs: Inputs, outcomes: Outcomes, *, with_side: bool) -> dict[str, float]:
    """The information in the decisions net of any unconditional template or skip effect: d3 = V - C_perm and dc = the
    choice alone against its permutation expectation (per event, week-clustered SE)."""
    fr = dec.frame
    if not len(fr):
        return {"mean": 0.0, "se": 0.0, "choice_mean": 0.0, "choice_se": 0.0, "n": 0.0}
    idx = fr["idx"].to_numpy(int)
    out = outcomes.take(idx)
    mask = inputs.mask[idx]
    cls = feas_class(inputs.take(idx), with_side=with_side)
    tp, kept = fr["tpl"].to_numpy(int), fr["kept"].to_numpy(bool)
    v = np.where(kept, _val(out, mask, tp), 0.0)
    e_dec, e_cho = perm_expectation(fr, out, mask, cls)
    d3, dc = v - e_dec, _val(out, mask, tp) - e_cho
    wk = fr["week"].to_numpy()
    return {"mean": float(d3.mean()), "se": week_se(d3, wk), "choice_mean": float(dc.mean()),
            "choice_se": week_se(dc, wk), "n": float(len(fr))}


def _leak_seeds(spec: ModelSpec, learner: str) -> tuple[int, ...]:
    return spec.seeds[:1] if learner == "nn" else spec.seeds


def shuffle_leg(inputs: Inputs, outcomes: Outcomes, spec: ModelSpec, learner: str, *,
                years: Sequence[int] | None = None, threads: int = 8,
                synthetic: bool = True) -> dict[str, Any]:
    """Labels permuted (whole event rows) within T x feasibility class; both info deltas inside +-4 SE."""
    cls = np.char.add(feas_class(inputs, with_side=False), np.where(real_rows(inputs.events), "|r", "|s"))
    rng = np.random.default_rng(spec.boot_seed)
    perm = np.arange(outcomes.n)
    for c in np.unique(cls):
        idx = np.flatnonzero(cls == c)
        perm[idx] = rng.permutation(idx)
    shuf = outcomes.permuted(perm)
    dec = walk_forward(inputs, shuf, spec, learner, years=years, seeds=_leak_seeds(spec, learner), threads=threads,
                       synthetic=synthetic)
    d = _info(dec, inputs, shuf, with_side=True)
    ok = abs(d["mean"]) <= spec.shuffle_se * d["se"] and abs(d["choice_mean"]) <= spec.shuffle_se * d["choice_se"]
    return {**d, "ok": bool(ok)}


def planted_leg(inputs: Inputs, outcomes: Outcomes, spec: ModelSpec, learner: str, *,
                years: Sequence[int] | None = None, threads: int = 8,
                synthetic: bool = True) -> dict[str, Any]:
    """A planted column (the realised ATR_T of the most often feasible template, 0 where infeasible, plus noise of
    its own size) replaces the last selected column; the pipeline must find it: an info delta - 1.645 SE > 0."""
    t_star = int(np.argmax(inputs.mask.mean(0)))
    a = np.where(inputs.mask[:, t_star], np.nan_to_num(outcomes._a["atr"][:, t_star], nan=0.0), 0.0)
    noise = np.random.default_rng(spec.boot_seed).normal(0.0, float(np.std(a)) or 1.0, len(a))
    dec = walk_forward(inputs, outcomes, spec, learner, years=years, seeds=_leak_seeds(spec, learner),
                       threads=threads, planted=a + noise, synthetic=synthetic)
    d = _info(dec, inputs, outcomes, with_side=True)
    caught = (d["mean"] - spec.planted_z * d["se"] > 0) or (d["choice_mean"] - spec.planted_z * d["choice_se"] > 0)
    return {**d, "caught": bool(caught)}


def truncation_leg(inputs: Inputs, outcomes: Outcomes, spec: ModelSpec, learner: str, *,
                   years: Sequence[int] | None = None, threads: int = 8, synthetic: bool = True) -> bool:
    """Each fold's decisions are bit-identical when every row decided after its year is cut."""
    seeds = _leak_seeds(spec, learner)
    same = True
    dec_ns = epoch_ns(utc_index(inputs.events["decision_utc"]))
    for y in (spec.oof_years if years is None else years):
        full = walk_forward(inputs, outcomes, spec, learner, years=(y,), seeds=seeds, threads=threads,
                            synthetic=synthetic)
        cut_at = pd.Timestamp(f"{int(y) + 1}-01-01", tz="UTC").value
        keep = np.flatnonzero(dec_ns < cut_at)
        cut = walk_forward(inputs.take(keep), outcomes.with_rows(keep), spec, learner, years=(y,), seeds=seeds,
                           threads=threads, synthetic=synthetic)
        cols = ["idx", "tpl", "best", "kept"]
        c = cut.frame[cols].copy()
        c["idx"] = keep[c["idx"].to_numpy(int)]                 # back to positions in the full rows
        same &= len(full.frame) == len(c) and full.frame[cols].reset_index(drop=True).equals(c.reset_index(drop=True))
    return bool(same)


def fill_leg(cands: pd.DataFrame, entries: pd.DataFrame, rows_1m: pd.DataFrame, spec: BL.LabelSpec,
             delay_s: Callable[[str, pd.Timestamp], float] | None = None) -> dict[str, Any]:
    """The fill leg on the data (section B4): every filled level entry (E1/E1m/EK/EKm) fills on a 1m bar opening at
    or after decision + send delay, whose ask (long) / bid (short) trades at least one tick through the level (mid
    low <= L - h - tick, mirrored), and no earlier bar of its window does."""
    c = cands.set_index("event_id")
    lvl_e = entries[entries["entry"].isin(["E1", "E1m", "EK", "EKm"]) & (entries["status"] == BL.FILLED)]
    ts = epoch_ns(utc_index(rows_1m["ts_utc"]))
    lo, hi = rows_1m["low"].to_numpy(float), rows_1m["high"].to_numpy(float)
    sess = np.asarray(DEFAULT_SESSIONS.session_label(utc_index(rows_1m["ts_utc"]))).astype(str)
    hfac = 0.5 * spec.spread_bp * 1e-4 * np.array([BL.factor(spec, s) for s in sess])   # h / L per minute
    bad: list[str] = []
    for r in lvl_e.to_dict("records"):
        ev = c.loc[r["event_id"]]
        side, L = int(ev["side"]), float(r["level_px"])
        dec = pd.Timestamp(ev["decision_utc"])
        dly = 0.0 if delay_s is None else delay_s(str(ev["tf"]), dec)
        start = dec.value + int(dly * 1e9)
        j = int(r["fill_row"])
        a = int(np.searchsorted(ts, start, side="left"))
        if j < 0 or j >= len(ts) or ts[j] < start or j < a:
            bad.append(str(r["event_id"]))
            continue
        h = L * hfac[a:j + 1]
        hit = lo[a:j + 1] <= L - h - spec.tick if side > 0 else hi[a:j + 1] >= L + h + spec.tick
        if not hit[-1] or hit[:-1].any():
            bad.append(str(r["event_id"]))
    return {"ok": not bad, "checked": int(len(lvl_e)), "failures": bad[:20], "n_failures": len(bad)}


def prefix_leg(full: pd.DataFrame, rebuild: Callable[[Sequence[Any]], pd.DataFrame]) -> dict[str, Any]:
    """Per-event prefix truncation (section B4): `rebuild(ids)` recomputes the rows of `full` (features, boxes, key
    zones, S_swing / S_kz and target levels) from minutes cut at each decision; every value must be bit-identical
    (NaN equal to NaN)."""
    got = rebuild(list(full.index)).reindex(index=full.index, columns=full.columns)
    bad = []
    for col in full.columns:
        a, b = full[col], got[col]
        same = [(x is y) or (x == y) or (_isnan(x) and _isnan(y)) if not isinstance(x, (list, np.ndarray))
                else np.array_equal(np.asarray(x, float), np.asarray(y, float), equal_nan=True)
                for x, y in zip(a, b, strict=True)]
        if not all(same):
            bad.append(col)
    return {"ok": not bad, "events": int(len(full)), "columns_failed": bad}


def _isnan(x: Any) -> bool:
    try:
        return bool(np.isnan(x))
    except TypeError:
        return x is None or x is pd.NaT


class DataLegs(FrozenRecord):
    """The data legs run by the script before the read: the fill leg, the per-event prefix leg (500 seeded events per
    T) and the upstream PIT tests (higher-rung available_utc shift, key-zone prefix truncation, labels' legs)."""
    fill_ok: bool
    prefix_ok: bool
    upstream_ok: bool
    detail: dict[str, Any] = Field(default_factory=dict)


class LeakRead(FrozenRecord):
    """Booleans only (ruling 2026-12-24 section 1.5): the planted and truncation legs run on real labels, before the look
    is spent. Keyed config/learner."""
    data: DataLegs
    shuffle: dict[str, bool]
    planted: dict[str, bool]
    truncation: dict[str, bool]
    live: Literal[False] = False

    @property
    def passed(self) -> bool:
        return (self.data.fill_ok and self.data.prefix_ok and self.data.upstream_ok and bool(self.shuffle)
                and all(self.shuffle.values()) and all(self.planted.values()) and all(self.truncation.values()))


def leak_suite(inputs: Inputs, outcomes: Outcomes, spec: ModelSpec, data: DataLegs, *, threads: int = 8,
               learners: Sequence[str] = LEARNERS, log: Callable[[str], None] | None = None) -> LeakRead:
    """Section B4, binding before any OOF statistic: the data legs first (no fit if they fail), then per configuration
    and learner the shuffle, planted and truncation legs."""
    if not (data.fill_ok and data.prefix_ok and data.upstream_ok):
        return LeakRead(data=data, shuffle={}, planted={}, truncation={})
    sh, pl, tr = {}, {}, {}
    for cfg in spec.configs:
        for ln in learners:
            k = f"{cfg}/{ln}"
            kw: dict[str, Any] = {"threads": threads, "synthetic": cfg != "C0"}
            sh[k] = bool(shuffle_leg(inputs, outcomes, spec, ln, **kw)["ok"])
            pl[k] = bool(planted_leg(inputs, outcomes, spec, ln, **kw)["caught"])
            tr[k] = truncation_leg(inputs, outcomes, spec, ln, **kw)
            if log:
                log(f"leak {k}: shuffle {sh[k]}, planted {pl[k]}, truncation {tr[k]}")
    return LeakRead(data=data, shuffle=sh, planted=pl, truncation=tr)


# ------------------------------------------------------------------------------------------------ K and the read
def k_cells(spec: ModelSpec = FROZEN) -> tuple[str, ...]:
    """The cells a round books, one K row each (card section 7): configuration x learner x T, 1d included, and the
    combination table."""
    return (*(f"{c}/{ln}/{tf}" for c in spec.configs for ln in LEARNERS for tf in PRIMARY_TFS), "rules")


def k_row(cell: str, spec: ModelSpec = FROZEN) -> dict[str, Any]:
    """What `require_k_booked` looks for in a booked row (the evaluator adds the rest)."""
    return {"family": FAMILY, "config": {"spec": SPEC_ID, "round": spec.round_no, "cell": cell,
                                         "card_sha256": CARD_SHA256, "pool": {"sha256": POOL_SHA256},
                                         **({"k_eff": spec.rule_cap} if cell == "rules" else {})}}


def require_k_booked(registry_rows: Sequence[Mapping[str, Any]], spec: ModelSpec = FROZEN) -> list[dict[str, Any]]:
    """The booked trial row of every cell of the round. Any missing: KNotBooked, before any row is read."""
    found = []
    for cell in k_cells(spec):
        want = k_row(cell, spec)
        hit = [dict(r) for r in registry_rows if is_trial(dict(r)) and r.get("family") == FAMILY
               and all((r.get("config") or {}).get(k) == v for k, v in want["config"].items() if k != "pool")
               and ((r.get("config") or {}).get("pool") or {}).get("sha256") == POOL_SHA256]
        if not hit:
            raise KNotBooked(f"box-learn-v2: no booked K row for round {spec.round_no} cell {cell} (family {FAMILY}); "
                             "refused")
        found.append(hit[0])
    return found


CODE_FILES: tuple[str, ...] = (__file__, NN.__file__, BL.__file__, BF.__file__, BC.__file__, BS.__file__)


def code_sha() -> str:
    h = hashlib.sha256()
    for f in CODE_FILES:
        h.update(Path(f).read_bytes())
    return h.hexdigest()


def read_parts(inputs: Inputs, spec: ModelSpec, *, family: str, window: str, label_hash: str,
               evidence: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """What a read is booked under: the spec, the code (`CODE_FILES`), the events and the label hash, the family and
    the window, and the caller's `evidence`: the commit and the sha256 of every input file."""
    ev = hashlib.sha256("\n".join(inputs.events["event_id"].astype(str)).encode()).hexdigest()
    return {"spec": spec.model_dump(mode="json"), "code": code_sha(), "events": ev, "label_hash": label_hash,
            "family": family, "window": window, "c5_excluded": list(inputs.excluded),
            "evidence": dict(evidence or {})}


def read_key(inputs: Inputs, spec: ModelSpec, *, family: str, window: str, label_hash: str,
             evidence: Mapping[str, Any] | None = None) -> str:
    """The sha256 of `read_parts`."""
    blob = read_parts(inputs, spec, family=family, window=window, label_hash=label_hash, evidence=evidence)
    return hashlib.sha256(json.dumps(blob, sort_keys=True).encode()).hexdigest()


class HistoryRead(FrozenRecord):
    read_key: str
    round_no: int
    leak: LeakRead
    seed_gate: dict[str, SeedGateRead]               # configuration -> the NN's gate
    cells: dict[str, dict[str, CellStats]]          # config/learner -> T -> stats
    keep: dict[str, KeepTest | None]                 # learner -> C1 against C0 (None: a cell of it was not scored)
    nominee: Nominee | None                          # the round's best candidate; the line nominates once, later
    selected: dict[str, dict[int, tuple[str, ...]]]
    k_eff: int
    c5_excluded: tuple[str, ...] = ()
    live: Literal[False] = False


Fits = dict[str, Decisions]                          # config/learner -> its out-of-fold decisions


def history_read(inputs: Inputs, outcomes: Outcomes, spec: ModelSpec, *, registry_rows: Sequence[Mapping[str, Any]],
                 ledger: Path | str, booked_read: str, label_hash: str, k_eff: int, data_legs: DataLegs,
                 save: Callable[[LeakRead, Fits], str], evidence: Mapping[str, Any] | None = None, threads: int = 8,
                 log: Callable[[str], None] | None = None
                 ) -> tuple[HistoryRead, Fits]:
    """A round's learn read, once (module docstring order). `save` persists the leak read and the decisions and returns
    their sha256; it runs before any out-of-fold statistic and a failure is fatal. Then the `scoring` row spends the
    look, and only then are they scored. `k_eff` is the registry's n_trials_effective (the DSR's K adds 39)."""
    require_k_booked(registry_rows, spec)
    if spec != FROZEN:
        raise SpecNotFrozen("box-learn-v2: the read runs the card's frozen spec only")
    assert_fit_windows(inputs.events)
    key = read_key(inputs, spec, family=FAMILY_MODEL, window="learn", label_hash=label_hash, evidence=evidence)
    if booked_read != key:
        raise WN.ReadNotBooked(f"box-learn-v2: booked read {booked_read[:12]} is not this read's key {key[:12]}")
    WN.require_booked_read(ledger, FAMILY_MODEL, key)
    leak = leak_suite(inputs, outcomes, spec, data_legs, threads=threads, log=log)
    if not leak.passed:
        raise LeakSuiteFailed(f"box-learn-v2 leak suite failed: {leak.model_dump()}", leak)
    fits = {f"{c}/{ln}": walk_forward(inputs, outcomes, spec, ln, threads=threads, keep_train=True, log=log,
                                      synthetic=c != "C0") for c in spec.configs for ln in ("lightgbm", "nn")}
    saved = save(leak, fits)
    WN.record_scoring(ledger, FAMILY_MODEL, key=key, round_no=spec.round_no,
                      ref={"read_key": key, "saved_sha256": saved, "decisions": {k: d.sha() for k, d in fits.items()}})
    if log:
        log("the look is spent: scoring")
    return score_round(fits, leak, inputs, outcomes, spec, key=key, k_eff=k_eff), fits


def score_round(fits: Fits, leak: LeakRead, inputs: Inputs, outcomes: Outcomes, spec: ModelSpec, *, key: str, k_eff: int
                ) -> HistoryRead:
    """Every statistic of a round from its saved decisions: deterministic, so a crash in here is repeated from the
    file (`rescore`), never refitted."""
    keff = int(k_eff) + spec.k_eff_extra
    gates = {c: seed_gate(fits[f"{c}/nn"], spec) for c in spec.configs}      # label-free, before any OOF outcome
    cells = {k: score(d, inputs, outcomes, spec, seed_read=gates[k.split("/")[0]] if d.learner == "nn" else None,
                      config=k.split("/")[0], k_eff=keff) for k, d in fits.items()}
    keep: dict[str, KeepTest | None] = {}
    for ln in LEARNERS if "C1" in spec.configs else ():
        ok = [t for t in PRIMARY_TFS if ln != "nn" or all(gates[c].passed.get(t, False) for c in ("C0", "C1"))]
        keep[ln] = keep_test(fits[f"C0/{ln}"], fits[f"C1/{ln}"], inputs, outcomes, spec, tfs=ok) \
            if set(NOMINABLE) <= set(ok) else None
    return HistoryRead(read_key=key, round_no=spec.round_no, leak=leak, seed_gate=gates, cells=cells, keep=keep,
                       nominee=nominee(cells, keep), selected={k: d.selected for k, d in fits.items()}, k_eff=keff,
                       c5_excluded=inputs.excluded)


# ------------------------------------------------------------------------------------------------ rules (B7)
class Rule(FrozenRecord):
    tf: str
    template: tuple[str, str, str]
    conditions: tuple[tuple[str, str, float], ...]       # (column, "<=" | ">", threshold snapped to a decile)
    folds: tuple[int, ...]
    seeds: tuple[int, ...]
    train_n: int = 0
    train_net_r: float | None = None


class RuleRead(FrozenRecord):
    source: str
    rules: tuple[Rule, ...]
    shap_main: dict[str, float] = Field(default_factory=dict)
    shap_interaction: dict[str, float] = Field(default_factory=dict)
    live: Literal[False] = False


def _snap(v: float, deciles: np.ndarray) -> float:
    return float(deciles[np.argmin(np.abs(deciles - v))]) if len(deciles) else float(v)


def _leaf_rules(tree: Any, names: Sequence[str], x: np.ndarray) -> list[tuple[tuple[tuple[str, str, float], ...], int]]:
    t = tree.tree_
    dec = {j: np.unique(np.nanquantile(x[:, j], np.linspace(0.1, 0.9, 9))) if np.isfinite(x[:, j]).any()
           else np.array([]) for j in range(x.shape[1])}
    out: list[tuple[tuple[tuple[str, str, float], ...], int]] = []

    def walk(node: int, conds: tuple[tuple[str, str, float], ...]) -> None:
        if t.children_left[node] == -1:
            cls = int(tree.classes_[int(np.argmax(t.value[node][0]))])
            if cls >= 0 and conds:
                out.append((tuple(sorted(conds)), cls))
            return
        j = int(t.feature[node])
        thr = _snap(float(t.threshold[node]), dec[j])
        walk(int(t.children_left[node]), (*conds, (names[j], "<=", thr)))
        walk(int(t.children_right[node]), (*conds, (names[j], ">", thr)))
    walk(0, ())
    return out


def _match(x: pd.DataFrame, conds: Sequence[tuple[str, str, float]]) -> np.ndarray:
    m = np.ones(len(x), dtype=bool)
    for col, op, thr in conds:
        v = x[col].to_numpy(float)
        with np.errstate(invalid="ignore"):
            m &= (v <= thr) if op == "<=" else (v > thr)
    return m


def discover_rules(dec: Decisions, inputs: Inputs, outcomes: Outcomes, spec: ModelSpec) -> RuleRead:
    """Section B7 on training rows only: per fold, seed and T a depth-<=3 surrogate tree of the model's in-sample
    action (template or skip), thresholds snapped to training deciles; a rule is (<= 3 conditions, T, template), kept
    when it appears in >= 3 of the folds and >= 3 of the seeds (NN; LightGBM: folds only), ranked by training net R
    per filled matched trade, at most 40."""
    from sklearn.tree import DecisionTreeClassifier
    seen: dict[tuple[Any, ...], dict[str, set[int]]] = {}
    for (year, seed), (tr, tpl, kept) in sorted(dec.train_choices.items()):
        names = list(dec.selected[year])
        x = inputs.X.iloc[tr][names].to_numpy(float)
        tfs = inputs.events["tf"].to_numpy()[tr]
        act = np.where(kept, tpl, -1)
        for tf in np.unique(tfs):
            sel = tfs == tf
            if sel.sum() < 50 or len(np.unique(act[sel])) < 2:
                continue
            clf = DecisionTreeClassifier(max_depth=spec.rule_depth, min_samples_leaf=max(30, int(0.01 * sel.sum())),
                                         random_state=0)
            clf.fit(x[sel], act[sel])
            for conds, cls in _leaf_rules(clf, names, x[sel]):
                k = (str(tf), int(cls), conds)
                d = seen.setdefault(k, {"folds": set(), "seeds": set()})
                d["folds"].add(int(year))
                d["seeds"].add(int(seed))
    need_seeds = spec.rule_min_seeds if dec.learner == "nn" else 1
    last = max(dec.selected) if dec.selected else None
    rules: list[Rule] = []
    for (tf, cls, conds), d in seen.items():
        if len(d["folds"]) < spec.rule_min_folds or len(d["seeds"]) < need_seeds:
            continue
        net_r, n = None, 0
        if last is not None:
            tr = np.flatnonzero(train_mask(inputs.events, last, spec) & real_rows(inputs.events)
                                & (inputs.events["tf"].to_numpy() == tf))
            m = _match(inputs.X.iloc[tr].reset_index(drop=True), conds) & inputs.mask[tr, cls]
            if m.any():
                o = outcomes.take(tr[m])
                f = o.filled[:, cls]
                n = int(f.sum())
                net_r = float(o.r[f, cls].mean()) if n else None
        rules.append(Rule(tf=tf, template=TEMPLATES[cls], conditions=conds, folds=tuple(sorted(d["folds"])),
                          seeds=tuple(sorted(d["seeds"])), train_n=n, train_net_r=net_r))
    rules.sort(key=lambda r: -(r.train_net_r if r.train_net_r is not None else -np.inf))
    return RuleRead(source=dec.learner, rules=tuple(rules[:spec.rule_cap]))


def feasible_max(v: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Per row, the best predicted value over that row's feasible templates (none feasible: 0, a skip)."""
    w = np.where(mask, v, -np.inf).max(1)
    return np.where(np.isfinite(w), w, 0.0)


def friedman_h(f: Callable[[np.ndarray, np.ndarray], np.ndarray], x: np.ndarray, cols: Sequence[int], *,
               masks: np.ndarray, chunk: int = 200) -> dict[tuple[int, int], float]:
    """Friedman and Popescu (2008) pairwise H^2 for every pair of `cols` on rows `x`: partial dependences at the
    rows' own values, averaged over all rows as background; each evaluation keeps its background row's feasibility
    mask (`f(z, mask)`). Descriptive, run after the read (section B7)."""
    n = len(x)

    def pd_of(cc: Sequence[int]) -> np.ndarray:
        vals = np.empty(n)
        cc = list(cc)
        for a in range(0, n, chunk):
            blk = x[a:a + chunk]
            z = np.tile(x, (len(blk), 1))
            z[:, cc] = np.repeat(blk[:, cc], n, axis=0)
            vals[a:a + len(blk)] = f(z, np.tile(masks, (len(blk), 1))).reshape(len(blk), n).mean(1)
        return vals - vals.mean()
    one = {j: pd_of([j]) for j in cols}
    out: dict[tuple[int, int], float] = {}
    for i, j in enumerate(cols):
        for k in cols[i + 1:]:
            pjk = pd_of([j, k])
            den = float((pjk ** 2).sum())
            out[(j, k)] = float(((pjk - one[j] - one[k]) ** 2).sum() / den) if den > 0 else 0.0
    return out


def _sample_rows(inputs: Inputs, year: int, spec: ModelSpec) -> np.ndarray:
    tr = np.flatnonzero(train_mask(inputs.events, year, spec) & real_rows(inputs.events))
    rng = np.random.default_rng(spec.boot_seed)
    return np.sort(rng.choice(tr, size=min(spec.h_rows, len(tr)), replace=False))


def interaction_report(dec: Decisions, inputs: Inputs, spec: ModelSpec, threads: int = 8) -> dict[str, Any]:
    """Section B7 discovery aids on the last fold's training rows (`h_rows` = 2,000 sampled; reported, decide
    nothing). LightGBM: `shap` TreeExplainer interaction values on those rows (one seeded feasible template per row),
    the mean |value| per column pair, and the main effects. NN: Friedman's H^2 over the `h_top` most frequently
    selected columns, f = the seed-mean best predicted value over each row's feasible templates (run after the
    read, not part of it)."""
    if not dec.models:
        return {}
    year = max(dec.models)
    names = list(dec.selected[year])
    rows = _sample_rows(inputs, year, spec)
    xa = inputs.X.iloc[rows][names].to_numpy(np.float64)
    side = inputs.events["side"].to_numpy(float)[rows]
    tf = inputs.events["tf"].map(TF_CODE).to_numpy(float)[rows]
    mask = inputs.mask[rows]
    if dec.learner == "lightgbm":
        import shap
        rng = np.random.default_rng(spec.boot_seed)
        keep = mask.any(1)
        tpl = np.array([rng.choice(np.flatnonzero(m)) if m.any() else 0 for m in mask])
        feats = np.column_stack([xa, side, tf, tpl])[keep].astype(np.float64)
        iv = np.asarray(shap.TreeExplainer(dec.models[year]).shap_interaction_values(feats))
        cols = [*names, "side", "tf", "template_id"]
        mabs = np.abs(iv).mean(0)
        pairs = {f"{cols[i]}*{cols[j]}": float(mabs[i, j] * 2) for i in range(len(cols))
                 for j in range(i + 1, len(cols))}
        top = dict(sorted(pairs.items(), key=lambda kv: -kv[1])[:40])
        return {"shap_rows": int(keep.sum()), "shap_interaction": top,
                "shap_main": {c: float(mabs[i, i]) for i, c in enumerate(cols)}}
    sc, fits = dec.models[year]

    def f(z: np.ndarray, mz: np.ndarray) -> np.ndarray:
        d = NN.design(z[:, :len(names)], z[:, len(names)], z[:, len(names) + 1], sc)
        return np.mean([feasible_max(ft.predict(d, spec, fast=True), mz) for ft in fits], axis=0)
    full = np.column_stack([xa, side, tf])
    h = friedman_h(f, full, list(range(min(spec.h_top, len(names)))), masks=mask)
    return {"h_rows": int(len(rows)), "friedman_h": {f"{names[j]}*{names[k]}": v for (j, k), v in h.items()}}


def combination_table(hr: HistoryRead, fits: Fits, inputs: Inputs, outcomes: Outcomes, spec: ModelSpec) -> RuleRead:
    """The round's one combination table (K row `rules`; descriptive, training rows only, decides nothing). Per learner
    the retained configuration (C1 where its keep test held); per T the NN's actions where its seed gate passed, else
    LightGBM's."""
    cfg = {ln: "C1" if (k := hr.keep.get(ln)) is not None and k.kept else "C0" for ln in LEARNERS}
    stable = {tf for tf, ok in hr.seed_gate[cfg["nn"]].passed.items() if ok}
    rn = discover_rules(fits[f"{cfg['nn']}/nn"], inputs, outcomes, spec)
    rg = discover_rules(fits[f"{cfg['lightgbm']}/lightgbm"], inputs, outcomes, spec)
    rules = [r for r in rn.rules if r.tf in stable] + [r for r in rg.rules if r.tf not in stable]
    rules.sort(key=lambda r: -(r.train_net_r if r.train_net_r is not None else -np.inf))
    return RuleRead(source=f"in-sample, training rows; {cfg['nn']}/nn:{sorted(stable)} {cfg['lightgbm']}/lightgbm:rest",
                    rules=tuple(rules[:spec.rule_cap]))


# ------------------------------------------------------------------------------------------------ B6 (evaluator only)
def assert_final_window(events: pd.DataFrame, window: str) -> None:
    """The rows of a final read (ruling 2026-12-24 section 3): 15m, 1h or 4h, decided inside FINAL_SPANS with the label
    horizon inside too. test_old starts at 2008-02-01: 2006-07 fails the intraday quality check."""
    lo, hi = FINAL_SPANS[window]
    dec, end = utc_index(events["decision_utc"]), utc_index(events["horizon_end_utc"])
    if not len(events) or not events["tf"].astype(str).isin(NOMINABLE).all() or not real_rows(events).all():
        raise WindowRefused(f"a {window} read takes real rows of {NOMINABLE} only, and at least one")
    if not bool(np.asarray((dec >= lo) & (dec < hi) & (end < hi)).all()):
        raise WindowRefused(f"a {window} row outside [{lo.date()}, {hi.date()}), or its horizon unknown or past the end")


def confirm_veto(rows: pd.DataFrame, tfs: Sequence[str]) -> dict[str, bool]:
    """The 2018-25 veto per nominated T (ruling 2026-12-24 section 4, point 4), on one row per candidate: `v` the net in
    ATR under the nominee (a skip 0) and `v_rand` under C_rand. Net > 0, better than C_rand, net > 0 over 2021-22."""
    out = {}
    for tf in tfs:
        g = rows[rows["tf"].astype(str) == tf]
        v, rand = g["v"].to_numpy(float), g["v_rand"].to_numpy(float)
        mid = np.isin(utc_index(g["decision_utc"]).year, (2021, 2022))
        out[tf] = bool(len(v) and mid.any() and v.mean() > 0 and (v - rand).mean() > 0 and v[mid].mean() > 0)
    return out


def _exactly(ids: Sequence[str], events: pd.DataFrame) -> bool:
    return sorted(map(str, ids)) == sorted(events["event_id"].astype(str)) and events["event_id"].is_unique


def evaluator_read(window: str, *, events: pd.DataFrame, manifest: Mapping[str, Any], read_key: str | None, expected_key: str, ledger: Path | str,
                   nomination: Nominee | None, run: Callable[[], pd.DataFrame]) -> pd.DataFrame:
    """The evaluator's entry point for the nominee's confirm veto and then its one test_old read. Refuses unless
    explicitly invoked with the read key equal to `expected_key`, for the very nominee of the ledger's `learn_pass` row
    and its T, on rows inside the window (`assert_final_window`); then books the read once (`windows.record_read_once`,
    which also checks the order and that the veto passed) and only then calls `run`. `events` must be the whole candidate
    build of the window and T: the count and id sha256 of `manifest` (`box_learn_candidates.event_ids`), which the ledger
    keeps. `run` returns one row per event, by event_id, with `v` and `v_rand`; any other set of events is refused. On
    confirm the veto (`confirm_veto`) is written to the ledger: a T that fails ends the line. Never called by this module or by scripts/research/box_learn_stage_b.py."""
    if window not in FINAL_SPANS:
        raise EvaluatorRefused(f"evaluator_read is for test_old / confirm only, not {window!r}")
    if not read_key or read_key != expected_key:
        raise EvaluatorRefused("evaluator_read refused: invoke it explicitly with this read's key")
    if nomination is None or not nomination.tfs:
        raise EvaluatorRefused("no nominee: test_old and confirm stay sealed")
    if set(events["tf"].astype(str)) != set(nomination.tfs):
        raise EvaluatorRefused(f"the rows are not those of the nominated T {nomination.tfs}: a T was not nominated or is "
                               "missing")
    assert_final_window(events, window)
    whole = {t: dict(manifest[t]) for t in nomination.tfs if t in manifest}
    if not events["event_id"].is_unique or BC.event_ids(events) != whole:
        raise EvaluatorRefused(f"the events are not the whole {window} build its manifest names: {whole}")
    held, asked = WN.nominee_of(ledger, FAMILY_MODEL), nomination.model_dump(mode="json")
    if held is not None and held != asked:
        raise EvaluatorRefused(f"{asked} is not the line's nominee {held}")
    WN.record_read_once(ledger, FAMILY_MODEL, window, ref={"read_key": read_key, "nominee": asked, "events": whole})
    got = run()
    if not _exactly(list(got["event_id"]), events):
        raise EvaluatorRefused(f"the {window} results are not one row for each of the {len(events)} events")
    if window == "confirm":
        rows = events[["event_id", "tf", "decision_utc"]].merge(got[["event_id", "v", "v_rand"]], on="event_id")
        if not np.isfinite(rows[["v", "v_rand"]].to_numpy(float)).all():
            raise EvaluatorRefused("a confirm result is missing")
        WN.record_veto(ledger, FAMILY_MODEL, key=read_key, passed=confirm_veto(rows, nomination.tfs))
    return got


def test_old_p(v_kept: np.ndarray, v_rand: np.ndarray, weeks: np.ndarray, spec: ModelSpec = FROZEN) -> float:
    """One T's test_old p: the larger of the one-sided p on the net and on its difference to C_rand (both must hold),
    ISO-week clustered stationary bootstrap."""
    def p_pos(v: np.ndarray) -> float:
        k = np.asarray(weeks).astype(str)
        uk, inv = np.unique(k, return_inverse=True)
        s = np.bincount(inv, weights=v, minlength=len(uk))
        c = np.bincount(inv, minlength=len(uk)).astype(float)
        idx = stationary_bootstrap_indices(len(uk), spec.boot, float(spec.mean_block_weeks), spec.boot_seed)
        means = s[idx].sum(1) / c[idx].sum(1)
        return float(np.mean(means - means.mean() >= v.mean()))
    a, b = np.asarray(v_kept, float), np.asarray(v_rand, float)
    return max(p_pos(a), p_pos(a - b)) if len(a) else 1.0


test_old_p.__test__ = False                                      # type: ignore[attr-defined]  # not a pytest test


def final_test(p: Mapping[str, float], kept_n: Mapping[str, int], spec: ModelSpec = FROZEN) -> dict[str, str]:
    """test_old's verdict per nominated T: NOT_READY below `kept_min` kept trades, else PASS or FAIL by Holm at 5 % over
    every nominated T (a NOT_READY one still counts in the correction)."""
    out = {t: "NOT_READY" for t in p if kept_n[t] < spec.kept_min}
    going = True
    for i, t in enumerate(sorted(p, key=lambda t: 1.0 if t in out else p[t])):
        if t in out:
            continue
        going = going and p[t] <= 0.05 / (len(p) - i)
        out[t] = "PASS" if going else "FAIL"
    return out
