"""box-learn-v1 Stage A candidates (docs/research/prereg-2026-12-15-box-learn-v1.md, frozen at 4e7a3261, section A1).

* Event (one family; the timeframe is a variant): bar t of T has a candle BODY close through a live replica box edge,
  long when close[t-1] <= top < close[t], short mirrored; several boxes crossed: the farthest is broken. This is
  `arm_rules_redbox.events` verbatim (`crossing`, `next_edge`) on the replica's own-T `sr_channel` boxes in force at t
  (`arm_rules_redbox._boxes`, the `box_break_close` roster's boxes). No filter: MFI, trend, golden zone and break depth
  are recorded (`arm_rules_redbox._features`), never gates. Both sides.
* Timeframes: primary 15m / 1h / 4h; secondary 5m / 2h / 1d / 1w (history only, descriptive, not modelled).
* decision_utc = the decision bar's close (`visible_at`). Everything on a candidate is decision-time state, read from
  bars closed by then: the broken level L, the boxes in force at t (for X_next beyond any entry), the next rung's boxes
  of its last CLOSED bar (X_htf; joined with `asof_join` on `available_utc` = that bar's close), the swing pivots of T
  confirmed before the break bar (S_swing), ATR14 of T, and the key-zone book in force (`zone_books`: every zone's price, edges, role,
  strength and strength_pct, the book `goldbot.features.key_levels` builds, evaluated once over the full history at
  each decision). Cutting every 1m bar after decision_utc leaves every column bit-identical (tested).
* `lot` = 0.01: the account lot setting in effect (owner, 2026-12-15; card section 0), recorded on every candidate.

Market data and the rows built from it stay local (~/tmp): never committed. Nothing here labels, books or orders.
"""
from __future__ import annotations

import hashlib
from typing import NamedTuple

import numpy as np
import pandas as pd

from goldbot.data import holdout_guard
from goldbot.data.resample import mid, resample_bars
from goldbot.data.store import asof_join
from goldbot.data.timeutil import epoch_ns, utc_index
from goldbot.features import key_levels as kl
from goldbot.features import smc_replica as smc
from goldbot.features.technical import atr
from goldbot.research import arm_rules_redbox as RB

SPEC_ID = "box-learn-v2"
CARD = "docs/research/prereg-2026-12-24-box-learn-v2.md"
CARD_SHA = "c1a2e68741ef05ca8ed01a3bea7b872a0af2a397"
PRIMARY_TFS = ("15m", "1h", "4h", "1d")             # round 2 (owner 2026-12-24): 1d is a trained timeframe
SECONDARY_TFS = ("5m", "2h", "1w")
TIMEFRAMES = PRIMARY_TFS + SECONDARY_TFS
LADDER = ("15m", "1h", "4h", "1d", "1w")            # section B1: the rung ladder (k0..k3)
HOLD_BARS = {"15m": 96, "1h": 48, "4h": 24, "1d": 10}   # section A1; 1d: round 2, two trading weeks
DISASTER_ATR = {"15m": 3.0, "1h": 2.5, "4h": 2.0, "1d": 2.0}   # section A4: D_T = k x ATR14(T); 1d as 4h
LOT = 0.01                                          # section 0: the account lot setting in effect (default)
ATR_N = 14
SWING_LEN = smc.DEFAULT_PARAMS.sr_pivot_len         # the replica's own pivots (the boxes' pivots)
SWING_LOOKBACK = smc.DEFAULT_PARAMS.sr_lookback     # pivots the boxes still see
ROLE_CODE = {"support": -1, "inside": 0, "resistance": 1}


def htf_of(tf: str) -> str | None:
    """The next rung up the ladder (X_htf's boxes); None off the ladder (5m, 2h) and above 1w."""
    if tf not in LADDER:
        return None
    i = LADDER.index(tf)
    return LADDER[i + 1] if i + 1 < len(LADDER) else None


def event_id(tf: str, decision_ns: int, side: int, shift_h: int = 0) -> str:
    tail = f"|+{shift_h}h" if shift_h else ""             # a synthetic event never carries a real event's id
    return hashlib.sha256(f"{SPEC_ID}|{tf}|{decision_ns}|{side}{tail}".encode()).hexdigest()[:16]


# ------------------------------------------------------------------------------------------------ key-zone books
class ZoneBook(NamedTuple):
    """Every zone of the book in force at one time, by price (the KeyZones record as arrays)."""
    price: np.ndarray
    lo: np.ndarray
    hi: np.ndarray
    strength: np.ndarray
    strength_pct: np.ndarray        # NaN = None (warming up)
    role: np.ndarray                # ROLE_CODE: -1 support, 0 inside, +1 resistance (vs the last close)
    flipped: np.ndarray
    tfs: np.ndarray                 # key_levels.TF_BIT mask
    touches: np.ndarray
    as_of_ns: int
    close: float
    atr_1d: float
    pct_ready: bool
    history_days: float


def zone_books(bars_1m: pd.DataFrame, times: pd.DatetimeIndex) -> list[ZoneBook | None]:
    """The key-zone book in force at each of `times` (increasing), in one pass over the full history: the values
    `key_levels.zones_asof(bars_1m, t)` gives at each t (one book per evaluation, the strength_pct pool of the
    trailing days, roles vs the last 1m close visible by t). None where `zones_asof` has no zone (no bar yet, ATR(1d)
    warming up). The loop is `key_levels._fill_frames`', keeping the whole book instead of the nearest zone."""
    raw = kl._raw(bars_1m)
    t_ns = epoch_ns(utc_index(pd.Series(times)))
    if len(t_ns) > 1 and bool((np.diff(t_ns) < 0).any()):
        raise ValueError("zone_books needs increasing times")
    out: list[ZoneBook | None] = [None] * len(t_ns)
    if not len(t_ns) or raw.empty:
        return out
    inp = kl._inputs(raw)
    base_vis = epoch_ns(utc_index(raw["visible_at"]))
    src = np.searchsorted(base_vis, t_ns, side="right") - 1
    ev = np.searchsorted(inp.grid_vis, t_ns, side="right") - 1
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
            if src[r] < 0:
                continue
            close = float(inp.base_close[src[r]])
            role = np.zeros(len(z.price), dtype=np.int8)
            flipped = np.zeros(len(z.price), dtype=bool)
            for i in range(len(z.price)):
                ro, fl = kl.role_of(z, i, close)
                role[i], flipped[i] = ROLE_CODE[ro], fl
            out[r] = ZoneBook(price=z.price.astype(float), lo=z.lo.astype(float), hi=z.hi.astype(float),
                              strength=z.strength.astype(float), strength_pct=pct.astype(float), role=role,
                              flipped=flipped, tfs=z.bits.astype(np.int64), touches=z.touches.astype(np.int64),
                              as_of_ns=int(e), close=close, atr_1d=float(inp.atr_1d[k]),
                              pct_ready=pool.sorted is not None,
                              history_days=(int(e) - inp.start_ns) / kl.DAY_NS)
    return out


# ------------------------------------------------------------------------------------------------ candidates
ZONE_COLS = ("kz_price", "kz_lo", "kz_hi", "kz_strength", "kz_strength_pct", "kz_role", "kz_flipped", "kz_tfs",
             "kz_touches")
DECISION_COLS: tuple[str, ...] = (
    "event_id", "tf", "decision_utc", "side", "level", "box_top", "box_bottom", "box_height", "broken_k",
    "box_tops", "box_bots", "n_boxes", "n_boxes_crossed", "close", "prev_close", "atr_t", "d_t_dist", "next_box",
    "break_depth_pct", "close_in_box", "mfi", "mfi_confirms", "trend_swing", "golden_zone", "hold_bars",
    "htf", "htf_available_utc", "htf_tops", "htf_bots", "swing_hi", "swing_lo",
    *ZONE_COLS, "kz_as_of_utc", "kz_close", "kz_atr_1d", "kz_pct_ready", "kz_history_days", "kz_mature", "lot")


def moved(frame: pd.DataFrame, hours: int) -> pd.DataFrame:
    """`frame` with ts_utc and visible_at moved by `hours`, nothing else touched."""
    d = pd.Timedelta(hours=hours)
    return frame.assign(ts_utc=utc_index(frame["ts_utc"]) + d, visible_at=utc_index(frame["visible_at"]) + d)


def decision_bars(bars_1m: pd.DataFrame, tf: str, shift_h: int = 0) -> pd.DataFrame:
    """Mid bars of T from 1m (`resample_bars`, tick_count kept for the money flow), with `visible_at` = the close.
    `shift_h` (synthetic rows only, v2 card section 6): the bar origins moved that many hours later. The clock is moved
    back before the resample and forward after it, so every price is a real one and no DST edge is met."""
    if not shift_h:
        return mid(resample_bars(bars_1m, tf)).reset_index(drop=True)
    return moved(mid(resample_bars(moved(bars_1m, -shift_h), tf)).reset_index(drop=True), shift_h)


def _swings(bars: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Confirmed pivot highs / lows of T, stamped at their confirming bar (NaN elsewhere): `smc_replica.pivot_points`
    at the replica's own `sr_pivot_len`, the pivots the boxes are built from."""
    return smc.pivot_points(bars["high"].to_numpy(float), bars["low"].to_numpy(float), SWING_LEN)


def _recent(piv: np.ndarray, t: int) -> list[float]:
    """Pivot values confirmed at bars t - 1 - SWING_LOOKBACK .. t - 1, newest first: the decision bar t is the break
    bar, so its own close never confirms a pivot that decision uses (quant sign-off 2026-12-15, item 6)."""
    seg = piv[max(0, t - 1 - SWING_LOOKBACK):t][::-1]
    return [float(x) for x in seg[np.isfinite(seg)]]


def _htf_ladders(bars_1m: pd.DataFrame, htf: str, decisions: pd.DatetimeIndex
                 ) -> tuple[list[list[float]], list[list[float]], pd.DatetimeIndex]:
    """The next rung's boxes of its last bar CLOSED by each decision (`asof_join` on available_utc = its close)."""
    hb = decision_bars(bars_1m, htf)
    trace = RB._boxes(hb) if len(hb) >= 2 else []
    right = pd.DataFrame({"available_utc": utc_index(hb["visible_at"]), "_hrow": np.arange(len(hb))})
    left = pd.DataFrame({"ts_utc": decisions, "_ord": np.arange(len(decisions))})
    j = asof_join(left, right).sort_values("_ord")
    tops, bots, avail = [], [], []
    for r in j["_hrow"].to_numpy(dtype=float):
        if np.isfinite(r) and int(r) < len(trace):
            t_, b_ = trace[int(r)]
            tops.append([float(x) for x in t_])
            bots.append([float(x) for x in b_])
            avail.append(right["available_utc"].iloc[int(r)])
        else:
            tops.append([])
            bots.append([])
            avail.append(pd.NaT)
    return tops, bots, pd.DatetimeIndex(pd.to_datetime(pd.Series(avail), utc=True))


def event_ids(cands: pd.DataFrame) -> dict[str, dict[str, object]]:
    """Per T, the count and the sha256 of the sorted event ids: what a build's manifest says its rows are."""
    return {str(tf): {"n": int(len(g)), "sha256": hashlib.sha256("\n".join(sorted(g["event_id"].astype(str))).encode()
                                                                 ).hexdigest()}
            for tf, g in cands.groupby(cands["tf"].astype(str))}


def build_candidates(bars_1m: pd.DataFrame, tf: str, lo: pd.Timestamp | None = None,
                     hi: pd.Timestamp | None = None, *, as_of: pd.Timestamp | None = None,
                     shift_h: int = 0) -> pd.DataFrame:
    """Every box body-close break on T decided in [lo, hi) (default: every bar), with its decision-time state
    (DECISION_COLS; module docstring). `bars_1m`: BAR_COLUMNS 1m bars in time order, warm-up included (the boxes need
    `smc_replica.context_bars()` bars of T, the key zones key_levels.MATURE_DAYS of history). A bar counts as complete
    once a minute is visible at its close, or at `as_of`: the clock of a caller that holds every minute visible by
    then (a bar whose last minute had no tick is over by the clock, never by the minutes). `shift_h`: T's own bars
    start that many hours later (`decision_bars`); the next rung keeps its real bars."""
    if tf not in TIMEFRAMES:
        raise ValueError(f"box-learn-v1 candidates run on {TIMEFRAMES}, not {tf}")
    holdout_guard.refuse(bars_1m["ts_utc"], what="box_learn candidates")
    bars = decision_bars(bars_1m, tf, shift_h)
    if len(bars) < 2:
        return pd.DataFrame(columns=list(DECISION_COLS))
    trace = RB._boxes(bars)
    o, c = bars["open"].to_numpy(float), bars["close"].to_numpy(float)
    a = atr(bars, ATR_N).to_numpy(float)
    ev = RB.events(o, c, a, trace, HOLD_BARS.get(tf, 1))
    if ev.empty:
        return pd.DataFrame(columns=list(DECISION_COLS))
    vis = utc_index(bars["visible_at"])
    idx = ev["idx"].to_numpy(int)
    dec = vis[idx]
    known = utc_index(bars_1m["visible_at"]).max()
    keep = np.asarray(dec <= (known if as_of is None else max(known, as_of)))             # the decision bar is complete
    if lo is not None:
        keep &= np.asarray(dec >= lo)
    if hi is not None:
        keep &= np.asarray(dec < hi)
    ev = ev[keep].reset_index(drop=True)
    if ev.empty:
        return pd.DataFrame(columns=list(DECISION_COLS))
    ev = RB._features(bars, ev)
    idx = ev["idx"].to_numpy(int)
    dec = pd.DatetimeIndex(vis[idx])
    side = ev["side"].to_numpy(int)
    ph, pl = _swings(bars)
    rows: dict[str, list[object]] = {k: [] for k in DECISION_COLS}
    htf = htf_of(tf)
    if htf is not None:
        h_tops, h_bots, h_avail = _htf_ladders(bars_1m, htf, dec)
    books = zone_books(bars_1m, dec)
    dec_ns = epoch_ns(dec)
    for n, t in enumerate(idx):
        tops, bots = (np.asarray(x, float) for x in trace[t])
        s = int(side[n])
        k = int(np.flatnonzero((tops == ev["box_top"].iloc[n]) & (bots == ev["box_bottom"].iloc[n]))[0])
        crossed = ((c[t - 1] <= tops) & (c[t] > tops)) if s > 0 else ((c[t - 1] >= bots) & (c[t] < bots))
        bk = books[n]
        r = rows
        r["event_id"].append(event_id(tf, int(dec_ns[n]), s, shift_h))
        r["tf"].append(tf)
        r["decision_utc"].append(dec[n])
        r["side"].append(s)
        r["level"].append(float(tops[k] if s > 0 else bots[k]))
        r["box_top"].append(float(tops[k]))
        r["box_bottom"].append(float(bots[k]))
        r["box_height"].append(float(tops[k] - bots[k]))
        r["broken_k"].append(k)
        r["box_tops"].append([float(x) for x in tops])
        r["box_bots"].append([float(x) for x in bots])
        r["n_boxes"].append(len(tops))
        r["n_boxes_crossed"].append(int(crossed.sum()))
        r["close"].append(float(c[t]))
        r["prev_close"].append(float(c[t - 1]))
        r["atr_t"].append(float(a[t]))
        r["d_t_dist"].append(DISASTER_ATR[tf] * float(a[t]) if tf in DISASTER_ATR else float("nan"))
        r["next_box"].append(float(ev["next_box"].iloc[n]))
        r["break_depth_pct"].append(float(ev["break_depth_pct"].iloc[n]))
        r["close_in_box"].append(bool(ev["close_in_box"].iloc[n]))
        r["mfi"].append(float(ev["mfi"].iloc[n]))
        r["mfi_confirms"].append(bool(ev["mfi_confirms"].iloc[n]))
        r["trend_swing"].append(float(ev["trend_swing"].iloc[n]))
        r["golden_zone"].append(bool(ev["golden_zone"].iloc[n]))
        r["hold_bars"].append(HOLD_BARS.get(tf, -1))
        r["htf"].append(htf or "")
        r["htf_available_utc"].append(h_avail[n] if htf else pd.NaT)
        r["htf_tops"].append(h_tops[n] if htf else [])
        r["htf_bots"].append(h_bots[n] if htf else [])
        r["swing_hi"].append(_recent(ph, int(t)))
        r["swing_lo"].append(_recent(pl, int(t)))
        for col, f in zip(ZONE_COLS, ("price", "lo", "hi", "strength", "strength_pct", "role", "flipped", "tfs",
                                      "touches"), strict=True):
            r[col].append([] if bk is None else getattr(bk, f).tolist())
        r["kz_as_of_utc"].append(pd.Timestamp(bk.as_of_ns, unit="ns", tz="UTC") if bk else pd.NaT)
        r["kz_close"].append(bk.close if bk else float("nan"))
        r["kz_atr_1d"].append(bk.atr_1d if bk else float("nan"))
        r["kz_pct_ready"].append(bool(bk.pct_ready) if bk else False)
        r["kz_history_days"].append(bk.history_days if bk else float("nan"))
        r["kz_mature"].append(bool(bk.history_days >= kl.MATURE_DAYS) if bk else False)
        r["lot"].append(LOT)
    out = pd.DataFrame(rows)
    out["decision_utc"] = utc_index(out["decision_utc"])
    out["htf_available_utc"] = pd.to_datetime(out["htf_available_utc"], utc=True)
    out["kz_as_of_utc"] = pd.to_datetime(out["kz_as_of_utc"], utc=True)
    return out
