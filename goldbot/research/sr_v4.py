"""sr-v4: per-arm entry filters trained on history replay, served on demo (H-108). The signed card is
docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md (rev 3), amended by
docs/research/prereg-amendment-2026-11-29-sr-v4-confirm-untestable.md. The frozen constants are the settings block
`research.self_retrain_v4` (`config.SelfRetrainV4Settings`, card section 10); the driver is
scripts/research/sr_v4_train.py.

What the card fixes and where it lives here:
- **K first** (section 9, C5: "every sr-v4 per-arm fit is a registry trial"): `require_k_booked` refuses a fit unless
  a registry trial row with config {"spec": "sr-v4", "arm": <arm>} is named for every arm fitted. The evaluator books
  them on the brain; this module never writes the registry.
- **Learn only** (section 2): "any row with decision or horizon end at or after 2018-01-01 raises, and so does any row
  before 2010-01-01" (`assert_learn`, a raise, never a bare statement that `python -O` strips). Confirm and the
  holdout stay sealed; the amendment records any SCREEN-POSITIVE arm "UNTESTABLE (confirm)", so nothing here reads
  2018 onward.
- **Rows** come from `history_rows.load_history_rows` (r2 labels with full costs, parity masking at both brokers),
  built under the rev-4 cost model only (`check_rows_provenance`: the pinned rows sha, the rev-4 `cost_model_version`,
  the parity report's feature version, replay r2; quant M2 on #542). Rev 4 (H1): "History barriers of `stop_usd` arms
  are volatility-matched: k(t) = L_tf(t) / L_REF[tf] ... stop = stop_usd·k, target = target_r·stop. The slippage prior
  and the commission are multiplied by k. The swap stays dated on the decision price. ATR-stop arms (RBR15) have
  k = 1." Every row carries its k (`vol_k`); RBR15 rows must be k = 1, and a `stop_usd` arm whose rows are all k = 1
  is the literal-$ sensitivity ("reported and never selected"), refused (`check_vol_k`).
  Tier: rows touching an r11 C/F/P month over their lookback, decision or horizon are dropped and counted
  (`drop_tiered`).
- **Columns** (section 3): the label-blind core-12 order after parity removals, cut to the frozen c
  (`final_order` = `history_rows.arm_order`, cross-checked against the report's own record). Directional columns are
  multiplied by side (`self_retrain.design`).
- **Model**: "ĝ(x) = a + βᵀz, closed-form ridge in float64, as `objective.fit_offset`", uniqueness weights normalised
  so that Σw = n_eff, λ = 540 effective rows, intercept unpenalised, median imputation and a frozen scaler from the
  training fold. "No grid, no tuning, no GBT, no selector."
- **Keep iff ĝ(x) − cost(x) > 0** (`objective.keep_rule`). No fitted threshold and no calibration map (Q4: "none may
  be added"). cost(x) is decision-time only (`cost_x`): "spread + commission + slippage at ub95 + expected swap over
  the arm's hold. It never carries a realised leg", with the slippage prior and commission x k (rev 4).
- **Validation** (section 4): expanding yearly folds, OOF 2014-17, purged and embargoed (`train_mask`), and the leak
  suite that must pass before any OOF statistic (`leak_suite`): truncation invariance, the +0.05 R oracle canary and
  the day-block shuffle. The feature-level legs (1m/5m truncation, the ±1-bar shift, the planted look-ahead) are
  history_rows' own tests (data lane, PR #542).
- **History read** (section 5, `history_verdict`): HARMFUL / ABSTAIN / SCREEN-POSITIVE / NULL, a seen screen, never
  evidence. Rev 4 (M1): "Δ is also computed with costs at the arm's live median cost(x) in R; HARMFUL if either
  one-sided 95 % upper bound is < 0. Spread_R per arm-year is reported."

- **Phase A** (section 6): v0 per non-HARMFUL arm, refitted on all of 2010-17 with the same c, exported as a
  `self_retrain.LogitModel` on the 40 frozen INPUTS (coefficient 0 off its columns), so engine/shadow_scoring scores
  it unchanged and `sr_v3_serve.gross_row` gives ĝ. Its tau is 1.0: under the sr-v2 rule (score >= tau) it keeps
  nothing, so a mistaken listing in GATE_SPECS fails closed, as the card's `<ARM>V4` arms must. sr-v4 is scored
  (shadow_scoring.SCORED_SPECS), never gated here: gating is Phase B, after the trading-safety review of the hook.

Market-derived outputs (fits, OOF scores, reports) stay local (ADR 0048).
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.config import SelfRetrainV4Settings
from goldbot.data import holdout_guard
from goldbot.data.store import asof_join
from goldbot.data.timeutil import epoch_ns, utc_index
from goldbot.db.connection import Database, now_ns
from goldbot.labels.triple_barrier import rollover_nights
from goldbot.research import history_rows as HR
from goldbot.research import objective as O
from goldbot.research import self_retrain as sr
from goldbot.research.feature_snapshots import ENGINE_MINUTES
from goldbot.research.registry import is_trial

SPEC_VERSION = "sr-v4"
PREREG = "docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md"
AMENDMENT = "docs/research/prereg-amendment-2026-11-29-sr-v4-confirm-untestable.md"
REGISTRY_FAMILY = "self_retrain_v4_filter"
CARD = SelfRetrainV4Settings()
# card section 1: the 9 arms at their native timeframes (RB1H dropped, Q2; F1A dropped, rev 3)
NATIVE_TF: dict[str, str] = {"Z1P": "1m", "Z2P": "1m", "Z9D": "5m", "Z10D": "5m", "Z5P": "5m", "Z3D": "5m",
                             "S1B": "5m", "S1A": "5m", "RBR15": "15m"}
ARMS: tuple[str, ...] = tuple(CARD.capacity)
LEARN_FROM = HR.LEARN_FROM
SEAL = HR.SEAL
COST_MODEL = HR.COST_MODEL_VERSION
# cost models built before card rev 4 (literal-$ barriers and priors): refused for the fit (quant H1/M2 on #542). The
# rev-4 version is history_rows.COST_MODEL_VERSION once the rows lane bumps it; until then every row is refused
PRE_REV4_COST_MODELS: tuple[str, ...] = ("hr-r2-prior-v1",)
K_COL = "vol_k"                                    # the row's volatility-match factor k(t) (rev 4 VOL_MATCH)
K_ONE_ARMS = frozenset(CARD.vol_match_k_one_arms)  # ATR-stop arms: k = 1
GROSS, NET = "label_mid_r", "label_sim_r"          # r2 gross at mid (the fit's label), r2 net (reads)
BAD_TIERS = frozenset({"C", "F", "P"})
CANARY_R = 0.05                                    # section 4: "an oracle canary of +0.05 R in gross is recovered"
SHUFFLE_SE = 4.0                                   # "OOF AUC inside 0.5 ± 4·SE"
SERVE_TAU = 1.0                                    # the export keeps nothing under the sr-v2 rule: fail closed
PHASE_A_RUN = "sr-v4-v0"


class LearnWindowBreach(HR.WindowBreach):
    """A row reaching outside learn 2010-01-01..2017-12-31 (card section 2): raised, never stripped."""


class KNotBooked(RuntimeError):
    """A fit asked for without a booked registry trial per arm (card section 9)."""


class ParityRefused(ValueError):
    """The parity report's own arm order is not the card's rule applied to its verdicts."""


class LeakSuiteFailed(RuntimeError):
    """A leg of the section 4 leak suite failed: no OOF statistic is computed."""


class RowsRefused(ValueError):
    """Rows that are not the pinned rev-4 build (sha, cost model, feature version, replay version, k)."""


class NotServed(ValueError):
    """A HARMFUL arm, or one whose parity fails at the broker, is never registered for serving."""


# ---------------------------------------------------------------------------------------------- the seal
def assert_learn(rows: pd.DataFrame) -> None:
    """Every row decided in [LEARN_FROM, SEAL) with its horizon end (and label exit, when present) before SEAL."""
    if not len(rows):
        return
    holdout_guard.refuse(rows, what="sr-v4 rows", col="decision_utc")
    dec = utc_index(rows["decision_utc"])
    if bool((dec < LEARN_FROM).any()) or bool((dec >= SEAL).any()):
        raise LearnWindowBreach(f"an sr-v4 row decided outside learn [{LEARN_FROM.date()}, {SEAL.date()}): "
                                f"{dec.min()} .. {dec.max()}")
    for col in ("horizon_end_utc", "label_exit_utc"):
        if col not in rows.columns:
            if col == "horizon_end_utc":
                raise LearnWindowBreach("sr-v4 rows without horizon_end_utc: the seal cannot be checked")
            continue
        end = pd.DatetimeIndex(pd.to_datetime(rows[col], utc=True))
        if bool(np.asarray(end.isna()).any()) or bool(np.asarray(end >= SEAL).any()):
            raise LearnWindowBreach(f"an sr-v4 row whose {col} is unknown or at/after {SEAL.date()}")


# ---------------------------------------------------------------------------------------------- K booked first
def require_k_booked(refs: str | None, registry_rows: Sequence[Mapping[str, Any]],
                     arms: Collection[str]) -> dict[str, dict[str, Any]]:
    """The booked trial row of every arm in `arms`, from `refs` (comma-separated trial numbers, config hashes or
    timestamps of registry rows). Each named row must be a trial (`registry.is_trial`: not a pre-registration) whose
    config is {"spec": "sr-v4", "arm": <arm>}; an arm without one refuses the whole fit (KNotBooked)."""
    if refs is None or not refs.strip():
        raise KNotBooked("sr-v4: a fit needs --k-booked <registry row ref> (card section 9: K is booked on the brain "
                         "before any OOF statistic); none given")
    want = [r.strip() for r in refs.split(",") if r.strip()]
    out: dict[str, dict[str, Any]] = {}
    for row in registry_rows:
        cfg = row.get("config") or {}
        named = any(ref in (str(row.get("trial")), str(row.get("config_hash")), str(row.get("ts"))) for ref in want)
        if named and is_trial(dict(row)) and cfg.get("spec") == SPEC_VERSION and cfg.get("arm") in arms:
            out[str(cfg["arm"])] = dict(row)
    missing = sorted(set(arms) - set(out))
    if missing:
        raise KNotBooked(f"sr-v4: no booked sr-v4 trial row among --k-booked {refs!r} for {missing}: refused")
    return out


# ---------------------------------------------------------------------------------------------- columns and tiers
def final_order(report: Mapping[str, Any], arm: str) -> dict[str, Any]:
    """The arm's served order (card sections 2-3) from the parity report: `history_rows.arm_order` on the report's
    verdicts at the arm's native timeframe, and refused (ParityRefused) when the report records another order."""
    if report.get("spec") != HR.PARITY_SPEC:
        raise ValueError(f"parity report spec {report.get('spec')!r} is not {HR.PARITY_SPEC}")
    got = HR.arm_order(dict(report), arm, NATIVE_TF[arm])
    if got["c"] != CARD.capacity[arm]:
        raise ParityRefused(f"{arm}: history_rows c {got['c']} is not the card's {CARD.capacity[arm]}")
    rec = (report.get("arms") or {}).get(arm)
    if rec is not None and list(rec.get("order", [])) != list(got["order"]):
        raise ParityRefused(f"{arm}: the report records order {rec.get('order')}, its verdicts give {got['order']}")
    return got


def drop_tiered(rows: pd.DataFrame, tiers: Mapping[str, str]) -> tuple[pd.DataFrame, dict[str, int]]:
    """Rows without any r11 C/F/P month (card section 2: "decision month, horizon or lookback"; the lookback is the
    engine memory, ENGINE_MINUTES). `tiers` maps "YYYY-MM" to the source's tier; an ungraded month is kept and
    counted."""
    if not len(rows):
        return rows, {"rows": 0, "dropped": 0, "kept": 0, "ungraded_rows": 0}
    dec = utc_index(rows["decision_utc"])
    a = (dec - pd.Timedelta(minutes=ENGINE_MINUTES)).tz_localize(None).to_period("M")
    b = pd.DatetimeIndex(pd.to_datetime(rows["horizon_end_utc"], utc=True)).tz_localize(None).to_period("M")
    lo, hi = int(min(a.min().ordinal, b.min().ordinal)), int(max(a.max().ordinal, b.max().ordinal))
    months = [str(pd.Period(ordinal=o, freq="M")) for o in range(lo, hi + 1)]
    bad = np.concatenate([[0], np.cumsum([tiers.get(m) in BAD_TIERS for m in months])])
    none = np.concatenate([[0], np.cumsum([m not in tiers for m in months])])
    ia = np.asarray([p.ordinal for p in a]) - lo
    ib = np.asarray([p.ordinal for p in b]) - lo + 1
    drop = (bad[ib] - bad[ia]) > 0
    kept = rows[~drop].reset_index(drop=True)
    return kept, {"rows": len(rows), "dropped": int(drop.sum()), "kept": len(kept),
                  "ungraded_rows": int(((none[ib] - none[ia]) > 0)[~drop].sum())}


def design(rows: pd.DataFrame, order: Sequence[str]) -> pd.DataFrame:
    """The arm's inputs: self_retrain.design (directional columns signed, side) cut to its served order."""
    return sr.design(rows)[list(order)]


# ---------------------------------------------------------------------------------------------- cost(x)
class DecisionCost(FrozenRecord):
    """The r2 cost priors of the history rows (history_rows.HistoryCosts, `hr-r2-prior-v1`), used at decision time:
    per-leg slippage prior (never a credit), round-trip commission, the swap markups on DTB3 and the rollover clock."""
    prior_usd: float = 0.15
    commission_rt_per_oz: float = 0.08
    markup_long_pct: float = 0.74
    markup_short_pct: float = 0.74
    server_tz: str = "NY+7"
    triple_weekday: int = 2

    def check_manifest(self, meta: Mapping[str, Any]) -> None:
        """Refuse rows whose manifest states another cost model or other base priors (the cost(x) offset and the labels'
        costs are one; rev 4 scales the base slippage and commission by each row's k)."""
        cp = meta.get("cost_priors") or {}
        check_cost_model(str(meta.get("cost_model", "")))
        ok = (math.isclose(float(cp.get("prior_usd", math.nan)), self.prior_usd)
              and math.isclose(float(cp.get("commission_rt_per_oz", math.nan)), self.commission_rt_per_oz)
              and [float(x) for x in cp.get("markup_pct", [])] == [self.markup_long_pct, self.markup_short_pct]
              and cp.get("server_tz") == self.server_tz)
        if not ok:
            raise ValueError(f"rows manifest cost {meta.get('cost_model')!r} / {cp} is not sr-v4's {self}: refused")


def check_cost_model(version: str) -> None:
    """The rows' cost model must be the rev-4 one (`history_rows.COST_MODEL_VERSION`, never a pre-rev-4 version)."""
    v = str(version)
    if any(v.startswith(old) for old in PRE_REV4_COST_MODELS) or not v.startswith(HR.COST_MODEL_VERSION):
        raise RowsRefused(f"cost_model_version {v!r} is not the card rev 4 build (volatility-matched barriers and "
                          f"priors, {HR.COST_MODEL_VERSION!r}; pre-rev-4 {list(PRE_REV4_COST_MODELS)} refused)")


def check_rows_provenance(meta: Mapping[str, Any], file_sha256: str, report: Mapping[str, Any], *,
                          expected_sha: str | None) -> None:
    """Quant M2 on #542, independent of the manifest beside the file: the rows file's sha256 equals the sha the fit
    pins (`expected_sha`) and the manifest's; the parity report's feature version is the rows'; replay r2; the rev-4
    cost model."""
    from goldbot.research.exploration_data import REPLAY_V2
    if not expected_sha:
        raise RowsRefused("sr-v4: the fit pins the rows sha256 (--expected-sha); none given")
    if file_sha256 != expected_sha or meta.get("sha256") != expected_sha:
        raise RowsRefused(f"rows sha256 {file_sha256[:12]} / manifest {str(meta.get('sha256'))[:12]} is not the pinned "
                          f"{expected_sha[:12]}: refused")
    if report.get("feature_version") != meta.get("feature_version"):
        raise RowsRefused(f"parity report feature version {report.get('feature_version')!r} is not the rows' "
                          f"{meta.get('feature_version')!r}")
    if meta.get("replay_version") != REPLAY_V2:
        raise RowsRefused(f"rows replay {meta.get('replay_version')!r} is not {REPLAY_V2}")
    check_cost_model(str(meta.get("cost_model", "")))


def row_k(rows: pd.DataFrame) -> np.ndarray:
    """Each row's k (`vol_k`), finite and > 0; a missing column raises (never a silent k = 1)."""
    if K_COL not in rows.columns:
        raise RowsRefused(f"rows without {K_COL}: not a card rev 4 build")
    k = rows[K_COL].to_numpy(dtype=float)
    if not (np.isfinite(k).all() and (k > 0).all()):
        raise RowsRefused(f"{K_COL} must be finite and > 0")
    return k


def check_vol_k(rows: pd.DataFrame, arm: str) -> None:
    """Rev 4: an ATR-stop arm has k = 1 on every row; a `stop_usd` arm whose rows all carry k = 1 is the literal-$
    sensitivity (SENSITIVITY: "reported, never selected"), refused for the fit. Every row's version is the rev-4 one."""
    k = row_k(rows)
    for v in pd.unique(rows["cost_model_version"].astype(str)):
        check_cost_model(str(v))
    if arm in K_ONE_ARMS and not np.all(k == 1.0):
        raise RowsRefused(f"{arm} is an ATR-stop arm: k must be 1 on every row (rev 4)")
    if arm not in K_ONE_ARMS and len(k) and np.all(k == 1.0):
        raise RowsRefused(f"{arm}: every row has k = 1: the literal-$ sensitivity is never selected (rev 4)")


def full_hold_nights(rows: pd.DataFrame, dc: DecisionCost) -> np.ndarray:
    """Rollover nights over [decision, decision + max_hold_s]: known at decision."""
    d = utc_index(rows["decision_utc"])
    end = d + pd.to_timedelta(rows["max_hold_s"].to_numpy(dtype=float), unit="s")
    return rollover_nights(d, end, dc.server_tz, dc.triple_weekday).astype(float)


def night_share_of(train: pd.DataFrame, dc: DecisionCost) -> float:
    """Training rows' nights held / full-hold nights (decision_cost.priors' rule; 1.0 with no full-hold night)."""
    if not len(train):
        return 1.0
    held = rollover_nights(utc_index(train["decision_utc"]), utc_index(train["label_exit_utc"]), dc.server_tz,
                           dc.triple_weekday).astype(float).sum()
    full = float(full_hold_nights(train, dc).sum())
    return float(held / full) if full > 0 else 1.0


def cost_x(rows: pd.DataFrame, *, night_share: float, dc: DecisionCost | None = None,
           k: np.ndarray | float = 1.0) -> np.ndarray:
    """cost(x) in R from decision-time columns only: (the quoted spread at decision `spread_dec_usd` + k x (2 x the
    per-leg slippage prior + the round-trip commission) + full-hold nights x night_share x the swap PAID per night at
    the decision price `price_dec` and the dated DTB3 `dtb3_pct`) / stop_dist. `k` is rev 4's volatility match
    (history rows: `row_k`; live rows: 1); `stop_dist` is already the matched stop. The spread is the quoted one and
    the swap stays dated on the price (rev 4). A received swap is never credited. Any missing or non-finite input
    raises."""
    dc = dc or DecisionCost()
    kk = np.broadcast_to(np.asarray(k, dtype=float), (len(rows),))
    if not (np.isfinite(kk).all() and (kk > 0).all()):
        raise ValueError("cost_x: k must be finite and > 0")
    cols = ("side", "stop_dist", "spread_dec_usd", "price_dec", "dtb3_pct", "max_hold_s")
    v = {c: rows[c].to_numpy(dtype=float) for c in cols}
    if not all(np.isfinite(a).all() for a in v.values()) or (v["stop_dist"] <= 0).any() or (v["spread_dec_usd"] < 0).any():
        raise ValueError("cost_x: decision-time inputs must be finite, stop_dist > 0 and spread >= 0")
    rate, price, side = v["dtb3_pct"], v["price_dec"], v["side"]
    per_night = np.where(side > 0, price * (rate + dc.markup_long_pct),
                         np.maximum(0.0, price * (dc.markup_short_pct - rate))) / 36_500.0
    usd = (v["spread_dec_usd"] + kk * (2.0 * dc.prior_usd + dc.commission_rt_per_oz)
           + full_hold_nights(rows, dc) * float(night_share) * np.maximum(per_night, 0.0))
    return np.asarray(usd / v["stop_dist"], dtype=float)


def decision_quotes(bars_1m: pd.DataFrame, decisions: pd.DatetimeIndex) -> tuple[np.ndarray, np.ndarray]:
    """(spread, mid) of the last 1m bar visible at each decision (ask_close − bid_close, their mean), through
    `asof_join` on the bar's availability: max(visible_at, available_utc). The same function serves the history rows
    (Dukascopy bars) and the forward read (broker bars). NaN where no bar was visible."""
    eff = utc_index(bars_1m["visible_at"])
    if "available_utc" in bars_1m.columns:
        eff = pd.DatetimeIndex(np.maximum(epoch_ns(eff), epoch_ns(utc_index(bars_1m["available_utc"]))), tz="UTC")
    right = pd.DataFrame({"available_utc": eff,
                          "q_spread": (bars_1m["ask_close"] - bars_1m["bid_close"]).to_numpy(float),
                          "q_mid": ((bars_1m["ask_close"] + bars_1m["bid_close"]) / 2).to_numpy(float)})
    left = pd.DataFrame({"ts_utc": pd.DatetimeIndex(decisions), "_pos": np.arange(len(decisions))})
    got = asof_join(left, right).sort_values("_pos")
    return got["q_spread"].to_numpy(float), got["q_mid"].to_numpy(float)


def live_median_cost_r(live_rows: pd.DataFrame, *, night_share: float, dc: DecisionCost | None = None) -> float:
    """Rev 4 M1: the arm's live median cost(x) in R, from live candidates' decision-time columns (broker quotes, k = 1:
    L_REF is the live level)."""
    if not len(live_rows):
        raise ValueError("live_median_cost_r: no live rows")
    return float(np.median(cost_x(live_rows, night_share=night_share, dc=dc, k=1.0)))


# ---------------------------------------------------------------------------------------------- weights and folds
def uniqueness(rows: pd.DataFrame) -> np.ndarray:
    """López de Prado average uniqueness of each label over [decision, horizon end)."""
    return O.uniqueness_weights(epoch_ns(utc_index(rows["decision_utc"])),
                                epoch_ns(utc_index(rows["horizon_end_utc"])))


def n_eff(rows: pd.DataFrame, u: np.ndarray, *, rho: float) -> float:
    """Card section 3: min(Σu, Kish(u)) / max(1, 1 + (m̄ − 1)·ρ), m̄ = Σm²/Σm of the per-session-day uniqueness mass."""
    if not len(u):
        return 0.0
    m = pd.Series(u).groupby(rows["session_day"].to_numpy()).sum().to_numpy(float)
    mbar = float((m ** 2).sum() / m.sum()) if m.sum() > 0 else 1.0
    return float(min(float(u.sum()), O.kish_n_eff(u)) / max(1.0, 1.0 + (mbar - 1.0) * rho))


def year_start(y: int) -> pd.Timestamp:
    return pd.Timestamp(f"{y}-01-01", tz="UTC")


def train_mask(rows: pd.DataFrame, year: int, embargo_days: int) -> np.ndarray:
    """Training rows of test year `year`: decided from LEARN_FROM to the end of year − 1, and purged: horizon end
    before the year's first decision minus the embargo (card section 4)."""
    dec = utc_index(rows["decision_utc"])
    end = utc_index(rows["horizon_end_utc"])
    test = np.asarray(dec.year == year)
    first = dec[test].min() if test.any() else year_start(year)
    return np.asarray((dec >= LEARN_FROM) & (dec < year_start(year))
                      & (end < first - pd.Timedelta(days=int(embargo_days))))


def fit(train: pd.DataFrame, order: Sequence[str], cfg: SelfRetrainV4Settings, tf: str) -> O.OffsetModel:
    """The fixed model on one training set: fit_offset on r2 gross, uniqueness weights scaled to Σw = n_eff."""
    if not len(train):
        raise ValueError("sr-v4 fit: no training rows")
    u = uniqueness(train)
    ne = n_eff(train, u, rho=cfg.rho_u_day[tf])
    deff = max(1.0, O.kish_n_eff(u) / ne) if ne > 0 else 1.0
    return O.fit_offset(design(train, order), train[GROSS].to_numpy(float), u, lam0=cfg.lambda_rows,
                        design_effect=deff)


def _fold(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings, year: int,
          dc: DecisionCost) -> tuple[O.OffsetModel, pd.DataFrame]:
    m = train_mask(rows, year, cfg.embargo_days[arm])
    train = rows[m]
    model = fit(train, order, cfg, NATIVE_TF[arm])
    test = rows[np.asarray(utc_index(rows["decision_utc"]).year == year)]
    g = model.predict_gross(design(test, order))
    c = cost_x(test, night_share=night_share_of(train, dc), dc=dc, k=row_k(test))
    out = pd.DataFrame({"candidate_id": test["candidate_id"].to_numpy(), "year": year,
                        "session_day": test["session_day"].to_numpy(), "side": test["side"].to_numpy(float),
                        "g_hat": g, "cost_x": c, "keep": O.keep_rule(g, c),
                        "gross": test[GROSS].to_numpy(float), "net": test[NET].to_numpy(float),
                        "spread_r": (test["spread_dec_usd"] / test["stop_dist"]).to_numpy(float)})
    return model, out


@dataclass
class WalkForward:
    models: dict[int, O.OffsetModel] = field(default_factory=dict)
    oof: pd.DataFrame = field(default_factory=pd.DataFrame)


def walk_forward(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings,
                 dc: DecisionCost | None = None) -> WalkForward:
    """The OOF years' fits and scores; the same c and columns in every fold."""
    dc = dc or DecisionCost()
    wf = WalkForward()
    parts = []
    for y in cfg.oof_years:
        wf.models[y], part = _fold(rows, arm, order, cfg, y, dc)
        parts.append(part)
    wf.oof = pd.concat(parts, ignore_index=True)
    return wf


# ---------------------------------------------------------------------------------------------- the served v0
@dataclass
class V0:
    offset: O.OffsetModel
    served: sr.LogitModel
    night_share: float
    n_train: int
    n_eff: float


def export(m: O.OffsetModel) -> sr.LogitModel:
    """The fit as a LogitModel on the 40 frozen INPUTS (shadow_scoring loads it unchanged): its own impute, centre,
    scale and coefficients on its columns, 0 elsewhere; tau SERVE_TAU, so the sr-v2 rule keeps nothing (fail closed).
    `sr_v3_serve.gross_row` on it is ĝ; `score_row` is σ(ĝ)."""
    pos = {c: i for i, c in enumerate(m.features)}
    med, mu, sd, coef = [], [], [], []
    for c in sr.INPUTS:
        j = pos.get(c)
        med.append(float(m.impute[j]) if j is not None else 0.0)
        mu.append(float(m.center[j]) if j is not None else 0.0)
        sd.append(float(m.scale[j]) if j is not None else 1.0)
        coef.append(float(m.coef[j]) if j is not None else 0.0)
    if set(m.features) - set(sr.INPUTS):
        raise ValueError(f"sr-v4 export: columns {sorted(set(m.features) - set(sr.INPUTS))} are not served inputs")
    return sr.LogitModel(inputs=sr.INPUTS, medians=tuple(med), means=tuple(mu), scales=tuple(sd), coef=tuple(coef),
                         intercept=float(m.intercept), tau=SERVE_TAU)


def gross_from_score(p: float) -> float:
    """ĝ back from a logged score σ(ĝ) (exploration_model_scores.score of an sr-v4 model)."""
    return float(math.log(p / (1.0 - p)))


def fit_v0(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings,
           dc: DecisionCost | None = None) -> V0:
    """v0: refitted on all of 2010-17 with the same c, λ and scaler rule (card section 4)."""
    dc = dc or DecisionCost()
    train = rows[np.asarray(utc_index(rows["horizon_end_utc"]) < SEAL)]
    m = fit(train, order, cfg, NATIVE_TF[arm])
    return V0(offset=m, served=export(m), night_share=night_share_of(train, dc), n_train=len(train),
              n_eff=n_eff(train, uniqueness(train), rho=cfg.rho_u_day[NATIVE_TF[arm]]))


def v0_sha(served: sr.LogitModel, manifest: Mapping[str, Any], cost_version: str) -> str:
    """The v0 sha over body, training manifest and cost version (card sections 6-7)."""
    body = json.dumps({"body": served.model_dump(mode="json"), "manifest": dict(manifest), "cost": cost_version},
                      sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


# ---------------------------------------------------------------------------------------------- leak suite
def truncation_invariance(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings,
                          dc: DecisionCost | None = None) -> dict[int, bool]:
    """Per OOF year: perturbing every label decided or resolved at or after the fold start leaves that fold's ĝ and
    cost(x) bit for bit unchanged."""
    dc = dc or DecisionCost()
    rng = np.random.default_rng(cfg.seed)
    out = {}
    for y in cfg.oof_years:
        start = year_start(y)
        hit = np.asarray((utc_index(rows["decision_utc"]) >= start) | (utc_index(rows["horizon_end_utc"]) >= start))
        poked = rows.copy()
        poked.loc[hit, GROSS] = rng.normal(0, 5, int(hit.sum()))
        poked.loc[hit, NET] = rng.normal(0, 5, int(hit.sum()))
        poked.loc[hit, "label_exit_utc"] = poked.loc[hit, "horizon_end_utc"]
        _, a = _fold(rows, arm, order, cfg, y, dc)
        _, b = _fold(poked, arm, order, cfg, y, dc)
        out[y] = bool(np.array_equal(a["g_hat"].to_numpy(), b["g_hat"].to_numpy())
                      and np.array_equal(a["cost_x"].to_numpy(), b["cost_x"].to_numpy()))
    return out


def canary(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings,
           dc: DecisionCost | None = None) -> dict[str, Any]:
    """+CANARY_R x side planted in gross (an oracle the model sees: side is in every arm's order). The ridge is linear
    in its label, so the OOF shift mean((ĝ_canary − ĝ) x side) is the planted signal after shrinkage; recovered when
    it is at least half of CANARY_R."""
    base = walk_forward(rows, arm, order, cfg, dc).oof
    planted = rows.assign(**{GROSS: rows[GROSS] + CANARY_R * rows["side"].astype(float)})
    got = walk_forward(planted, arm, order, cfg, dc).oof
    rec = float(((got["g_hat"] - base["g_hat"]) * base["side"]).mean())
    return {"recovered": rec, "pass": bool(rec >= 0.5 * CANARY_R)}


def auc(y: np.ndarray, score: np.ndarray) -> float:
    """Mann-Whitney AUC of `score` for y = 1 (ties at half)."""
    r = pd.Series(score).rank().to_numpy(float)
    n1 = int(y.sum())
    n0 = len(y) - n1
    if n1 == 0 or n0 == 0:
        return math.nan
    return float((r[y.astype(bool)].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def shuffle_auc(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings,
                dc: DecisionCost | None = None) -> dict[str, Any]:
    """Labels permuted in session-day blocks (seed cfg.seed): the OOF AUC of ĝ for gross > 0 lies inside
    0.5 ± SHUFFLE_SE x its null SE, sqrt((n1 + n0 + 1) / (12 n1 n0))."""
    s = rows.sort_values(["decision_utc", "candidate_id"], kind="stable").reset_index(drop=True)
    days = s["session_day"].to_numpy()
    blocks = [np.flatnonzero(days == d) for d in pd.unique(days)]
    perm = np.random.default_rng(cfg.seed).permutation(len(blocks))
    idx = np.concatenate([blocks[i] for i in perm])
    shuffled = s.assign(**{GROSS: s[GROSS].to_numpy()[idx], NET: s[NET].to_numpy()[idx]})
    oof = walk_forward(shuffled, arm, order, cfg, dc).oof
    y = (oof["gross"].to_numpy(float) > 0).astype(int)
    a = auc(y, oof["g_hat"].to_numpy(float))
    n1, n0 = int(y.sum()), int(len(y) - y.sum())
    se = math.sqrt((n1 + n0 + 1) / (12.0 * n1 * n0)) if n1 and n0 else math.inf
    return {"auc": a, "se": se, "pass": bool(math.isfinite(a) and abs(a - 0.5) <= SHUFFLE_SE * se)}


def leak_suite(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings,
               dc: DecisionCost | None = None) -> dict[str, Any]:
    """Stage 0 legs run here (0 K, before the read); every one must pass."""
    trunc = truncation_invariance(rows, arm, order, cfg, dc)
    out: dict[str, Any] = {"truncation": {str(k): v for k, v in trunc.items()}, "canary": canary(rows, arm, order, cfg, dc),
           "shuffle": shuffle_auc(rows, arm, order, cfg, dc)}
    out["pass"] = bool(all(trunc.values()) and out["canary"]["pass"] and out["shuffle"]["pass"])
    return out


# ---------------------------------------------------------------------------------------------- the history read
def history_verdict(oof: pd.DataFrame, cfg: SelfRetrainV4Settings, *, live_cost_r: float | None,
                    boot: int | None = None) -> dict[str, Any]:
    """Card section 5 on OOF 2014-17 (a seen screen, never evidence). HARMFUL: Δ = mean((keep − 1)·net) has a
    one-sided 95 % upper bound < 0 at the history costs OR, rev 4 M1 (HARMFUL_COSTS), at the arm's live median
    cost(x) in R, net_live = gross − `live_cost_r` with the same keep (not served; a missing live cost refuses). ABSTAIN: < 100 kept rows or < 30 kept days. SCREEN-POSITIVE: S >=
    min_edge_r with lower bound > 0, kept mean net > 0, gross skill >= 0, S >= 0 at 2x cost with the keep fixed;
    recorded UNTESTABLE (confirm) under the 2026-11-29 amendment, never read. NULL otherwise. Day-block bootstrap
    (cfg.boot draws, mean block cfg.mean_block_days, seed cfg.seed)."""
    if live_cost_r is None or not math.isfinite(float(live_cost_r)) or live_cost_r < 0:
        raise ValueError("history_verdict: rev 4 HARMFUL needs the arm's live median cost(x) in R (HARMFUL_COSTS)")
    b = cfg.boot if boot is None else int(boot)
    net, gross = oof["net"].to_numpy(float), oof["gross"].to_numpy(float)
    keep, day = oof["keep"].to_numpy(bool), oof["session_day"].to_numpy()
    rd = O.read(net, gross, keep, day, cost_x=oof["cost_x"].to_numpy(float), boot=b, seed=cfg.seed,
                mean_block=cfg.mean_block_days)
    neg_delta, neg_lo = O.paired_delta(net, np.ones(len(net), bool), keep, day, boot=b, seed=cfg.seed,
                                       mean_block=cfg.mean_block_days)
    delta, delta_ub = -neg_delta, -neg_lo
    net_live = gross - float(live_cost_r)
    neg_live, neg_live_lo = O.paired_delta(net_live, np.ones(len(net), bool), keep, day, boot=b, seed=cfg.seed,
                                           mean_block=cfg.mean_block_days)
    delta_live, delta_live_ub = -neg_live, -neg_live_lo
    legs = {"s_min": rd.s >= cfg.min_edge_r, "s_lower_bound": rd.s_lo is not None and rd.s_lo > 0,
            "kept_mean": rd.kept_mean is not None and rd.kept_mean > 0,
            "gross_skill": rd.decomposition.gross_skill >= 0, "cost_stress": rd.s_stress >= 0}
    if delta_ub < 0 or delta_live_ub < 0:
        verdict = "HARMFUL"
    elif rd.abstain:
        verdict = "ABSTAIN"
    elif all(legs.values()):
        verdict = "SCREEN-POSITIVE"
    else:
        verdict = "NULL"
    confirm = f"UNTESTABLE (confirm): {AMENDMENT}; v0 sha recorded, no read, no K" if verdict == "SCREEN-POSITIVE" \
        else "not entered (only SCREEN-POSITIVE may enter, section 7 R7)"
    return {"verdict": verdict, "served": verdict != "HARMFUL", "confirm": confirm, "legs": legs,
            "delta": delta, "delta_ub": delta_ub, "live_cost_r": float(live_cost_r), "delta_live": delta_live,
            "delta_live_ub": delta_live_ub, "read": rd.model_dump(mode="json")}


def describe(oof: pd.DataFrame) -> dict[str, Any]:
    """Descriptive per OOF year (never a selector): n, keep share, S, AUC and IC of ĝ, calibration-in-the-large
    (mean clipped gross − mean ĝ) and slope (OLS of clipped gross on ĝ), Spread_R (rev 4 M1); and ĝ deciles x mean
    net R."""
    out: dict[str, Any] = {"years": {}}
    for y, g in oof.groupby("year"):
        gross, gh = O.clip_r(g["gross"].to_numpy(float)), g["g_hat"].to_numpy(float)
        var = float(np.var(gh))
        out["years"][str(y)] = {
            "n": len(g), "keep_share": float(g["keep"].mean()),
            "s": O.s_statistic(O.clip_r(g["net"].to_numpy(float)), g["keep"].to_numpy(float)),
            "auc": auc((gross > 0).astype(int), gh), "ic": float(pd.Series(gh).corr(pd.Series(gross), "spearman")),
            "cal_in_large": float(gross.mean() - gh.mean()),
            "slope": float(np.cov(gh, gross, bias=True)[0, 1] / var) if var > 0 else None,
            "spread_r": float(g["spread_r"].mean()) if "spread_r" in g else None}
    dec = pd.qcut(oof["g_hat"].rank(method="first"), 10, labels=False)
    out["deciles_net"] = [float(x) for x in pd.Series(O.clip_r(oof["net"].to_numpy(float))).groupby(dec.to_numpy())
                          .mean()]
    return out


def fit_arm(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings, *,
            k_row: Mapping[str, Any] | None, live_cost_r: float | None, dc: DecisionCost | None = None,
            boot: int | None = None) -> dict[str, Any]:
    """One arm end to end, in the card's order: K booked (`k_row`), the seal, the leak suite (LeakSuiteFailed before
    any OOF statistic), the walk-forward and its history read, v0 and its 2017 keep share (the breaker baseline), the
    half-split coefficient signs. Returns the report record and the v0 (under "v0")."""
    if not k_row:
        raise KNotBooked(f"sr-v4 {arm}: no booked registry trial row: refused")
    dc = dc or DecisionCost()
    assert_learn(rows)
    check_vol_k(rows, arm)
    leak = leak_suite(rows, arm, order, cfg, dc)
    if not leak["pass"]:
        raise LeakSuiteFailed(f"sr-v4 {arm}: leak suite failed {leak}: no OOF statistic computed")
    wf = walk_forward(rows, arm, order, cfg, dc)
    verdict = history_verdict(wf.oof, cfg, live_cost_r=live_cost_r, boot=boot)
    v0 = fit_v0(rows, arm, order, cfg, dc)
    y17 = rows[np.asarray(utc_index(rows["decision_utc"]).year == 2017)]
    keep17 = float(O.keep_rule(v0.offset.predict_gross(design(y17, order)),
                               cost_x(y17, night_share=v0.night_share, dc=dc, k=row_k(y17))).mean()) \
        if len(y17) else None
    dec = utc_index(rows["decision_utc"])
    halves = {}
    for name, m in (("2010-13", dec < year_start(2014)), ("2014-17", dec >= year_start(2014))):
        part = rows[np.asarray(m)]
        halves[name] = dict(zip(order, fit(part, order, cfg, NATIVE_TF[arm]).coef, strict=True)) if len(part) else {}
    signs = {c: bool(np.sign(halves["2010-13"].get(c, 0.0)) == np.sign(halves["2014-17"].get(c, 0.0)))
             for c in order}
    return {"arm": arm, "tf": NATIVE_TF[arm], "order": list(order), "c": CARD.capacity[arm], "k_row": dict(k_row),
            "n_rows": len(rows), "n_eff_v0": v0.n_eff, "leak_suite": leak, "verdict": verdict,
            "describe": describe(wf.oof), "keep_share_2017_v0": keep17, "half_split_signs_agree": signs,
            "coefficients_v0": dict(zip(order, v0.offset.coef, strict=True)), "intercept_v0": v0.offset.intercept,
            "night_share_v0": v0.night_share, "v0": v0, "oof": wf.oof}


# ---------------------------------------------------------------------------------------------- Phase A
def serving_feature_version() -> str:
    """The feature version the engine stamps on every candidate's vector (`feature_snapshots.decision_features` over
    `pipeline.DEFAULT_FEATURE_NAMES`). The history rows carry the version of their subset
    (`history_rows.DECISION_FEATURES`), whose sr-v2 columns the data lane's code oracle holds bit-equal to the engine's
    on >= 2,000 decisions per timeframe; the scorer skips any vector whose version a model did not record, so a v0 is
    registered under the engine's version, with the rows' version kept in its record."""
    from goldbot.features.registry import feature_version
    from goldbot.research.pipeline import DEFAULT_FEATURE_NAMES
    return feature_version(list(DEFAULT_FEATURE_NAMES))


def register_v0(db: Database, *, broker: str, arm: str, v0: V0, sha: str, feature_version: str, verdict: str,
                parity_pass: bool, activation: pd.Timestamp, detail: Mapping[str, Any]) -> str:
    """Phase A (card section 6): the v0 of a non-HARMFUL arm whose parity passes at `broker`, as a SHADOW sr-v4 row
    of `self_retrain_models`. engine/shadow_scoring scores every candidate of the arm with it (SCORED_SPECS); sr-v4
    is not in GATE_SPECS, so it gates nothing. Data cutoff = SEAL (learn end); scores are all forward."""
    if verdict == "HARMFUL":
        raise NotServed(f"sr-v4 {arm}: HARMFUL at the history read: not served (card section 5)")
    if not parity_pass:
        raise NotServed(f"sr-v4 {arm}: parity fails at {broker}: not served there")
    text = v0.served.model_dump_json()
    version = f"{PHASE_A_RUN}-{broker}-{arm}-{sha[:12]}"
    oos = {"spec": SPEC_VERSION, "phase": "A-shadow", "verdict": verdict, "v0_sha": sha, "prereg": PREREG,
           **dict(detail)}
    with db.write() as conn:
        conn.execute(
            "INSERT INTO self_retrain_models (model_version, run_id, broker, arm_id, spec_version, status, "
            "status_reason, gate_pass, cutoff_ns, activation_ns, n_train, n_features, n_weights, model, oos, "
            "recorded_ns, status_ns, model_sha256, feature_versions) "
            "VALUES (?, ?, ?, ?, ?, 'shadow', ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (version, PHASE_A_RUN, broker, arm, SPEC_VERSION, f"sr-v4 Phase A shadow ({verdict})", int(SEAL.value),
             int(activation.value), int(v0.n_train), len(sr.INPUTS), v0.served.n_weights, text,
             json.dumps(oos, default=str), now_ns(), now_ns(), sr.model_sha256(text), json.dumps([feature_version])))
    return version


__all__ = ["AMENDMENT", "ARMS", "CANARY_R", "DecisionCost", "KNotBooked", "LeakSuiteFailed", "LearnWindowBreach",
           "NATIVE_TF", "NotServed", "PRE_REV4_COST_MODELS", "RowsRefused", "ParityRefused", "PREREG", "REGISTRY_FAMILY", "SEAL", "SERVE_TAU", "SPEC_VERSION",
           "V0", "WalkForward", "assert_learn", "check_cost_model", "check_rows_provenance", "check_vol_k", "cost_x", "decision_quotes", "describe", "drop_tiered", "export",
           "final_order", "fit", "fit_arm", "fit_v0", "full_hold_nights", "gross_from_score", "history_verdict",
           "leak_suite", "live_median_cost_r", "n_eff", "night_share_of", "register_v0", "require_k_booked", "row_k", "shuffle_auc", "train_mask",
           "truncation_invariance", "uniqueness", "v0_sha", "walk_forward"]
