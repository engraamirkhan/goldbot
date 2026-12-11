"""geo-v1: one action-conditioned LightGBM model of exit geometry, with skip and scale-down size (plan 2026-12-11,
"Build geo-v1: one LightGBM model, net of costs, over the 40 features x 8 fixed exit templates + skip. It picks stop,
target and trail per trade, skips a trade when the 20th percentile of the best template is < 0, and may only scale size
DOWN (0.25-1, stop never widened)"; architecture plan geo-v1 §2, §3, §5). Research only: it fits, decides and reads on
history and returns frozen records; nothing here imports the engine, the RiskGate or an order path (tested). Serving
(S3), the store and the loop (S2) code against `GeoBoosters`, `decide` and `feasible`.

What the plan fixes and where it lives here:
- **K first** (§5: "K is booked before any fit (`require_k_booked`, family geo-v1)"): `fit` and the private
  walk-forward refuse unless a named registry trial row has config {"spec": "geo-v1", "spec_sha": `spec_sha(spec)`}
  (`registry.is_trial`; quant HIGH 3: one K row books one spec). This module never writes the registry; the evaluator
  books K 1 on the brain after the quant review.
- **Windows** (`refuse_sealed`, quant MED 4): fits read learn 2010-17 (horizon before 2018) or demo rows from
  2026-10-26; the holdout and the confirm window in between are refused.
- **Columns** (reading 3: "The cap counts the action column: 36 market columns (label-blind, highest coverage of the
  frozen FEATURES), plus side, arm, tf and tpl"): `market_columns` picks by non-null share alone (ties by FEATURES
  order) on the training rows; `design` is one row per candidate x template and calls `model.check_feature_cap`.
  Market columns are `self_retrain.design`'s (directional columns centred and multiplied by side).
- **Action set** (reading 1: "Stop never widened ... At the minimum lot (all exploration rows) this means stop <= d0.
  Training applies the same mask"): `feasible`; G0 (the arm's own bracket) always is.
- **Heads** (§2: "heads mean, q20 and q80 and auxiliary heads mfe and mae"): one booster each, LightGBM model strings
  (never a pickle, ADR 0010); the auxiliary heads are skipped when the rows carry no mfe_r / mae_r (§4).
- **Decision** (`decide`): among feasible templates, argmax of the mean head (a tie goes to the lower index, G0
  first); skip when the chosen template's own q20 is < 0; size f = clamp(sigma_ref / (q80 - q20) of the chosen template,
  0.25, 1). sigma_ref is the median in-sample q80 - q20 over the training rows' feasible actions, frozen at the first
  fit and inherited by every fine-tune. f only ever scales down (reading 4: a no-op at the minimum lot, reported).
- **Fine-tune** (§5: "It appends <= 50 trees (lr 0.02, 15 leaves, min_data_in_leaf 50) through `init_model`"): `fit`
  with `init`, on the parent's columns and vocabularies; the parent's sha is recorded.
- **Validation** (§5: "Folds are expanding years with OOF 2014-17, built with `sr_v4.train_mask`, purged and embargoed
  by the maximum hold"): `_walk_forward`, private, reached only through `history_read` and `leak_suite`; learn
  2010-17 only (`sr_v4.assert_learn`, a raise).
- **Gate** (§5, `gate`), decided at f = 1 (the f-scaled value is reported apart): the rows of one event averaged
  (`per_event`), Δ1 = V_model - V_G0, Δ2 = V_model - V_random (a sha-seeded uniform feasible template) and Δ3 = V_model
  - E_perm (the model's own decisions permuted within (arm, feasibility class), exact expectation; quant HIGH 1); day
  sums, `rl_exits._day_block_lo`. NOT_READY unless n >= 200 events, >= 20 days, coverage (mean non-null share of the
  market columns) >= 0.80 and every year of oof_years present with >= 60 events; then HARMFUL when ub95(Δ1) < 0, ABSTAIN when keep
  share < 0.10 ("a finding that the arms should be skipped. It is not an edge"), PASS when lo95 of Δ1, Δ2 and Δ3 are
  all > BOUND_EPS, else NULL (HARMFUL needs ub95(Δ1) < -BOUND_EPS). V_model and its bounds against 0 R are
  reported only. Harm is checked before abstain so a harmful model is never reported as a skip finding.
- **Leak suite** (§5: "shuffled labels give Δ≈0; truncation is invariant; a planted leak is caught"): `leak_suite`,
  binding before any OOF statistic in `history_read`. The legs read `info_delta` (per event, day-clustered SE): the
  shuffle leg needs both Δ3 and the template-choice Δ inside ±4 SE; the planted leg reads the template choice, so it
  is caught even when the model keeps nothing (quant HIGH 2).
- **The read** (`history_read`): refused unless its id is `read_key` of this spec and these rows and is booked in the
  read-once ledger under family geo-v1 (`windows.require_booked_read`, family registered in READ_ONCE_FAMILIES).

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
BOUND_EPS = 1e-12          # a lower bound must clear float round-off (an exact-zero Δ3 sums to ~1e-19), not just 0
DEMO_FROM = pd.Timestamp("2026-10-26", tz="UTC")          # demo rows start here (after the holdout)
Verdict = Literal["PASS", "NULL", "HARMFUL", "ABSTAIN", "NOT_READY"]


class KNotBooked(RuntimeError):
    """A fit asked for without a booked geo-v1 registry trial (§5: K is booked before any fit)."""


class ConfirmSealed(sr_v4.LearnWindowBreach):
    """A row in the confirm window 2018-01-01 up to the demo start (quant MED 4): never fitted."""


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
    n_year_min: int = Field(60, ge=60)                          # quant LOW 9: events per OOF year present
    seed: int = 20261211
    boot: int = Field(2_000, ge=100)
    mean_block_days: int = Field(5, ge=1)


SPEC = GeoSpec()


def checked(spec: GeoSpec) -> GeoSpec:
    """`spec` re-validated: `model_copy(update=...)` skips the field validators, so a loosened copy is refused here."""
    return GeoSpec(**spec.model_dump())


# ---------------------------------------------------------------------------------------------- K booked first
# quant card 4: K and the read bind the code that fits and reads, not only the constants
CODE_FILES: tuple[str, ...] = (str(Path(__file__)), str(Path(GL.__file__)))


def spec_sha(spec: GeoSpec) -> str:
    """sha256 of the (re-validated) spec's JSON plus the bytes of geo_v1.py and geo_labels.py (CODE_FILES): what a
    geo-v1 K row's config carries as `spec_sha`, so an edit to either module needs a new K row and a new read id."""
    h = hashlib.sha256(checked(spec).model_dump_json().encode())
    for f in CODE_FILES:
        h.update(Path(f).read_bytes())
    return h.hexdigest()


def require_k_booked(refs: str | None, registry_rows: Sequence[Mapping[str, Any]], spec: GeoSpec) -> dict[str, Any]:
    """The booked geo-v1 trial row among `refs` (comma-separated trial numbers, config hashes or timestamps): a trial
    (not a pre-registration) whose config is {"spec": "geo-v1", "spec_sha": spec_sha(spec)} (quant HIGH 3: a K row
    books one spec, never any geo-v1 fit). None named: KNotBooked, before any row is read."""
    if refs is None or not refs.strip():
        raise KNotBooked("geo-v1: a fit needs --k-booked <registry row ref> (K is booked before any fit); none given")
    want = [r.strip() for r in refs.split(",") if r.strip()]
    want_sha = spec_sha(spec)
    for row in registry_rows:
        cfg = row.get("config") or {}
        named = any(ref in (str(row.get("trial")), str(row.get("config_hash")), str(row.get("ts"))) for ref in want)
        if named and is_trial(dict(row)) and cfg.get("spec") == SPEC_VERSION and cfg.get("spec_sha") == want_sha:
            return dict(row)
    raise KNotBooked(f"geo-v1: no booked geo-v1 trial row for spec {want_sha[:12]} among --k-booked {refs!r}: "
                     "refused")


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


def refuse_sealed(rows: pd.DataFrame) -> None:
    """Quant MED 4: rows are learn 2010-17 (horizon before 2018) or demo from DEMO_FROM; the holdout is refused first,
    then any row deciding before learn (test_old 2006-02..2009 is read once, never fitted), in [2018-01-01, DEMO_FROM)
    or a learn row whose horizon reaches 2018 (ConfirmSealed)."""
    holdout_guard.refuse(rows, what="geo-v1 rows", col="decision_utc")
    if not len(rows):
        return
    dec = utc_index(rows["decision_utc"])
    end = utc_index(rows["horizon_end_utc"]) if "horizon_end_utc" in rows.columns else dec
    early = np.asarray(dec < sr_v4.LEARN_FROM)
    if early.any():
        raise ConfirmSealed(f"geo-v1: {int(early.sum())} row(s) decided before learn ({sr_v4.LEARN_FROM.date()}; "
                            "test_old is a read-once window): never fitted")
    bad = np.asarray(((dec >= sr_v4.SEAL) & (dec < DEMO_FROM)) | ((dec < sr_v4.SEAL) & (end >= sr_v4.SEAL)))
    if bad.any():
        raise ConfirmSealed(f"geo-v1: {int(bad.sum())} row(s) in the sealed confirm window [{sr_v4.SEAL.date()}, "
                            f"{DEMO_FROM.date()}) or reaching it: never fitted")


def fit(rows: pd.DataFrame, spec: GeoSpec = SPEC, *, k_refs: str | None, registry_rows: Sequence[Mapping[str, Any]],
        init: GeoBoosters | None = None, market: Sequence[str] | None = None) -> GeoBoosters:
    """Fit every head on `rows` (one row per candidate, NET_COLS labelled), feasible actions only; with `init`, append
    `ft_trees` trees to each of the parent's heads on the parent's design. Refused without K booked for this spec, on
    the holdout, and on the confirm window up to the demo start (`refuse_sealed`)."""
    require_k_booked(k_refs, registry_rows, spec)
    spec = checked(spec)
    refuse_sealed(rows)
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
    """Per candidate: the chosen template `tpl`, `skip`, size `f` in [f_min, f_max], and the chosen mean and q20
    (`choose`)."""
    P = predict(m, rows)
    return choose(P["mean"], P["q20"], P["q80"], feasible(rows), sigma_ref=m.sigma_ref, spec=spec).set_index(rows.index)


def choose(mean: np.ndarray, q20: np.ndarray, q80: np.ndarray, ok: np.ndarray, *, sigma_ref: float,
           spec: GeoSpec = SPEC) -> pd.DataFrame:
    """The decision rule on (n, 8) head predictions: the feasible argmax of the mean (ties to the lower index), skipped
    when THAT template's own q20 is < 0 (quant card 2: never another template's q20), size f = clamp(sigma_ref /
    (q80 - q20) of the chosen template, f_min, f_max)."""
    spec = checked(spec)
    m = np.where(ok, mean, -np.inf)
    tpl = np.argmax(m, axis=1)
    i = np.arange(len(m))
    q_lo = np.asarray(q20)[i, tpl]
    spread = np.asarray(q80)[i, tpl] - q_lo
    with np.errstate(divide="ignore", invalid="ignore"):
        f = np.where(spread > 0, sigma_ref / spread, spec.f_max)
    return pd.DataFrame({"tpl": tpl, "skip": q_lo < 0, "f": np.clip(f, spec.f_min, spec.f_max),
                         "mean": m[i, tpl], "q20_chosen": q_lo})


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
    """`event_key` when the rows carry one, else decision time and side, with the instrument in front when the rows
    span more than one (quant MED 6)."""
    if "event_key" in rows.columns:
        return rows["event_key"].astype(str).to_numpy()
    dec = utc_index(rows["decision_utc"])
    key = [f"{t.isoformat()}:{int(s)}" for t, s in zip(dec, rows["side"], strict=True)]
    if "instrument" in rows.columns and rows["instrument"].nunique() > 1:
        key = [f"{i}:{k}" for i, k in zip(rows["instrument"].astype(str), key, strict=True)]
    return np.array(key)


def coverage_share(rows: pd.DataFrame, market: Sequence[str]) -> np.ndarray:
    """Per candidate, the non-null share of the market columns (quant LOW 8)."""
    return rows[list(market)].notna().mean(axis=1).to_numpy(dtype=float)


def _day(rows: pd.DataFrame) -> np.ndarray:
    if "session_day" in rows.columns:
        return rows["session_day"].astype(str).to_numpy()
    return np.asarray(session_date(utc_index(rows["decision_utc"])).strftime("%Y-%m-%d"))


def _fold(rows: pd.DataFrame, spec: GeoSpec, year: int, *, k_refs: str | None,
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
                        "covered": coverage_share(test, m.market), "kept": ~skip, "tpl": tpl, "f": f,
                        "v_model": np.where(skip, 0.0, net[i, tpl]),
                        "v_model_sized": np.where(skip, 0.0, f * net[i, tpl]), "v_g0": net[:, 0],
                        "v_random": net[i, rnd], "arm": test["arm"].astype(str).to_numpy(),
                        "feasible_key": feasibility_key(ok), "model_sha": m.sha256})
    out[GL.NET_COLS] = net
    return out


def _walk_forward(rows: pd.DataFrame, spec: GeoSpec = SPEC, *, k_refs: str | None,
                  registry_rows: Sequence[Mapping[str, Any]], extra: Sequence[str] = ()) -> pd.DataFrame:
    """The OOF frame over `spec.oof_years`, expanding yearly folds purged and embargoed by the longest hold. Private:
    reached only through `history_read` and `leak_suite` (quant HIGH 3). Refused without K booked for this spec and on
    any row outside learn 2010-17. v_model is at f = 1 (the gate's value); v_model_sized carries f."""
    require_k_booked(k_refs, registry_rows, spec)
    spec = checked(spec)
    sr_v4.assert_learn(rows)
    emb = embargo_days(rows)
    parts = [_fold(rows, spec, y, k_refs=k_refs, registry_rows=registry_rows, embargo=emb, extra=extra)
             for y in spec.oof_years]
    parts = [p for p in parts if len(p)]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


# ---------------------------------------------------------------------------------------------- the gate
class GateRead(FrozenRecord):
    verdict: Verdict
    n: int                          # events (the rows of one event averaged)
    days: int
    coverage: float
    keep_share: float
    rows_per_year: dict[str, int]
    delta_vs_g0: float              # per event, net R at f = 1
    delta_vs_random: float
    delta_vs_perm: float            # Δ3: against the same decisions permuted within the feasibility class
    lo95_vs_g0: float | None        # day-block one-sided 95 % bounds of the mean day sum
    ub95_vs_g0: float | None
    lo95_vs_random: float | None
    lo95_vs_perm: float | None
    delta_vs_g0_sized: float        # reported only: the f-scaled value against G0 (never decides the verdict)
    v_model_mean: float             # reported only (quant card 3): V_model per event at f = 1
    lo95_model: float | None        # its day-block bounds against the skip-all baseline (0 R)
    ub95_model: float | None
    not_ready: tuple[str, ...]
    live: Literal[False] = False


def _bounds(daily: np.ndarray, spec: GeoSpec) -> tuple[float | None, float | None]:
    lo = _day_block_lo(daily, boot=spec.boot, seed=spec.seed, mean_block=spec.mean_block_days)
    neg = _day_block_lo(-daily, boot=spec.boot, seed=spec.seed, mean_block=spec.mean_block_days)
    return lo, None if neg is None else -neg


def perm_expectation(oof: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Per row, the exact expected value over a uniform permutation of the decisions within its (arm, feasibility
    class) (quant re-review 3: skipping a losing arm earns no Δ3; a one-row class contributes exactly 0):
    (decisions with skip at f = 1, the template choice alone never skipping); E_i = (1/|C|) sum_j kept_j net[i, tpl_j]."""
    net = oof[GL.NET_COLS].to_numpy(dtype=float)
    tpl, kept = oof["tpl"].to_numpy(dtype=int), oof["kept"].to_numpy(dtype=bool)
    key = (oof["arm"].astype(str) + "|" + oof["feasible_key"].astype(str)).to_numpy()
    dec, cho = np.zeros(len(oof)), np.zeros(len(oof))
    for k in np.unique(key):
        idx = np.flatnonzero(key == k)
        c_all = np.bincount(tpl[idx], minlength=N_TPL).astype(float)
        c_kept = np.bincount(tpl[idx][kept[idx]], minlength=N_TPL).astype(float)
        sub = net[idx]
        cho[idx] = np.where(c_all > 0, sub, 0.0) @ c_all / len(idx)
        dec[idx] = np.where(c_kept > 0, sub, 0.0) @ c_kept / len(idx)
    return dec, cho


def per_event(oof: pd.DataFrame) -> pd.DataFrame:
    """One row per event key (quant MED 6: the rows of one event averaged, never the first kept): d1 = V_model - V_G0,
    d2 = V_model - V_random, d3 = V_model - E_perm (all at f = 1), dc = the template choice against its permutation
    expectation, d1_sized, the kept and covered shares, day and year."""
    i = np.arange(len(oof))
    e_dec, e_cho = perm_expectation(oof)
    net = oof[GL.NET_COLS].to_numpy(dtype=float)
    v = oof["v_model"].to_numpy(dtype=float)
    sized = oof["v_model_sized"].to_numpy(dtype=float) if "v_model_sized" in oof.columns else v
    g0 = oof["v_g0"].to_numpy(dtype=float)
    frame = pd.DataFrame({"event_key": oof["event_key"].astype(str).to_numpy(),
                          "day": oof["day"].astype(str).to_numpy(),
                          "year": oof["year"].astype(str).to_numpy() if "year" in oof.columns else "",
                          "d1": v - g0, "d2": v - oof["v_random"].to_numpy(dtype=float), "d3": v - e_dec,
                          "dc": net[i, oof["tpl"].to_numpy(dtype=int)] - e_cho, "d1_sized": sized - g0, "v": v,
                          "kept": oof["kept"].astype(float).to_numpy(),
                          "covered": oof["covered"].astype(float).to_numpy()})
    num = ["d1", "d2", "d3", "dc", "d1_sized", "v", "kept", "covered"]
    agg: dict[str, str] = {**dict.fromkeys(num, "mean"), "day": "first", "year": "first"}
    return frame.groupby("event_key", sort=True).agg(agg).reset_index()


def gate(oof: pd.DataFrame, spec: GeoSpec = SPEC) -> GateRead:
    """The §5 verdict on an OOF frame, one value per event, decided at f = 1. PASS needs lo95 > 0 against G0, the
    random twin AND the decisions' own permutation within the feasibility class (quant HIGH 1: skipping a losing
    book at random beats the first two and not the third)."""
    spec = checked(spec)
    ev = per_event(oof)
    n, days = len(ev), int(ev["day"].nunique())
    cov = float(ev["covered"].mean()) if n else 0.0
    keep = float(ev["kept"].mean()) if n else 0.0
    counts = ev.groupby("year").size()
    # quant ruling: every OOF year must be present with >= n_year_min events (a missing year counts 0)
    per_year = {str(y): int(counts.get(str(y), 0)) for y in spec.oof_years}
    per_year |= {str(y): int(c) for y, c in counts.items() if str(y) not in per_year}
    daily = ev.groupby("day")[["d1", "d2", "d3", "v"]].sum()
    lo1, ub1 = _bounds(daily["d1"].to_numpy(), spec)
    lo2, _ = _bounds(daily["d2"].to_numpy(), spec)
    lo3, _ = _bounds(daily["d3"].to_numpy(), spec)
    lo_v, ub_v = _bounds(daily["v"].to_numpy(), spec)
    checks = [(f"n {n} < {spec.n_min}", n < spec.n_min), (f"days {days} < {spec.days_min}", days < spec.days_min),
              (f"coverage {cov:.3f} < {spec.coverage_min}", cov < spec.coverage_min),
              *((f"year {y}: {c} events < {spec.n_year_min}", c < spec.n_year_min) for y, c in per_year.items())]
    why = tuple(w for w, bad in checks if bad)
    verdict: Verdict
    if why:
        verdict = "NOT_READY"
    elif ub1 is not None and ub1 < -BOUND_EPS:          # quant card 1: mirrors PASS
        verdict = "HARMFUL"
    elif keep < spec.keep_min:
        verdict = "ABSTAIN"
    elif all(b is not None and b > BOUND_EPS for b in (lo1, lo2, lo3)):
        verdict = "PASS"
    else:
        verdict = "NULL"

    def mean(c: str) -> float:
        return float(ev[c].mean()) if n else 0.0
    return GateRead(verdict=verdict, n=n, days=days, coverage=cov, keep_share=keep, rows_per_year=per_year,
                    delta_vs_g0=mean("d1"), delta_vs_random=mean("d2"), delta_vs_perm=mean("d3"), lo95_vs_g0=lo1,
                    ub95_vs_g0=ub1, lo95_vs_random=lo2, lo95_vs_perm=lo3, delta_vs_g0_sized=mean("d1_sized"),
                    v_model_mean=mean("v"), lo95_model=lo_v, ub95_model=ub_v, not_ready=why)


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


def info_delta(oof: pd.DataFrame) -> dict[str, float]:
    """The information in the per-event assignment, net of any unconditional template or skip effect: d3 (decisions
    against their permutation expectation within the feasibility class) as `mean` / `se`, and dc (the template choice
    alone, f = 1, never skipping) as `choice_mean` / `choice_se`, which a model that skips everything cannot hide.
    Means per event; SEs clustered by day from the day sums (quant MED 5): sqrt(days) x sd(day sums) / events."""
    if not len(oof):
        return {"mean": 0.0, "se": 0.0, "choice_mean": 0.0, "choice_se": 0.0, "n": 0.0, "days": 0.0}
    ev = per_event(oof)
    daily = ev.groupby("day")[["d3", "dc"]].sum()
    n, days = len(ev), len(daily)

    def se(c: str) -> float:
        return float(math.sqrt(days) * daily[c].std(ddof=1) / n) if days > 1 else 0.0
    return {"mean": float(ev["d3"].mean()), "se": se("d3"), "choice_mean": float(ev["dc"].mean()),
            "choice_se": se("dc"), "n": float(n), "days": float(days)}


class LeakRead(FrozenRecord):
    shuffle_delta: float
    shuffle_se: float
    shuffle_choice_delta: float
    shuffle_choice_se: float
    shuffle_ok: bool
    truncation_ok: bool
    planted_delta: float            # the template-choice info Δ with the planted column (quant HIGH 2)
    planted_se: float
    planted_keep_share: float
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
    """The three legs: shuffled labels give both info Δ inside ±4 SE (`shuffle_ok`); each fold's decisions are
    bit-identical when every row after its year is cut (truncation); a planted column carrying G1 - G0 plus noise of its own size is caught
    (the template-choice info Δ - 1.645 SE > 0: it holds when the model keeps nothing, quant HIGH 2)."""
    spec = checked(spec)
    shuf = info_delta(_walk_forward(shuffled_labels(rows, spec.seed), spec, k_refs=k_refs,
                                    registry_rows=registry_rows))
    emb = embargo_days(rows)
    dec = utc_index(rows["decision_utc"])
    same = True
    for y in spec.oof_years:
        full = _fold(rows, spec, y, k_refs=k_refs, registry_rows=registry_rows, embargo=emb)
        cut = _fold(rows[np.asarray(dec < sr_v4.year_start(y + 1))], spec, y, k_refs=k_refs,
                   registry_rows=registry_rows, embargo=emb)
        cols = ["tpl", "f", "kept", "v_model"]
        same &= len(full) == len(cut) and (not len(full) or full[cols].equals(cut[cols]))
    diff = (rows[GL.NET_COLS[1]] - rows[GL.NET_COLS[0]]).to_numpy(dtype=float)
    noise = np.random.default_rng(spec.seed).normal(0.0, float(np.nanstd(diff)) or 1.0, len(rows))
    p_oof = _walk_forward(rows.assign(**{PLANTED_COL: diff + noise}), spec, k_refs=k_refs,
                          registry_rows=registry_rows, extra=(PLANTED_COL,))
    planted = info_delta(p_oof)
    return LeakRead(shuffle_delta=shuf["mean"], shuffle_se=shuf["se"], shuffle_choice_delta=shuf["choice_mean"],
                    shuffle_choice_se=shuf["choice_se"], shuffle_ok=shuffle_ok(shuf),
                    truncation_ok=bool(same), planted_delta=planted["choice_mean"], planted_se=planted["choice_se"],
                    planted_keep_share=float(p_oof["kept"].mean()) if len(p_oof) else 0.0,
                    planted_caught=planted["choice_mean"] - PLANTED_Z * planted["choice_se"] > 0)


# ---------------------------------------------------------------------------------------------- the read
def read_key(spec: GeoSpec, rows: pd.DataFrame) -> str:
    """The id the history read is booked under: sha256 over the spec, `spec_sha` (spec + code) and the rows."""
    blob = {"spec": checked(spec).model_dump(mode="json"), "spec_sha": spec_sha(spec), "rows": rows_sha(rows)}
    return hashlib.sha256(json.dumps(blob, sort_keys=True).encode()).hexdigest()


def history_read(rows: pd.DataFrame, spec: GeoSpec = SPEC, *, k_refs: str | None,
                 registry_rows: Sequence[Mapping[str, Any]], ledger: Path | str,
                 booked_read: str) -> tuple[GateRead, LeakRead]:
    """The history OOF read 2014-17, once: K booked, learn only, the read id equal to `read_key` and booked in the
    ledger under FAMILY, then the leak suite (binding), then the walk-forward and the gate."""
    require_k_booked(k_refs, registry_rows, spec)
    spec = checked(spec)
    sr_v4.assert_learn(rows)
    key = read_key(spec, rows)
    if booked_read != key:
        raise WN.ReadNotBooked(f"geo-v1 read: booked id {booked_read[:12]} is not this read's read_key {key[:12]}")
    WN.require_booked_read(ledger, FAMILY, key)
    leak = leak_suite(rows, spec, k_refs=k_refs, registry_rows=registry_rows)
    if not leak.passed:
        raise LeakSuiteFailed(f"geo-v1 leak suite failed: {leak.model_dump()}")
    return gate(_walk_forward(rows, spec, k_refs=k_refs, registry_rows=registry_rows), spec), leak
