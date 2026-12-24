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
- Stop, target and hold follow the live engine (engine/exploration.py `_pending`): target = target_r x stop,
  max_hold_s = (max_bars + 1) x tf. Barriers are VOLATILITY-MATCHED (quant H1 on #542, sr-v4 card rev 4 section 2):
  "History barriers of `stop_usd` arms are volatility-matched: k(t) = L_tf(t) / L_REF[tf]. L_tf(t) is the median ATR14
  of the arm's decision bars over the 60 sessions before the decision (point in time). L_REF[tf] is the same statistic
  on the broker stores at 2026-11-06 (mean of icm and vantage), frozen in code with its input sha. stop = stop_usd.k,
  target = target_r.stop. The slippage prior and the commission are multiplied by k. The swap stays dated on the
  decision price. ATR-stop arms (RBR15) have k = 1. The training target is unchanged: gross r2 R at mid, clipped
  +-10 R. The literal-$ rows are one pre-declared sensitivity, reported and never selected." (`vol_level`, `vol_k`,
  L_REF; the literal-$ rows carry LITERAL_COST_MODEL and the default loader refuses them.) Corrected by the quant on
  #545: L_REF[tf] is the median ATR14 over EVERY session of the broker stores 2026-10-01..2026-11-06 (about 27
  sessions, not 60), mean of icm and vantage (`ref_level`, L_REF_SESSIONS); the +-25 % acceptance test covers the
  gap. A bar's session day is that of its open (`bar_session_day`).
- Parity (C5). History rows count toward a live cell only per (tf, column) that passed the Dukascopy vs broker
  feature parity at both brokers (`parity_stats`, scripts/research/history_replay_rows.py parity): the loader masks
  every other column to NaN and the structural pair always. With `arm` it returns that arm's card order only. A
  masked column is constant in a history-only fit (median imputation, 0 weight under L2); in a pooled live + history
  fit it is NOT neutral: it is attenuated and confounded with the source, so pooled fits use the arm's order only.

Market data, rows and the report's inputs stay local (~/tmp): never committed or published (ADR 0048).
"""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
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
COST_MODEL_VERSION = "hr-r2-vm-v2"                       # sr-v4 rev 4/5: vol-matched barriers and $ priors
LITERAL_COST_MODEL = "hr-r2-prior-v1"                    # literal-$ barriers: the pre-declared sensitivity only
VOL_SESSIONS = 60                                         # sessions before the decision in L_tf(t)
VOLMATCH_MAX = 0.25        # quant H1: |median history stop/ATR14 - live| / live per stop_usd arm, else the arm is refused
# arms whose STOP is structural / in ATR units: the stop itself is not multiplied by k, but k is computed for them and
# every dollar quantity is (costs, the $ stop band's edges): ADR 0114 decision 1 as amended (quant ruling 2 on #542)
ATR_STOP_ARMS: frozenset[str] = frozenset({"RBR15"})
# L_REF[tf] (quant correction on #545): the median ATR14 of the tf's decision bars over EVERY session of the broker
# stores from L_REF_SESSIONS[0] to L_REF_SESSIONS[1] (inclusive, about 27 sessions; not 60), mean of icm and vantage.
# Frozen; `scripts/research/history_replay_rows.py lref` recomputes it from the inputs whose sha256 are
# L_REF_INPUT_SHA and refuses a difference
L_REF_SESSIONS: tuple[str, str] = ("2026-10-01", "2026-11-06")
L_REF: dict[str, float] = {
    "15m": 6.962632177074553,
    "1h": 14.758479884101652,
    "1m": 1.5736798164114567,
    "2h": 20.261919148118498,
    "4h": 27.384457208438512,
    "5m": 3.808336954243493,
}
L_REF_INPUT_SHA: dict[str, str] = {
    "icm-demo_m1_2026-10.parquet": "290d486c56183edf06fc5c9bc9bd9971ecb8c417efb3e22e8381ffe45f785100",
    "icm-demo_m1_2026-11.parquet": "314e3bfaef8d2ec03c96f35ccaa45e61d24e33b8a49bb74ccb1438e099f6b983",
    "vantage-demo_m1_2026-10.parquet": "c53b6c35c5eb5a17c7b069ec233e83ba5b4331e94bfd54005ff6747dd048667c",
    "vantage-demo_m1_2026-11.parquet": "0f07f16bb86e243018dd65896d64628ca091cf019bf377294035b3ed5276219e",
}
# the inputs' fingerprint (sha256 of the sorted name -> sha256 map above): what s_ref_sha256 in every manifest records
REF_INPUTS_SHA256 = hashlib.sha256(json.dumps(L_REF_INPUT_SHA, sort_keys=True).encode()).hexdigest()
# s_REF[tf] (quant on #555, for the rev-5 spread match k . s_REF . spread_dec / S60): the median 1m decision-time
# quoted spread (ask_close - bid_close, the measure of spread_dec_usd and spread_s60_usd) over the L_REF_SESSIONS of the
# broker stores, mean of icm and vantage. One measure for every tf (the quote is a 1m quantity), recorded per tf because
# the trainer reads it per tf. Frozen; `history_replay_rows.py lref` recomputes it and refuses a difference
S_REF: dict[str, float] = {"1m": 0.08000000000015461, "5m": 0.08000000000015461, "15m": 0.08000000000015461}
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
# spread_paid_usd is a DIAGNOSTIC residual (quant F1 on #542: (label_mid_r - label_sim_r) x stop_dist less the entry and
# exit charges, commission and swap): the spread is already paid inside label_sim_r through the bid/ask path, so it is
# never subtracted from label_sim_r again. It can be slightly negative on one row (the bid/ask path may exit at another
# minute than the mid path) and is meaningful as a mean over rows, not per row
LABEL_COLS: tuple[str, ...] = ("label_exit_utc", "label_sim_r", "label_mid_r", "label_barrier", "entry_price",
                               "exit_price", "entry_charge_usd", "exit_charge_usd", "swap_usd", "dtb3_pct",
                               "spread_paid_usd", "stop_overshoot_usd", "cost_model_version")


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
    if "max_hold_s" in rows.columns and "horizon_end_utc" in rows.columns:
        # quant M2a: never trust a stored horizon; recompute it from decision + MAX_SEND_DELAY + max_hold_s
        again = sr.horizon_end(rows)
        stored = pd.DatetimeIndex(pd.to_datetime(rows["horizon_end_utc"], utc=True))
        if bool(np.asarray(stored < again).any()) or bool(np.asarray(again >= SEAL).any()):
            raise WindowBreach("a history row's stored horizon_end_utc is earlier than decision + delay + max_hold_s, "
                               f"or that horizon reaches {SEAL.date()}")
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


def engine_row(seen: pd.DataFrame, tf: str, at: pd.Timestamp,
               memory_minutes: int = fsnap.ENGINE_MINUTES) -> dict[str, Any] | None:
    """`feature_snapshots.decision_features` on minutes already restricted to those available at `at`, for the
    sr-v2 columns only. None with fewer than MIN_BARS decision bars (the engine builds no frame)."""
    complete = seen.tail(memory_minutes).reset_index(drop=True)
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


def engine_rows(minutes: pd.DataFrame, tf: str, decisions: pd.DatetimeIndex, *,
                memory_minutes: int = fsnap.ENGINE_MINUTES) -> pd.DataFrame:
    """The engine's sr-v2 row at each distinct decision: minutes counted from max(visible_at, available_utc) (a
    revised minute from its write time), the last `memory_minutes` of them (default: the engine's ENGINE_MINUTES).
    One row per decision, in time order."""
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
        r = engine_row(seen, tf, at, memory_minutes) or {}
        if r and pd.Timestamp(r["available_utc_max"]) > at:
            raise ValueError(f"look-ahead: a feature bar available at {r['available_utc_max']} > {at}")
        rows.append({"decision_utc": at, **{c: r.get(c) for c in cols[1:]},
                     "memory_minutes": min(len(seen), memory_minutes)})
    out = pd.DataFrame(rows, columns=cols)
    out["memory_minutes"] = out["memory_minutes"].astype(np.int64)
    for c in sr.FEATURES:
        out[c] = pd.to_numeric(out[c], errors="coerce").astype(float)
    return out


def engine_feature_version() -> str:
    """The version of the rows' feature subset (DECISION_FEATURES): the oracle record's `rows_feature_version`."""
    return feature_version(list(DECISION_FEATURES))


def serving_feature_version() -> str:
    """The version the engine stamps on every candidate's vector (`pipeline.DEFAULT_FEATURE_NAMES`): the oracle
    record's `feature_version` (`sr_v4.serving_feature_version`, #555 check_oracle)."""
    from goldbot.research.pipeline import DEFAULT_FEATURE_NAMES
    return feature_version(list(DEFAULT_FEATURE_NAMES))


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


# ---------------------------------------------------------------------------------------------- vol-matching (H1)
def atr14_bars(db: pd.DataFrame) -> np.ndarray:
    """ATR14 ($) of decision bars on mid prices (features.technical.atr, the engine's atr14)."""
    from goldbot.features.technical import atr
    return atr(mid(db).reset_index(drop=True), 14).to_numpy(dtype=float)


def bar_session_day(db: pd.DataFrame) -> np.ndarray:
    """The session day of each bar's open (`ts_utc`): a bar whose nominal close passes the 17:00 New York roll (the
    Friday 20:00 2h bar, closing at 22:00 on a market shut at 21:00) belongs to the session it traded in, never to a
    Saturday."""
    from goldbot.research.history_replay import session_day
    return np.asarray(session_day(utc_index(db["ts_utc"])).astype("datetime64[D]"))


def ref_spread(b1: pd.DataFrame, first_day: str, last_day: str) -> tuple[float, int]:
    """The median 1m quoted spread (ask_close - bid_close, the decision-time quote) of every session day in
    [first_day, last_day]; with the session count."""
    sp = (b1["ask_close"] - b1["bid_close"]).to_numpy(dtype=float)
    day = bar_session_day(b1)
    sel = np.isfinite(sp) & (day >= np.datetime64(first_day)) & (day <= np.datetime64(last_day))
    return float(np.median(sp[sel])), int(len(np.unique(day[sel])))


def ref_level(db: pd.DataFrame, first_day: str, last_day: str) -> tuple[float, int]:
    """The median ATR14 of the decision bars of every session day in [first_day, last_day]; with the session count."""
    a = atr14_bars(db)
    day = bar_session_day(db)
    sel = np.isfinite(a) & (day >= np.datetime64(first_day)) & (day <= np.datetime64(last_day))
    return float(np.median(a[sel])), int(len(np.unique(day[sel])))


STALE_QUOTE = pd.Timedelta(minutes=5)     # a decision's quote is at most 5 minutes old (sr_v4 ruling 1, #555)


def decision_quotes(bars_1m: pd.DataFrame, decisions: pd.DatetimeIndex) -> tuple[np.ndarray, np.ndarray]:
    """(spread_dec_usd, price_dec) of the last 1m bar available at each decision (ask_close - bid_close, their mean),
    through `asof_join` on max(visible_at, available_utc), at most STALE_QUOTE old: the rule of
    `sr_v4.decision_quotes` (#555), so history and the forward read take the same quote. NaN where none qualifies
    (a stale quote): the caller excludes and counts the row."""
    eff = utc_index(bars_1m["visible_at"])
    if "available_utc" in bars_1m.columns:
        eff = pd.DatetimeIndex(np.maximum(epoch_ns(eff), epoch_ns(utc_index(bars_1m["available_utc"]))), tz="UTC")
    right = pd.DataFrame({"available_utc": eff,
                          "q_spread": (bars_1m["ask_close"] - bars_1m["bid_close"]).to_numpy(float),
                          "q_mid": ((bars_1m["ask_close"] + bars_1m["bid_close"]) / 2).to_numpy(float)})
    left = pd.DataFrame({"ts_utc": pd.DatetimeIndex(decisions), "_pos": np.arange(len(decisions))})
    got = asof_join(left, right, tolerance=STALE_QUOTE).sort_values("_pos")
    return got["q_spread"].to_numpy(float), got["q_mid"].to_numpy(float)


def trailing_session_median(values: np.ndarray, day: np.ndarray, decisions: pd.DatetimeIndex, *, sessions: int,
                            min_sessions: int) -> tuple[np.ndarray, np.ndarray]:
    """Per decision, the median of `values` (one per bar, `day` its session day, bars in time order) over the
    `sessions` session days strictly before the decision's session day; (level, sessions used), NaN below
    `min_sessions`. Point in time: every bar read closed before the decision's session started."""
    from goldbot.research.history_replay import session_day
    ok = np.isfinite(values)
    days, bounds = np.unique(day[ok], return_index=True)           # bars in time order: each day is contiguous
    vals = values[ok]
    ends = np.append(bounds[1:], len(vals))
    dec_day = np.asarray(session_day(pd.DatetimeIndex(decisions)).astype("datetime64[D]"))
    pos = np.searchsorted(days, dec_day, side="left")
    level = np.full(len(dec_day), np.nan)
    used = np.minimum(pos, sessions).astype(np.int64)
    cache: dict[int, float] = {}
    for i, q in enumerate(pos):
        if q < min_sessions:
            continue
        q = int(q)
        if q not in cache:
            cache[q] = float(np.median(vals[bounds[q - min(q, sessions)]:ends[q - 1]]))
        level[i] = cache[q]
    return level, used


def vol_level(db: pd.DataFrame, decisions: pd.DatetimeIndex, *, sessions: int = VOL_SESSIONS,
              min_sessions: int | None = None) -> tuple[np.ndarray, np.ndarray]:
    """L_tf(t): the median ATR14 of the decision bars in the `sessions` session days before each decision's session
    day (point in time: every such bar closed, and its ATR read only earlier bars, before the decision). Returns
    (level, sessions used); NaN where fewer than `min_sessions` (default `sessions`) session days precede."""
    return trailing_session_median(atr14_bars(db), bar_session_day(db), decisions, sessions=sessions,
                                   min_sessions=sessions if min_sessions is None else min_sessions)


def spread_s60(b1: pd.DataFrame, decisions: pd.DatetimeIndex, *, sessions: int = VOL_SESSIONS) -> np.ndarray:
    """`spread_s60_usd` (quant on #555, for the rev-5 spread match k . s_REF . spread_dec / S60): the median 1m
    decision-time quoted spread (ask_close - bid_close, the measure of `spread_dec_usd`) over the `sessions` session
    days strictly before the decision's session day. NaN with fewer sessions."""
    spread = (b1["ask_close"] - b1["bid_close"]).to_numpy(dtype=float)
    return trailing_session_median(spread, bar_session_day(b1), decisions, sessions=sessions,
                                   min_sessions=sessions)[0]


def vol_k(arm: str, tf: str, level: np.ndarray) -> np.ndarray:
    """k(t) = L_tf(t) / L_REF[tf] for EVERY arm (ADR 0114 decision 1 as amended: a structural / ATR stop is not
    multiplied, but its costs and dollar band are)."""
    if tf not in L_REF:
        raise KeyError(f"no frozen L_REF for {tf}: history barriers cannot be volatility-matched")
    return np.asarray(level, dtype=float) / L_REF[tf]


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
    cost_model: str = COST_MODEL_VERSION                     # LITERAL_COST_MODEL for the literal-$ sensitivity

    def version(self) -> str:
        body = json.dumps({"prior": self.prior_usd, "comm": self.commission_rt_per_oz, "ml": self.markup_long_pct,
                           "ms": self.markup_short_pct, "tz": self.server_tz, "triple": self.triple_weekday,
                           "dtb3": hashlib.sha256(np.ascontiguousarray(
                               self.dtb3[["rate_pct"]].to_numpy(float)).tobytes()).hexdigest()[:12]},
                          sort_keys=True)
        if self.cost_model == COST_MODEL_VERSION:
            body += json.dumps({"l_ref": L_REF, "l_ref_sha": L_REF_INPUT_SHA}, sort_keys=True)
        return f"{self.cost_model}:{hashlib.sha256(body.encode()).hexdigest()[:12]}"

    def rate_pct(self, at: pd.DatetimeIndex) -> np.ndarray:
        """DTB3 (% a year) as of each instant, joined on availability only (NaN before the first publication)."""
        left = pd.DataFrame({"ts_utc": pd.DatetimeIndex(at), "_pos": np.arange(len(at))})
        got = asof_join(left, self.dtb3[["available_utc", "rate_pct"]]).sort_values("_pos")
        return got["rate_pct"].to_numpy(dtype=float)

    def model(self, *, start: pd.Timestamp, price: float, rate_pct: float, k: float = 1.0) -> ReplayCostsV2:
        """The r2 model of one row: the slippage prior on every leg and the commission, both x k (the row's volatility
        match; 1 for the literal-$ sensitivity), the dated swap at the row's own price (never scaled)."""
        if not (np.isfinite(k) and k > 0):
            raise ValueError(f"vol-match k {k} is not a finite positive number")
        night = price * 100.0 / 100.0 / 365.0                 # $/lot/night per 1 % a year (100 oz lots)
        swap = SwapSpec(long_usd_per_lot=-night * (rate_pct + self.markup_long_pct),
                        short_usd_per_lot=night * (rate_pct - self.markup_short_pct),
                        triple_weekday=self.triple_weekday, server_tz=self.server_tz)
        return ReplayCostsV2(broker="history", version=self.version(), effective_utc=start - pd.Timedelta(1, "ns"),
                             prior_usd=self.prior_usd * k, commission_rt_per_oz=self.commission_rt_per_oz * k,
                             swap=swap)


def stop_overshoot(b: pd.DataFrame, rep: Any, side: int, stop: float) -> float:
    """The stop's overshoot in an r2 stop fill ($/oz >= 0): the fill without it (the stop level, or the exit minute's
    gapped open when worse) less the fill with it; 0 for a target or time exit."""
    if rep.barrier != "stop":
        return 0.0
    minute = pd.Timestamp(rep.exit_utc) - pd.Timedelta(minutes=1)
    j = int(np.searchsorted(epoch_ns(utc_index(b["ts_utc"])), minute.value, side="left"))
    o = float(b[("bid_open" if side > 0 else "ask_open")].iloc[j])
    level = rep.entry_price - side * stop
    plain = min(level, o) if side > 0 else max(level, o)
    return max(0.0, side * (plain - rep.exit_price))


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
        m = costs.model(start=starts[i], price=float(close_mid[known]), rate_pct=float(rates[i]),
                        k=float(r.get("vol_k", 1.0)))
        rep = replay_label_v2(b.iloc[k0:k1], side=int(r["side"]), decision_utc=decision,
                              stop_dist=float(r["stop_dist"]), target_dist=float(r["target_dist"]),
                              max_hold_s=int(r["max_hold_s"]), tf=str(r["tf"]), costs=m, entry_delay_s=delay)
        if rep is None:
            continue
        if k1 >= len(b) and rep.barrier == "time" and pd.Timestamp(rep.exit_utc) < deadline:
            continue                                    # cannot happen (time exits at or after the deadline): guard
        side = int(r["side"])
        stop = float(r["stop_dist"])
        move = side * (rep.exit_price - rep.entry_price)
        swap = max(0.0, round(move - rep.entry_charge_usd - rep.exit_charge_usd - m.commission_rt_per_oz
                              - rep.sim_r * stop, 12))
        overshoot = stop_overshoot(b, rep, side, stop)
        # quant F1 on #542: the spread the bid/ask path actually paid (entry AND exit), as the residual of the path
        # against mid: (mid_r - sim_r) x stop less every other charge. The stop's overshoot sits in its fill price
        # (r2: exit_charge is 0 on a stop), so it is a charge here too, never spread. May be slightly negative when
        # the two paths exit at different minutes
        paid = ((rep.mid_r - rep.sim_r) * stop - rep.entry_charge_usd - rep.exit_charge_usd - overshoot
                - m.commission_rt_per_oz - swap)
        out.append((r["candidate_id"], pd.Timestamp(rep.exit_utc), rep.sim_r, rep.mid_r, rep.barrier,
                    rep.entry_price, rep.exit_price, rep.entry_charge_usd, rep.exit_charge_usd,
                    swap, float(rates[i]), paid, overshoot, m.version))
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
# columns kept out of every order whatever the report says, with the reason (quant L2 on #542)
ORDER_EXCLUDED: dict[str, str] = {"vol_of_vol_60": "passes icm 1m on the edge (level 0.092 sd, sd ratio 1.194); needs a "
                                                   "longer parity window (quant L2, #542)"}
# Z1P dropped at 0 K (quant ruling 1 on #542: vol-match 0.257 > 0.25); F1A and RB1H dropped earlier
CARD_C: dict[str, int] = {"Z2P": 7, "Z9D": 6, "Z10D": 6, "Z5P": 6, "Z3D": 5, "S1B": 5, "S1A": 3, "RBR15": 2}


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
    candidates = [x for x in (*CORE_12, *P30_REST) if x not in STRUCTURAL_NAN and x not in ORDER_EXCLUDED]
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


def ref_fields() -> dict[str, Any]:
    """The frozen references every manifest carries (names the sr-v4 trainer reads): s_ref per tf, s_ref_sha256, and
    L_REF with its sessions and input sha."""
    return {"s_ref": dict(S_REF), "s_ref_sha256": REF_INPUTS_SHA256, "l_ref": dict(L_REF),
            "l_ref_sha256": REF_INPUTS_SHA256,
            "l_ref_sessions": list(L_REF_SESSIONS), "l_ref_input_sha": dict(L_REF_INPUT_SHA)}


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
           "seal": {"from": str(LEARN_FROM), "before": str(SEAL)}, "cost_model": meta.get("cost_model", COST_MODEL_VERSION),
           "replay_version": REPLAY_V2, "structural_nan": list(STRUCTURAL_NAN), **ref_fields(),
           "counts": counts}
    (out_dir / f"{name}.json").write_text(json.dumps(man, indent=1, sort_keys=True, default=str))
    return p


def load_history_rows(rows_dir: Path | str, *, broker: str, parity: Path | str, expected_sha: Mapping[str, str],
                      arm: str | None = None, tf: str | None = None,
                      cost_model: str = COST_MODEL_VERSION, volmatch: Path | str | None = None) -> pd.DataFrame:
    """History rows for one broker's per-arm filter, in self_retrain's row shape (`design` reads them). Training rows
    only: never out of sample, never evidence.

    Provenance (quant M2 on #542): only the files named in `expected_sha` (name -> sha256, pinned by the fit's
    manifest) are read, and a file whose bytes differ is refused; the manifest's feature_version must equal the parity
    report's, its replay_version must be r2 and its cost model must start with `cost_model` (the literal-$
    sensitivity is read only by naming LITERAL_COST_MODEL). The seal is re-asserted with the horizon recomputed.
    Only the sr-v4 card arms (CARD_C) are returned (F1A, RB1H dropped). A timeframe with no column passing parity at
    both brokers (4h) is refused. Masking: STRUCTURAL_NAN and every column that did not pass at this broker and at
    every PARITY_BROKERS broker are NaN (attrs["masked"] per tf); with `arm`, only that arm's card order
    (`arm_order`) is returned and every other feature column is dropped (attrs["order"] per tf). Columns follow
    self_retrain.load_rows: arm_id, tf, side, decision_utc, session_day, max_hold_s, label_sim_r, label_mid_r,
    label_exit_utc, plus `source` and `broker`."""
    d = Path(rows_dir)
    p_par = Path(parity)
    if not p_par.exists():
        raise FileNotFoundError(f"no parity report at {p_par}: history rows are not admitted without one (quant C5)")
    report = json.loads(p_par.read_text())
    # quant H1 acceptance: a stop_usd arm whose vol-matched history stop is not in live ATR units (volmatch record,
    # `history_replay_rows.py volcheck`) is refused; the literal-$ sensitivity is never matched and needs no record
    failed_vm: set[str] = set()
    if cost_model == COST_MODEL_VERSION:
        if volmatch is None or not Path(volmatch).exists():
            raise FileNotFoundError("no volmatch record: vol-matched history rows are not admitted without one (H1)")
        vm = json.loads(Path(volmatch).read_text())
        failed_vm = {a for a, c in vm.get("arms", {}).items() if c.get("pass") is False}
        unjudged = {a for a in CARD_C if vm.get("arms", {}).get(a, {}).get("pass") is not True} - failed_vm
        failed_vm |= unjudged
    if not expected_sha:
        raise ValueError("expected_sha is empty: the fit must pin the sha256 of every rows file it reads")
    frames = []
    for name, want in expected_sha.items():
        if not name or Path(name).name != name or name in (".", ".."):
            raise ValueError(f"expected_sha key {name!r} is not a bare rows file name under {d}: refused")
        p, man = d / f"{name}.parquet", d / f"{name}.json"
        if not p.exists() or not man.exists():
            raise FileNotFoundError(f"{name}: pinned by the fit but not under {d}")
        got = _sha256(p)
        meta = json.loads(man.read_text())
        if got != want or meta.get("sha256") != got:
            raise ValueError(f"{p.name}: sha256 {got[:12]} is not the pinned {str(want)[:12]}: refused")
        if meta.get("feature_version") != report.get("feature_version"):
            raise ValueError(f"{p.name}: feature_version {meta.get('feature_version')!r} is not the parity report's "
                             f"{report.get('feature_version')!r}")
        if meta.get("replay_version") != REPLAY_V2:
            raise ValueError(f"{p.name}: replay_version {meta.get('replay_version')!r} is not {REPLAY_V2}")
        if not str(meta.get("cost_model", "")).startswith(cost_model):
            raise ValueError(f"{p.name}: cost model {meta.get('cost_model')!r} is not {cost_model}")
        frames.append(pd.read_parquet(p))
    rows = pd.concat(frames, ignore_index=True)
    rows = rows[rows["arm"].isin(set(CARD_C) - failed_vm)]
    if arm is not None:
        if arm not in CARD_C:
            raise ValueError(f"{arm} is not an sr-v4 card arm")
        if arm in failed_vm:
            raise ValueError(f"{arm}: vol-matched history stop not in live ATR units (H1 acceptance failed): refused")
        rows = rows[rows["arm"] == arm]
    if tf is not None:
        rows = rows[rows["tf"] == tf]
    rows = rows.reset_index(drop=True)
    for c in ("decision_utc", "horizon_end_utc", "label_exit_utc"):
        rows[c] = pd.to_datetime(rows[c], utc=True)
    assert_sealed(rows)
    masked: dict[str, list[str]] = {}
    orders: dict[str, list[str]] = {}
    for t in sorted(rows["tf"].astype(str).unique()):
        ok = (passing_columns(report, broker, t) & passing_at_all_brokers(report, t)) - set(STRUCTURAL_NAN)
        if not ok:
            raise ValueError(f"{t}: no column passed parity at both brokers: history rows at {t} are refused")
        drop = sorted(c for c in sr.FEATURES if c not in ok)
        rows.loc[rows["tf"] == t, drop] = np.nan
        masked[t] = drop
        if arm is not None:
            orders[t] = [c for c in arm_order(report, arm, t)["order"] if c in ok or c == "side"]
    if arm is not None:
        keep = {c for o in orders.values() for c in o}
        rows = rows.drop(columns=[c for c in sr.FEATURES if c not in keep])
        for t, o in orders.items():
            rows.loc[rows["tf"] == t, [c for c in keep if c not in o and c != "side"]] = np.nan
    rows = rows.rename(columns={"arm": "arm_id"})
    rows["source"] = SOURCE
    rows["broker"] = broker
    rows["is_control"] = False
    rows.attrs["masked"] = masked
    rows.attrs["order"] = orders
    rows.attrs["volmatch_refused"] = sorted(failed_vm)
    return rows.sort_values(["decision_utc", "candidate_id"]).reset_index(drop=True)


__all__ = ["ATR_STOP_ARMS", "COST_MODEL_VERSION", "L_REF", "LITERAL_COST_MODEL", "ORDER_EXCLUDED", "INPUTS_38", "LEARN_FROM", "PARITY_SPEC", "SEAL", "SOURCE", "STRUCTURAL_NAN",
           "HistoryCosts", "WindowBreach", "assert_sealed", "engine_feature_version", "engine_row", "engine_rows",
           "label_bars", "label_rows", "arm_order", "arm_parity", "atr14_bars", "card_inputs", "decision_quotes", "ref_fields", "serving_feature_version", "stop_overshoot", "ref_spread", "spread_s60", "trailing_session_median", "vol_k", "vol_level", "concat_rows", "drop_short_memory", "memory_of", "passing_at_all_brokers", "load_history_rows", "parity_stats", "passing_columns", "write_rows"]
