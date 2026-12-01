"""sr-v4: per-arm entry filters trained on history replay, served on demo (H-108). The signed card is
docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md (rev 4, rev 5 for the history spread term), amended by
docs/research/prereg-amendment-2026-11-29-sr-v4-confirm-untestable.md, with the quant's rulings on PR #555
(comment 7255152608). The frozen constants are the settings block `research.self_retrain_v4`
(`config.SelfRetrainV4Settings`, card section 10); the driver is scripts/research/sr_v4_train.py.

What the card fixes and where it lives here:
- **K first** (section 9, C5: "every sr-v4 per-arm fit is a registry trial"): `require_k_booked` refuses a fit unless
  a registry trial row with config {"spec": "sr-v4", "arm": <arm>} is named for every arm fitted. The evaluator books
  them on the brain; this module never writes the registry.
- **Learn only** (section 2): "any row with decision or horizon end at or after 2018-01-01 raises, and so does any row
  before 2010-01-01" (`assert_learn`, a raise, never a bare statement that `python -O` strips). Confirm and the
  holdout stay sealed; the amendment records any SCREEN-POSITIVE arm "UNTESTABLE (confirm)", so nothing here reads
  2018 onward.
- **Rows** come from `history_rows.load_history_rows`, the pinned build only (`check_rows_provenance`: the rows sha
  the fit pins, the cost model exactly `hr-r2-vm-v2`, the parity report's feature version, replay r2; quant M2 on
  #542 and ruling 8 on #555). Rev 4 (H1): "History barriers of `stop_usd` arms are volatility-matched: k(t) =
  L_tf(t) / L_REF[tf] ... stop = stop_usd·k, target = target_r·stop. The slippage prior and the commission are
  multiplied by k. The swap stays dated on the decision price." Ruling (2) on #542 (rev 6): k is computed for every
  arm; a structural stop (RBR15's box ± ATR) is not multiplied, every dollar quantity is (costs, the spread term, the
  stop band). Every row carries its k (`vol_k`); an arm whose rows are all k = 1 is the literal-$ sensitivity
  ("reported and never selected"), refused (`check_vol_k`). Z1P is dropped at 0 K (ruling (1), K 8). Tier: rows
  touching an r11 C/F/P session
  month over their lookback, decision or horizon are dropped and counted (`drop_tiered`).
- **Columns** (section 3): the label-blind core-12 order after parity removals, cut to the frozen c
  (`final_order` = `history_rows.arm_order`, cross-checked against the report's own record). Directional columns are
  multiplied by side (`self_retrain.design`).
- **Model**: "ĝ(x) = a + βᵀz, closed-form ridge in float64, as `objective.fit_offset`", uniqueness weights normalised
  so that Σw = n_eff, λ = 540 effective rows, intercept unpenalised, median imputation and a frozen scaler from the
  training fold. "No grid, no tuning, no GBT, no selector."
- **Keep iff ĝ(x) − cost(x) > 0** (`objective.keep_rule`). No fitted threshold and no calibration map (Q4: "none may
  be added"). cost(x) is decision-time only: "spread + commission + slippage at ub95 + expected swap over the arm's
  hold. It never carries a realised leg". History (`history_cost_x`): slippage ub95 = the r2 prior·k, commission·k,
  and rev 5's spread term k·s_REF[tf]·spread_dec/S60. Live (`live_cost_x`): k = 1, the quoted spread and
  max(0.15, the measured per-leg ub95) (ruling 1). A quote older than STALE_QUOTE at the decision is refused.
- **Validation** (section 4): expanding yearly folds, OOF 2014-17, purged and embargoed (`train_mask`), and the leak
  suite that must pass before any OOF statistic (`leak_suite`). The binding leak checks are the exact ones, for every
  arm: label truncation invariance here (bit-identical per fold) and, in history_rows, feature truncation at 1m-1w, the
  availability raise and the 2,000-decision oracle. Corroborating controls (quant rulings (a), (b) on #555): the
  +0.05 R oracle canary, the day-block shuffle, a planted leak at the arm's detectable size max(0.52, 0.5 + 1.5·MDE)
  that the shuffle must catch (the card's 0.52 reported, detectable or not), the +1-bar harness control (the scores
  move, the frames postdate the decision) and the one-sided −1-bar check (no AUC gain beyond 4·SE).
- **History read** (section 5, `history_verdict`) on net_eq (rev 5: the label's paid spread swapped for the spread
  term; the native net is reported only): HARMFUL / ABSTAIN / SCREEN-POSITIVE / NULL, a seen screen, never evidence.
  Rev 4 M1 with ruling 6: Δ also at the arm's live median cost(x) in R with the LIVE keep 1[ĝ − c_live > 0]; HARMFUL
  if either one-sided 95 % upper bound is < 0.
- **Phase A** (section 6): v0 per non-HARMFUL arm, refitted on all of 2010-17 with the same c, exported as a
  `self_retrain.LogitModel` on the 40 frozen INPUTS (coefficient 0 off its columns), so engine/shadow_scoring scores
  it unchanged and `sr_v3_serve.gross_row` gives ĝ. Its tau is SERVE_TAU = 2.0, above any sigmoid, so under the
  sr-v2 rule (score >= tau) it keeps nothing; and `shadow_scoring.may_gate` refuses sr-v4 until Phase B. Registration
  needs the code oracle's record for these rows and the engine's feature version (ruling 7).

Market-derived outputs (fits, OOF scores, reports) stay local (ADR 0048).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
from pydantic import Field

from goldbot.base import FrozenRecord
from goldbot.config import SelfRetrainV4Settings
from goldbot.data import holdout_guard
from goldbot.data.daily import session_date
from goldbot.data.store import asof_join
from goldbot.data.timeutil import epoch_ns, utc_index
from goldbot.db.connection import Database, now_ns
from goldbot.labels.triple_barrier import rollover_nights
from goldbot.research import history_rows as HR
from goldbot.research import objective as O
from goldbot.research import self_retrain as sr
from goldbot.research.feature_snapshots import ENGINE_MINUTES
from goldbot.research.registry import is_trial

log = logging.getLogger(__name__)

SPEC_VERSION = "sr-v4"
PREREG = "docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md"
AMENDMENT = "docs/research/prereg-amendment-2026-11-29-sr-v4-confirm-untestable.md"
REGISTRY_FAMILY = "self_retrain_v4_filter"
CARD = SelfRetrainV4Settings()
# card section 1: the 9 arms at their native timeframes (RB1H dropped, Q2; F1A dropped, rev 3)
NATIVE_TF: dict[str, str] = {"Z2P": "1m", "Z9D": "5m", "Z10D": "5m", "Z5P": "5m", "Z3D": "5m",
                             "S1B": "5m", "S1A": "5m", "RBR15": "15m"}
ARMS: tuple[str, ...] = tuple(CARD.capacity)
LEARN_FROM = HR.LEARN_FROM
SEAL = HR.SEAL
# ruling 8 on #555: the rows' cost model, the token before ":" compared EXACTLY (a prefix would refuse a rev-4 name
# that extends an old one forever, and admit an old one under a new suffix)
ALLOWED_COST_MODELS = frozenset({"hr-r2-vm-v2"})
K_COL = "vol_k"                                    # the row's volatility-match factor k(t) (rev 4 VOL_MATCH)
# ruling (2) on #542: k is computed for every arm; these arms' structural stop is not multiplied (their costs, spread
# term and stop band are)
STRUCTURAL_STOP_ARMS = frozenset(CARD.vol_match_structural_stop_arms)
GROSS, NET = "label_mid_r", "label_sim_r"          # r2 gross at mid (the fit's label), r2 native net (report only)
BAD_TIERS = frozenset({"C", "F", "P"})
CANARY_R = 0.05                                    # section 4: "an oracle canary of +0.05 R in gross is recovered"
SHUFFLE_SE = 4.0                                   # "OOF AUC inside 0.5 ± 4·SE"
PLANTED_LEAK_AUC = 0.52                            # section 4: "a planted 0.52-AUC leak ... fail"
SHIFT_SAMPLE = 4000                                # rows per arm the ±1-bar shift leg rebuilds features for
STALE_QUOTE = pd.Timedelta(minutes=5)              # ruling 1: a decision's quote is at most 5 min old, else refused
# ruling 8: --live-costs comes from the decision-time columns of live candidates in this pre-declared window
LIVE_COST_WINDOW: tuple[str, str] = ("2026-10-01", "2026-11-06")
# the per-leg slippage ub95 of the row's broker cell as of its decision (ruling 1; sr_v4_live.LiveSlip.per_leg): known
# at the decision, so a decision-time column
SLIP_COL = "slip_ub95_usd"
LIVE_COST_COLUMNS = frozenset({"side", "stop_dist", "spread_dec_usd", "price_dec", "dtb3_pct", "max_hold_s",
                               "decision_utc", SLIP_COL})
SERVE_TAU = 2.0                                    # above any σ(ĝ), even a saturated 1.0: keeps nothing (safety LOW)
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
    """Rows that are not the pinned build (sha, cost model, feature version, replay version, k, spread columns)."""


class NotServed(ValueError):
    """A HARMFUL arm, one whose parity fails at the broker or one without its oracle record is never registered."""


class CapacityExceeded(ValueError):
    """Erratum 1: c is above the floored Riley count on the realised smallest-fold training design."""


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


def _session_month(ts: pd.DatetimeIndex) -> pd.PeriodIndex:
    """The r11 tier month of an instant: the month of its 21:00-UTC session (`daily.session_date`, as
    feature_store's tiers), not of its UTC date (code review LOW 3 on #555)."""
    return pd.PeriodIndex(session_date(ts), freq="M")


def drop_tiered(rows: pd.DataFrame, tiers: Mapping[str, str]) -> tuple[pd.DataFrame, dict[str, int]]:
    """Rows without any r11 C/F/P session month (card section 2: "decision month, horizon or lookback"; the lookback
    is the engine memory, ENGINE_MINUTES; the last instant held is horizon end − 1 ns). `tiers` maps "YYYY-MM" to the
    source's tier; an ungraded month is kept and counted."""
    if not len(rows):
        return rows, {"rows": 0, "dropped": 0, "kept": 0, "ungraded_rows": 0}
    dec = utc_index(rows["decision_utc"])
    a = _session_month(dec - pd.Timedelta(minutes=ENGINE_MINUTES))
    b = _session_month(utc_index(rows["horizon_end_utc"]) - pd.Timedelta(1, "ns"))
    lo, hi = int(min(a.min().ordinal, b.min().ordinal)), int(max(a.max().ordinal, b.max().ordinal))
    months = [str(pd.Period(ordinal=o, freq="M")) for o in range(lo, hi + 1)]
    bad = np.concatenate([[0], np.cumsum([tiers.get(m) in BAD_TIERS for m in months])])
    none = np.concatenate([[0], np.cumsum([m not in tiers for m in months])])
    ia = np.asarray([x.ordinal for x in a]) - lo
    ib = np.asarray([x.ordinal for x in b]) - lo + 1
    drop = (bad[ib] - bad[ia]) > 0
    kept = rows[~drop].reset_index(drop=True)
    return kept, {"rows": len(rows), "dropped": int(drop.sum()), "kept": len(kept),
                  "ungraded_rows": int(((none[ib] - none[ia]) > 0)[~drop].sum())}


def design(rows: pd.DataFrame, order: Sequence[str]) -> pd.DataFrame:
    """The arm's inputs: self_retrain.design (directional columns signed, side) cut to its served order; a column
    outside the sr-v2 features (the leak suite's planted column) is taken from the rows as it is."""
    X = sr.design(rows)
    for c in order:
        if c not in X.columns:
            X[c] = rows[c].to_numpy(dtype=float)
    return X[list(order)]


# ---------------------------------------------------------------------------------------------- the rows' build
class DecisionCost(FrozenRecord):
    """The r2 cost priors of the history rows (history_rows.HistoryCosts), used at decision time: per-leg slippage
    prior (never a credit), round-trip commission, the swap markups on DTB3, the rollover clock, and rev 5's s_REF[tf]
    (the broker median quoted spread 2026-10-01..11-06, frozen with its input sha, from the rows manifest)."""
    prior_usd: float = 0.15
    commission_rt_per_oz: float = 0.08
    markup_long_pct: float = 0.74
    markup_short_pct: float = 0.74
    server_tz: str = "NY+7"
    triple_weekday: int = 2
    s_ref: dict[str, float] = Field(default_factory=dict)
    s_ref_sha256: str | None = None
    l_ref: dict[str, float] = Field(default_factory=dict)        # rev 4 L_REF[tf]: k's reference, pinned like s_REF
    l_ref_sha256: str | None = None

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

    @classmethod
    def from_manifest(cls, meta: Mapping[str, Any]) -> DecisionCost:
        """The priors checked against the manifest, with its s_REF (rev 5) and L_REF (rev 4; quant field contract on
        #555): every native tf a positive value, each table with its input sha. A manifest without them is not the
        rev-4/5 build (RowsRefused)."""
        need = set(NATIVE_TF.values())
        refs = {}
        for name in ("s_ref", "l_ref"):
            table = {str(k): float(v) for k, v in (meta.get(name) or {}).items()}
            if not meta.get(f"{name}_sha256") or not need <= set(table) \
                    or not all(math.isfinite(v) and v > 0 for v in table.values()):
                raise RowsRefused(f"rows manifest without {name} for {sorted(need)} and {name}_sha256 (card rev 4/5)")
            refs[name] = table
        dc = cls(s_ref=refs["s_ref"], s_ref_sha256=str(meta["s_ref_sha256"]), l_ref=refs["l_ref"],
                 l_ref_sha256=str(meta["l_ref_sha256"]))
        dc.check_manifest(meta)
        return dc


PRIOR_FIELDS: tuple[str, ...] = ("prior_usd", "commission_rt_per_oz", "markup_long_pct", "markup_short_pct",
                                 "server_tz", "triple_weekday")


def cost_priors(dc: DecisionCost) -> dict[str, Any]:
    """The base priors `live_cost_x` prices with (k = 1 and the quoted spread: s_REF and L_REF play no part live),
    floats as `float.hex` so two records compare bit for bit. The fit writes them to its manifest (`cost_priors`)."""
    return {f: (float(v).hex() if isinstance(v, float) else v) for f in PRIOR_FIELDS for v in (getattr(dc, f),)}


def cost_priors_sha256(dc: DecisionCost) -> str:
    """Quant N1: the fingerprint of `cost_priors(dc)`. register-serving stores the fit's in sr_v4_serving_params and
    the gate refuses `stale:cost_model` unless the DecisionCost it prices with has the same one (a changed default
    in code never silently reprices a fitted v0)."""
    return hashlib.sha256(json.dumps(cost_priors(dc), sort_keys=True).encode()).hexdigest()


def check_cost_model(version: str) -> None:
    """The rows' cost model token (before ":") must be exactly one of ALLOWED_COST_MODELS (ruling 8 on #555)."""
    token = str(version).split(":", 1)[0]
    if token not in ALLOWED_COST_MODELS:
        raise RowsRefused(f"cost_model_version {version!r} is not the card rev 4/5 build {sorted(ALLOWED_COST_MODELS)} "
                          "(volatility-matched barriers, priors and spread term)")


def check_rows_provenance(meta: Mapping[str, Any], file_sha256: str, report: Mapping[str, Any], *,
                          expected_sha: str | None) -> None:
    """Quant M2 on #542, independent of the manifest beside the file: the rows file's sha256 equals the sha the fit
    pins (`expected_sha`) and the manifest's; the parity report's feature version is the rows'; replay r2; the cost
    model."""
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
    """Rev 4 with ruling (2) on #542 (k is computed for every arm, RBR15 included): an arm whose rows all carry k = 1
    is the literal-$ sensitivity (SENSITIVITY: "reported, never selected") or a build from before k reached every arm,
    refused for the fit. Every row's version is the allowed one, and every row carries rev 5's spread columns."""
    k = row_k(rows)
    for v in pd.unique(rows["cost_model_version"].astype(str)):
        check_cost_model(str(v))
    missing = {"spread_paid_usd", "spread_s60_usd"} - set(rows.columns)
    if missing:
        raise RowsRefused(f"rows without {sorted(missing)}: not a card rev 5 build")
    if len(k) and np.all(k == 1.0):
        raise RowsRefused(f"{arm}: every row has k = 1: the literal-$ sensitivity is never selected (rev 4)")


# ---------------------------------------------------------------------------------------------- cost(x)
def full_hold_nights(rows: pd.DataFrame, dc: DecisionCost) -> np.ndarray:
    """Rollover nights over [decision, decision + max_hold_s]: known at decision."""
    d = utc_index(rows["decision_utc"])
    end = d + pd.to_timedelta(rows["max_hold_s"].to_numpy(dtype=float), unit="s")
    return rollover_nights(d, end, dc.server_tz, dc.triple_weekday).astype(float)


def night_share_of(train: pd.DataFrame, dc: DecisionCost) -> float:
    """Training rows' nights held / full-hold nights (decision_cost.priors' rule; 1.0 with no full-hold night). Live
    and forward uses take v0's history night_share, never live exits (ruling 1)."""
    if not len(train):
        return 1.0
    held = rollover_nights(utc_index(train["decision_utc"]), utc_index(train["label_exit_utc"]), dc.server_tz,
                           dc.triple_weekday).astype(float).sum()
    full = float(full_hold_nights(train, dc).sum())
    return float(held / full) if full > 0 else 1.0


def cost_x(rows: pd.DataFrame, *, night_share: float, dc: DecisionCost | None = None,
           k: np.ndarray | float = 1.0, slip_leg_usd: np.ndarray | float | None = None,
           spread_usd: np.ndarray | None = None) -> np.ndarray:
    """cost(x) in R from decision-time columns only: (spread + k x (2 x the per-leg slippage ub95 + the round-trip
    commission) + full-hold nights x night_share x the swap PAID per night at the decision price `price_dec` and the
    dated DTB3 `dtb3_pct`) / stop_dist. The spread is `spread_usd` when given (history: `spread_term_usd`), else the
    quoted `spread_dec_usd`; the per-leg slippage is `slip_leg_usd` when given, else the r2 prior. `stop_dist` is the
    row's own (history: already volatility-matched). A received swap is never credited. Any missing or non-finite
    input raises. Callers: `history_cost_x` and `live_cost_x`."""
    dc = dc or DecisionCost()
    n = len(rows)
    kk = np.broadcast_to(np.asarray(k, dtype=float), (n,))
    slip = np.broadcast_to(np.asarray(dc.prior_usd if slip_leg_usd is None else slip_leg_usd, dtype=float), (n,))
    if not (np.isfinite(kk).all() and (kk > 0).all() and np.isfinite(slip).all() and (slip >= 0).all()):
        raise ValueError("cost_x: k must be finite and > 0, slippage finite and >= 0")
    cols = ("side", "stop_dist", "spread_dec_usd", "price_dec", "dtb3_pct", "max_hold_s")
    v = {c: rows[c].to_numpy(dtype=float) for c in cols}
    spread = v["spread_dec_usd"] if spread_usd is None else np.asarray(spread_usd, dtype=float)
    if not all(np.isfinite(a).all() for a in (*v.values(), spread)) or (v["stop_dist"] <= 0).any() \
            or (spread < 0).any():
        raise ValueError("cost_x: decision-time inputs must be finite, stop_dist > 0 and spread >= 0")
    rate, price, side = v["dtb3_pct"], v["price_dec"], v["side"]
    per_night = np.where(side > 0, price * (rate + dc.markup_long_pct),
                         np.maximum(0.0, price * (dc.markup_short_pct - rate))) / 36_500.0
    usd = (spread + kk * (2.0 * slip + dc.commission_rt_per_oz)
           + full_hold_nights(rows, dc) * float(night_share) * np.maximum(per_night, 0.0))
    return np.asarray(usd / v["stop_dist"], dtype=float)


def spread_scale(rows: pd.DataFrame, dc: DecisionCost) -> np.ndarray:
    """Rev 5: each history row's spread scale k · s_REF[tf] / S60(t), S60 = its median decision-time quoted spread
    over the 60 sessions before the decision session (`spread_s60_usd`, point in time)."""
    s60 = rows["spread_s60_usd"].to_numpy(dtype=float)
    if not (np.isfinite(s60).all() and (s60 > 0).all()):
        raise RowsRefused("spread_s60_usd must be finite and > 0")
    tfs = rows["tf"].astype(str).to_numpy()
    missing = sorted(set(tfs) - set(dc.s_ref))
    if missing:
        raise RowsRefused(f"no s_REF for {missing} (card rev 5)")
    sref = np.array([dc.s_ref[t] for t in tfs], dtype=float)
    return np.asarray(row_k(rows) * sref / s60, dtype=float)


def spread_term_usd(rows: pd.DataFrame, dc: DecisionCost) -> np.ndarray:
    """Rev 5 (B1 on #555): the history spread term of cost(x), k · s_REF[tf] · spread_dec(t) / S60(t)."""
    return np.asarray(spread_scale(rows, dc) * rows["spread_dec_usd"].to_numpy(dtype=float), dtype=float)


def history_cost_x(rows: pd.DataFrame, *, night_share: float, dc: DecisionCost) -> np.ndarray:
    """History cost(x): slippage ub95 = the r2 prior·k, commission·k, rev 5's spread term (ruling 1)."""
    return cost_x(rows, night_share=night_share, dc=dc, k=row_k(rows), spread_usd=spread_term_usd(rows, dc))


def live_cost_x(rows: pd.DataFrame, *, night_share: float, slip_ub95_usd: np.ndarray | float,
                dc: DecisionCost | None = None) -> np.ndarray:
    """Live cost(x) (Phase A forward read, Phase B gate, the M1 live median): k = 1, the quoted spread, per-leg
    slippage max(prior, the measured ub95 of the broker's cell as of the decision) and v0's history night_share
    (ruling 1)."""
    dc = dc or DecisionCost()
    slip = np.maximum(dc.prior_usd, np.asarray(slip_ub95_usd, dtype=float))
    return cost_x(rows, night_share=night_share, dc=dc, k=1.0, slip_leg_usd=slip)


def net_eq(rows: pd.DataFrame, dc: DecisionCost) -> np.ndarray:
    """Card rev 5 (#557; quant C1 on #555): net_eq = label_sim_r + spread_paid_R · (1 − k·s_REF/S60). The spread
    the label actually PAID is rescaled to the live level, never swapped for the decision-time quote (paid > quoted
    falls mostly on fast-market stop-outs, so a swap would flatter losers). `spread_paid_usd` is the label path's
    residual against mid (F1 on #542: (mid R − sim R)·stop − entry and exit charges − commission·k − swap), so it may
    be slightly negative when the bid/ask path exits at another minute: any finite value is accepted. Section 5 reads
    use it; the native net is reported, never selected."""
    paid = rows["spread_paid_usd"].to_numpy(dtype=float)
    if not np.isfinite(paid).all():
        raise RowsRefused("spread_paid_usd must be finite")
    paid_r = paid / rows["stop_dist"].to_numpy(dtype=float)
    return np.asarray(rows[NET].to_numpy(dtype=float) + paid_r * (1.0 - spread_scale(rows, dc)), dtype=float)


def decision_quotes(bars_1m: pd.DataFrame, decisions: pd.DatetimeIndex) -> tuple[np.ndarray, np.ndarray]:
    """(spread, mid) of the last 1m bar visible at each decision (ask_close − bid_close, their mean), through
    `asof_join` on the bar's availability: max(visible_at, available_utc), at most STALE_QUOTE old (ruling 1: a
    Sunday-open decision never takes Friday's quote). NaN where no quote qualifies: the caller excludes and counts it.
    The same function serves the history rows (Dukascopy bars) and the forward read (broker bars)."""
    eff = utc_index(bars_1m["visible_at"])
    if "available_utc" in bars_1m.columns:
        eff = pd.DatetimeIndex(np.maximum(epoch_ns(eff), epoch_ns(utc_index(bars_1m["available_utc"]))), tz="UTC")
    right = pd.DataFrame({"available_utc": eff,
                          "q_spread": (bars_1m["ask_close"] - bars_1m["bid_close"]).to_numpy(float),
                          "q_mid": ((bars_1m["ask_close"] + bars_1m["bid_close"]) / 2).to_numpy(float)})
    left = pd.DataFrame({"ts_utc": pd.DatetimeIndex(decisions), "_pos": np.arange(len(decisions))})
    got = asof_join(left, right, tolerance=STALE_QUOTE).sort_values("_pos")
    return got["q_spread"].to_numpy(float), got["q_mid"].to_numpy(float)


def live_median_cost_r(live_rows: pd.DataFrame, *, night_share: float, slip_ub95_usd: np.ndarray | float,
                       dc: DecisionCost | None = None) -> float:
    """Rev 4 M1: the arm's live median cost(x) in R (`live_cost_x` over live candidates)."""
    if not len(live_rows):
        raise ValueError("live_median_cost_r: no live rows")
    return float(np.median(live_cost_x(live_rows, night_share=night_share, slip_ub95_usd=slip_ub95_usd, dc=dc)))


def live_costs_record(live_rows: Mapping[str, pd.DataFrame], *, night_share: Mapping[str, float],
                      slip_ub95_usd: Mapping[str, float] | None = None, dc: DecisionCost | None = None,
                      provenance: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The --live-costs document (ruling 8): per arm, the live median cost(x) from the decision-time columns of its
    live candidates decided in LIVE_COST_WINDOW, at k = 1 with v0's history night_share. The per-leg slippage is
    `slip_ub95_usd[arm]` when given, else each row's own SLIP_COL (its broker cell as of its decision, ruling 1); the
    arm then records their median and maximum, both >= the prior. With a `broker` column each arm records its rows per
    broker; `provenance` (input shas, the broker rule, exclusion counts) is recorded as given."""
    lo, hi = (pd.Timestamp(x, tz="UTC") for x in LIVE_COST_WINDOW)
    prior = DecisionCost().prior_usd
    cols = sorted(LIVE_COST_COLUMNS if slip_ub95_usd is None else LIVE_COST_COLUMNS - {SLIP_COL})
    arms: dict[str, Any] = {}
    for arm, rows in live_rows.items():
        dec = utc_index(rows["decision_utc"])
        inside = np.asarray((dec >= lo) & (dec < hi + pd.Timedelta(days=1)))
        r = rows.loc[inside, cols]
        slip: np.ndarray | float
        if slip_ub95_usd is None:
            per = np.maximum(prior, r[SLIP_COL].to_numpy(dtype=float))
            slip = per
            summary = {"slip_ub95_usd": float(np.median(per)) if len(r) else math.nan,
                       "slip_ub95_usd_max": float(per.max()) if len(r) else math.nan}
        else:
            slip = max(prior, float(slip_ub95_usd[arm]))
            summary = {"slip_ub95_usd": slip}
        arms[arm] = {"median_cost_r": live_median_cost_r(r, night_share=night_share[arm], slip_ub95_usd=slip, dc=dc),
                     "n": len(r), "night_share": float(night_share[arm]), **summary}
        if "broker" in rows.columns:
            arms[arm]["brokers"] = {str(b): int(n) for b, n in
                                    rows.loc[inside, "broker"].value_counts().sort_index().items()}
    doc: dict[str, Any] = {"spec": SPEC_VERSION, "window": list(LIVE_COST_WINDOW), "k": 1.0, "columns": cols,
                           "arms": arms}
    if provenance:
        doc["provenance"] = dict(provenance)
    return doc


def check_live_costs(doc: Mapping[str, Any], *, file_sha256: str, expected_sha: str | None,
                     night_share: Mapping[str, float], arms: Collection[str]) -> dict[str, float]:
    """The --live-costs document as ruling 8 pins it: its sha256 is the fit's `expected_sha`, its window is
    LIVE_COST_WINDOW, k = 1, decision-time columns only, slippage >= the prior, and each arm's night_share is v0's.
    Returns {arm: live median cost(x) in R}."""
    if not expected_sha or file_sha256 != expected_sha:
        raise RowsRefused(f"--live-costs sha256 {file_sha256[:12]} is not the pinned {str(expected_sha)[:12]}")
    if list(doc.get("window", [])) != list(LIVE_COST_WINDOW) or float(doc.get("k", math.nan)) != 1.0:
        raise RowsRefused(f"--live-costs window {doc.get('window')} / k {doc.get('k')} is not {LIVE_COST_WINDOW} at k 1")
    cols = set(doc.get("columns", []))
    if not cols or not cols <= LIVE_COST_COLUMNS:
        raise RowsRefused(f"--live-costs columns {sorted(cols - LIVE_COST_COLUMNS)} are not decision-time")
    out: dict[str, float] = {}
    for arm in arms:
        a = (doc.get("arms") or {}).get(arm)
        if a is None:
            raise RowsRefused(f"--live-costs has no {arm}")
        c, slip = float(a.get("median_cost_r", math.nan)), float(a.get("slip_ub95_usd", math.nan))
        if not (math.isfinite(c) and c >= 0) or not slip >= DecisionCost().prior_usd:
            raise RowsRefused(f"--live-costs {arm}: cost {c} or slippage {slip} below the r2 prior")
        if not math.isclose(float(a.get("night_share", math.nan)), float(night_share[arm]), abs_tol=1e-12):
            raise RowsRefused(f"--live-costs {arm}: night_share {a.get('night_share')} is not v0's {night_share[arm]}")
        out[arm] = c
    return out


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


# Erratum 1 (2026-12-01, quant ruling): the card's capacity rule on the REALISED training design (the rows the fit
# reads, after the tier drop): smallest fold = the training rows of the first OOF year, n_eff at the tf's rho_u,day,
# Riley (1 - 430/n)(n + 540)/430, floored. sr-v4's served v0 exceeds it and stays frozen as fitted, disclosed (Erratum
# 1, docs/research/history-replay/sr-v4-capacity-realised-2026-12-01.md). The disclosure is keyed on the exact served
# (arm, c) of each v0 (the table's "served c"), so a refit of a disclosed arm at any other c is refused like every
# other spec
FIRST_OOF_YEAR = 2014
RILEY_PER_INPUT = 430.0
CAPACITY_DISCLOSED: dict[str, dict[str, int]] = {
    "sr-v4": {"Z2P": 7, "Z9D": 6, "Z10D": 6, "Z5P": 6, "Z3D": 5, "S1B": 5, "S1A": 3, "RBR15": 2}}
CAPACITY_DISCLOSURE = "Erratum 1 (2026-12-01): the served v0 frozen as fitted over the card's capacity; no refit, no K"


def realised_capacity(rows: pd.DataFrame, arm: str, cfg: SelfRetrainV4Settings) -> dict[str, Any]:
    """{fold_rows, fold_n_eff, riley, allowed} of `arm` on `rows` (the fit's own rows): the smallest fold's n_eff
    (`train_mask(rows, FIRST_OOF_YEAR, embargo)`, `uniqueness`, `n_eff` at the arm's tf rho) and the floored Riley
    count (0 when n <= 430). Reads decision and horizon times only, never a label."""
    tf = NATIVE_TF[arm]
    fold = rows[train_mask(rows, FIRST_OOF_YEAR, int(cfg.embargo_days[arm]))].reset_index(drop=True)
    n = n_eff(fold, uniqueness(fold), rho=float(cfg.rho_u_day[tf])) if len(fold) else 0.0
    riley = (1.0 - RILEY_PER_INPUT / n) * (n + cfg.lambda_rows) / RILEY_PER_INPUT if n > 0 else 0.0
    return {"fold_rows": len(fold), "fold_n_eff": n, "riley": riley, "allowed": max(0, math.floor(riley))}


def check_capacity(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings) -> dict[str, Any]:
    """Erratum 1: refuse (CapacityExceeded) a fit whose c (`len(order)`, the β columns it fits) exceeds
    `realised_capacity`. Only a served (arm, c) in CAPACITY_DISCLOSED (the frozen sr-v4 v0, never refit) is let
    through, with the over-capacity returned and logged, so re-running its trainer reproduces its fit unchanged; the
    same arm at any other c is refused. Returns the capacity with c, over and disclosed."""
    cap = realised_capacity(rows, arm, cfg) | {"c": len(order)}
    cap["over"] = cap["c"] > cap["allowed"]
    cap["disclosed"] = bool(cap["over"] and CAPACITY_DISCLOSED.get(SPEC_VERSION, {}).get(arm) == cap["c"])
    if cap["over"] and not cap["disclosed"]:
        raise CapacityExceeded(f"{SPEC_VERSION} {arm}: c {cap['c']} exceeds the floored Riley count {cap['allowed']} "
                               f"on the realised smallest fold (n_eff {cap['fold_n_eff']:.1f}, {cap['fold_rows']} rows):"
                               " refused before any fit (Erratum 1)")
    if cap["over"]:
        log.warning("%s %s: c %d over the realised capacity %d (fold n_eff %.1f): %s", SPEC_VERSION, arm, cap["c"],
                    cap["allowed"], cap["fold_n_eff"], CAPACITY_DISCLOSURE)
    return cap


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
    c = history_cost_x(test, night_share=night_share_of(train, dc), dc=dc)
    stop = test["stop_dist"].to_numpy(float)
    out = pd.DataFrame({"candidate_id": test["candidate_id"].to_numpy(), "year": year,
                        "session_day": test["session_day"].to_numpy(), "side": test["side"].to_numpy(float),
                        "g_hat": g, "cost_x": c, "keep": O.keep_rule(g, c),
                        "gross": test[GROSS].to_numpy(float), "net": net_eq(test, dc),
                        "net_native": test[NET].to_numpy(float),
                        "spread_paid_r": test["spread_paid_usd"].to_numpy(float) / stop,
                        "spread_term_r": spread_term_usd(test, dc) / stop})
    return model, out


@dataclass
class WalkForward:
    models: dict[int, O.OffsetModel] = field(default_factory=dict)
    oof: pd.DataFrame = field(default_factory=pd.DataFrame)


def walk_forward(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings,
                 dc: DecisionCost) -> WalkForward:
    """The OOF years' fits and scores; the same c and columns in every fold."""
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
    if set(m.features) - set(sr.INPUTS):
        raise ValueError(f"sr-v4 export: columns {sorted(set(m.features) - set(sr.INPUTS))} are not served inputs")
    pos = {c: i for i, c in enumerate(m.features)}
    med, mu, sd, coef = [], [], [], []
    for c in sr.INPUTS:
        j = pos.get(c)
        med.append(float(m.impute[j]) if j is not None else 0.0)
        mu.append(float(m.center[j]) if j is not None else 0.0)
        sd.append(float(m.scale[j]) if j is not None else 1.0)
        coef.append(float(m.coef[j]) if j is not None else 0.0)
    return sr.LogitModel(inputs=sr.INPUTS, medians=tuple(med), means=tuple(mu), scales=tuple(sd), coef=tuple(coef),
                         intercept=float(m.intercept), tau=SERVE_TAU)


def gross_from_score(p: float) -> float:
    """ĝ back from a logged score σ(ĝ) (exploration_model_scores.score of an sr-v4 model)."""
    return float(math.log(p / (1.0 - p)))


def fit_v0(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings, dc: DecisionCost) -> V0:
    """v0: refitted on all of 2010-17 with the same c, λ and scaler rule (card section 4)."""
    train = v0_rows(rows)
    m = fit(train, order, cfg, NATIVE_TF[arm])
    return V0(offset=m, served=export(m), night_share=night_share_of(train, dc), n_train=len(train),
              n_eff=n_eff(train, uniqueness(train), rho=cfg.rho_u_day[NATIVE_TF[arm]]))


def v0_rows(rows: pd.DataFrame) -> pd.DataFrame:
    """v0's training rows: every row whose horizon ends before SEAL."""
    return rows[np.asarray(utc_index(rows["horizon_end_utc"]) < SEAL)]


def v0_sha(served: sr.LogitModel, manifest: Mapping[str, Any], cost_version: str) -> str:
    """The v0 sha over body, training manifest and cost version (card sections 6-7)."""
    body = json.dumps({"body": served.model_dump(mode="json"), "manifest": dict(manifest), "cost": cost_version},
                      sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


# ---------------------------------------------------------------------------------------------- leak suite
def truncation_invariance(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings,
                          dc: DecisionCost) -> dict[int, bool]:
    """Per OOF year: perturbing every label decided or resolved at or after the fold start leaves that fold's ĝ and
    cost(x) bit for bit unchanged."""
    rng = np.random.default_rng(cfg.seed)
    out = {}
    for y in cfg.oof_years:
        start = year_start(y)
        hit = np.asarray((utc_index(rows["decision_utc"]) >= start) | (utc_index(rows["horizon_end_utc"]) >= start))
        poked = rows.copy()
        poked.loc[hit, GROSS] = rng.normal(0, 5, int(hit.sum()))
        poked.loc[hit, NET] = rng.normal(0, 5, int(hit.sum()))
        poked.loc[hit, "spread_paid_usd"] = rng.uniform(0, 5, int(hit.sum()))
        poked.loc[hit, "label_exit_utc"] = poked.loc[hit, "horizon_end_utc"]
        _, a = _fold(rows, arm, order, cfg, y, dc)
        _, b = _fold(poked, arm, order, cfg, y, dc)
        out[y] = bool(np.array_equal(a["g_hat"].to_numpy(), b["g_hat"].to_numpy())
                      and np.array_equal(a["cost_x"].to_numpy(), b["cost_x"].to_numpy()))
    return out


def canary(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings,
           dc: DecisionCost) -> dict[str, Any]:
    """+CANARY_R x side planted in gross (an oracle the model sees: side is in every arm's order). The ridge is linear
    in its label, so the OOF shift mean((ĝ_canary − ĝ) x side) is the planted signal after shrinkage; recovered when
    it is at least half of CANARY_R. `expected` = CANARY_R·n/(n + λ) at the smallest fold's n_eff (ruling 3)."""
    base = walk_forward(rows, arm, order, cfg, dc).oof
    planted = rows.assign(**{GROSS: rows[GROSS] + CANARY_R * rows["side"].astype(float)})
    got = walk_forward(planted, arm, order, cfg, dc).oof
    rec = float(((got["g_hat"] - base["g_hat"]) * base["side"]).mean())
    first = rows[train_mask(rows, cfg.oof_years[0], cfg.embargo_days[arm])]
    ne = n_eff(first, uniqueness(first), rho=cfg.rho_u_day[NATIVE_TF[arm]])
    return {"recovered": rec, "expected": CANARY_R * ne / (ne + cfg.lambda_rows), "fold_n_eff": ne,
            "pass": bool(rec >= 0.5 * CANARY_R)}


def auc(y: np.ndarray, score: np.ndarray) -> float:
    """Mann-Whitney AUC of `score` for y = 1 (ties at half)."""
    r = pd.Series(score).rank().to_numpy(float)
    n1 = int(y.sum())
    n0 = len(y) - n1
    if n1 == 0 or n0 == 0:
        return math.nan
    return float((r[y.astype(bool)].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def null_se(y: np.ndarray) -> float:
    """The AUC's null SE sqrt((n1 + n0 + 1) / (12 n1 n0)) (unclustered: stricter against false passes, ruling 4)."""
    n1, n0 = int(y.sum()), int(len(y) - y.sum())
    return math.sqrt((n1 + n0 + 1) / (12.0 * n1 * n0)) if n1 and n0 else math.inf


def _oof_auc(oof: pd.DataFrame) -> tuple[float, float]:
    y = (oof["gross"].to_numpy(float) > 0).astype(int)
    return auc(y, oof["g_hat"].to_numpy(float)), null_se(y)


def day_block_shuffle(rows: pd.DataFrame, seed: int) -> pd.DataFrame:
    """Rows in time order with gross and native net permuted in whole session-day blocks."""
    s = rows.sort_values(["decision_utc", "candidate_id"], kind="stable").reset_index(drop=True)
    days = s["session_day"].to_numpy()
    blocks = [np.flatnonzero(days == d) for d in pd.unique(days)]
    perm = np.random.default_rng(seed).permutation(len(blocks))
    idx = np.concatenate([blocks[i] for i in perm])
    return s.assign(**{GROSS: s[GROSS].to_numpy()[idx], NET: s[NET].to_numpy()[idx]})


def shuffle_auc(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings,
                dc: DecisionCost) -> dict[str, Any]:
    """Labels permuted in session-day blocks (seed cfg.seed): the OOF AUC of ĝ for gross > 0 lies inside
    0.5 ± SHUFFLE_SE x its null SE. `min_detectable_auc` = SHUFFLE_SE x SE (B2)."""
    a, se = _oof_auc(walk_forward(day_block_shuffle(rows, cfg.seed), arm, order, cfg, dc).oof)
    return {"auc": a, "se": se, "min_detectable_auc": SHUFFLE_SE * se,
            "pass": bool(math.isfinite(a) and abs(a - 0.5) <= SHUFFLE_SE * se)}


def _leak_column(y: np.ndarray, target: float, seed: int) -> np.ndarray:
    """A column whose realised AUC for y is `target`: N(0, 1) noise + δ·y, δ found by bisection."""
    z = np.random.default_rng(seed + 1).normal(size=len(y))
    lo, hi = 0.0, 2.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if auc(y, z + mid * y) < target else (lo, mid)
    return z + hi * y


def planted_leak(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings,
                 dc: DecisionCost) -> dict[str, Any]:
    """B2 (b) with quant ruling (b) on #555: a positive control of the shuffle detector. On the day-block-shuffled
    labels a planted column encoding them joins the order at the arm's detectable size, target = max(0.52, 0.5 +
    1.5·MDE), MDE = SHUFFLE_SE·SE at the arm's OOF n; the shuffle leg must CATCH it (|OOF AUC − 0.5| > MDE) on every
    arm. The card's 0.52 is run as well and reported, detectable or not. Exact truncation invariance stays the binding
    leak check; this leg never passes through to it."""
    s = day_block_shuffle(rows, cfg.seed)
    y = (s[GROSS].to_numpy(float) > 0).astype(int)
    oof = np.asarray(utc_index(s["decision_utc"]).year.isin(cfg.oof_years))
    mde = SHUFFLE_SE * null_se(y[oof])
    target = max(PLANTED_LEAK_AUC, 0.5 + 1.5 * mde)

    def run(auc_target: float) -> dict[str, Any]:
        f = s.assign(_planted_leak=_leak_column(y, auc_target, cfg.seed))
        a, se = _oof_auc(walk_forward(f, arm, [*order, "_planted_leak"], cfg, dc).oof)
        return {"target": auc_target, "auc": a, "se": se, "caught": bool(math.isfinite(a) and abs(a - 0.5)
                                                                           > SHUFFLE_SE * se)}
    sized, card = run(target), run(PLANTED_LEAK_AUC)
    return {"min_detectable_auc": mde, "sized": sized, "card_0_52": card | {"detectable": PLANTED_LEAK_AUC - 0.5 > mde},
            "pass": sized["caught"]}


def neighbour_bar_closes(minutes: pd.DataFrame, tf: str,
                         decisions: pd.DatetimeIndex) -> tuple[pd.DatetimeIndex, pd.DatetimeIndex]:
    """The ±1-bar shift's instants (code re-check MEDIUM on #555): the close of the first decision bar that EXISTS
    after each decision (+1) and of the last one before it (−1), from the `tf` bars of `minutes`. A decision at the
    21:00 UTC break or a Friday close shifts to the first bar after the gap, never into it (where no newer bar would
    exist and the +1 frame would not postdate the decision). NaT where no such bar exists."""
    from goldbot.data.resample import resample_bars
    closes = pd.DatetimeIndex(pd.to_datetime(resample_bars(minutes, tf)["visible_at"], utc=True)).sort_values()
    c, d = epoch_ns(closes), epoch_ns(pd.DatetimeIndex(decisions))
    hi = np.searchsorted(c, d, side="right")
    lo = np.searchsorted(c, d, side="left") - 1
    nat = pd.NaT

    def pick(i: np.ndarray) -> pd.DatetimeIndex:
        ok = (i >= 0) & (i < len(closes))
        return pd.DatetimeIndex([closes[j] if k else nat for j, k in zip(i, ok, strict=True)], tz="UTC")
    return pick(hi), pick(lo)


def features_postdate(plus: pd.DataFrame, rows: pd.DataFrame) -> bool:
    """Every +1-bar frame row's newest bar (`available_utc_max`) became available after its candidate's decision."""
    avail = pd.DatetimeIndex(pd.to_datetime(plus.set_index("candidate_id")["available_utc_max"]
                                            .reindex(rows["candidate_id"]), utc=True))
    return bool(len(avail)) and bool(np.all(np.asarray(avail > utc_index(rows["decision_utc"]))))


def feature_shift(rows: pd.DataFrame, plus: pd.DataFrame, minus: pd.DataFrame, arm: str, order: Sequence[str],
                  cfg: SelfRetrainV4Settings, dc: DecisionCost) -> dict[str, Any]:
    """B2 (a) with quant ruling (a) on #555, a corroborating control (the binding leak checks are the exact ones: label
    truncation here, feature truncation, the availability raise and the oracle in history_rows), on the candidates of
    `plus` / `minus` (candidate_id, `available_utc_max` and the features computed one decision bar after / before the
    decision, `history_rows.engine_rows`):
    - +1 bar, a harness control: the frames carry the next bar (every `available_utc_max` after the decision) and the
      scores read them (the walk-forward's fold models give a different ĝ on >= 99 % of candidates, max |Δĝ| > 0).
      Its AUC change is reported only.
    - −1 bar, the look-ahead check, one-sided: refitted on the earlier features, the OOF AUC may fall but must not rise
      by more than SHUFFLE_SE·SE."""
    ids = set(plus["candidate_id"]) & set(minus["candidate_id"])
    base = rows[rows["candidate_id"].isin(ids)].sort_values(["decision_utc", "candidate_id"]).reset_index(drop=True)
    cols = [c for c in order if c in sr.FEATURES]

    def swapped(frame: pd.DataFrame) -> pd.DataFrame:
        f = frame.set_index("candidate_id")[cols]
        return base.assign(**{c: base["candidate_id"].map(f[c]).to_numpy(dtype=float) for c in cols})
    wf = walk_forward(base, arm, order, cfg, dc)
    a_b, se = _oof_auc(wf.oof)
    shifted = swapped(plus)
    year = utc_index(shifted["decision_utc"]).year
    g_plus = np.full(len(shifted), np.nan)
    for y, m in wf.models.items():
        sel = np.asarray(year == y)
        g_plus[sel] = m.predict_gross(design(shifted[sel], order))
    g_base = wf.oof.set_index("candidate_id")["g_hat"].reindex(shifted["candidate_id"]).to_numpy(dtype=float)
    scored = np.isfinite(g_plus) & np.isfinite(g_base)
    moved = float(np.mean(g_plus[scored] != g_base[scored])) if scored.any() else 0.0
    after = features_postdate(plus, base)
    oof_plus = wf.oof.assign(g_hat=pd.Series(g_plus, index=shifted["candidate_id"]).reindex(wf.oof["candidate_id"])
                             .to_numpy())
    a_p, _ = _oof_auc(oof_plus)
    a_m, _ = _oof_auc(walk_forward(swapped(minus), arm, order, cfg, dc).oof)
    band = SHUFFLE_SE * se
    plus_ok = moved >= 0.99 and bool(np.nanmax(np.abs(g_plus[scored] - g_base[scored])) > 0) and after
    minus_ok = bool(a_m - a_b <= band)
    return {"n": len(base), "se": se, "auc_base": a_b, "auc_plus": a_p, "auc_plus_change": a_p - a_b,
            "auc_minus": a_m, "plus_moved_share": moved, "plus_features_postdate_decision": after,
            "plus_ok": plus_ok, "minus_ok": minus_ok, "binding": "exact truncation (labels, features, availability, "
            "oracle)", "pass": bool(plus_ok and minus_ok)}


def leak_suite(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings, dc: DecisionCost, *,
               shift: tuple[pd.DataFrame, pd.DataFrame] | None) -> dict[str, Any]:
    """Section 4 legs run here (0 K, before the read); every one must pass. The ±1-bar shift needs its feature frames
    (`shift`): without them the suite fails (B2: required before the read)."""
    trunc = truncation_invariance(rows, arm, order, cfg, dc)
    out: dict[str, Any] = {"truncation": {str(k): v for k, v in trunc.items()},
                           "canary": canary(rows, arm, order, cfg, dc), "shuffle": shuffle_auc(rows, arm, order, cfg, dc),
                           "planted_leak": planted_leak(rows, arm, order, cfg, dc),
                           "feature_shift": feature_shift(rows, shift[0], shift[1], arm, order, cfg, dc)
                           if shift is not None else {"pass": False, "why": "no ±1-bar feature frames"}}
    out["pass"] = bool(all(trunc.values()) and all(out[k]["pass"] for k in
                                                   ("canary", "shuffle", "planted_leak", "feature_shift")))
    return out


# ---------------------------------------------------------------------------------------------- the history read
def history_verdict(oof: pd.DataFrame, cfg: SelfRetrainV4Settings, *, live_cost_r: float | None,
                    boot: int | None = None) -> dict[str, Any]:
    """Card section 5 on OOF 2014-17 (a seen screen, never evidence), on net_eq (rev 5). HARMFUL: Δ = mean((keep −
    1)·net) has a one-sided 95 % upper bound < 0 at the history costs, OR (rev 4 M1, HARMFUL_COSTS; ruling 6) at the
    arm's live median cost(x) in R with the live keep: keep_live = 1[ĝ − c_live > 0], net_live = gross − c_live (not
    served; a missing live cost refuses). ABSTAIN: < 100 kept rows or < 30 kept days. SCREEN-POSITIVE: S >=
    min_edge_r with lower bound > 0, kept mean net > 0, gross skill >= 0, S >= 0 at 2x cost with the keep fixed;
    recorded UNTESTABLE (confirm) under the 2026-11-29 amendment, never read. NULL otherwise. Day-block bootstrap
    (cfg.boot draws, mean block cfg.mean_block_days, seed cfg.seed)."""
    if live_cost_r is None or not math.isfinite(float(live_cost_r)) or live_cost_r < 0:
        raise ValueError("history_verdict: rev 4 HARMFUL needs the arm's live median cost(x) in R (HARMFUL_COSTS)")
    b = cfg.boot if boot is None else int(boot)
    net, gross = oof["net"].to_numpy(float), oof["gross"].to_numpy(float)
    keep, day = oof["keep"].to_numpy(bool), oof["session_day"].to_numpy()
    ones = np.ones(len(net), bool)
    rd = O.read(net, gross, keep, day, cost_x=oof["cost_x"].to_numpy(float), boot=b, seed=cfg.seed,
                mean_block=cfg.mean_block_days)
    neg_delta, neg_lo = O.paired_delta(net, ones, keep, day, boot=b, seed=cfg.seed, mean_block=cfg.mean_block_days)
    delta, delta_ub = -neg_delta, -neg_lo
    net_live = gross - float(live_cost_r)
    keep_live = O.keep_rule(oof["g_hat"].to_numpy(float), np.full(len(net), float(live_cost_r)))
    neg_live, neg_live_lo = O.paired_delta(net_live, ones, keep_live, day, boot=b, seed=cfg.seed,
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
            "delta": delta, "delta_ub": delta_ub, "live_cost_r": float(live_cost_r),
            "keep_share_live": float(keep_live.mean()), "delta_live": delta_live, "delta_live_ub": delta_live_ub,
            "read": rd.model_dump(mode="json")}


def describe(oof: pd.DataFrame) -> dict[str, Any]:
    """Descriptive per OOF year (never a selector): n, keep share, S on net_eq and on the native net (reported only),
    AUC and IC of ĝ, calibration-in-the-large (mean clipped gross − mean ĝ) and slope (OLS of clipped gross on ĝ),
    Spread_R paid and the spread term in R (rev 4 M1, rev 5); and ĝ deciles x mean net_eq."""
    out: dict[str, Any] = {"years": {}}
    for y, g in oof.groupby("year"):
        gross, gh = O.clip_r(g["gross"].to_numpy(float)), g["g_hat"].to_numpy(float)
        kf = g["keep"].to_numpy(float)
        var = float(np.var(gh))
        out["years"][str(y)] = {
            "n": len(g), "keep_share": float(kf.mean()), "s": O.s_statistic(O.clip_r(g["net"].to_numpy(float)), kf),
            "s_native": O.s_statistic(O.clip_r(g["net_native"].to_numpy(float)), kf),
            "auc": auc((gross > 0).astype(int), gh), "ic": float(pd.Series(gh).corr(pd.Series(gross), "spearman")),
            "cal_in_large": float(gross.mean() - gh.mean()),
            "slope": float(np.cov(gh, gross, bias=True)[0, 1] / var) if var > 0 else None,
            "spread_paid_r": float(g["spread_paid_r"].mean()), "spread_term_r": float(g["spread_term_r"].mean())}
    dec = pd.qcut(oof["g_hat"].rank(method="first"), 10, labels=False)
    out["deciles_net"] = [float(x) for x in pd.Series(O.clip_r(oof["net"].to_numpy(float))).groupby(dec.to_numpy())
                          .mean()]
    return out


def fit_arm(rows: pd.DataFrame, arm: str, order: Sequence[str], cfg: SelfRetrainV4Settings, *,
            k_row: Mapping[str, Any] | None, live_cost_r: float | None, dc: DecisionCost,
            shift: tuple[pd.DataFrame, pd.DataFrame] | None, boot: int | None = None) -> dict[str, Any]:
    """One arm end to end, in the card's order: K booked (`k_row`), the seal, the build checks, the leak suite
    (LeakSuiteFailed before any OOF statistic), the walk-forward and its history read, v0 and its 2017 keep share (the
    breaker baseline), the half-split coefficient signs. Returns the report record and the v0 (under "v0")."""
    if not k_row:
        raise KNotBooked(f"sr-v4 {arm}: no booked registry trial row: refused")
    assert_learn(rows)
    check_capacity(rows, arm, order, cfg)          # Erratum 1: before any statistic
    check_vol_k(rows, arm)
    leak = leak_suite(rows, arm, order, cfg, dc, shift=shift)
    if not leak["pass"]:
        raise LeakSuiteFailed(f"sr-v4 {arm}: leak suite failed {leak}: no OOF statistic computed")
    wf = walk_forward(rows, arm, order, cfg, dc)
    verdict = history_verdict(wf.oof, cfg, live_cost_r=live_cost_r, boot=boot)
    v0 = fit_v0(rows, arm, order, cfg, dc)
    y17 = rows[np.asarray(utc_index(rows["decision_utc"]).year == 2017)]
    keep17 = float(O.keep_rule(v0.offset.predict_gross(design(y17, order)),
                               history_cost_x(y17, night_share=v0.night_share, dc=dc)).mean()) if len(y17) else None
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


def check_oracle(oracle: Mapping[str, Any], *, rows_sha: str, rows_feature_version: str, tf: str) -> None:
    """Ruling 7 on #555 under the shared contract of F2 on #542: {"rows_sha256", "rows_feature_version",
    "feature_version" (the ENGINE's version the oracle's features_at stands for, `serving_feature_version()`),
    "timeframes": {tf: {"pass", "n", "max_abs_diff", "mask_differs"}}}. It must name these rows and their feature
    version, the engine's version, and pass at the arm's tf; anything else refuses (NotServed)."""
    if oracle.get("rows_sha256") != rows_sha:
        raise NotServed(f"oracle record rows_sha256 {str(oracle.get('rows_sha256'))[:12]} is not these rows' "
                        f"{rows_sha[:12]}")
    if oracle.get("rows_feature_version") != rows_feature_version:
        raise NotServed(f"oracle record rows_feature_version {oracle.get('rows_feature_version')!r} is not these "
                        f"rows' {rows_feature_version!r}")
    if oracle.get("feature_version") != serving_feature_version():
        raise NotServed(f"oracle record feature_version {oracle.get('feature_version')!r} is not the engine's "
                        f"{serving_feature_version()!r}")
    if ((oracle.get("timeframes") or {}).get(tf) or {}).get("pass") is not True:
        raise NotServed(f"oracle record has no pass under timeframes[{tf!r}]")


def model_version_of(broker: str, arm: str, sha: str) -> str:
    return f"{PHASE_A_RUN}-{broker}-{arm}-{sha[:12]}"


def registered(db: Database, version: str) -> bool:
    """A v0 row of this version is already in self_retrain_models (a rerun skips it; code review LOW 2)."""
    with db.connection() as conn:
        return conn.execute("SELECT 1 FROM self_retrain_models WHERE model_version = ?", (version,)).fetchone() \
            is not None


def register_v0(db: Database, *, broker: str, arm: str, v0: V0, sha: str, feature_version: str, verdict: str,
                parity_pass: bool, oracle: Mapping[str, Any], rows_sha: str, rows_feature_version: str,
                activation: pd.Timestamp,
                detail: Mapping[str, Any]) -> str:
    """Phase A (card section 6): the v0 of a non-HARMFUL arm whose parity passes at `broker` and whose oracle record
    names these rows and the engine's feature version, as a SHADOW sr-v4 row of `self_retrain_models`.
    engine/shadow_scoring scores every candidate of the arm with it (SCORED_SPECS); `may_gate` refuses sr-v4 until
    Phase B, so it gates nothing. Data cutoff = SEAL (learn end); scores are all forward."""
    if verdict == "HARMFUL":
        raise NotServed(f"sr-v4 {arm}: HARMFUL at the history read: not served (card section 5)")
    if not parity_pass:
        raise NotServed(f"sr-v4 {arm}: parity fails at {broker}: not served there")
    check_oracle(oracle, rows_sha=rows_sha, rows_feature_version=rows_feature_version, tf=NATIVE_TF[arm])
    text = v0.served.model_dump_json()
    version = model_version_of(broker, arm, sha)
    oos = {"spec": SPEC_VERSION, "phase": "A-shadow", "verdict": verdict, "v0_sha": sha, "prereg": PREREG,
           "rows_sha256": rows_sha, **dict(detail)}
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


__all__ = ["ALLOWED_COST_MODELS", "CAPACITY_DISCLOSED", "CAPACITY_DISCLOSURE", "CapacityExceeded", "FIRST_OOF_YEAR", "check_capacity", "realised_capacity", "AMENDMENT", "ARMS", "CANARY_R", "DecisionCost", "KNotBooked", "LeakSuiteFailed",
           "LearnWindowBreach", "LIVE_COST_WINDOW", "NATIVE_TF", "NotServed", "ParityRefused", "PLANTED_LEAK_AUC",
           "PREREG", "REGISTRY_FAMILY", "RowsRefused", "SEAL", "SERVE_TAU", "SLIP_COL", "SPEC_VERSION", "STALE_QUOTE", "V0",
           "WalkForward", "assert_learn", "check_cost_model", "check_live_costs", "check_oracle",
           "check_rows_provenance", "check_vol_k", "cost_priors", "cost_priors_sha256", "PRIOR_FIELDS", "cost_x", "day_block_shuffle", "decision_quotes", "describe",
           "drop_tiered", "export", "feature_shift", "final_order", "fit", "fit_arm", "fit_v0", "full_hold_nights",
           "gross_from_score", "history_cost_x", "history_verdict", "leak_suite", "live_cost_x", "live_costs_record",
           "live_median_cost_r", "model_version_of", "n_eff", "neighbour_bar_closes", "features_postdate", "net_eq", "night_share_of", "null_se", "planted_leak",
           "register_v0", "registered", "require_k_booked", "row_k", "shuffle_auc", "spread_scale", "spread_term_usd", "train_mask",
           "truncation_invariance", "uniqueness", "v0_rows", "v0_sha", "walk_forward"]
