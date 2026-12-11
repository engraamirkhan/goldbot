"""geo-v1 feedback loop: nightly fine-tune, weekly refit, promotion and rollback (owner requirement 2026-12-11;
geo-v1 architecture section 5 "Fine-tune", slice S2; ml-proposal section 4).

Owner rules, as built:
* "Nightly fine-tune from closed demo outcomes": `finetune` appends at most FINETUNE.num_boost_round (50) trees, lr
  0.02, 15 leaves, min_data_in_leaf 50, to the served model (init from its heads). "Runs only when >= 30 new closed
  rows for the family; else WARN no update": a family with fewer new rows (closed since the parent's data cutoff, up
  to the held-back block) is left out, and with none left the run is WARN `geo:no_update`.
* "Weekly full refit": `refit` fits from scratch on history and every demo row, parent = the served model (so a revert
  restores the previous champion). History weights are scaled so their sum equals the demo weight sum (1:1 by weight).
  It serves only when BOTH recorded history-read facts pass, never a walk-forward run here (quant review 6 and its
  ruling on 8a7df982): the read ledger's completion row for the booked read_key and spec_sha has verdict PASS
  (`geo_store.history_read_passed`), AND the evaluator's verdict row on the booked history trial in the research
  registry is HISTORY_PASS (`director.verdict_of`; "continue" alone is lossy: it can sit on NOT_READY or ABSTAIN). Its `reference_bins` come from its demo rows when it has MIN_REF_DEMO of them, else from the
  REF_HISTORY_YEAR history rows (quant review 3), so a stationary demo sample does not read as drift.
* "Shrinkage": demo rows are weighted by a 30-day half-life and by n/(n+100) per arm (shrink toward the family), and
  mixed 1:1 by count and weight with a stratified history sample (`training_mix`).
* "A 20 % L2 move cap": per head, ||child(probe) - parent(probe)|| / max(||parent(probe)||, L2_FLOOR_RMS sqrt(n))
  on a fixed probe set (a 0.10 R RMS floor that never depends on labels, so a parent near 0 R can still move); above
  L2_MOVE_CAP the appended trees' leaves are scaled by cap/move through `set_leaf_output` (boosting is additive, so the
  move is then exactly the cap).
* Admissible demo rows (quant ruling 2026-12-11): a demo row enters a fit and the coverage figure only if it was
  decided on or after NOMINAL_FROM (2026-11-15) and carries a point-in-time snapshot (`read_rule` in READ_RULES).
  Coverage is the mean non-null share of the trainer's market columns (the 36 label-blind ones) over the admissible
  rows, and the COVERAGE_MIN floor applies to it. Every run reports labels, admissible and with_features
  (`FeatureCounts`: with_features/admissible and admissible/labels).
* "PSI > 0.25 skip": PSI of each model column of the fine-tune's admissible demo window (its present values; missing
  values are the coverage floor's business) against the served model's `reference_bins` (stored in
  every artifact's report); any column above PSI_SKIP skips the fine-tune (WARN `geo:drift`). A champion without
  reference bins cannot be checked, so the fine-tune is skipped (fails closed). The weekly refit is the drift remedy
  and is not skipped.
* "Keep new trees only if they beat the parent on a held-back recent block": the last HOLDBACK_DAYS distinct UTC days
  of demo decisions are never trained on (rows closing after the block start are purged). Signed card ruling 5: the
  challenger must be within PARENT_TOL (0.01 R) of the parent there (a strict beat on 5 days of point estimates
  promotes on noise; the guards below and the auto-revert carry the owner's intent), AND beat no-model and the random
  template on the card's 20-day prequential score of served decisions (`PrequentialRead`, from S3); without that read
  the challenger is held (`no_prequential`). Block values come from all-template replay labels (`trainer.value`),
  never from the served template's fill; fills (`fill_r` of taken rows) are reported apart. The demo frame carries
  every candidate, untaken and model-skipped ones included (`geo:taken_only` otherwise).
* "Rollback by dropping appended trees": `rollback_check` re-points serving to the parent (whose trees are the child's
  minus the appended ones; `finetune` refuses any fit that changed the parent's trees or appended more than 50).
  "2 reverts in 7 days -> weekly-only + FAIL": a freeze row stops nightly fine-tunes until a refit is promoted.
* "Every run returns rows used, weights changed and its score against no-model/twin/parent (0 weights changed ->
  WARN)": `GeoRun`, which also carries lane 2's contract keys (rows_in, weights_changed, published, not_started, oos).
* `loop_sha` (quant review 7): the sha256 of this file's and geo_store.py's bytes. finetune, refit and rollback_check
  take the booked K row's loop_sha and refuse to run (FAIL `loop_sha:mismatch`) on any other.

The model itself is S1's (goldbot/research/geo_v1.py), reached through the `GeoTrainer` protocol; S4 wires the adapter
and the jobs. Demo only: this module trains and points; it sends nothing and imports nothing from engine/risk/execution.
"""
from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, Protocol

import lightgbm as lgb
import numpy as np
import pandas as pd
from pydantic import computed_field

from goldbot.base import FrozenRecord
from goldbot.data.timeutil import epoch_ns
from goldbot.db.connection import Database
from goldbot.research import geo_store as gs
from goldbot.research.director import verdict_of
from goldbot.research.drift import psi, reference_bins
from goldbot.research.geo_constants import LOOP, LoopConstants

MIN_NEW_ROWS = 30            # owner: >= 30 new closed rows per family, else WARN no update
COVERAGE_MIN = 0.80          # architecture section 4: coverage below 80 % -> no fine-tune, no promotion
NOMINAL_FROM = pd.Timestamp("2026-11-15", tz="UTC")       # quant ruling: demo rows decided before it never enter
READ_RULES = ("engine_read-1", "engine_read-2")            # ... nor rows without a point-in-time snapshot (ADR 0120)
PSI_SKIP = 0.25              # owner: PSI > 0.25 skips the run
L2_MOVE_CAP = 0.20           # owner: per-update L2 move cap 20 %
HALF_LIFE_DAYS = 30.0        # 30-day half-life on demo rows
ARM_SHRINK_K = 100.0         # arm weight n / (n + k): shrink toward the family
HOLDBACK_DAYS = 5            # the embargoed last 5 session days, never trained on
MIN_BLOCK_ROWS = 30          # a held-back block smaller than this cannot promote
MAX_TREES_ADDED = 50         # <= 50 appended trees per head
PARENT_TOL = 0.01            # signed card ruling 5: within 0.01 R of the parent on the held-back block
L2_FLOOR_RMS = 0.10          # quant review 4: the L2 cap's denominator is at least 0.10 R RMS over the probe
MIN_REF_DEMO = 500           # quant review 3: a refit's reference bins come from its demo rows from 500 on ...
REF_HISTORY_YEAR = 2017      # ... else from the last learn year of history
HISTORY_PASS = "continue"    # the evaluator's verdict decision that reads the history gate as PASS (registry)
REVERT_E = LOOP.revert_e     # forward e-process against the parent above this reverts (the kill sim's rung)
REVERT_MIN_N = LOOP.revert_min_n   # the day-clustered bound reverts from this many of the champion's own rows
REVERTS_TO_FREEZE = 2        # two reverts in 7 days -> weekly-only + FAIL
_NS_DAY = 86_400_000_000_000
# quant ruling 2026-12-11: the loop constants and the demo reads (labels, prequential, kill rule) are the loop too
LOOP_FILES: tuple[Path, ...] = (Path(__file__), Path(gs.__file__), Path(__file__).with_name("geo_demo.py"),
                                Path(__file__).with_name("geo_constants.py"))


def loop_sha() -> str:
    """sha256 over the bytes of LOOP_FILES in order (geo_loop.py, geo_store.py, geo_demo.py, geo_constants.py), read
    now (an edit after import is seen)."""
    h = hashlib.sha256()
    for f in LOOP_FILES:
        h.update(f.read_bytes())
    return h.hexdigest()

Job = Literal["geo_finetune", "geo_refit", "geo_rollback", "geo_shadow_check"]
Status = Literal["ok", "WARN", "FAIL"]


class FitParams(FrozenRecord):
    num_boost_round: int
    learning_rate: float
    num_leaves: int
    min_data_in_leaf: int


FINETUNE = FitParams(num_boost_round=MAX_TREES_ADDED, learning_rate=0.02, num_leaves=15, min_data_in_leaf=50)


class GeoTrainer(Protocol):
    """What the loop needs from S1's geo_v1: its columns and versions, the design matrix, a fit (init: the parent's
    heads to append to, None for a refit; params: FINETUNE, or None for the spec's refit settings) returning head name
    -> LightGBM model string, and the realised net R per row of the model's choice (0 for a skip). market_columns: the
    label-blind market columns (36) whose non-null share is the coverage figure."""
    @property
    def columns(self) -> tuple[str, ...]: ...

    @property
    def market_columns(self) -> tuple[str, ...]: ...

    @property
    def spec_version(self) -> str: ...

    @property
    def feature_version(self) -> str: ...

    def design(self, rows: pd.DataFrame) -> pd.DataFrame: ...

    def fit(self, rows: pd.DataFrame, weight: np.ndarray, *, init: Mapping[str, str] | None,
            params: FitParams | None, seed: int) -> dict[str, str]: ...

    def value(self, heads: Mapping[str, str], rows: pd.DataFrame) -> np.ndarray: ...


class RowsUsed(FrozenRecord):
    history: int = 0
    new_demo: int = 0
    demo_total: int = 0


class FeatureCounts(FrozenRecord):
    """Quant ruling 2026-12-11: labels = closed demo rows read; admissible = decided on or after NOMINAL_FROM with a
    point-in-time snapshot; with_features = admissible rows with every market column present; coverage = the mean
    non-null share of the market columns over the admissible rows."""
    labels: int = 0
    admissible: int = 0
    with_features: int = 0
    coverage: float | None = None
    untaken: int | None = None        # admissible rows not taken or skipped by the model (None: no such columns)

    @computed_field   # type: ignore[prop-decorator]
    @property
    def with_features_share(self) -> float | None:
        return self.with_features / self.admissible if self.admissible else None

    @computed_field   # type: ignore[prop-decorator]
    @property
    def admissible_share(self) -> float | None:
        return self.admissible / self.labels if self.labels else None


class GeoOos(FrozenRecord):
    """The held-back block, for the parent check: mean replay-label net R per candidate of the model's choice and of
    its parent's (None for a first model). fill_n / fill_mean: the served template's fills of the taken rows, reported
    apart and never compared."""
    n: int
    days: int
    model: float
    parent: float | None
    fill_n: int = 0
    fill_mean: float | None = None

    @computed_field   # type: ignore[prop-decorator]
    @property
    def vs_parent(self) -> float | None:
        return None if self.parent is None else self.model - self.parent


class PrequentialRead(FrozenRecord):
    """The card's prequential score of served decisions (S3), all-template replay labels: mean net R per candidate of
    the model's choice, no-model (template 0, always take) and the random feasible template, over `n` decisions on
    `days` distinct session days. coverage: the mean non-null share of the model's market columns over those rows
    (None when not read); fill_n / fill_mean: the taken rows' fills, shown apart and never compared."""
    n: int
    days: int
    model: float
    no_model: float
    twin: float
    coverage: float | None = None
    fill_n: int = 0
    fill_mean: float | None = None

    @computed_field   # type: ignore[prop-decorator]
    @property
    def vs_no_model(self) -> float:
        return self.model - self.no_model

    @computed_field   # type: ignore[prop-decorator]
    @property
    def vs_twin(self) -> float:
        return self.model - self.twin


class HarmRead(FrozenRecord):
    """The forward read of the served model (computed by the labelling job from its own capped model-branch rows since
    its pointer row, `geo_demo._harm_stream`): n and its distinct session days, the anytime-valid e-process for harm
    against the parent, and the cumulative mean delta against no-model with its day-clustered standard error
    (`day_bound`; None without rows). The rolling 200-row window is gone (quant S6 ruling Q1)."""
    n: int
    days: int = 0                      # distinct session days of the n rows (clause 2 needs LOOP.bound_min_days)
    e_vs_parent: float
    delta_mean: float | None = None
    delta_se: float | None = None


def day_bound(d: np.ndarray, day: np.ndarray) -> tuple[int, float | None, float | None]:
    """(n, mean, SE_day) of the per-row deltas `d` with session days `day` (quant S6 ruling Q1): SE_day =
    sqrt(sum_d (S_d - n_d m)^2) / n, S_d the day's sum and n_d its rows, so a day effect widens it (one row a day is
    the iid standard error). (0, None, None) without rows."""
    x = np.asarray(d, dtype=float)
    n = len(x)
    if not n:
        return 0, None, None
    m = float(x.mean())
    _, inv = np.unique(np.asarray(day), return_inverse=True)
    sums = np.bincount(inv, weights=x)
    counts = np.bincount(inv)
    return n, m, float(math.sqrt(float(((sums - counts * m) ** 2).sum())) / n)


def bound_trips(n: int, mean: float | None, se: float | None, *, n_min: int, days: int,
                c: LoopConstants = LOOP) -> bool:
    """Kill clause 2 / revert clause 2 (card sections 8 and 10, quant S6 ruling Q1 and the S7 day floor): n >= n_min,
    days >= bound_min_days, mean < kill_delta and mean + kill_z x SE_day < 0, all four."""
    return (n >= n_min and days >= c.bound_min_days and mean is not None and se is not None and math.isfinite(mean)
            and math.isfinite(se) and mean < c.kill_delta and mean + c.kill_z * se < 0)


class GeoRun(FrozenRecord):
    """One run's report. rows_in / weights_changed / published / not_started / oos are lane 2's output contract;
    weights_changed counts leaf values that changed in the SERVED model (0 when the challenger was held)."""
    job: Job
    status: Status
    rows_in: int = 0
    rows_used: RowsUsed = RowsUsed()
    features: FeatureCounts = FeatureCounts()
    weights_changed: int = 0
    challenger_weights_changed: int = 0
    published: int = 0
    not_started: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    oos: GeoOos | None = None
    prequential: PrequentialRead | None = None
    reference_source: str | None = None
    trees_added: int = 0
    l2_move: float | None = None
    shrink: float | None = None
    max_psi: float | None = None
    families: dict[str, int] = {}
    families_skipped: tuple[str, ...] = ()
    champion_sha: str | None = None
    challenger_sha: str | None = None
    served_sha: str | None = None


def drift_skips(max_psi: float) -> bool:
    """Owner: "PSI > 0.25 skip" (0.25 itself runs)."""
    return max_psi > PSI_SKIP


def thin(read: PrequentialRead, c: LoopConstants = LOOP) -> str | None:
    """`prequential:thin ...` when the read is under either floor (PREQ_MIN_N decisions, PREQ_MIN_DAYS session days;
    quant ruling 2026-12-11), else None."""
    if read.n < c.preq_min_n or read.days < c.preq_min_days:
        return f"prequential:thin(n={read.n}<{c.preq_min_n} or days={read.days}<{c.preq_min_days})"
    return None


def promote_or_hold(oos: GeoOos, prequential: PrequentialRead | None) -> tuple[bool, str]:
    """Signed card ruling 5: on the held-back block the challenger is within PARENT_TOL of its parent (a block under
    MIN_BLOCK_ROWS holds); on the lineage prequential score of served decisions (the champion's ancestry, the last
    PREQ_MIN_DAYS distinct session days) it beats no-model and the random template, strictly. No read holds
    (`no_prequential`); a read under PREQ_MIN_N rows or PREQ_MIN_DAYS days holds (`prequential:thin`, quant ruling
    2026-12-11)."""
    if oos.n < MIN_BLOCK_ROWS:
        return False, f"oos:n={oos.n}<{MIN_BLOCK_ROWS}"
    if oos.parent is not None and not oos.model >= oos.parent - PARENT_TOL:
        return False, f"oos:below_parent({oos.model:.4f}<{oos.parent:.4f}-{PARENT_TOL})"
    if prequential is None:
        return False, "no_prequential"
    if (why := thin(prequential)) is not None:
        return False, why
    if not prequential.model > prequential.no_model:
        return False, f"prequential:not_above_no_model({prequential.model:.4f}<={prequential.no_model:.4f})"
    if not prequential.model > prequential.twin:
        return False, f"prequential:not_above_twin({prequential.model:.4f}<={prequential.twin:.4f})"
    return True, "within 0.01 R of the parent on the block; beats no-model and twin prequentially"


def training_mix(demo: pd.DataFrame, history: pd.DataFrame, *, now: pd.Timestamp, seed: int
                 ) -> tuple[pd.DataFrame, np.ndarray, RowsUsed]:
    """Demo rows (30-day half-life on their close, times n/(n+100) per arm) then a history sample stratified by family
    with as many rows as the demo set, whose weights sum to the demo weights (demo:history 1:1)."""
    age_days = (_ns(now) - demo["closed_ns"].to_numpy(dtype=np.int64)) / _NS_DAY
    n_arm = demo.groupby("arm_id")["arm_id"].transform("size").to_numpy(dtype=float)
    w_demo = 0.5 ** (np.clip(age_days, 0, None) / HALF_LIFE_DAYS) * n_arm / (n_arm + ARM_SHRINK_K)
    rng = np.random.default_rng(seed)
    picks: list[pd.DataFrame] = []
    for fam, k in demo["family"].value_counts().sort_index().items():
        pool = history[history["family"] == fam]
        if len(pool):
            picks.append(pool.iloc[np.sort(rng.choice(len(pool), size=min(int(k), len(pool)), replace=False))])
    hist = pd.concat(picks, ignore_index=True) if picks else history.iloc[:0]
    w_hist = np.full(len(hist), w_demo.sum() / len(hist)) if len(hist) else np.empty(0)
    rows = pd.concat([demo, hist], ignore_index=True)
    return rows, np.concatenate([w_demo, w_hist]), RowsUsed(history=len(hist), demo_total=len(demo))


def l2_move(parent: str, child: str, X: pd.DataFrame) -> float:
    """||child(X) - parent(X)|| / max(||parent(X)||, L2_FLOOR_RMS sqrt(n)) on raw scores."""
    p = np.asarray(lgb.Booster(model_str=parent).predict(X, raw_score=True), dtype=float)
    c = np.asarray(lgb.Booster(model_str=child).predict(X, raw_score=True), dtype=float)
    d = float(np.linalg.norm(c - p))
    base = max(float(np.linalg.norm(p)), L2_FLOOR_RMS * float(np.sqrt(len(p))))
    return d / base if base > 0 else (0.0 if d == 0 else float("inf"))


def _ns(ts: pd.Timestamp) -> int:
    return int(epoch_ns(pd.DatetimeIndex([pd.Timestamp(ts)]))[0])


def _report(job: Job, *, warnings: list[str], not_started: list[str], published: int = 0, weights_changed: int = 0,
            rows_in: int = 0, oos: GeoOos | None = None, **extra: Any) -> GeoRun:
    """A fine-tune's or refit's report. ok only when weights changed in the served model, rows were used, OOS was read
    and nothing was left unstarted; WARN otherwise (owner: "0 weights changed -> WARN")."""
    if weights_changed == 0:
        warnings.append("geo:no_weights_changed")
    counts = extra.get("features")
    if isinstance(counts, FeatureCounts) and counts.admissible:
        if counts.untaken is None:
            warnings.append("geo:untaken_unknown")
        elif counts.untaken == 0:
            warnings.append("geo:taken_only")
    ok = bool(published) and weights_changed > 0 and rows_in > 0 and not not_started and oos is not None
    return GeoRun(job=job, status="ok" if ok else "WARN", warnings=tuple(dict.fromkeys(warnings)),
                  not_started=tuple(not_started), published=published, weights_changed=weights_changed,
                  rows_in=rows_in, oos=oos, **extra)


def _block(demo: pd.DataFrame) -> tuple[int, pd.DataFrame]:
    """The held-back block: demo rows decided on the last HOLDBACK_DAYS distinct UTC days; returns its start (ns)."""
    days = demo["decided_ns"].to_numpy(dtype=np.int64) // _NS_DAY
    last = np.unique(days)[-HOLDBACK_DAYS:]
    start = int(last[0]) * _NS_DAY
    return start, demo[demo["decided_ns"] >= start]


def _oos(trainer: GeoTrainer, child: Mapping[str, str], parent: Mapping[str, str] | None, block: pd.DataFrame
         ) -> GeoOos:
    """Replay-label values only (`trainer.value`); the fills of taken rows are counted and averaged apart."""
    fills = block["fill_r"].dropna() if "fill_r" in block else pd.Series(dtype=float)
    return GeoOos(n=len(block), days=int(np.unique(block["decided_ns"].to_numpy(dtype=np.int64) // _NS_DAY).size),
                  model=float(np.mean(trainer.value(child, block))) if len(block) else 0.0,
                  parent=None if parent is None else (float(np.mean(trainer.value(parent, block))) if len(block)
                                                      else 0.0),
                  fill_n=len(fills), fill_mean=float(fills.mean()) if len(fills) else None)


def coverage(rows: pd.DataFrame, market_columns: tuple[str, ...]) -> float:
    """Quant ruling: the mean non-null share of the market columns over `rows` (1.0 for no rows: nothing to cover)."""
    if not len(rows):
        return 1.0
    return float(rows[list(market_columns)].notna().mean(axis=1).mean())


def admissible(demo: pd.DataFrame) -> pd.Series:
    """Quant ruling: decided on or after NOMINAL_FROM and carrying a point-in-time snapshot (read_rule in READ_RULES)."""
    return (demo["decided_ns"] >= _ns(NOMINAL_FROM)) & demo["read_rule"].isin(READ_RULES)


def _admissible(demo: pd.DataFrame, now: pd.Timestamp, market_columns: tuple[str, ...]
                ) -> tuple[pd.DataFrame, FeatureCounts]:
    """The closed demo rows known at `now` that may enter a fit, and the run's feature counts. An empty frame without
    the loop's columns (no template labels yet) is an empty read, never a KeyError (code review S6 C2)."""
    if demo.empty:
        need = ["closed_ns", "decided_ns", "read_rule", *market_columns]
        demo = demo.reindex(columns=[*demo.columns, *(c for c in need if c not in demo.columns)])
    seen = _visible(demo, now)
    adm = seen[admissible(seen)]
    full = int(adm[list(market_columns)].notna().all(axis=1).sum())
    untaken: int | None = None
    if "taken" in adm or "served_role" in adm:
        out = pd.Series(False, index=adm.index)
        if "taken" in adm:
            out |= ~adm["taken"].astype(bool)
        if "served_role" in adm:
            out |= adm["served_role"].eq("skip")
        untaken = int(out.sum())
    return adm, FeatureCounts(labels=len(seen), admissible=len(adm), with_features=full,
                              coverage=coverage(adm, market_columns) if len(adm) else None, untaken=untaken)


def _leaves(b: lgb.Booster, tree: int) -> int:
    return int(b.dump_model(start_iteration=tree, num_iteration=1)["tree_info"][0]["num_leaves"])


def _append_and_cap(parent: Mapping[str, str], child: Mapping[str, str], X: pd.DataFrame
                    ) -> tuple[dict[str, str] | None, str, int, float, float, int]:
    """Check every head of `child` is `parent` plus 1..50 appended trees (parent's trees unchanged on X), then cap its
    L2 move. Returns (heads or None, refusal, trees added, max move before the cap, smallest shrink, leaves changed)."""
    out: dict[str, str] = {}
    added, worst, shrink, changed = 0, 0.0, 1.0, 0
    if set(child) != set(parent):
        return None, "finetune:heads_differ", 0, 0.0, 1.0, 0
    for head, p_str in parent.items():
        p, c = lgb.Booster(model_str=p_str), lgb.Booster(model_str=child[head])
        n_p, n_c = p.current_iteration(), c.current_iteration()
        if n_c - n_p > MAX_TREES_ADDED:
            return None, f"finetune:trees>{MAX_TREES_ADDED}", 0, 0.0, 1.0, 0
        if n_c < n_p or not np.allclose(c.predict(X, num_iteration=n_p, raw_score=True),
                                        p.predict(X, raw_score=True), rtol=0, atol=1e-9):
            return None, "finetune:not_append_only", 0, 0.0, 1.0, 0
        added = max(added, n_c - n_p)
        move = l2_move(p_str, child[head], X)
        worst = max(worst, move)
        f = 1.0 if move <= L2_MOVE_CAP else (L2_MOVE_CAP / move if np.isfinite(move) else 0.0)
        shrink = min(shrink, f)
        for t in range(n_p, n_c):
            for leaf in range(_leaves(c, t)):
                v = c.get_leaf_output(t, leaf) * f
                if f != 1.0:
                    c.set_leaf_output(t, leaf, v)
                changed += int(v != 0.0)
        out[head] = c.model_to_string() if f != 1.0 else child[head]
    return out, "", added, worst, shrink, changed


def _drift(trainer: GeoTrainer, champion: gs.GeoModel, rows: pd.DataFrame) -> tuple[float | None, str]:
    ref = champion.report.get("reference_bins")
    if not isinstance(ref, dict) or not ref:
        return None, "drift:no_reference"
    X = trainer.design(rows)
    scores = {c: psi(r, v[np.isfinite(v)]) for c, r in ref.items() if c in X.columns
              for v in (X[c].to_numpy(dtype=float),) if np.isfinite(v).any()}
    if not scores:
        return None, "drift:no_reference"
    col = max(scores, key=lambda c: scores[c])
    return scores[col], f"drift:psi {col}={scores[col]:.3f}>{PSI_SKIP}"


def _visible(demo: pd.DataFrame, now: pd.Timestamp) -> pd.DataFrame:
    """Closed demo outcomes known at `now` (an open trade has no label yet)."""
    return demo[demo["closed_ns"].to_numpy(dtype=np.int64) <= _ns(now)]


KILLED = "killed"             # the kill latch is set: terminal for the spec (learning_contract `terminal`)


def killed_reason(db: Database, state: str) -> str:
    """not_started for a set kill latch (`killed:<latch day>`, terminal) or an unreadable one (`suspension_unread`, a
    fault). The latch day dates the closure deadline (SRE re-verify S7 N3: WARN for 7 days, then FAIL); a latch whose
    day cannot be read stays a bare `killed`, which the contract FAILs at once."""
    if state != "suspended":
        return "suspension_unread"
    since = gs.suspended_since(db)
    return KILLED if since is None else f"{KILLED}:{pd.Timestamp(since, tz='UTC'):%Y-%m-%d}"


def _loop_refused(job: Job, booked_loop_sha: str) -> GeoRun | None:
    if booked_loop_sha == loop_sha():
        return None
    return GeoRun(job=job, status="FAIL", not_started=("loop_sha:mismatch",), warnings=("geo:loop_sha_mismatch",))


def finetune(db: Database, *, demo: pd.DataFrame, history: pd.DataFrame, probe: pd.DataFrame, trainer: GeoTrainer,
             now: pd.Timestamp, seed: int, code_sha: str, prequential: PrequentialRead | None,
             booked_loop_sha: str) -> GeoRun:
    """The nightly fine-tune (S4 schedules it at 23:35 UTC or later, after the 23:10 feature snapshot). demo / history
    rows carry: family, arm_id, decided_ns, closed_ns, read_rule (demo), the trainer's columns and label, r_g0
    (template 0's net R) and r_twin (the random twin's), plus taken / served_role / fill_r for the reports. Every
    candidate is in the frame, untaken and model-skipped ones included. prequential: the 20-day served read (S3)."""
    job: Job = "geo_finetune"
    refused = _loop_refused(job, booked_loop_sha)
    if refused is not None:
        return refused
    warns: list[str] = []
    demo, counts = _admissible(demo, now, trainer.market_columns)
    ptr = gs.serving(db)
    if ptr is None:
        return _report(job, warnings=["geo:no_update"], not_started=["no_champion"], features=counts)
    if ptr.state == "shadow":                   # quant ruling 2026-12-11: a shadow is never fine-tuned before its look
        return _report(job, warnings=["geo:no_update"], not_started=["shadow_pointer"], served_sha=ptr.model_sha,
                       features=counts)
    if ptr.weekly_only:                         # always dated: the Pointer refuses weekly_only without frozen_ns
        assert ptr.frozen_ns is not None
        return _report(job, warnings=["geo:weekly_only"],
                       not_started=[f"weekly_only:{pd.Timestamp(ptr.frozen_ns, tz='UTC'):%Y-%m-%d}"],
                       champion_sha=ptr.model_sha, served_sha=ptr.model_sha, features=counts)
    susp = gs.suspension_state(db)
    if susp != "clear":
        return _report(job, warnings=["geo:no_update"], not_started=[killed_reason(db, susp)],
                       champion_sha=ptr.model_sha, served_sha=ptr.model_sha, features=counts)
    try:
        champ = gs.load(db, ptr.model_sha)
    except gs.GeoArtifactError as exc:
        return _report(job, warnings=["geo:no_update"], not_started=[f"champion:{exc}"], champion_sha=ptr.model_sha,
                       features=counts)
    base: dict[str, Any] = {"champion_sha": champ.model_sha, "served_sha": champ.model_sha, "features": counts}
    if demo.empty:
        return _report(job, warnings=["geo:no_update"], not_started=["no_demo_rows"], **base)
    cutoff, block = _block(demo)
    closed = demo["closed_ns"].to_numpy(dtype=np.int64)
    new = demo[(closed > champ.data_cutoff_ns) & (closed <= cutoff)]
    families = {str(k): int(v) for k, v in new["family"].value_counts().sort_index().items()}
    keep = sorted(f for f, n in families.items() if n >= MIN_NEW_ROWS)
    skipped = tuple(sorted(f for f in families if f not in keep))
    base |= {"families": families, "families_skipped": skipped}
    done = gs.slot_artifact(db, kind="finetune", parent_sha=champ.model_sha, data_cutoff_ns=cutoff)
    if done is not None:
        return _report(job, warnings=["geo:no_update"], not_started=["slot:already_run"], challenger_sha=done, **base)
    if not keep:
        thin = [f"rows:{f}={n}<{MIN_NEW_ROWS}" for f, n in families.items()] or ["rows:none"]
        return _report(job, warnings=["geo:no_update"], not_started=thin, **base)
    new = new[new["family"].isin(keep)]
    block = block[block["family"].isin(keep)]
    train_demo = demo[(closed <= cutoff) & demo["family"].isin(keep)]
    # the floor holds on the admissible rows of the fine-tune window and of the OOS block (architecture section 4)
    cov = min(coverage(train_demo, trainer.market_columns), coverage(block, trainer.market_columns))
    if cov < COVERAGE_MIN:
        return _report(job, warnings=["geo:coverage"], not_started=[f"coverage:{cov:.2f}<{COVERAGE_MIN}"], **base)
    max_psi, why = _drift(trainer, champ, train_demo)
    if max_psi is None or drift_skips(max_psi):
        return _report(job, warnings=["geo:drift"], not_started=[why], max_psi=max_psi, **base)
    rows, w, used = training_mix(train_demo, history, now=now, seed=seed)
    used = used.model_copy(update={"new_demo": len(new)})
    parent_heads = champ.heads()
    child = trainer.fit(rows, w, init=parent_heads, params=FINETUNE, seed=seed)
    heads, refusal, added, move, shrink, changed = _append_and_cap(parent_heads, child, trainer.design(probe))
    if heads is None:
        return _report(job, warnings=["geo:no_update"], not_started=[refusal], rows_in=len(rows), rows_used=used,
                       **base)
    run_kw: dict[str, Any] = {"rows_in": len(rows), "rows_used": used, "trees_added": added, "l2_move": move,
                              "shrink": shrink, "max_psi": max_psi, "challenger_weights_changed": changed}
    if added == 0:
        return _report(job, warnings=warns, not_started=[], **run_kw, **base)
    oos = _oos(trainer, heads, parent_heads, block)
    model = gs.build(heads=heads, columns=trainer.columns, parent_sha=champ.model_sha, kind="finetune",
                     spec_version=trainer.spec_version, feature_version=trainer.feature_version,
                     data_cutoff_ns=cutoff, rows_sha=gs.rows_sha(rows), seed=seed, code_sha=code_sha,
                     report={"oos": oos.model_dump(mode="json"), "l2_move": move, "shrink": shrink,
                             "reference_bins": champ.report.get("reference_bins")})
    gs.put(db, model, now=now)
    ok, reason = promote_or_hold(oos, prequential)
    if not ok:
        warns += ["geo:held", reason]
        return _report(job, warnings=warns, not_started=[], oos=oos, prequential=prequential,
                       challenger_sha=model.model_sha, **run_kw, **base)
    gs.promote(db, model.model_sha, reason=f"finetune: {reason}", now=now)
    return _report(job, warnings=warns, not_started=[], oos=oos, prequential=prequential, published=1,
                   weights_changed=changed, challenger_sha=model.model_sha, **run_kw,
                   **(base | {"served_sha": model.model_sha}))


def _reference(trainer: GeoTrainer, train_demo: pd.DataFrame, history: pd.DataFrame
               ) -> tuple[dict[str, dict[str, Any]], str]:
    """Quant review 3: the refit's demo rows from MIN_REF_DEMO on, else the REF_HISTORY_YEAR history rows (all
    history when it has none of that year)."""
    if len(train_demo) >= MIN_REF_DEMO:
        return reference_bins(trainer.design(train_demo)), "demo"
    year = pd.DatetimeIndex(pd.to_datetime(history["decided_ns"], utc=True)).year == REF_HISTORY_YEAR
    if year.any():
        return reference_bins(trainer.design(history[year])), f"history:{REF_HISTORY_YEAR}"
    return reference_bins(trainer.design(history)), "history:all"


def refit(db: Database, *, demo: pd.DataFrame, history: pd.DataFrame, probe: pd.DataFrame, trainer: GeoTrainer,
          now: pd.Timestamp, seed: int, code_sha: str, registry_rows: Sequence[Mapping[str, Any]],
          history_trial: Mapping[str, Any], prequential: PrequentialRead | None, booked_loop_sha: str,
          read_ledger: Path, booked_read_key: str, booked_spec_sha: str) -> GeoRun:
    """The weekly full refit (S4 schedules it): from scratch on every history row and every demo row closed before the
    held-back block (half-life and arm shrink), history weights scaled to the demo weight sum (1:1 by weight). The
    gate is recorded, never computed here: the completion row in `read_ledger` for (booked_read_key,
    booked_spec_sha) with verdict PASS, AND the registry verdict on `history_trial` == HISTORY_PASS. Serves only with that pass and `promote_or_hold`.

    Shadow bootstrap (quant ruling 2026-12-11): with nothing served, a refit that passes the gate, block coverage >=
    COVERAGE_MIN and block n >= MIN_BLOCK_ROWS enters SHADOW (no parent comparison, never promote); a live shadow is
    not replaced before its look (`shadow_pointer`, no fit); after MAX_SHADOW_ATTEMPTS under this K the procedure
    stays EMPTY ("bootstrap NULL (underpowered)", no fit)."""
    job: Job = "geo_refit"
    refused = _loop_refused(job, booked_loop_sha)
    if refused is not None:
        return refused
    susp = gs.suspension_state(db)
    if susp != "clear":                         # the kill latch closed the spec: no fit, no shadow (C4)
        return _report(job, warnings=["geo:no_update"], not_started=[killed_reason(db, susp)])
    warns: list[str] = []
    read_ok, read_why = gs.history_read_passed(read_ledger, read_key=booked_read_key, spec_sha=booked_spec_sha)
    registry_ok = verdict_of([dict(r) for r in registry_rows], dict(history_trial)) == HISTORY_PASS
    gate_ok = read_ok and registry_ok
    if not read_ok:
        warns.append(read_why)
    if not registry_ok:
        warns.append("history read: registry verdict is not continue")
    ptr = gs.serving(db)
    k_id = str(history_trial.get("config_hash") or "")
    if ptr is not None and ptr.state == "shadow":
        return _report(job, warnings=[*warns, "geo:no_update"], not_started=["shadow_pointer"],
                       served_sha=ptr.model_sha)
    if ptr is None and gs.shadow_attempts(db, k_id) >= LOOP.max_shadow_attempts:
        return _report(job, warnings=[*warns, "geo:no_update", "bootstrap NULL (underpowered)"],
                       not_started=["bootstrap_null"])
    parent: gs.GeoModel | None = None
    if ptr is not None:
        try:
            parent = gs.load(db, ptr.model_sha)
        except gs.GeoArtifactError:
            warns.append("geo:champion_unreadable")
    parent_sha = None if parent is None else parent.model_sha
    demo, counts = _admissible(demo, now, trainer.market_columns)
    base: dict[str, Any] = {"champion_sha": parent_sha, "served_sha": None if ptr is None else ptr.model_sha,
                            "features": counts}
    if demo.empty:
        cutoff, block, train_demo = _ns(now), demo, demo
    else:
        cutoff, block = _block(demo)
        train_demo = demo[demo["closed_ns"].to_numpy(dtype=np.int64) <= cutoff]
    done = gs.slot_artifact(db, kind="refit", parent_sha=parent_sha, data_cutoff_ns=cutoff)
    if done is not None:
        return _report(job, warnings=["geo:no_update"], not_started=["slot:already_run"], challenger_sha=done, **base)
    _, w_demo, _ = training_mix(train_demo, history.iloc[:0], now=now, seed=seed)
    rows = pd.concat([train_demo, history], ignore_index=True)
    w_hist = np.full(len(history), w_demo.sum() / len(history) if w_demo.sum() > 0 and len(history) else 1.0)
    w = np.concatenate([w_demo, w_hist])
    since = -1 if parent is None else parent.data_cutoff_ns
    new_demo = int((train_demo["closed_ns"].to_numpy(dtype=np.int64) > since).sum())
    used = RowsUsed(history=len(history), new_demo=new_demo, demo_total=len(train_demo))
    heads = trainer.fit(rows, w, init=None, params=None, seed=seed)
    ref, ref_source = _reference(trainer, train_demo, history)
    changed = sum(int(sum(_leaves(b, t) for t in range(b.current_iteration())))
                  for b in (lgb.Booster(model_str=s) for s in heads.values()))
    oos = _oos(trainer, heads, None if parent is None else parent.heads(), block)
    model = gs.build(heads=heads, columns=trainer.columns, parent_sha=parent_sha, kind="refit",
                     spec_version=trainer.spec_version, feature_version=trainer.feature_version, data_cutoff_ns=cutoff,
                     rows_sha=gs.rows_sha(rows), seed=seed, code_sha=code_sha,
                     report={"oos": oos.model_dump(mode="json"), "gate_ok": gate_ok, "reference_bins": ref,
                             "reference_source": ref_source})
    gs.put(db, model, now=now)
    run_kw: dict[str, Any] = {"rows_in": len(rows), "rows_used": used, "trees_added": max(
        (lgb.Booster(model_str=s).current_iteration() for s in heads.values()), default=0),
        "challenger_weights_changed": changed, "oos": oos, "challenger_sha": model.model_sha,
        "prequential": prequential, "reference_source": ref_source}
    bootstrap = ptr is None
    if bootstrap:                               # EMPTY: the shadow's gates only, no parent and no prequential
        ok, reason = (oos.n >= MIN_BLOCK_ROWS), f"oos:n={oos.n}<{MIN_BLOCK_ROWS}"
    else:
        ok, reason = promote_or_hold(oos, prequential)
    cov = coverage(block, trainer.market_columns)
    if not gate_ok:
        ok, reason = False, "geo:gate_not_pass"
    elif cov < COVERAGE_MIN:
        ok, reason = False, f"geo:coverage {cov:.2f}<{COVERAGE_MIN}"
    if not ok:
        return _report(job, warnings=[*warns, "geo:held", reason], not_started=[], **run_kw, **base)
    if bootstrap:
        gs.shadow(db, model.model_sha, k_id=k_id, now=now, max_attempts=LOOP.max_shadow_attempts,
                  reason=f"refit bootstrap: gate PASS, coverage {cov:.2f}, block n={oos.n}")
        return _report(job, warnings=[*warns, "geo:shadow"], not_started=[], published=1, **run_kw,
                       **(base | {"served_sha": model.model_sha}))
    gs.promote(db, model.model_sha, reason=f"refit: {reason}", now=now)
    return _report(job, warnings=warns, not_started=[], published=1, weights_changed=changed, **run_kw,
                   **(base | {"served_sha": model.model_sha}))


def shadow_check(db: Database, read: PrequentialRead | None, *, now: pd.Timestamp, booked_loop_sha: str) -> GeoRun:
    """The SHADOW's one fixed look (quant ruling 2026-12-11), run nightly after the kill rule and the rollback check.
    `read` is the shadow sha's own labelled admissible decisions made after its shadow row. Under either floor
    (PREQ_MIN_DAYS distinct session days, PREQ_MIN_N rows) nothing happens (`shadow:thin`). On the first night at
    the floors: promote when the model is strictly above no-model AND strictly above the random template, coverage >=
    COVERAGE_MIN and no kill is latched; otherwise write shadow_failed. Either way that sha never gets a second look.
    Reports n, days, the three means and the fills apart (`prequential`)."""
    job: Job = "geo_shadow_check"
    refused = _loop_refused(job, booked_loop_sha)
    if refused is not None:
        return refused
    ptr = gs.serving(db)
    if ptr is None or ptr.state != "shadow":
        return GeoRun(job=job, status="ok", not_started=("no_shadow",),
                      served_sha=None if ptr is None else ptr.model_sha)
    if read is None:
        return GeoRun(job=job, status="ok", warnings=("shadow:thin(no read)",), served_sha=ptr.model_sha)
    if (why := thin(read)) is not None:
        return GeoRun(job=job, status="ok", warnings=(why.replace("prequential:", "shadow:", 1),), prequential=read,
                      served_sha=ptr.model_sha)
    fails: list[str] = []
    if not read.model > read.no_model:
        fails.append(f"model {read.model:.4f}<=no_model {read.no_model:.4f}")
    if not read.model > read.twin:
        fails.append(f"model {read.model:.4f}<=twin {read.twin:.4f}")
    if read.coverage is None or not read.coverage >= COVERAGE_MIN:
        fails.append(f"coverage {read.coverage}<{COVERAGE_MIN}")
    susp = gs.suspension_state(db)
    if susp != "clear":
        fails.append(f"kill:{susp}")
    detail = (f"look: n={read.n}, days={read.days}, model={read.model:.4f}, no_model={read.no_model:.4f}, "
              f"twin={read.twin:.4f}, coverage={read.coverage}, fills n={read.fill_n} mean={read.fill_mean}")
    if fails:
        gs.shadow_failed(db, ptr.model_sha, reason=f"{detail}; failed: {'; '.join(fails)}", now=now)
        return GeoRun(job=job, status="WARN", warnings=("geo:shadow_failed", *fails), prequential=read,
                      challenger_sha=ptr.model_sha)
    gs.promote(db, ptr.model_sha, reason=f"shadow {detail}", now=now)
    return GeoRun(job=job, status="ok", warnings=("geo:shadow_promoted",), published=1, prequential=read,
                  champion_sha=ptr.model_sha, challenger_sha=ptr.model_sha, served_sha=ptr.model_sha)


def rollback_check(db: Database, read: HarmRead, *, now: pd.Timestamp, booked_loop_sha: str) -> GeoRun:
    """Revert to the parent when the forward e-process against it exceeds REVERT_E, or when the champion's own rows
    since its pointer row trip the day-clustered bound (`bound_trips` from REVERT_MIN_N rows on BOUND_MIN_DAYS session
    days; cumulative, the rolling window is gone). The read is on the capped harm stream (quant S7 ruling). A second revert within 7 days freezes the model to the weekly refit and reports FAIL."""
    job: Job = "geo_rollback"
    refused = _loop_refused(job, booked_loop_sha)
    if refused is not None:
        return refused
    ptr = gs.serving(db)
    if ptr is None:
        return GeoRun(job=job, status="WARN", not_started=("no_champion",))
    if ptr.state == "shadow":                   # a shadow has no revert (quant ruling 2026-12-11)
        return GeoRun(job=job, status="ok", not_started=("shadow_pointer",), served_sha=ptr.model_sha)
    harm = read.e_vs_parent > REVERT_E or bound_trips(read.n, read.delta_mean, read.delta_se, n_min=REVERT_MIN_N,
                                                      days=read.days)
    if not harm:
        return GeoRun(job=job, status="ok", champion_sha=ptr.model_sha, served_sha=ptr.model_sha)
    why = (f"harm: e={read.e_vs_parent:.2f}, delta_mean={read.delta_mean}, delta_se={read.delta_se}, n={read.n}, "
           f"days={read.days}")
    to = gs.revert(db, reason=why, now=now)
    warns = ["geo:reverted"] + ([] if to is not None else ["geo:closed_no_parent"])
    frozen = gs.reverts_since(db, now - gs.REVERT_WINDOW) >= REVERTS_TO_FREEZE
    if frozen:
        gs.freeze(db, reason=f"{REVERTS_TO_FREEZE} reverts in 7 days", now=now)
        warns.append("geo:frozen_weekly_only")
    return GeoRun(job=job, status="FAIL" if frozen else "WARN", warnings=tuple(warns), champion_sha=ptr.model_sha,
                  served_sha=to)
