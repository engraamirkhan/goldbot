"""geo-v1: one action-conditioned LightGBM model of exit geometry, with skip and scale-down size (plan 2026-12-11,
"Build geo-v1: one LightGBM model, net of costs, over the 40 features x 8 fixed exit templates + skip. It picks stop,
target and trail per trade, skips a trade when the 20th percentile of the best template is < 0, and may only scale size
DOWN (0.25-1, stop never widened)"; architecture plan geo-v1 §2, §3, §5). Research only: it fits, decides and reads on
history and returns frozen records; nothing here imports the engine, the RiskGate or an order path (tested). Serving
(S3), the store and the loop (S2) code against `GeoBoosters`, `decide` and `feasible`.

What the plan fixes and where it lives here:
- **K first** (§5: "K is booked before any fit (`require_k_booked`, family geo-v1)"): `fit` and `walk_forward` refuse
  unless a named registry trial row has config {"spec": "geo-v1"} (`registry.is_trial`). This module never writes the
  registry; the evaluator books K 1 on the brain after the quant review.
- **Columns** (reading 3: "The cap counts the action column: 36 market columns (label-blind, highest coverage of the
  frozen FEATURES), plus side, arm, tf and tpl"): `market_columns` picks by non-null share alone (ties by FEATURES
  order) on the training rows; `design` is one row per candidate x template and calls `model.check_feature_cap`.
  Market columns are `self_retrain.design`'s (directional columns centred and multiplied by side).
- **Action set** (reading 1: "Stop never widened ... At the minimum lot (all exploration rows) this means stop <= d0.
  Training applies the same mask"): `feasible`; G0 (the arm's own bracket) always is.
- **Heads** (§2: "heads mean, q20 and q80 and auxiliary heads mfe and mae"): one booster each, LightGBM model strings
  (never a pickle, ADR 0010); the auxiliary heads are skipped when the rows carry no mfe_r / mae_r (§4).
- **Decision** (`decide`): among feasible templates, argmax of the mean head (a tie goes to the lower index, G0
  first); skip when the best feasible q20 is < 0; size f = clamp(sigma_ref / (q80 - q20) of the chosen template,
  0.25, 1). sigma_ref is the median in-sample q80 - q20 over the training rows' feasible actions, frozen at the first
  fit and inherited by every fine-tune. f only ever scales down (reading 4: a no-op at the minimum lot, reported).
- **Fine-tune** (§5: "It appends <= 50 trees (lr 0.02, 15 leaves, min_data_in_leaf 50) through `init_model`"): `fit`
  with `init`, on the parent's columns and vocabularies; the parent's sha is recorded.
- **Validation** (§5: "Folds are expanding years with OOF 2014-17, built with `sr_v4.train_mask`, purged and embargoed
  by the maximum hold"): `walk_forward`, learn 2010-17 only (`sr_v4.assert_learn`, a raise).
- **Gate** (§5, `gate`): per candidate, one per event key, Δ1 = V_model - V_G0 and Δ2 = V_model - V_random (a sha-seeded
  uniform feasible template at f = 1); day sums, `rl_exits._day_block_lo`. Not ready unless n >= 200, >= 20 days and
  coverage >= 0.80; then HARMFUL when ub95(Δ1) < 0, ABSTAIN when keep share < 0.10 ("a finding that the arms should be
  skipped. It is not an edge"), PASS when lo95(Δ1) > 0 and lo95(Δ2) > 0, else NULL. Harm is checked before abstain
  so a harmful model is never reported as a skip finding.
- **Leak suite** (§5: "shuffled labels give Δ≈0; truncation is invariant; a planted leak is caught"): `leak_suite`,
  binding before any OOF statistic in `history_read`. The shuffle and planted legs read `info_delta`: the model's
  per-candidate assignment against the same decisions dealt at random among candidates of the same feasibility, so a
  template's unconditional mean (or skipping a losing arm) cannot pass for information.
- **The read** (`history_read`): refused unless its id is `read_key` of this spec and these rows and is booked in the
  read-once ledger under family geo-v1 (`windows.require_booked_read`); the family's READ_ONCE_FAMILIES registration
  arrives with the card.

Market-derived outputs (fits, OOF frames, reads) stay local (ADR 0048).
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import Field

from goldbot.base import FrozenRecord
from goldbot.data import holdout_guard
from goldbot.data.daily import session_date
from goldbot.data.timeutil import utc_index
from goldbot.research import geo_labels as GL
from goldbot.research import self_retrain as sr
from goldbot.research import sr_v4
from goldbot.research import windows as WN
from goldbot.research.model import check_feature_cap
from goldbot.research.registry import is_trial
from goldbot.research.rl_exits import _day_block_lo

try:
    import lightgbm as lgb
except ImportError:  # pragma: no cover
    lgb = None  # type: ignore[assignment]

SPEC_VERSION = "geo-v1"
FAMILY = "geo-v1"
N_TPL = len(GL.TEMPLATES)
ACTION_COLS: tuple[str, ...] = ("side", "arm", "tf", "tpl")
CATEGORICAL: list[str] = ["arm", "tf", "tpl"]
HEADS: tuple[str, ...] = ("mean", "q20", "q80")
AUX_HEADS: dict[str, str] = {"mfe": "mfe_r", "mae": "mae_r"}
SHUFFLE_SE = 4.0            # the shuffle leg passes when |info Δ| <= 4 SE
PLANTED_Z = 1.645           # the planted leak is caught when info Δ - 1.645 SE > 0
PLANTED_COL = "geo_planted_leak"
Verdict = Literal["PASS", "NULL", "HARMFUL", "ABSTAIN", "NOT_READY"]


class KNotBooked(RuntimeError):
    """A fit asked for without a booked geo-v1 registry trial (§5: K is booked before any fit)."""


class LeakSuiteFailed(RuntimeError):
    """A leg of the leak suite failed: no OOF statistic is computed."""


class GeoSpec(FrozenRecord):
    """The frozen constants (the card freezes them; a loosened `model_copy` is refused by `checked`)."""
    spec_id: Literal["geo-v1"] = "geo-v1"
    n_market: int = Field(36, ge=1, le=36)                      # reading 3: 36 market + side, arm, tf, tpl = 40
    oof_years: tuple[int, ...] = (2014, 2015, 2016, 2017)
    n_trees: int = Field(300, ge=1, le=2_000)
    learning_rate: float = Field(0.03, gt=0, le=0.3)
    num_leaves: int = Field(15, ge=2, le=63)
    min_data_in_leaf: int = Field(50, ge=20)
    ft_trees: int = Field(50, ge=1, le=50)                      # §5: <= 50 trees per fine-tune
    ft_learning_rate: float = Field(0.02, gt=0, le=0.02)
    ft_num_leaves: int = Field(15, ge=2, le=15)
    ft_min_data_in_leaf: int = Field(50, ge=50)
    q_lo: float = Field(0.2, gt=0, lt=0.5)
    q_hi: float = Field(0.8, gt=0.5, lt=1)
    f_min: float = Field(0.25, ge=0.25, le=1.0)                 # size only scales down, to 0.25 at most
    f_max: float = Field(1.0, gt=0, le=1.0)
    n_min: int = Field(200, ge=200)
    days_min: int = Field(20, ge=20)
    coverage_min: float = Field(0.80, ge=0.80, le=1.0)
    keep_min: float = Field(0.10, ge=0.10, le=1.0)
    seed: int = 20261211
    boot: int = Field(2_000, ge=100)
    mean_block_days: int = Field(5, ge=1)


SPEC = GeoSpec()


def checked(spec: GeoSpec) -> GeoSpec:
    """`spec` re-validated: `model_copy(update=...)` skips the field validators, so a loosened copy is refused here."""
    return GeoSpec(**spec.model_dump())


# ---------------------------------------------------------------------------------------------- K booked first
def require_k_booked(refs: str | None, registry_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The booked geo-v1 trial row among `refs` (comma-separated trial numbers, config hashes or timestamps): a trial
    (not a pre-registration) whose config spec is geo-v1. None named: KNotBooked, before any row is read."""
    if refs is None or not refs.strip():
        raise KNotBooked("geo-v1: a fit needs --k-booked <registry row ref> (K is booked before any fit); none given")
    want = [r.strip() for r in refs.split(",") if r.strip()]
    for row in registry_rows:
        cfg = row.get("config") or {}
        named = any(ref in (str(row.get("trial")), str(row.get("config_hash")), str(row.get("ts"))) for ref in want)
        if named and is_trial(dict(row)) and cfg.get("spec") == SPEC_VERSION:
            return dict(row)
    raise KNotBooked(f"geo-v1: no booked geo-v1 trial row among --k-booked {refs!r}: refused")


# ---------------------------------------------------------------------------------------------- columns and mask
def market_columns(rows: pd.DataFrame, n: int = SPEC.n_market) -> tuple[str, ...]:
    """The `n` frozen FEATURES with the highest non-null share in `rows` (ties by FEATURES order), in FEATURES order.
    Reads feature columns only, never a label."""
    share = {c: float(rows[c].notna().mean()) if c in rows.columns and len(rows) else 0.0 for c in sr.FEATURES}
    ranked = sorted((c for c in sr.FEATURES if share[c] > 0), key=lambda c: (-share[c], sr.FEATURES.index(c)))
    keep = set(ranked[:n])
    return tuple(c for c in sr.FEATURES if c in keep)


def _codes(values: pd.Series, vocab: Sequence[str]) -> np.ndarray:
    idx = {v: float(i) for i, v in enumerate(vocab)}
    return values.astype(str).map(idx).to_numpy(dtype=float)       # unseen -> NaN (missing)


def design(rows: pd.DataFrame, market: Sequence[str], arms: Sequence[str] | None = None,
           tfs: Sequence[str] | None = None) -> pd.DataFrame:
    """One row per candidate x template (candidate-major): the market columns, side, the arm and tf codes and the
    template index. Refused over the 40-feature cap (the action column counts)."""
    cols = [*market, *ACTION_COLS]
    check_feature_cap(cols)
    base = sr.design(rows)
    m = pd.DataFrame({c: base[c].to_numpy(dtype=float) if c in base.columns else rows[c].to_numpy(dtype=float)
                      for c in market})
    m["side"] = rows["side"].to_numpy(dtype=float)
    m["arm"] = _codes(rows["arm"], sorted(rows["arm"].astype(str).unique()) if arms is None else arms)
    m["tf"] = _codes(rows["tf"], sorted(rows["tf"].astype(str).unique()) if tfs is None else tfs)
    out = m.loc[np.repeat(np.arange(len(m)), N_TPL)].reset_index(drop=True)
    out["tpl"] = np.tile(np.arange(N_TPL, dtype=float), len(m))
    return out[cols]


def feasible(rows: pd.DataFrame) -> np.ndarray:
    """(n, 8) bool: a template is feasible when its stop is at most the arm's own d0 (reading 1); G0 always."""
    s = GL.stop_d0(rows)
    ok = np.isfinite(s) & (s <= 1.0 + 1e-9)
    ok[:, 0] = True
    return ok


def feasibility_key(ok: np.ndarray) -> np.ndarray:
    return np.array(["".join("1" if b else "0" for b in r) for r in ok])


# ---------------------------------------------------------------------------------------------- the model
def rows_sha(rows: pd.DataFrame) -> str:
    """sha256 of the rows' content (columns sorted by name, index ignored)."""
    r = rows.reindex(columns=sorted(map(str, rows.columns)))
    h = hashlib.sha256(json.dumps(list(r.columns)).encode())
    h.update(pd.util.hash_pandas_object(r, index=False).to_numpy().tobytes())
    return h.hexdigest()


class GeoBoosters(FrozenRecord):
    """A fitted geo-v1 model: LightGBM model strings per head, the design it reads and the sizing reference, with the
    sha256 of all of it. Never live from here (serving loads it through the store, S2/S3)."""
    spec: GeoSpec
    market: tuple[str, ...]
    columns: tuple[str, ...]
    arms: tuple[str, ...]
    tfs: tuple[str, ...]
    sigma_ref: float
    heads: dict[str, str]
    n_rows: int
    rows_sha: str
    parent_sha: str | None = None
    sha256: str
    live: Literal[False] = False

    def compute_sha256(self) -> str:
        return hashlib.sha256(self.model_dump_json(exclude={"sha256"}).encode()).hexdigest()


def _booster(text: str) -> Any:
    return lgb.Booster(model_str=text)


def n_trees(m: GeoBoosters) -> dict[str, int]:
    return {h: int(_booster(t).num_trees()) for h, t in m.heads.items()}


def predict(m: GeoBoosters, rows: pd.DataFrame) -> dict[str, np.ndarray]:
    """(n, 8) per head."""
    X = design(rows, m.market, m.arms, m.tfs)
    return {h: np.asarray(_booster(t).predict(X)).reshape(len(rows), N_TPL) for h, t in m.heads.items()}


def _params(spec: GeoSpec, objective: str, alpha: float | None, fine: bool) -> dict[str, Any]:
    p: dict[str, Any] = {"objective": objective, "seed": spec.seed, "deterministic": True, "force_row_wise": True,
                         "num_threads": 1, "verbosity": -1, "feature_pre_filter": False,
                         "learning_rate": spec.ft_learning_rate if fine else spec.learning_rate,
                         "num_leaves": spec.ft_num_leaves if fine else spec.num_leaves,
                         "min_data_in_leaf": spec.ft_min_data_in_leaf if fine else spec.min_data_in_leaf}
    if alpha is not None:
        p["alpha"] = alpha
    return p


def fit(rows: pd.DataFrame, spec: GeoSpec = SPEC, *, k_refs: str | None, registry_rows: Sequence[Mapping[str, Any]],
        init: GeoBoosters | None = None, market: Sequence[str] | None = None) -> GeoBoosters:
    """Fit every head on `rows` (one row per candidate, NET_COLS labelled), feasible actions only; with `init`, append
    `ft_trees` trees to each of the parent's heads on the parent's design. Refused without K booked, or on the
    holdout."""
    require_k_booked(k_refs, registry_rows)
    spec = checked(spec)
    holdout_guard.refuse(rows, what="geo-v1 rows", col="decision_utc")
    if lgb is None:  # pragma: no cover
        raise RuntimeError("geo-v1 needs lightgbm")
    if init is not None:
        mk, arms, tfs = init.market, init.arms, init.tfs
    else:
        mk = tuple(market) if market is not None else market_columns(rows, spec.n_market)
        arms = tuple(sorted(rows["arm"].astype(str).unique()))
        tfs = tuple(sorted(rows["tf"].astype(str).unique()))
    X = design(rows, mk, arms, tfs)
    y = rows[GL.NET_COLS].to_numpy(dtype=float).ravel()
    ok = feasible(rows).ravel() & np.isfinite(y)
    w = np.repeat(rows["w"].to_numpy(dtype=float) if "w" in rows.columns else np.ones(len(rows)), N_TPL)
    targets: dict[str, tuple[np.ndarray, str, float | None]] = {
        "mean": (y, "regression", None), "q20": (y, "quantile", spec.q_lo), "q80": (y, "quantile", spec.q_hi)}
    for h, col in AUX_HEADS.items():
        if col in rows.columns and bool(np.isfinite(rows[col].to_numpy(dtype=float)).any()):
            targets[h] = (np.repeat(rows[col].to_numpy(dtype=float), N_TPL), "regression", None)
    heads: dict[str, str] = {}
    fine = init is not None
    for h, (t, obj, alpha) in targets.items():
        m = ok & np.isfinite(t)
        if not m.any():
            raise ValueError(f"geo-v1 fit: no feasible labelled row for head {h}")
        ds = lgb.Dataset(X[m], label=t[m], weight=w[m], categorical_feature=CATEGORICAL, free_raw_data=False)
        parent = _booster(init.heads[h]) if init is not None and h in init.heads else None
        b = lgb.train(_params(spec, obj, alpha, fine), ds, num_boost_round=spec.ft_trees if fine else spec.n_trees,
                      init_model=parent)
        heads[h] = b.model_to_string()
    if init is not None:
        sigma = init.sigma_ref
    else:
        spread = (np.asarray(_booster(heads["q80"]).predict(X[ok])) - np.asarray(_booster(heads["q20"]).predict(X[ok])))
        spread = spread[spread > 0]
        sigma = float(np.median(spread)) if len(spread) else 1.0
    out = GeoBoosters(spec=spec, market=tuple(mk), columns=tuple(X.columns), arms=arms, tfs=tfs, sigma_ref=sigma,
                      heads=heads, n_rows=len(rows), rows_sha=rows_sha(rows),
                      parent_sha=None if init is None else init.sha256, sha256="")
    return out.model_copy(update={"sha256": out.compute_sha256()})


def decide(m: GeoBoosters, rows: pd.DataFrame, spec: GeoSpec = SPEC) -> pd.DataFrame:
    """Per candidate: the chosen template `tpl`, `skip`, size `f` in [f_min, f_max], and the chosen mean and the best
    feasible q20 (module docstring)."""
    spec = checked(spec)
    P = predict(m, rows)
    ok = feasible(rows)
    mean = np.where(ok, P["mean"], -np.inf)
    q20 = np.where(ok, P["q20"], -np.inf)
    tpl = np.argmax(mean, axis=1)
    i = np.arange(len(rows))
    spread = P["q80"][i, tpl] - P["q20"][i, tpl]
    with np.errstate(divide="ignore", invalid="ignore"):
        f = np.where(spread > 0, m.sigma_ref / spread, spec.f_max)
    return pd.DataFrame({"tpl": tpl, "skip": q20.max(axis=1) < 0, "f": np.clip(f, spec.f_min, spec.f_max),
                         "mean": mean[i, tpl], "q20_best": q20.max(axis=1)}, index=rows.index)


def random_template(rows: pd.DataFrame, ok: np.ndarray, seed: int) -> np.ndarray:
    """The random twin: a uniform feasible template from a sha-seeded u per candidate (order independent)."""
    ids = rows["candidate_id"].astype(str) if "candidate_id" in rows.columns else pd.Series(rows.index.astype(str))
    out = np.empty(len(rows), dtype=int)
    for k, (cid, r) in enumerate(zip(ids, ok, strict=True)):
        u = int(hashlib.sha256(f"{seed}:{cid}".encode()).hexdigest()[:8], 16) / 2**32
        choices = np.flatnonzero(r)
        out[k] = int(choices[min(int(u * len(choices)), len(choices) - 1)])
    return out


# ---------------------------------------------------------------------------------------------- walk-forward
def embargo_days(rows: pd.DataFrame) -> int:
    """The purge embargo: the longest hold in whole days (at least one)."""
    hold = utc_index(rows["horizon_end_utc"]) - utc_index(rows["decision_utc"])
    return max(1, math.ceil(hold.max() / pd.Timedelta(days=1))) if len(rows) else 1


def _event_key(rows: pd.DataFrame) -> np.ndarray:
    if "event_key" in rows.columns:
        return rows["event_key"].astype(str).to_numpy()
    dec = utc_index(rows["decision_utc"])
    return np.array([f"{t.isoformat()}:{int(s)}" for t, s in zip(dec, rows["side"], strict=True)])


def _day(rows: pd.DataFrame) -> np.ndarray:
    if "session_day" in rows.columns:
        return rows["session_day"].astype(str).to_numpy()
    return np.asarray(session_date(utc_index(rows["decision_utc"])).strftime("%Y-%m-%d"))


def fold(rows: pd.DataFrame, spec: GeoSpec, year: int, *, k_refs: str | None,
         registry_rows: Sequence[Mapping[str, Any]], embargo: int, extra: Sequence[str] = ()) -> pd.DataFrame:
    """One OOF year: fit on the purged earlier rows, decide on the year's labelled candidates. `extra` columns replace
    the last market columns (the planted-leak leg only)."""
    dec = utc_index(rows["decision_utc"])
    train = rows[sr_v4.train_mask(rows, year, embargo)].reset_index(drop=True)
    test = rows[np.asarray(dec.year == year) & np.isfinite(rows[GL.NET_COLS[0]].to_numpy(dtype=float))]
    test = test.reset_index(drop=True)
    if not len(test) or not len(train):
        return pd.DataFrame()
    market = (*market_columns(train, spec.n_market - len(extra)), *extra)
    m = fit(train, spec, k_refs=k_refs, registry_rows=registry_rows, market=market)
    d = decide(m, test, spec)
    net = test[GL.NET_COLS].to_numpy(dtype=float)
    ok = feasible(test)
    i = np.arange(len(test))
    tpl, f, skip = d["tpl"].to_numpy(), d["f"].to_numpy(), d["skip"].to_numpy()
    rnd = random_template(test, ok, spec.seed)
    out = pd.DataFrame({"candidate_id": test["candidate_id"].astype(str) if "candidate_id" in test.columns else i,
                        "event_key": _event_key(test), "day": _day(test), "year": year,
                        "covered": test[list(m.market)].notna().any(axis=1).to_numpy(), "kept": ~skip,
                        "tpl": tpl, "f": f, "v_model": np.where(skip, 0.0, f * net[i, tpl]), "v_g0": net[:, 0],
                        "v_random": net[i, rnd], "feasible_key": feasibility_key(ok), "model_sha": m.sha256})
    out[GL.NET_COLS] = net
    return out


def walk_forward(rows: pd.DataFrame, spec: GeoSpec = SPEC, *, k_refs: str | None,
                 registry_rows: Sequence[Mapping[str, Any]], extra: Sequence[str] = ()) -> pd.DataFrame:
    """The OOF frame over `spec.oof_years`, expanding yearly folds purged and embargoed by the longest hold. Refused
    without K booked and on any row outside learn 2010-17."""
    require_k_booked(k_refs, registry_rows)
    spec = checked(spec)
    sr_v4.assert_learn(rows)
    emb = embargo_days(rows)
    parts = [fold(rows, spec, y, k_refs=k_refs, registry_rows=registry_rows, embargo=emb, extra=extra)
             for y in spec.oof_years]
    parts = [p for p in parts if len(p)]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


# ---------------------------------------------------------------------------------------------- the gate
class GateRead(FrozenRecord):
    verdict: Verdict
    n: int
    days: int
    coverage: float
    keep_share: float
    delta_vs_g0: float              # per candidate, net R
    delta_vs_random: float
    lo95_vs_g0: float | None        # day-block one-sided 95 % bounds of the mean day sum
    ub95_vs_g0: float | None
    lo95_vs_random: float | None
    not_ready: tuple[str, ...]
    live: Literal[False] = False


def _bounds(daily: np.ndarray, spec: GeoSpec) -> tuple[float | None, float | None]:
    lo = _day_block_lo(daily, boot=spec.boot, seed=spec.seed, mean_block=spec.mean_block_days)
    neg = _day_block_lo(-daily, boot=spec.boot, seed=spec.seed, mean_block=spec.mean_block_days)
    return lo, None if neg is None else -neg


def gate(oof: pd.DataFrame, spec: GeoSpec = SPEC) -> GateRead:
    """The §5 verdict on an OOF frame (event_key, day, covered, kept, v_model, v_g0, v_random), one row per event."""
    spec = checked(spec)
    d = oof.drop_duplicates("event_key", keep="first")
    n, days = len(d), int(d["day"].nunique())
    cov = float(d["covered"].astype(bool).mean()) if n else 0.0
    keep = float(d["kept"].astype(bool).mean()) if n else 0.0
    d1 = (d["v_model"] - d["v_g0"]).to_numpy(dtype=float)
    d2 = (d["v_model"] - d["v_random"]).to_numpy(dtype=float)
    day = d["day"].to_numpy()
    lo1, ub1 = _bounds(pd.Series(d1).groupby(day).sum().to_numpy(), spec)
    lo2, _ = _bounds(pd.Series(d2).groupby(day).sum().to_numpy(), spec)
    why = tuple(w for w, bad in ((f"n {n} < {spec.n_min}", n < spec.n_min),
                                 (f"days {days} < {spec.days_min}", days < spec.days_min),
                                 (f"coverage {cov:.3f} < {spec.coverage_min}", cov < spec.coverage_min)) if bad)
    verdict: Verdict
    if why:
        verdict = "NOT_READY"
    elif ub1 is not None and ub1 < 0:
        verdict = "HARMFUL"
    elif keep < spec.keep_min:
        verdict = "ABSTAIN"
    elif lo1 is not None and lo2 is not None and lo1 > 0 and lo2 > 0:
        verdict = "PASS"
    else:
        verdict = "NULL"
    return GateRead(verdict=verdict, n=n, days=days, coverage=cov, keep_share=keep,
                    delta_vs_g0=float(d1.mean()) if n else 0.0, delta_vs_random=float(d2.mean()) if n else 0.0,
                    lo95_vs_g0=lo1, ub95_vs_g0=ub1, lo95_vs_random=lo2, not_ready=why)


# ---------------------------------------------------------------------------------------------- leak suite
LABEL_COLS: tuple[str, ...] = (*GL.NET_COLS, "mfe_r", "mae_r", "g0_exit")


def shuffled_labels(rows: pd.DataFrame, seed: int) -> pd.DataFrame:
    """The control: every label column permuted across candidates of the same feasibility (so an infeasible
    template's missing label never lands on a feasible action); decision-time columns kept."""
    out = rows.reset_index(drop=True).copy()
    cols = [c for c in LABEL_COLS if c in out.columns]
    rng = np.random.default_rng(seed)
    key = feasibility_key(feasible(out))
    for k in np.unique(key):
        idx = np.flatnonzero(key == k)
        out.loc[idx, cols] = out.loc[rng.permutation(idx), cols].to_numpy()
    return out


def _mean_se(d: np.ndarray) -> tuple[float, float]:
    return float(d.mean()), float(d.std(ddof=1) / math.sqrt(len(d))) if len(d) > 1 else 0.0


def info_delta(oof: pd.DataFrame, seed: int) -> dict[str, float]:
    """The information in the per-candidate assignment, net of any unconditional template or skip effect: V_model
    minus the value of the same (template, size, skip) decisions permuted among candidates of the same feasibility
    (`mean`, `se`), and the same for the template choice alone at f = 1 and never skipping (`choice_mean`,
    `choice_se`), which a model that skips everything cannot hide."""
    if not len(oof):
        return {"mean": 0.0, "se": 0.0, "choice_mean": 0.0, "choice_se": 0.0, "n": 0.0}
    rng = np.random.default_rng(seed)
    net = oof[GL.NET_COLS].to_numpy(dtype=float)
    tpl, f, kept = oof["tpl"].to_numpy(), oof["f"].to_numpy(dtype=float), oof["kept"].to_numpy(dtype=bool)
    perm = np.arange(len(oof))
    key = oof["feasible_key"].to_numpy()
    for k in np.unique(key):
        idx = np.flatnonzero(key == k)
        perm[idx] = rng.permutation(idx)
    i = np.arange(len(oof))
    v_perm = np.where(kept[perm], f[perm] * net[i, tpl[perm]], 0.0)
    m, se = _mean_se(oof["v_model"].to_numpy(dtype=float) - v_perm)
    cm, cse = _mean_se(net[i, tpl] - net[i, tpl[perm]])
    return {"mean": m, "se": se, "choice_mean": cm, "choice_se": cse, "n": float(len(oof))}


class LeakRead(FrozenRecord):
    shuffle_delta: float
    shuffle_se: float
    shuffle_choice_delta: float
    shuffle_choice_se: float
    shuffle_ok: bool
    truncation_ok: bool
    planted_delta: float
    planted_se: float
    planted_caught: bool
    live: Literal[False] = False

    @property
    def passed(self) -> bool:
        return self.shuffle_ok and self.truncation_ok and self.planted_caught


def shuffle_ok(d: Mapping[str, float]) -> bool:
    """The shuffle leg: both info Δ (decisions, and the template choice alone) inside ±SHUFFLE_SE standard errors."""
    return (abs(d["mean"]) <= SHUFFLE_SE * d["se"]) and (abs(d["choice_mean"]) <= SHUFFLE_SE * d["choice_se"])


def leak_suite(rows: pd.DataFrame, spec: GeoSpec = SPEC, *, k_refs: str | None,
               registry_rows: Sequence[Mapping[str, Any]]) -> LeakRead:
    """The three legs: shuffled labels give both info Δ inside ±4 SE (`shuffle_ok`); each fold's decisions are bit-identical when every
    row after its year is cut (truncation); a planted column carrying G1 - G0 plus noise of its own size is caught
    (info Δ lower bound > 0)."""
    spec = checked(spec)
    shuf = info_delta(walk_forward(shuffled_labels(rows, spec.seed), spec, k_refs=k_refs,
                                   registry_rows=registry_rows), spec.seed)
    emb = embargo_days(rows)
    dec = utc_index(rows["decision_utc"])
    same = True
    for y in spec.oof_years:
        full = fold(rows, spec, y, k_refs=k_refs, registry_rows=registry_rows, embargo=emb)
        cut = fold(rows[np.asarray(dec < sr_v4.year_start(y + 1))], spec, y, k_refs=k_refs,
                   registry_rows=registry_rows, embargo=emb)
        cols = ["tpl", "f", "kept", "v_model"]
        same &= len(full) == len(cut) and (not len(full) or full[cols].equals(cut[cols]))
    diff = (rows[GL.NET_COLS[1]] - rows[GL.NET_COLS[0]]).to_numpy(dtype=float)
    noise = np.random.default_rng(spec.seed).normal(0.0, float(np.nanstd(diff)) or 1.0, len(rows))
    planted = info_delta(walk_forward(rows.assign(**{PLANTED_COL: diff + noise}), spec, k_refs=k_refs,
                                      registry_rows=registry_rows, extra=(PLANTED_COL,)), spec.seed)
    return LeakRead(shuffle_delta=shuf["mean"], shuffle_se=shuf["se"], shuffle_choice_delta=shuf["choice_mean"],
                    shuffle_choice_se=shuf["choice_se"], shuffle_ok=shuffle_ok(shuf),
                    truncation_ok=bool(same), planted_delta=planted["mean"], planted_se=planted["se"],
                    planted_caught=planted["mean"] - PLANTED_Z * planted["se"] > 0)


# ---------------------------------------------------------------------------------------------- the read
def read_key(spec: GeoSpec, rows: pd.DataFrame) -> str:
    """The id the history read is booked under: sha256 over the spec and the rows' content."""
    blob = {"spec": checked(spec).model_dump(mode="json"), "rows": rows_sha(rows)}
    return hashlib.sha256(json.dumps(blob, sort_keys=True).encode()).hexdigest()


def history_read(rows: pd.DataFrame, spec: GeoSpec = SPEC, *, k_refs: str | None,
                 registry_rows: Sequence[Mapping[str, Any]], ledger: Path | str,
                 booked_read: str) -> tuple[GateRead, LeakRead]:
    """The history OOF read 2014-17, once: K booked, learn only, the read id equal to `read_key` and booked in the
    ledger under FAMILY, then the leak suite (binding), then the walk-forward and the gate."""
    require_k_booked(k_refs, registry_rows)
    spec = checked(spec)
    sr_v4.assert_learn(rows)
    key = read_key(spec, rows)
    if booked_read != key:
        raise WN.ReadNotBooked(f"geo-v1 read: booked id {booked_read[:12]} is not this read's read_key {key[:12]}")
    WN.require_booked_read(ledger, FAMILY, key)
    leak = leak_suite(rows, spec, k_refs=k_refs, registry_rows=registry_rows)
    if not leak.passed:
        raise LeakSuiteFailed(f"geo-v1 leak suite failed: {leak.model_dump()}")
    return gate(walk_forward(rows, spec, k_refs=k_refs, registry_rows=registry_rows), spec), leak
