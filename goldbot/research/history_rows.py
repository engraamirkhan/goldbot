"""History-replay TRAINING rows for the self_retrain per-arm filters (backlog 278 Stage 1; quant ruling C5 on PR #533,
Q1/Q2 on PR #534). Stage 0 (scripts/research/history_replay_counts.py, PR #535) counted the candidates; this module
gives each one the engine's feature row and an r2 label, and serves them to sr-v4 (`load_history_rows`).

The contract:
- Window. Learn only: every row is decided in [LEARN_FROM, SEAL) = 2010-01-01..2017-12-31, and its horizon end
  (decision + MAX_SEND_DELAY + max_hold_s) AND its label exit are before SEAL (`assert_sealed`, raised, never an
  assert). The label bars are cut at SEAL (`label_bars`), so a label that would need a 2018 minute does not resolve and
  the row is dropped (never censored). test_old, confirm 2018-25 and the holdout are never read (`holdout_guard`).
- Features = what the engine serves. `engine_rows` is `feature_snapshots.decision_features` (the nightly snapshot and
  the engine's shadow scorer, engine/shadow_scoring.py) restricted to the registry features that make the 39 sr-v2
  market columns: the last ENGINE_MINUTES minutes available at the decision (`available_utc`, else the close), the
  last FEATURE_WINDOW closed decision bars, the d1 context from the same memory. A test holds it bit-equal to
  `history_replay.features_at`. So `d1_atr_ratio_14_100` and `d1_rv_ratio` are NaN here exactly as live
  (90,000 minutes hold about 65 daily bars; they need 100+): STRUCTURAL_NAN, the explicit 38-input spec INPUTS_38.
  Building them from a longer daily history (data/htf_bars, fs-v1) is point in time but would train on values the
  engine never serves (train/serve skew): that waits for the engine/snapshots to read the closed-HTF store (W3-2).
- Labels = r2 (`exploration_data.replay_label_v2`, the live replay itself): entry at the open of the minute holding
  decision + the arm's send delay at ask (long) / bid (short), barriers on the exit side minute by minute, so the
  spread is paid once through the bid/ask path; each leg charged the r2 slippage prior (no ledger fills exist for
  2010-17; never a credit), the stop's overshoot in its fill; commission at the dearest configured broker's rate; swap
  for every rollover held through (`rollover_nights`, triple Wednesday, server NY+7) at the DATED financing rate:
  FRED DTB3 as of the row's session-day start (asof_join on available_utc) plus the measured XAUUSD markup, on the
  decision-time price (`HistoryCosts`). Every row carries `cost_model_version`.
- Stop, target and hold are the live engine's for the candidate (engine/exploration.py `_pending`): stop = risk_usd,
  target = target_r x risk_usd (NO_TARGET_R for a pyramid arm), max_hold_s = (max_bars + 1) x tf.
- Parity (C5). History rows count toward a live cell only per (broker, tf, column) that passed the Dukascopy vs
  broker feature parity (`parity_stats`, report written by scripts/research/history_replay_rows.py --parity): the
  loader masks every other column to NaN (the trainer's median imputation then makes it a constant the L2 fit gives
  0 weight), and the structural pair always.

Market data, rows and the report's inputs stay local (~/tmp): never committed or published (ADR 0048).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import Field

from goldbot.base import FrozenRecord
from goldbot.data import holdout_guard
from goldbot.data.resample import mid, resample_bars
from goldbot.data.store import asof_join
from goldbot.data.timeutil import epoch_ns, utc_index
from goldbot.features import build_features
from goldbot.features.mtf import TF_LABEL, context_tfs, merge_higher_tf
from goldbot.features.registry import feature_version
from goldbot.labels.triple_barrier import SwapSpec
from goldbot.research import feature_snapshots as fsnap
from goldbot.research import self_retrain as sr
from goldbot.research.exploration_data import (
    REPLAY_V2,
    SLIPPAGE_FLOOR_USD,
    ReplayCostsV2,
    replay_label_v2,
    session_start,
)

LEARN_FROM = pd.Timestamp("2010-01-01", tz="UTC")
SEAL = pd.Timestamp("2018-01-01", tz="UTC")              # confirm 2018-25 starts here: nothing reaches it
SOURCE = "history_replay:dukascopy"
COST_MODEL_VERSION = "hr-r2-prior-v1"
STRUCTURAL_NAN: tuple[str, ...] = ("d1_atr_ratio_14_100", "d1_rv_ratio")
INPUTS_38: tuple[str, ...] = tuple(c for c in sr.INPUTS if c not in STRUCTURAL_NAN)
# the registry features that produce the 39 sr-v2 market columns (fs-v1's lists, tested equal to the full snapshot)
DECISION_FEATURES: tuple[str, ...] = ("expected_move", "microstructure", "breakout", "atr", "realised_vol",
                                      "vol_estimators", "jumps", "session", "returns", "tsmom", "trend_strength",
                                      "regime_stats", "moving_averages", "mean_reversion", "session_zones")
CONTEXT_FEATURES: tuple[str, ...] = ("atr", "moving_averages", "realised_vol")
CONTEXT_TF = "1d"                                         # the only context the 39 columns read (d1_ columns)
LABEL_SLACK = pd.Timedelta(days=7)                        # bars after a deadline: a weekend or holiday still resolves
ROW_COLS: tuple[str, ...] = ("candidate_id", "arm", "tf", "native", "side", "decision_utc", "session_day",
                             "stop_dist", "target_dist", "max_hold_s", "horizon_end_utc")
LABEL_COLS: tuple[str, ...] = ("label_exit_utc", "label_sim_r", "label_mid_r", "label_barrier", "entry_price",
                               "exit_price", "entry_charge_usd", "exit_charge_usd", "swap_usd", "dtb3_pct",
                               "cost_model_version")


class WindowBreach(RuntimeError):
    """A row reaching outside learn 2010-17 (quant C5): raised, never an assert, never stripped."""


# ---------------------------------------------------------------------------------------------- the seal
def assert_sealed(rows: pd.DataFrame) -> None:
    """Every row decided in [LEARN_FROM, SEAL) with its horizon end and label exit known and before SEAL."""
    if not len(rows):
        return
    holdout_guard.refuse(rows, what="history rows", col="decision_utc")
    dec = utc_index(rows["decision_utc"])
    if (dec < LEARN_FROM).any() or (dec >= SEAL).any():
        raise WindowBreach(f"a history row decided outside learn [{LEARN_FROM.date()}, {SEAL.date()}): "
                           f"{dec.min()} .. {dec.max()}")
    for col in ("horizon_end_utc", "label_exit_utc"):
        if col not in rows.columns:
            raise WindowBreach(f"history rows without {col}: the seal cannot be checked")
        end = pd.DatetimeIndex(pd.to_datetime(rows[col], utc=True))
        if bool(np.asarray(end.isna()).any()) or bool(np.asarray(end >= SEAL).any()):
            raise WindowBreach(f"a history row whose {col} is unknown or at/after {SEAL.date()}")


def label_bars(b1: pd.DataFrame) -> pd.DataFrame:
    """1m bars a label may read: closed before SEAL (nothing of 2018 can resolve a label)."""
    vis = utc_index(b1["visible_at"])
    out = b1[np.asarray(vis <= SEAL)].reset_index(drop=True)
    holdout_guard.refuse(out, what="history label bars")
    return out


# ---------------------------------------------------------------------------------------------- features
def _effective_ns(m: pd.DataFrame) -> np.ndarray:
    vis = epoch_ns(utc_index(m["visible_at"]))
    if "available_utc" in m.columns:
        vis = np.maximum(vis, epoch_ns(utc_index(m["available_utc"])))
    return vis


def engine_row(seen: pd.DataFrame, tf: str, at: pd.Timestamp) -> dict[str, Any] | None:
    """`feature_snapshots.decision_features` on minutes already restricted to those available at `at`, for the
    sr-v2 columns only. None with fewer than MIN_BARS decision bars (the engine builds no frame)."""
    complete = seen.tail(fsnap.ENGINE_MINUTES).reset_index(drop=True)
    if complete.empty:
        return None
    dec = resample_bars(complete, tf)
    dec = dec[pd.to_datetime(dec["visible_at"], utc=True) <= at].tail(fsnap.FEATURE_WINDOW).reset_index(drop=True)
    if len(dec) < fsnap.MIN_BARS:
        return None
    X = build_features(mid(dec), list(DECISION_FEATURES))
    latest = pd.to_datetime(dec["visible_at"], utc=True).max()
    if CONTEXT_TF in context_tfs(tf):
        hb = resample_bars(complete, CONTEXT_TF)
        hb = hb[pd.to_datetime(hb["visible_at"], utc=True) <= at].reset_index(drop=True)
        if len(hb) >= fsnap.MIN_CONTEXT_BARS:
            X = merge_higher_tf(X, build_features(mid(hb), list(CONTEXT_FEATURES)), hb, TF_LABEL[CONTEXT_TF])
            latest = max(latest, pd.to_datetime(hb["visible_at"], utc=True).max())
    last = X.iloc[-1]
    out: dict[str, Any] = {c: fsnap._num(last[c]) if c in X.columns else None for c in sr.FEATURES}
    out["available_utc_max"] = latest
    out["memory_from_utc"] = pd.Timestamp(complete["ts_utc"].iloc[0])
    return out


def engine_rows(minutes: pd.DataFrame, tf: str, decisions: pd.DatetimeIndex) -> pd.DataFrame:
    """The engine's sr-v2 row at each distinct decision: minutes counted from max(visible_at, available_utc) (a
    revised minute from its write time), the last ENGINE_MINUTES of them. One row per decision, in time order."""
    dec = pd.DatetimeIndex(pd.to_datetime(pd.Series(decisions), utc=True)).unique().sort_values()
    cols = ["decision_utc", "available_utc_max", "memory_from_utc", "memory_minutes", *sr.FEATURES]
    if not len(dec):
        return pd.DataFrame(columns=cols)
    m = minutes.sort_values("ts_utc", kind="stable").reset_index(drop=True)
    eff = _effective_ns(m)
    monotone = bool(np.all(np.diff(eff) >= 0))
    rows: list[dict[str, Any]] = []
    for at, at_ns in zip(dec, epoch_ns(dec), strict=True):
        if monotone:
            seen = m.iloc[:int(np.searchsorted(eff, at_ns, side="right"))]
        else:
            seen = m[eff <= at_ns]
        r = engine_row(seen, tf, at) or {}
        if r and pd.Timestamp(r["available_utc_max"]) > at:
            raise ValueError(f"look-ahead: a feature bar available at {r['available_utc_max']} > {at}")
        rows.append({"decision_utc": at, **{c: r.get(c) for c in cols[1:]},
                     "memory_minutes": min(len(seen), fsnap.ENGINE_MINUTES)})
    out = pd.DataFrame(rows, columns=cols)
    out["memory_minutes"] = out["memory_minutes"].astype(np.int64)
    for c in sr.FEATURES:
        out[c] = pd.to_numeric(out[c], errors="coerce").astype(float)
    return out


def engine_feature_version() -> str:
    return feature_version(list(DECISION_FEATURES))


def memory_of(minutes: pd.DataFrame, decisions: pd.Series | pd.DatetimeIndex) -> pd.DataFrame:
    """Per decision, the engine memory a row was built from: `memory_minutes` (minutes available at the decision,
    at most ENGINE_MINUTES) and `memory_from_utc` (the first of them), the same rule as `engine_rows`."""
    m = minutes.sort_values("ts_utc", kind="stable").reset_index(drop=True)
    eff = _effective_ns(m)
    if not bool(np.all(np.diff(eff) >= 0)):
        raise ValueError("memory_of needs minutes whose availability rises with time (history minutes)")
    dec = utc_index(pd.Series(decisions))
    seen = np.searchsorted(eff, epoch_ns(dec), side="right")
    n = np.minimum(seen, fsnap.ENGINE_MINUTES).astype(np.int64)
    ts_ns = epoch_ns(utc_index(m["ts_utc"])) if len(m) else np.zeros(1, np.int64)
    first = ts_ns[np.clip(seen - n, 0, max(len(m) - 1, 0))]
    start = np.where(n > 0, first, np.iinfo(np.int64).min)             # int64 min is NaT
    return pd.DataFrame({"memory_minutes": n, "memory_from_utc": pd.to_datetime(start, utc=True)})


def drop_short_memory(rows: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, int]]:
    """Rows built from a full ENGINE_MINUTES memory only (the engine never serves a shorter one: the learn bars are
    read with no warm-up, so the first weeks of 2010 are short); the count dropped per "arm|tf"."""
    short = rows["memory_minutes"].to_numpy(np.int64) < fsnap.ENGINE_MINUTES
    dropped = rows[short].groupby(["arm", "tf"]).size() if short.any() else pd.Series(dtype=int)
    return (rows[~short].reset_index(drop=True),
            {f"{a}|{t}": int(n) for a, t, n in dropped.reset_index().itertuples(index=False)})


def concat_rows(frames: list[pd.DataFrame], columns: list[str] | tuple[str, ...]) -> pd.DataFrame:
    """`frames` in one frame; an empty frame with `columns` when every one is empty."""
    kept = [r for r in frames if len(r)]
    return pd.concat(kept, ignore_index=True) if kept else pd.DataFrame(columns=list(columns))


# ---------------------------------------------------------------------------------------------- r2 labels
class HistoryCosts(FrozenRecord):
    """The dated r2 cost priors of a 2010-17 row (no measured costs exist then)."""
    dtb3: pd.DataFrame                                       # available_utc, rate_pct (FRED DTB3, data lane file)
    prior_usd: float = Field(SLIPPAGE_FLOOR_USD, ge=0)       # r2's per-leg prior, never a credit
    commission_rt_per_oz: float = Field(0.08, ge=0)          # 2 x the dearest configured $/lot/side (icm 4.0) / 100
    markup_long_pct: float = Field(0.74, ge=0)               # XAUUSD measured, swap-icm-2026-11-02 (settings.yaml)
    markup_short_pct: float = Field(0.74, ge=0)
    server_tz: str = "NY+7"
    triple_weekday: int = 2

    def version(self) -> str:
        body = json.dumps({"prior": self.prior_usd, "comm": self.commission_rt_per_oz, "ml": self.markup_long_pct,
                           "ms": self.markup_short_pct, "tz": self.server_tz, "triple": self.triple_weekday,
                           "dtb3": hashlib.sha256(np.ascontiguousarray(
                               self.dtb3[["rate_pct"]].to_numpy(float)).tobytes()).hexdigest()[:12]},
                          sort_keys=True)
        return f"{COST_MODEL_VERSION}:{hashlib.sha256(body.encode()).hexdigest()[:12]}"

    def rate_pct(self, at: pd.DatetimeIndex) -> np.ndarray:
        """DTB3 (% a year) as of each instant, joined on availability only (NaN before the first publication)."""
        left = pd.DataFrame({"ts_utc": pd.DatetimeIndex(at), "_pos": np.arange(len(at))})
        got = asof_join(left, self.dtb3[["available_utc", "rate_pct"]]).sort_values("_pos")
        return got["rate_pct"].to_numpy(dtype=float)

    def model(self, *, start: pd.Timestamp, price: float, rate_pct: float) -> ReplayCostsV2:
        """The r2 model of one row: priors on every leg, the dated swap at the row's own price."""
        night = price * 100.0 / 100.0 / 365.0                 # $/lot/night per 1 % a year (100 oz lots)
        swap = SwapSpec(long_usd_per_lot=-night * (rate_pct + self.markup_long_pct),
                        short_usd_per_lot=night * (rate_pct - self.markup_short_pct),
                        triple_weekday=self.triple_weekday, server_tz=self.server_tz)
        return ReplayCostsV2(broker="history", version=self.version(), effective_utc=start - pd.Timedelta(1, "ns"),
                             prior_usd=self.prior_usd, commission_rt_per_oz=self.commission_rt_per_oz, swap=swap)


def label_rows(bars_1m: pd.DataFrame, rows: pd.DataFrame, costs: HistoryCosts) -> pd.DataFrame:
    """r2 labels of `rows` (ROW_COLS) on 1m bid/ask bars. A row whose label does not resolve on these bars (the
    data ends, e.g. at SEAL) or that has no entry minute gets no output row."""
    from goldbot.research.arms import send_delay_s
    cols = ["candidate_id", *LABEL_COLS]
    if rows.empty or bars_1m.empty:
        return pd.DataFrame(columns=cols)
    b = bars_1m.sort_values("ts_utc", kind="stable").reset_index(drop=True)
    ts = epoch_ns(utc_index(b["ts_utc"]))
    close_mid = ((b["bid_close"] + b["ask_close"]) / 2).to_numpy(float)
    vis = epoch_ns(utc_index(b["visible_at"]))
    dec = utc_index(rows["decision_utc"])
    starts = pd.DatetimeIndex([session_start(str(d)) for d in rows["session_day"]])
    rates = costs.rate_pct(starts - pd.Timedelta(1, "ns"))
    out = []
    for i, r in enumerate(rows.to_dict("records")):
        decision = dec[i]
        if not np.isfinite(rates[i]):
            raise ValueError(f"{r['candidate_id']}: no DTB3 published before its session day: no dated swap prior")
        known = int(np.searchsorted(vis, decision.value, side="right")) - 1
        if known < 0:
            continue
        delay = send_delay_s(str(r["arm"]), str(r["tf"]), decision)
        deadline = decision + pd.Timedelta(seconds=float(delay)) + pd.Timedelta(seconds=int(r["max_hold_s"]))
        k0 = int(np.searchsorted(ts, (decision + pd.Timedelta(seconds=float(delay))).floor("min").value, side="left"))
        k1 = int(np.searchsorted(ts, (deadline + LABEL_SLACK).value, side="right"))
        if k0 >= len(b):
            continue
        m = costs.model(start=starts[i], price=float(close_mid[known]), rate_pct=float(rates[i]))
        rep = replay_label_v2(b.iloc[k0:k1], side=int(r["side"]), decision_utc=decision,
                              stop_dist=float(r["stop_dist"]), target_dist=float(r["target_dist"]),
                              max_hold_s=int(r["max_hold_s"]), tf=str(r["tf"]), costs=m, entry_delay_s=delay)
        if rep is None:
            continue
        if k1 >= len(b) and rep.barrier == "time" and pd.Timestamp(rep.exit_utc) < deadline:
            continue                                    # cannot happen (time exits at or after the deadline): guard
        move = int(r["side"]) * (rep.exit_price - rep.entry_price)
        swap = (move - rep.entry_charge_usd - rep.exit_charge_usd - m.commission_rt_per_oz
                - rep.sim_r * float(r["stop_dist"]))
        out.append((r["candidate_id"], pd.Timestamp(rep.exit_utc), rep.sim_r, rep.mid_r, rep.barrier,
                    rep.entry_price, rep.exit_price, rep.entry_charge_usd, rep.exit_charge_usd,
                    max(0.0, round(swap, 12)), float(rates[i]), m.version))
    res = pd.DataFrame(out, columns=cols)
    if len(res):
        res["label_exit_utc"] = pd.to_datetime(res["label_exit_utc"], utc=True)
    return res


# ---------------------------------------------------------------------------------------------- parity (C5)
PARITY_SPEC = "hr-parity-v2"
# the sr-v4 card's column bounds (prereg-2026-11-29-sr-v4-history-replay-filters.md rev 3, section 2, quant R2), plus
# the sample floor and the NaN-mask agreement this report adds (fail closed)
PARITY_MIN_N = 30            # paired decisions per (broker, tf, column)
PARITY_MASK_AGREE = 0.99     # share of decisions where both feeds agree on NaN or not
PARITY_MIN_RANK = 0.90       # Spearman rank correlation of the paired finite values (the sr-v3 A8 bar)
PARITY_MAX_MEAN_SD = 0.10    # |mean(dukascopy - broker)| in broker standard deviations (level)
PARITY_SD_RATIO = (0.8, 1.25)  # sd(dukascopy) / sd(broker) (scale)
PARITY_BROKERS: tuple[str, ...] = ("icm", "vantage")       # a column passes only at both (card: "at both brokers")
# sr-v4 card rev 3 (signed): the label-blind order (core-12, sr-v3 3.1 rev 8, then the rest of P30) and each arm's
# frozen column count c (side included). card_inputs = c + 1 (the intercept), never 0. F1A dropped (c 0), RB1H dropped
CORE_12: tuple[str, ...] = ("side", "tsmom_score", "dist_vwap48_atr", "rv_ratio", "er_30", "bb_z_20", "ret_16",
                            "ret_96", "donchian_pos_20", "adx14", "compression_8_96", "min_since_london_open")
CARD_C: dict[str, int] = {"Z1P": 6, "Z2P": 7, "Z9D": 6, "Z10D": 6, "Z5P": 6, "Z3D": 5, "S1B": 5, "S1A": 3, "RBR15": 2}


def parity_stats(duk: pd.DataFrame, brk: pd.DataFrame, columns: list[str] | tuple[str, ...]) -> dict[str, dict[str, Any]]:
    """Per column, Dukascopy vs broker feature rows on the same decisions (features only, never an outcome), and the
    pre-declared verdict: n >= PARITY_MIN_N, NaN masks agree on >= PARITY_MASK_AGREE, and on the finite pairs rank
    (Spearman >= PARITY_MIN_RANK), level (|mean diff| <= PARITY_MAX_MEAN_SD broker sd) and scale (sd ratio
    Dukascopy / broker inside PARITY_SD_RATIO) (sr-v4 card R2; a constant column: every pair equal). Anything not shown
    to agree fails (fail closed)."""
    j = duk.merge(brk, on="decision_utc", suffixes=("_d", "_b"))
    out: dict[str, dict[str, Any]] = {}
    for c in columns:
        a = j[f"{c}_d"].to_numpy(float) if f"{c}_d" in j else np.full(len(j), np.nan)
        b = j[f"{c}_b"].to_numpy(float) if f"{c}_b" in j else np.full(len(j), np.nan)
        fa, fb = np.isfinite(a), np.isfinite(b)
        both = fa & fb
        s: dict[str, Any] = {"n": int(len(j)), "n_finite": int(both.sum()),
                             "mask_agree": float((fa == fb).mean()) if len(j) else 0.0}
        why = []
        if len(j) < PARITY_MIN_N:
            why.append(f"n {len(j)} < {PARITY_MIN_N}")
        if s["mask_agree"] < PARITY_MASK_AGREE:
            why.append(f"NaN masks agree on {s['mask_agree']:.3f}")
        if both.sum() < PARITY_MIN_N:
            why.append(f"finite pairs {int(both.sum())} < {PARITY_MIN_N}")
        else:
            x, y = a[both], b[both]                          # x Dukascopy, y broker
            sd_b, sd_d = float(np.std(y)), float(np.std(x))
            s.update(sd_broker=sd_b, sd_dukascopy=sd_d, mean_diff=float(np.mean(x - y)),
                     mae=float(np.mean(np.abs(x - y))))
            if sd_b <= 1e-12 or sd_d <= 1e-12:
                s["rank_corr"] = 1.0 if np.allclose(x, y) else 0.0
                if not np.allclose(x, y):
                    why.append("constant on one feed, not equal on the other")
            else:
                s["rank_corr"] = float(pd.Series(x).rank().corr(pd.Series(y).rank()))
                s["mean_diff_sd"], s["sd_ratio"] = abs(s["mean_diff"]) / sd_b, sd_d / sd_b
                if s["rank_corr"] < PARITY_MIN_RANK:
                    why.append(f"rank corr {s['rank_corr']:.3f} < {PARITY_MIN_RANK}")
                if s["mean_diff_sd"] > PARITY_MAX_MEAN_SD:
                    why.append(f"mean diff {s['mean_diff_sd']:.3f} sd > {PARITY_MAX_MEAN_SD}")
                if not PARITY_SD_RATIO[0] <= s["sd_ratio"] <= PARITY_SD_RATIO[1]:
                    why.append(f"sd ratio {s['sd_ratio']:.3f} outside {PARITY_SD_RATIO}")
        s["pass"] = not why
        s["why"] = "; ".join(why) or "ok"
        out[c] = s
    return out


def passing_columns(report: dict[str, Any], broker: str, tf: str) -> set[str]:
    """The columns that passed for (broker, tf) in a parity report; none for a broker or tf it does not hold."""
    if report.get("spec") != PARITY_SPEC:
        raise ValueError(f"parity report spec {report.get('spec')!r} is not {PARITY_SPEC}")
    cell = report.get("brokers", {}).get(broker, {}).get(tf, {})
    return {c for c, s in cell.items() if s.get("pass") is True}


def passing_at_all_brokers(report: dict[str, Any], tf: str) -> set[str]:
    """Columns that passed at every broker of PARITY_BROKERS at `tf` (the card's "at both brokers")."""
    return set.intersection(*(passing_columns(report, b, tf) for b in PARITY_BROKERS))


def arm_parity(report: dict[str, Any], broker: str, tf: str, columns: list[str] | tuple[str, ...]) -> bool:
    """True only when EVERY column of `columns` passed for (broker, tf); a column the report never judged fails.
    `side` is not a feed feature and always passes."""
    ok = passing_columns(report, broker, tf) | {"side"}
    return bool(columns) and all(c in ok for c in columns)


def arm_order(report: dict[str, Any], arm: str, tf: str) -> dict[str, Any]:
    """The sr-v4 card's final order of `arm` (sections 2-3): the label-blind list core-12 then the rest of P30, every
    column that failed parity at either broker removed so the next takes its place, cut to the arm's frozen c.
    parity[arm] passes only when c passing columns fill it (every column of the final order passes at both brokers);
    otherwise the arm serves at the largest passing prefix count (`served_c`)."""
    from goldbot.research.sr_v3 import P30_REST
    c = CARD_C.get(arm, 0)
    ok = passing_at_all_brokers(report, tf) | {"side"}
    candidates = [x for x in (*CORE_12, *P30_REST) if x not in STRUCTURAL_NAN]
    order = [x for x in candidates if x in ok][:c]
    last = candidates.index(order[-1]) if order else -1
    return {"tf": tf, "c": c, "card_inputs": card_inputs(arm), "order": order, "served_c": len(order),
            "removed": [x for x in candidates[:last + 1] if x not in ok], "pass": c > 0 and len(order) == c}


def card_inputs(arm: str) -> int:
    """sr-v4 card R4: the arm's frozen column count c plus the intercept, never 0 (#534 reads it per arm)."""
    return int(CARD_C.get(arm, 0)) + 1


# ---------------------------------------------------------------------------------------------- store + loader
def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_rows(rows: pd.DataFrame, out_dir: Path, *, name: str, meta: dict[str, Any]) -> Path:
    """`rows` to <out_dir>/<name>.parquet (atomic) with <name>.json: sha256, counts per arm x tf, the seal."""
    assert_sealed(rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{name}.parquet"
    tmp = p.with_name(p.name + f".tmp{os.getpid()}")
    rows.to_parquet(tmp, index=False, compression="zstd")
    os.replace(tmp, p)
    counts = ({f"{a}|{t}": int(n) for a, t, n in rows.groupby(["arm", "tf"]).size().reset_index().itertuples(index=False)}
              if len(rows) else {})
    man = {**meta, "file": p.name, "sha256": _sha256(p), "rows": len(rows), "source": SOURCE,
           "seal": {"from": str(LEARN_FROM), "before": str(SEAL)}, "cost_model": COST_MODEL_VERSION,
           "replay_version": REPLAY_V2, "structural_nan": list(STRUCTURAL_NAN),
           "counts": counts}
    (out_dir / f"{name}.json").write_text(json.dumps(man, indent=1, sort_keys=True, default=str))
    return p


def load_history_rows(rows_dir: Path | str, *, broker: str, parity: Path | str, arm: str | None = None,
                      tf: str | None = None, names: tuple[str, ...] = ("rows_native", "rows_variants")) -> pd.DataFrame:
    """History rows for one broker's per-arm filter, in self_retrain's row shape (`design` reads them): the file's
    sha256 checked against its manifest, the seal re-asserted, STRUCTURAL_NAN and every column that did not pass
    parity at the row's timeframe at this broker AND at every PARITY_BROKERS broker (the card: "at both brokers")
    set to NaN (attrs["masked"] names them per tf). Columns follow
    self_retrain.load_rows: arm_id, tf, side, decision_utc, session_day, max_hold_s, label_sim_r, label_mid_r,
    label_exit_utc, plus `source` and `broker`. Training rows only: never out of sample, never evidence."""
    d = Path(rows_dir)
    p_par = Path(parity)
    if not p_par.exists():
        raise FileNotFoundError(f"no parity report at {p_par}: history rows are not admitted without one (quant C5)")
    report = json.loads(p_par.read_text())
    frames = []
    for name in names:
        p, man = d / f"{name}.parquet", d / f"{name}.json"
        if not p.exists():
            continue
        meta = json.loads(man.read_text())
        if meta.get("sha256") != _sha256(p):
            raise ValueError(f"{p.name}: sha256 differs from its manifest: refused")
        frames.append(pd.read_parquet(p))
    if not frames:
        raise FileNotFoundError(f"no history rows under {d}")
    rows = pd.concat(frames, ignore_index=True)
    if arm is not None:
        rows = rows[rows["arm"] == arm]
    if tf is not None:
        rows = rows[rows["tf"] == tf]
    rows = rows.reset_index(drop=True)
    for c in ("decision_utc", "horizon_end_utc", "label_exit_utc"):
        rows[c] = pd.to_datetime(rows[c], utc=True)
    assert_sealed(rows)
    masked: dict[str, list[str]] = {}
    for t in sorted(rows["tf"].astype(str).unique()):
        ok = (passing_columns(report, broker, t) & passing_at_all_brokers(report, t)) - set(STRUCTURAL_NAN)
        drop = sorted(c for c in sr.FEATURES if c not in ok)
        rows.loc[rows["tf"] == t, drop] = np.nan
        masked[t] = drop
    rows = rows.rename(columns={"arm": "arm_id"})
    rows["source"] = SOURCE
    rows["broker"] = broker
    rows["is_control"] = False
    rows.attrs["masked"] = masked
    return rows.sort_values(["decision_utc", "candidate_id"]).reset_index(drop=True)


__all__ = ["COST_MODEL_VERSION", "INPUTS_38", "LEARN_FROM", "PARITY_SPEC", "SEAL", "SOURCE", "STRUCTURAL_NAN",
           "HistoryCosts", "WindowBreach", "assert_sealed", "engine_feature_version", "engine_row", "engine_rows",
           "label_bars", "label_rows", "arm_order", "arm_parity", "card_inputs", "concat_rows", "drop_short_memory", "memory_of", "passing_at_all_brokers", "load_history_rows", "parity_stats", "passing_columns", "write_rows"]
