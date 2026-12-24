"""box-learn-v1 Stage A feature pool: the 97 columns of the frozen card's §B1
(docs/research/prereg-2026-12-15-box-learn-v1.md, frozen at 4e7a32611b26ca7b575e5abe8dffd93b03d615b4), per candidate,
point in time. Read-only research: nothing here reads a label or an outcome, sizes, gates or places an order.

Interface: `build_features(candidates, minutes, calendar=...)`. `candidates` carries decision_utc (the close of the
own-T bar t that broke the box), side (+1 / -1), tf (15m, 1h or 4h) and optionally level (the broken edge) and
box_top / box_bottom (the broken box), which are checked against the replica. `minutes` are the 1m bid/ask bars from
the start of the series (Dukascopy history from 2003: group F's maturity is counted from the first minute), with
`visible_at` (and `available_utc`; `visible_at` when absent). It returns the POOL columns, float64, in the
candidates' index.

Rung ladder: each candidate on T reads its own rung (k0) and the next three up {15m, 1h, 4h, 1d, 1w} (15m: 15m/1h/4h/
1d; 1h: 1h/4h/1d/1w; 4h: 4h/1d/1w, then a missing rung). A missing rung's columns are NaN (quant ruling 2,
2026-12-15): LightGBM takes NaN natively; the NN imputes the training-fold mean in the model lane, tf being the missing
flag; |rho| in stability selection is computed on rows where both columns are non-missing. A rung's value is that rung's last CLOSED bar at the decision:
its bars (resampled from the minutes, `available_utc` = the bar's `visible_at`, a corrected minute carries it later)
are joined with `asof_join` on `available_utc`. k0 is bar t itself (its close is the decision).

Minutes as known at the decision (quant ruling 7): a minute whose `visible_at` / `available_utc` is later than its
natural close (a correction or a late write) exists for a decision only from then on. Decisions are grouped by the
revisions known to them and each group is built on its own view (`_views`): the minutes without the later revisions,
the latest known version of each minute kept. History without revisions is one view (no cost).

C5 parity (card L264, quant ruling 4): `pool_parity` runs `history_rows.parity_stats` on the pool's D columns per
(broker, primary T) from Dukascopy and broker feature rows on the same decisions; `parity_failures` lists every
column that fails at ANY cell (a missing cell fails every column) and `mask_parity` sets those columns NaN at every T.
`tsmom_score` at 4h is structurally NaN (the engine's 90,000-minute memory < its 480-bar horizon) and is not judged
there, but it fails if either feed has a value.

Columns (names frozen in POOL). Interpretations of the card's short names are marked [i] (rev 1-2 text where it has
one); they are the principal's to confirm before the names and definitions go into the spec hash.
* A. Break geometry (k0; the replica's own-T sr_channel boxes in force at t, `arm_rules_redbox.crossing`, the farthest
  box crossed is the broken box; a = ATR14 of T, `technical.atr`, as the event and D_T use):
  box_height_atr = (top - bottom) / a; break_depth_h = side (close - broken edge) / height (box heights);
  [i] body_frac = side (close - open) / (high - low) of bar t (signed: < 0 a body against the break);
  [i] box_age_bars = bars the broken box (its exact top and bottom) has been in force without a break in the trace;
  [i] box_touches = bars of the last `sr_lookback` (300) up to t whose high or low lies in the box (the replica's
  touch count); n_boxes_crossed = boxes with close[t-1] <= top < close[t] (long; short mirrored);
  struct_stop_atr = side (close - structural stop) / a (stop: far side -/+ 0.1 a, the roster's);
  room_next_box_atr = side (next edge - close) / a (`next_edge`, broken box excluded; NaN = NO_NEXT_BOX);
  [i] room_opp_box_atr = side (close - nearest box edge behind the close, broken box excluded) / a;
  room_htf_box_atr = side (next box edge of the k1 rung beyond the close - close) / a (the X_htf level).
* B. Money flow (`smc_replica.money_flow`, n 12 on tick counts) at k0..k3: mfi; [i] mfi_turn = sign(mfi_p - mfi_p-1)
  (rev 1 "sign of delta", unsigned); [i] mfi_minmax5 = min of mfi over the rung's bars p-4..p for a long, max for a
  short (the roster's read; one column per rung, as the count of 13 requires); mfi_ok_k0 = the roster's money-flow
  confirmation (`box_break_close`: min <= 30 and turning up for a long, mirrored).
* B'. The six `mfi_signals.COLUMNS` at k0 and k1, as computed (bullish +1 / bearish -1, not side-signed).
* C. Structure at k0..k3: trend_swing_s = side x the replica's swing trend; [i] box_pos_atr = position of the decision
  close against that rung's boxes in that rung's ATR14 (rev 1: "in / above / below, distance in that rung's ATR"):
  0 inside a box, else side (close - nearest edge of the nearest box) / ATR (> 0: the box lies behind the trade);
  [i] atr_ratio = ATR14 / ATR100 of that rung (the repo's `atr_ratio_14_100`).
* C'. golden_zone (close strictly between the 50 % and 61.8 % retracement of the last 50 bars), trend_not_against
  (swing trend != -side), roster_rule (`box_break_close.decide` takes the side at t): 1.0 / 0.0.
* D. (quant ruling 1: accepted) The 37 market columns of the sr-v2 history rows: `self_retrain.FEATURES` less `history_rows.STRUCTURAL_NAN`
  (FEATURES has 39; the card's 37 are the 37 of `history_rows.INPUTS_38`), built exactly as the engine serves them
  (`history_rows.engine_rows`), the self_retrain SIGNED columns centred and signed by side (`self_retrain.design`).
* E. tier1_event_2h: a scheduled tier-1 calendar-v1 event within +-2 h of the decision, as known at the decision
  (a row counts from its `available_utc` until the event's next row, the blackout rule of `arm_rules.blackout_windows`);
  NaN before the calendar's first row (calendar-v1 starts 2010: 2003-09 decisions have no value).
* F. Key zones (`key_levels`, the book in force at the decision; zones of 15m-1w swings, previous day/week/month
  high-low, $50/$100): kz_with_* / kz_against_* = distance (ATR(14, 1d)) and strength_pct of the nearest zone with the
  trade (support at or below the close for a long, resistance above it for a short) and against it (the other side),
  as `key_level_frame` gives them; of the nearest zone ahead (the against zone): kz_ahead_tf_rank (`key_levels.TF_RANK`
  of its top timeframe, 0 = round number only) and kz_ahead_touches; [i] kz_edge_confluence = 1 when a zone's
  [lo, hi] lies within 0.25 ATR(1d) of the broken edge; kz_room_minus_box_atr = side (ahead zone price - close) / a -
  room_next_box_atr; [i] kz_break_crossed80 = 1 when a zone of strength_pct >= 80 has its price between close[t-1]
  (inclusive) and close[t] in the break's direction (NaN while strength_pct warms up). All nine are NaN until the book
  has KZ_MATURE_DAYS (540) of history (2004-07 for the 2003 series).

Point in time: own-T and rung values are causal recursions over bars closed by the decision; the per-event prefix
truncation test (tests/test_box_learn_features.py) holds every value bit-identical when every minute after the
decision is cut. Market data never enters the repo: callers read it from the local raw dir (ADR 0048).
"""
from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from typing import Any, NamedTuple

import numpy as np
import pandas as pd

from goldbot.data import holdout_guard
from goldbot.data.resample import mid, resample_bars
from goldbot.data.store import asof_join
from goldbot.data.timeutil import epoch_ns, utc_index
from goldbot.features import key_levels as kl
from goldbot.features import smc_replica as smc
from goldbot.features.mfi_signals import COLUMNS as MFI_SIGNALS
from goldbot.features.mfi_signals import mfi_signals
from goldbot.features.technical import atr
from goldbot.research import arm_rules_redbox as rb
from goldbot.research import feature_snapshots as fsnap
from goldbot.research import history_rows as HR
from goldbot.research import self_retrain as sr
from goldbot.research.model import check_feature_cap
from goldbot.specialists import box_break_close as bbc

CARD = "docs/research/prereg-2026-12-15-box-learn-v1.md"
CARD_SHA = "4e7a32611b26ca7b575e5abe8dffd93b03d615b4"
RUNGS: tuple[str, ...] = ("15m", "1h", "4h", "1d", "1w")
PRIMARY_TFS: tuple[str, ...] = ("15m", "1h", "4h", "1d")
N_RUNGS = 4
# Group D memory. The engine holds 90,000 minutes, about 65 daily bars, under its MIN_BARS of 120: a 1d row would always
# be empty. 1d reads about 300 trading days instead; serving 1d live needs the same memory (round 2, 2026-12-24).
MARKET_MEMORY = {"1d": 414_000}
P = smc.DEFAULT_PARAMS
ATR_N, ATR_SLOW = 14, 100
EVENT_WINDOW = pd.Timedelta(hours=2)
CONFLUENCE_ATR1D = 0.25
STRONG_PCT = 80.0
KZ_MATURE_DAYS = kl.MATURE_DAYS
MODEL_EXTRAS: tuple[str, ...] = ("side", "tf", "template_id")     # §B1 inputs beyond the selected pool columns


def _k(names: Iterable[str], rungs: Iterable[int]) -> tuple[str, ...]:
    rs = tuple(rungs)
    return tuple(f"{n}_k{r}" for n in names for r in rs)


GROUPS: dict[str, tuple[str, ...]] = {
    "A": ("box_height_atr", "break_depth_h", "body_frac", "box_age_bars", "box_touches", "n_boxes_crossed",
          "struct_stop_atr", "room_next_box_atr", "room_opp_box_atr", "room_htf_box_atr"),
    "B": (*_k(("mfi", "mfi_turn", "mfi_minmax5"), range(N_RUNGS)), "mfi_ok_k0"),
    "B'": _k(MFI_SIGNALS, (0, 1)),
    "C": _k(("trend_swing_s", "box_pos_atr", "atr_ratio"), range(N_RUNGS)),
    "C'": ("golden_zone", "trend_not_against", "roster_rule"),
    "D": tuple(c for c in sr.FEATURES if c not in HR.STRUCTURAL_NAN),
    "E": ("tier1_event_2h",),
    "F": ("kz_with_dist_atr", "kz_with_strength_pct", "kz_against_dist_atr", "kz_against_strength_pct",
          "kz_ahead_tf_rank", "kz_ahead_touches", "kz_edge_confluence", "kz_room_minus_box_atr", "kz_break_crossed80"),
}
POOL: tuple[str, ...] = tuple(c for g in GROUPS.values() for c in g)
if len(POOL) != 97 or len(set(POOL)) != 97:                         # the card's pool, refused at import otherwise
    raise RuntimeError(f"box-learn-v1 pool must be 97 distinct columns, got {len(POOL)}")


def assert_model_inputs(names: Collection[str]) -> None:
    """Refuse a model input set that is not POOL columns plus MODEL_EXTRAS, repeats a name, or exceeds the 40-column
    cap (`model.check_feature_cap`; NN 37 + side + tf = 39, LightGBM + template_id = 40)."""
    seen: set[str] = set()
    for n in names:
        if n in seen:
            raise ValueError(f"model input {n!r} listed twice")
        seen.add(n)
    unknown = [n for n in names if n not in POOL and n not in MODEL_EXTRAS]
    if unknown:
        raise ValueError(f"model inputs {unknown} are not in the box-learn-v1 pool (card §B1)")
    check_feature_cap(list(names))


def ladder(tf: str) -> tuple[str | None, ...]:
    """The rungs k0..k3 of a primary timeframe; None = a missing rung (above 1w)."""
    if tf not in PRIMARY_TFS:
        raise ValueError(f"box-learn-v1 models the primary timeframes {PRIMARY_TFS} only, not {tf!r}")
    i = RUNGS.index(tf)
    return tuple(RUNGS[i + r] if i + r < len(RUNGS) else None for r in range(N_RUNGS))


# ------------------------------------------------------------------------------------------------ rung frames
class RungFrame(NamedTuple):
    """One rung's closed bars (mid, `available_utc`) and the per-bar arrays the features read, by bar position."""
    tf: str
    bars: pd.DataFrame
    o: np.ndarray
    h: np.ndarray
    lo: np.ndarray
    c: np.ndarray
    atr14: np.ndarray
    atr_ratio: np.ndarray
    mfi: np.ndarray
    signals: np.ndarray            # (n, 6) MFI_SIGNALS
    trend: np.ndarray
    f1: np.ndarray
    f2: np.ndarray
    trace: list[tuple[np.ndarray, np.ndarray]]


def rung_frame(minutes: pd.DataFrame, tf: str) -> RungFrame:
    """`tf` bars of `minutes` from the first minute on, with every per-bar input of the pool."""
    bars = mid(resample_bars(minutes, tf)) if len(minutes) else pd.DataFrame(
        columns=["ts_utc", "visible_at", "open", "high", "low", "close", "spread", "tick_count"])
    bars = bars.reset_index(drop=True)
    bars["available_utc"] = pd.to_datetime(bars["visible_at"], utc=True)
    o, h, lo, c = (bars[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    n = len(bars)
    trace: list[tuple[np.ndarray, np.ndarray]] = []
    if n == 0:
        e = np.empty(0)
        return RungFrame(tf, bars, o, h, lo, c, e, e, e, np.empty((0, len(MFI_SIGNALS))), e, e, e, trace)
    a14 = atr(bars, ATR_N).to_numpy(dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = a14 / atr(bars, ATR_SLOW).to_numpy(dtype=float)
    frame = smc.replica_frame(bars, P)
    m = frame["mfi"].to_numpy(dtype=float)
    sig = mfi_signals(m, h, lo).to_numpy(dtype=float)
    smc.sr_channel_breaks(o, h, lo, c, P.sr_pivot_len, P.sr_width_pct, P.sr_max_channels, P.sr_lookback,
                          P.sr_range_window, trace)
    return RungFrame(tf, bars, o, h, lo, c, a14, ratio, m, sig, frame["trend_swing"].to_numpy(dtype=float),
                     frame["range_f1_dist_atr"].to_numpy(dtype=float), frame["range_f2_dist_atr"].to_numpy(dtype=float),
                     trace)


def rung_frames(minutes: pd.DataFrame, tfs: Iterable[str]) -> dict[str, RungFrame]:
    return {tf: rung_frame(minutes, tf) for tf in dict.fromkeys(tfs)}


def _positions(rung: RungFrame, decisions: pd.DatetimeIndex) -> np.ndarray:
    """Per decision, the position of the rung's last bar with available_utc <= decision (asof_join); -1 = none."""
    right = pd.DataFrame({"available_utc": rung.bars["available_utc"], "pos": np.arange(len(rung.bars), dtype=float)})
    left = pd.DataFrame({"ts_utc": decisions, "row": np.arange(len(decisions))})
    j = asof_join(left, right).sort_values("row")
    pos = j["pos"].to_numpy(dtype=float)
    return np.where(np.isfinite(pos), pos, -1).astype(np.int64)


# ------------------------------------------------------------------------------------------------ per-rung columns
def _sign(x: float) -> float:
    return float(np.sign(x)) if np.isfinite(x) else np.nan


def _box_pos(tops: np.ndarray, bots: np.ndarray, close: float, a: float, side: int) -> float:
    if not len(tops) or not (np.isfinite(a) and a > 0):
        return np.nan
    if ((bots <= close) & (close <= tops)).any():
        return 0.0
    edge = np.where(close > tops, tops, bots)
    k = int(np.argmin(np.abs(close - edge)))
    return float(side * (close - edge[k]) / a)


def _rung_values(r: RungFrame | None, p: int, side: int, close: float, out: dict[str, float], k: int) -> None:
    """B and C at rung k (and B' at k0, k1) from bar position p of rung r."""
    names = [f"{n}_k{k}" for n in ("mfi", "mfi_turn", "mfi_minmax5", "trend_swing_s", "box_pos_atr", "atr_ratio")]
    sig_names = [f"{n}_k{k}" for n in MFI_SIGNALS] if k <= 1 else []
    if r is None or p < 0:                       # a missing rung (4h's k3) or no closed bar yet: NaN
        for n in (*names, *sig_names):
            out[n] = np.nan
        return
    m = r.mfi
    w = m[p - bbc.MFI_WINDOW + 1:p + 1] if p >= bbc.MFI_WINDOW - 1 else np.empty(0)
    ext = np.nan
    if np.isfinite(w).any():
        ext = float(np.nanmin(w) if side > 0 else np.nanmax(w))
    tops, bots = (np.asarray(x, dtype=float) for x in r.trace[p])
    vals = [float(m[p]), _sign(m[p] - m[p - 1]) if p >= 1 else np.nan, ext, float(side * r.trend[p]),
            _box_pos(tops, bots, close, float(r.atr14[p]), side), float(r.atr_ratio[p])]
    out.update(zip(names, vals, strict=True))
    out.update(zip(sig_names, (float(x) for x in r.signals[p]), strict=False))


# ------------------------------------------------------------------------------------------------ group A, C'
def _box_age(trace: list[tuple[np.ndarray, np.ndarray]], t: int, top: float, bot: float) -> float:
    j = t
    while j > 0:
        prev, cur = trace[j - 1], trace[j]
        if not (prev[0] is cur[0] and prev[1] is cur[1]):
            pt, pb = np.asarray(prev[0], dtype=float), np.asarray(prev[1], dtype=float)
            if not ((pt == top) & (pb == bot)).any():
                break
        j -= 1
    return float(t - j)


def _own(r: RungFrame, t: int, side: int, level: float | None) -> tuple[dict[str, float], int, float]:
    """Groups A (less room_htf), B's mfi_ok_k0 and C' at own-T bar t; (values, broken box, ATR_T)."""
    tops, bots = (np.asarray(x, dtype=float) for x in r.trace[t])
    c, o, a = float(r.c[t]), float(r.o[t]), float(r.atr14[t])
    prev = float(r.c[t - 1]) if t >= 1 else np.nan
    s, k = rb.crossing(prev, c, tops, bots)
    edge = (tops[k] if side > 0 else bots[k]) if k >= 0 else np.nan
    if s != side or not (np.isfinite(a) and a > 0) or (
            level is not None and not np.isclose(edge, level, rtol=0.0, atol=1e-9 * max(1.0, abs(level)))):
        raise ValueError(f"{r.tf} bar {r.bars['visible_at'].iloc[t]} side {side}: not a break and close of the "
                         f"replica boxes in force (crossing {s}, edge {edge}, level {level})")
    top, bot = float(tops[k]), float(bots[k])
    height = top - bot
    stop = bot - bbc.BUFFER_ATR * a if side > 0 else top + bbc.BUFFER_ATR * a
    rng = float(r.h[t] - r.lo[t])
    a0 = max(0, t - P.sr_lookback)
    hw, lw = r.h[a0:t + 1], r.lo[a0:t + 1]
    touches = int((((hw >= bot) & (hw <= top)) | ((lw >= bot) & (lw <= top))).sum())
    crossed = int(((prev <= tops) & (c > tops)).sum() if side > 0 else ((prev >= bots) & (c < bots)).sum())
    nxt = rb.next_edge(tops, bots, c, side, k)
    opp = rb.next_edge(tops, bots, c, -side, k)
    m = r.mfi
    w = m[max(0, t - bbc.MFI_WINDOW + 1):t + 1]
    mfi_ok = 0.0
    if t >= 1 and np.isfinite(m[t]) and np.isfinite(m[t - 1]) and np.isfinite(w).any():
        mfi_ok = float(np.nanmin(w) <= bbc.MFI_LOW and m[t] > m[t - 1]) if side > 0 else \
            float(np.nanmax(w) >= bbc.MFI_HIGH and m[t] < m[t - 1])
    f1, f2 = float(r.f1[t]), float(r.f2[t])
    golden = float(np.isfinite(f1) and np.isfinite(f2) and f1 * f2 < 0)
    rule = bbc.decide(t, r.o, r.c, m, r.atr14, tops, bots, float(r.trend[t]), f1, f2)
    vals = {
        "box_height_atr": height / a, "break_depth_h": side * (c - edge) / height if height > 0 else np.nan,
        "body_frac": side * (c - o) / rng if rng > 0 else np.nan, "box_age_bars": _box_age(r.trace, t, top, bot),
        "box_touches": float(touches), "n_boxes_crossed": float(crossed), "struct_stop_atr": side * (c - stop) / a,
        "room_next_box_atr": side * (nxt - c) / a, "room_opp_box_atr": side * (c - opp) / a,
        "mfi_ok_k0": mfi_ok, "golden_zone": golden, "trend_not_against": float(r.trend[t] != -side),
        "roster_rule": float(rule == side)}
    return vals, k, a


# ------------------------------------------------------------------------------------------------ group E
def event_flag(decisions: pd.DatetimeIndex, calendar: pd.DataFrame) -> np.ndarray:
    """1.0 when a scheduled tier-1 event lies within +-EVENT_WINDOW of the decision as known then, else 0.0; NaN
    before the calendar's first tier-1 row is available (no coverage)."""
    dec = epoch_ns(utc_index(pd.Series(decisions)))
    cal = calendar[calendar["tier"].astype(int) == 1]
    if cal.empty:
        return np.full(len(dec), np.nan)
    av = epoch_ns(utc_index(cal["available_utc"]))
    ev = epoch_ns(utc_index(cal["event_utc"]))
    c = pd.DataFrame({"id": cal["event_id"].to_numpy(), "av": av, "ev": ev,
                      "sched": (cal["status"].astype(str) == "scheduled").to_numpy()}).sort_values(["id", "av"],
                                                                                                    kind="stable")
    nxt = c.groupby("id", sort=False)["av"].shift(-1).to_numpy(dtype=float)
    valid_to = np.full(len(nxt), np.iinfo(np.int64).max, dtype=np.int64)
    valid_to[~np.isnan(nxt)] = nxt[~np.isnan(nxt)].astype(np.int64)
    w = EVENT_WINDOW.value
    lo = np.maximum(c["ev"].to_numpy() - w, c["av"].to_numpy())
    hi = np.minimum(c["ev"].to_numpy() + w, valid_to)
    keep = c["sched"].to_numpy() & (lo <= hi)
    lo_s, hi_s = np.sort(lo[keep]), np.sort(hi[keep])
    inside = np.searchsorted(lo_s, dec, side="right") - np.searchsorted(hi_s, dec, side="left")
    out = (inside > 0).astype(float)
    out[dec < int(av.min())] = np.nan
    return out


# ------------------------------------------------------------------------------------------------ group F
class ZoneBook(NamedTuple):
    zones: kl.Clusters
    pct: np.ndarray
    atr_1d: float
    close: float
    pct_ready: bool
    mature: bool


def zone_books(minutes: pd.DataFrame, times: pd.DatetimeIndex) -> list[ZoneBook | None]:
    """The full key-zone book in force at each of `times` (increasing), as `key_levels.key_level_frames` evaluates it
    (the same walk over the 15m evaluation grid, every zone kept): None while ATR(1d) warms up."""
    raw = kl._raw(minutes)
    row_vis = epoch_ns(times)
    out: list[ZoneBook | None] = [None] * len(row_vis)
    if not len(row_vis) or not len(raw):
        return out
    base_vis = epoch_ns(utc_index(raw["visible_at"]))
    inp = kl._inputs(raw)
    src = np.searchsorted(base_vis, row_vis, side="right") - 1
    close = np.where(src >= 0, inp.base_close[np.clip(src, 0, None)], np.nan)
    mature = row_vis - inp.start_ns >= KZ_MATURE_DAYS * kl.DAY_NS
    ev = np.searchsorted(inp.grid_vis, row_vis, side="right") - 1
    bounds = np.searchsorted(ev, np.arange(len(inp.grid_vis) + 1), side="left")
    first = kl._first_of_day(inp.grid_vis)
    pool = kl._Pool()
    active = np.empty(0, dtype=np.int64)
    ptr = 0
    for k in range(len(inp.grid_vis)):
        e = inp.grid_vis[k]
        hi_ptr = int(np.searchsorted(inp.c_known, e, side="right"))
        active = np.concatenate((active[inp.c_expire[active] > e], np.arange(ptr, hi_ptr)))
        ptr = hi_ptr
        r0, r1 = int(bounds[k]), int(bounds[k + 1])
        if not first[k] and r0 == r1:
            continue
        if first[k]:
            pool.roll(int(e // kl.DAY_NS))
        z = kl._book(inp, k, active)
        if z is None:
            continue
        pct = pool.pct(z.strength)
        if first[k]:
            pool.days.append((int(e // kl.DAY_NS), z.strength))
        for r in range(r0, r1):
            out[r] = ZoneBook(z, pct, float(inp.atr_1d[k]), float(close[r]), pool.sorted is not None, bool(mature[r]))
    return out


def _zone_values(b: ZoneBook | None, side: int, edge: float, prev: float, c: float, a: float,
                 room_box: float) -> list[float]:
    names = GROUPS["F"]
    if b is None or not b.mature or not len(b.zones.price):
        return [np.nan] * len(names)
    z, x, a1 = b.zones, b.close, b.atr_1d
    i = int(np.searchsorted(z.price, x, side="right"))
    res = i if i < len(z.price) else -1
    sup = i - 1 if i > 0 else -1
    with_, against = (sup, res) if side > 0 else (res, sup)

    def dist(j: int) -> float:
        if j < 0:
            return np.nan
        return float((z.price[j] - x) / a1 if j == res else (x - z.price[j]) / a1)

    def pct(j: int) -> float:
        return float(b.pct[j]) if j >= 0 else np.nan

    rank = float(kl._TOP_RANK[int(z.bits[against]) & kl._TF_MASK]) if against >= 0 else np.nan
    touches = float(z.touches[against]) if against >= 0 else np.nan
    gap = np.maximum(np.maximum(z.lo - edge, edge - z.hi), 0.0)
    confl = float((gap <= CONFLUENCE_ATR1D * a1).any())
    room_zone = side * (z.price[against] - c) / a if against >= 0 else np.nan
    crossed = np.nan
    if b.pct_ready:
        lo_, hi_ = (prev, c) if side > 0 else (c, prev)
        hit = (z.price >= lo_) & (z.price < hi_) if side > 0 else (z.price > lo_) & (z.price <= hi_)
        crossed = float((hit & (b.pct >= STRONG_PCT)).any())
    return [dist(with_), pct(with_), dist(against), pct(against), rank, touches, confl,
            float(room_zone - room_box), crossed]


# ------------------------------------------------------------------------------------------------ the build
def _minutes(minutes: pd.DataFrame) -> pd.DataFrame:
    m = minutes.sort_values("ts_utc", kind="stable").reset_index(drop=True)
    if "available_utc" not in m.columns:
        m = m.assign(available_utc=pd.to_datetime(m["visible_at"], utc=True))
    holdout_guard.refuse(m, what="box-learn-v1 feature minutes")
    return m


def _effective_ns(m: pd.DataFrame) -> np.ndarray:
    vis = epoch_ns(utc_index(m["visible_at"]))
    return np.maximum(vis, epoch_ns(utc_index(m["available_utc"])))


def _views(m: pd.DataFrame, dec: pd.DatetimeIndex) -> list[tuple[np.ndarray, pd.DataFrame]]:
    """(candidate rows, minutes as known to them): one view per number of revisions known at the decisions."""
    eff = _effective_ns(m)
    late = eff > epoch_ns(utc_index(m["ts_utc"])) + 60 * 10**9
    if not late.any():
        return [(np.arange(len(dec)), m)]
    rev = np.unique(eff[late])
    known = np.searchsorted(rev, epoch_ns(dec), side="right")
    out = []
    for k in np.unique(known):
        keep = ~late | (eff <= (rev[k - 1] if k > 0 else np.iinfo(np.int64).min))
        v = m[keep].assign(_eff=eff[keep]).sort_values(["ts_utc", "_eff"], kind="stable")
        v = v.drop_duplicates("ts_utc", keep="last").drop(columns="_eff").reset_index(drop=True)
        out.append((np.flatnonzero(known == k), v))
    return out


def build_features(candidates: pd.DataFrame, minutes: pd.DataFrame, *, calendar: pd.DataFrame,
                   rungs: Mapping[str, RungFrame] | None = None) -> pd.DataFrame:
    """The POOL columns per candidate (module docstring), each from the minutes as known at its decision. `rungs`
    (from `rung_frames` on the same minutes) skips their rebuild; refused when the minutes hold revisions."""
    need = {"decision_utc", "side", "tf"} - set(candidates.columns)
    if need:
        raise ValueError(f"candidates lack {sorted(need)}")
    m = _minutes(minutes)
    dec = pd.DatetimeIndex(pd.to_datetime(candidates["decision_utc"], utc=True))
    holdout_guard.refuse(pd.Series(dec), what="box-learn-v1 candidates")
    views = _views(m, dec)
    if len(views) == 1 and views[0][1] is m:
        return _build(candidates, m, dec, calendar, rungs)
    if rungs:
        raise ValueError("prebuilt rungs cannot be used: the minutes hold revised minutes (built per view instead)")
    out = pd.DataFrame(np.nan, index=candidates.index, columns=list(POOL))
    for rows, view in views:
        part = _build(candidates.iloc[rows], view, dec[rows], calendar, None)
        out.iloc[rows] = part.to_numpy()
    return out.astype(np.float64)


def _build(candidates: pd.DataFrame, m: pd.DataFrame, dec: pd.DatetimeIndex, calendar: pd.DataFrame,
           rungs: Mapping[str, RungFrame] | None) -> pd.DataFrame:
    side = candidates["side"].astype(int).to_numpy()
    if not np.isin(side, (-1, 1)).all():
        raise ValueError("side must be +1 or -1")
    tfs = candidates["tf"].astype(str).to_numpy()
    lads = {tf: ladder(tf) for tf in dict.fromkeys(tfs)}
    want = [r for lad in lads.values() for r in lad if r is not None]
    built = dict(rungs or {})
    for tf in dict.fromkeys(want):
        if tf not in built:
            built[tf] = rung_frame(m, tf)
    pos = {tf: _positions(built[tf], dec) for tf in dict.fromkeys(want)}
    level = candidates["level"].astype(float).to_numpy() if "level" in candidates.columns else None
    zorder = np.argsort(epoch_ns(dec), kind="stable")
    books_sorted = zone_books(m, dec[zorder])
    books: list[ZoneBook | None] = [None] * len(dec)
    for j, i in enumerate(zorder):
        books[int(i)] = books_sorted[j]
    rows: list[dict[str, float]] = []
    for i in range(len(dec)):
        tf, s = str(tfs[i]), int(side[i])
        lad = lads[tf]
        own = built[tf]
        t = int(pos[tf][i])
        if t < 0 or own.bars["available_utc"].iloc[t] != dec[i]:
            raise ValueError(f"candidate {i}: decision {dec[i]} is not a {tf} bar close")
        vals, _k_box, a = _own(own, t, s, None if level is None else float(level[i]))
        c = float(own.c[t])
        for kk, rtf in enumerate(lad):
            _rung_values(built[rtf] if rtf else None, int(pos[rtf][i]) if rtf else -1, s, c, vals, kk)
        h1 = lad[1]
        p1 = int(pos[h1][i]) if h1 else -1
        htf = np.nan
        if h1 and p1 >= 0:
            tt, bb = (np.asarray(x, dtype=float) for x in built[h1].trace[p1])
            htf = s * (rb.next_edge(tt, bb, c, s, -1) - c) / a
        vals["room_htf_box_atr"] = htf
        edge = float(own.trace[t][0][_k_box] if s > 0 else own.trace[t][1][_k_box])
        prev = float(own.c[t - 1])
        vals.update(zip(GROUPS["F"], _zone_values(books[i], s, edge, prev, c, a, vals["room_next_box_atr"]),
                        strict=True))
        rows.append(vals)
    out = pd.DataFrame(rows, index=candidates.index, columns=[c for c in POOL if c not in GROUPS["D"] + GROUPS["E"]])
    market = _market(m, dec, tfs, side)
    for col in GROUPS["D"]:
        out[col] = market[col].to_numpy(dtype=float)       # positional: candidates may carry any index
    out["tier1_event_2h"] = event_flag(dec, calendar)
    return out[list(POOL)].astype(np.float64)


def _market(m: pd.DataFrame, dec: pd.DatetimeIndex, tfs: np.ndarray, side: np.ndarray) -> pd.DataFrame:
    """Group D: the engine's sr-v2 row at each decision (`history_rows.engine_rows`), SIGNED columns centred and
    signed by side as `self_retrain.design` does."""
    out = pd.DataFrame(np.nan, index=range(len(dec)), columns=list(GROUPS["D"]))
    for tf in dict.fromkeys(tfs):
        sel = np.flatnonzero(tfs == tf)
        rows = HR.engine_rows(m, str(tf), dec[sel],
                              memory_minutes=MARKET_MEMORY.get(str(tf), fsnap.ENGINE_MINUTES)).set_index("decision_utc")
        got = rows.reindex(dec[sel])
        for col in GROUPS["D"]:
            v = got[col].to_numpy(dtype=float)
            if col in sr.SIGNED:
                v = (v - sr.SIGNED[col]) * side[sel]
            out.loc[sel, col] = v
    return out


# ------------------------------------------------------------------------------------------------ C5 parity
PARITY_STRUCTURAL: dict[str, tuple[str, ...]] = {"4h": ("tsmom_score",)}
Feeds = Mapping[str, Mapping[str, tuple[pd.DataFrame, pd.DataFrame]]]


def pool_parity(feeds: Feeds, columns: tuple[str, ...] = GROUPS["D"]) -> dict[str, Any]:
    """C5 on the pool's columns: `feeds[broker][tf]` = (Dukascopy rows, broker rows), each with decision_utc and the
    columns, on the same decisions (features only, never an outcome). Per (broker in history_rows.PARITY_BROKERS,
    primary T): `history_rows.parity_stats`; a structural column (PARITY_STRUCTURAL) is not judged (pass None) when
    NaN on both feeds and fails when either holds a value; a missing cell fails every column (fail closed)."""
    brokers: dict[str, dict[str, dict[str, dict[str, object]]]] = {}
    for broker in HR.PARITY_BROKERS:
        brokers[broker] = {}
        for tf in PRIMARY_TFS:
            pair = feeds.get(broker, {}).get(tf)
            if pair is None:
                brokers[broker][tf] = {c: {"pass": False, "why": "no feed rows"} for c in columns}
                continue
            duk, brk = pair
            structural = [c for c in PARITY_STRUCTURAL.get(tf, ()) if c in columns]
            cell: dict[str, dict[str, object]] = dict(
                HR.parity_stats(duk, brk, [c for c in columns if c not in structural]))
            for c in structural:
                vals = np.concatenate([f[c].to_numpy(dtype=float) if c in f else np.empty(0) for f in (duk, brk)])
                cell[c] = ({"pass": None, "why": f"structural NaN at {tf}"} if not np.isfinite(vals).any()
                           else {"pass": False, "why": f"structural at {tf} but a feed holds values"})
            brokers[broker][tf] = cell
    return {"spec": HR.PARITY_SPEC, "card_sha": CARD_SHA, "columns": list(columns), "brokers": brokers}


def parity_failures(report: Mapping[str, Any]) -> tuple[str, ...]:
    """Columns that failed at any (broker, T) of the report, in pool order (card L264: NaN everywhere)."""
    cols = list(report["columns"])
    cells = report["brokers"]
    bad: set[str] = set()
    for broker in HR.PARITY_BROKERS:
        for tf in PRIMARY_TFS:
            cell = cells.get(broker, {}).get(tf, {})
            bad |= {c for c in cols if cell.get(c, {}).get("pass", False) is False}
    return tuple(c for c in POOL if c in bad)


def mask_parity(features: pd.DataFrame, failed: Iterable[str]) -> pd.DataFrame:
    """`features` with every failed column NaN at every T (no per-T masking)."""
    out = features.copy()
    for c in failed:
        out[c] = np.nan
    return out


__all__ = ["CARD", "CARD_SHA", "GROUPS", "MODEL_EXTRAS", "PARITY_STRUCTURAL", "POOL", "PRIMARY_TFS", "RUNGS",
           "RungFrame", "ZoneBook", "assert_model_inputs", "build_features", "event_flag", "ladder", "mask_parity",
           "parity_failures", "pool_parity", "rung_frame", "rung_frames", "zone_books"]
