"""box-learn-v1 Stage A labels from the 1m path only (docs/research/prereg-2026-12-15-box-learn-v1.md, frozen at
4e7a3261, sections A1, A2, B2). Research only: nothing here imports the engine, the RiskGate or an order path.

Entries (section A1; times on 1m bars stamped at their open, `visible_at` = close; send delay `arms.send_delay_s`,
0 s for 15m+):
- E1 (descriptive): a limit at the broken edge L, alive for ENTRY_TTL_BARS bars of T. It fills on the first 1m bar
  opening at or after decision + delay and closing by the close of T bar t + 4 whose ask (long) / bid (short) trades
  at least one tick through L: mid low <= L - h - tick (long), mid high >= L + h + tick (short), h = half W2's quoted
  spread (W2_SPREAD_BP) x the session factor of that minute. Fill at L (a gap never improves it): entry mid L - h (long), L + h (short). The fill bar counts for the stop
  (a fill bar touching the stop is a stop) but not for the target (its high may predate the fill).
- E1m (servable): a market order at the close of that first touching bar (+ delay): entry = its mid close; the path
  starts on the next bar.
- EK / EKm: the same two on the nearest key zone on the pullback side (a support zone below the close for a long, a
  resistance zone above it for a short; the zone's price), from the book in force at decision; infeasible (EK_FAR)
  when it lies more than EK_MAX_ATR x ATR_T from the close, or when there is none (EK_NONE).
- E0 (counterfactual): the mid open of the 1m bar holding decision + delay (geo-v1's rule); NO_BAR without one.
- No touch within the window: NO_RETEST, labelled 0 ($, ATR, R) and charged no cost.

Stops (prices from the entry; ATR = ATR14 of T at decision): S_box (broken box far side -/+ 0.1 ATR), S_swing (the
newest confirmed T pivot beyond the entry -/+ 0.1 ATR, from the pivots the decision bar saw), S_atr k in {1, 1.5, 2,
3}, S_bh k in {1, 1.5} box heights beyond L, S_kz (the far edge of the nearest zone behind the entry -/+ 0.1 ATR),
S_D (D_T = k x ATR14, section A4), S_none (no stop; descriptive, never served). Exits: X_next (the nearest T box edge
strictly beyond the entry, the broken box excluded, boxes at decision; none = NO_NEXT_BOX: the hold alone), X_htf (the
next rung's nearest edge beyond the entry), X_kz (the nearest opposing zone beyond the entry: a resistance-role zone
above a long's entry, support below a short's; its near edge), X_kz80 (the first zone beyond the entry with strength_pct
>= 80, its near edge; none while strength_pct is None), X_2R (2 x the stop distance), X_run (break-even at +1 R, then trail one stop
distance under the best high of the bars before). Every template also has the time exit: the close of the T bar
HOLD_BARS - 1 bars after the T bar holding the entry (the hold counts from the fill), at the last 1m close by then.

Replay (section A2): mid prices; a bar touching stop and target is a stop; a gapped stop fills at the bar's open (never
better than the stop); a target fills at the target; a trail level for bar j uses bars before j only. Costs, round
trip charged once: RT_BP x (half the entry minute's session factor + half the exit minute's; frozen, in the label hash) + OVERSHOOT_BP on a
stop exit, both in bp of the entry mid, + swap per rollover night actually crossed (Wednesday x 3; the research
rate on the trade's own notional, never credited). Labels in $/oz (net_usd), ATR_T (net_atr) and own R (net_r, the
template's stop distance, clipped at +/- CLIP_R; NaN for S_none). net_atr is NOT clipped: the model lane's level head
trains on it with Huber delta 1.0 ATR_T. X_kz / X_kz80 target the zone's near edge (lo for a long, hi for a short). Feasibility flags are label-free and stored next
to the label (beyond_dt: the stop lies beyond D_T, infeasible for serving; target_r: room in R), never applied here.

The 1m rows file is the record: every (event, entry) carries [path_start, path_end), its rows in that file, so any
stop on the menu is re-applied offline from the ordered path.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, NamedTuple

import numpy as np
import pandas as pd
from pydantic import Field

from goldbot.base import FrozenRecord
from goldbot.data.calendar import DEFAULT_SESSIONS
from goldbot.data.timeutil import epoch_ns, utc_index
from goldbot.labels.triple_barrier import SwapSpec, _server_days
from goldbot.research import arms as A
from goldbot.research import box_learn_candidates as BC
from goldbot.research.arm_rules_redbox import next_edge
from goldbot.research.history_replay import RT_BP as _W2_RT_BP

ENTRIES = ("E1", "E1m", "EK", "EKm", "E0")
SERVABLE_ENTRIES = ("E1m", "EKm", "E0")
STOP_ATR = {"S_atr1": 1.0, "S_atr1.5": 1.5, "S_atr2": 2.0, "S_atr3": 3.0}
STOP_BH = {"S_bh1": 1.0, "S_bh1.5": 1.5}
STOPS = ("S_box", "S_swing", *STOP_ATR, *STOP_BH, "S_kz", "S_D", "S_none")
SERVABLE_STOPS = STOPS[:-1]
EXITS = ("X_next", "X_htf", "X_kz", "X_kz80", "X_2R", "X_run")
TEMPLATES = tuple((e, s, x) for e in SERVABLE_ENTRIES for s in SERVABLE_STOPS for x in EXITS)
assert len(TEMPLATES) == 180                                    # section B2: 3 x 10 x 6

# h (quant sign-off 2026-12-15, item 1): half the quoted-spread component of the W2 cost of record. W2's $0.23 round
# trip at $4,000 (RT_BP 0.575 bp) is p90 spread both legs $0.12 + slippage upper CI $0.05 + commission $0.06
# (docs/research/cost-model-1m-2026-10-25.md line 20; docs/research/prereg-2026-11-24-rb-history.md section 5), so the
# quoted spread is 0.12 / 0.23 of RT_BP = 0.30 bp and h = 0.15 bp x the session factor of the fill minute.
W2_RT_USD, W2_SPREAD_USD = 0.23, 0.12
W2_SPREAD_BP = _W2_RT_BP * W2_SPREAD_USD / W2_RT_USD     # 0.30 bp
# GBPUSD for the GBP feasibility masks (quant sign-off 2026-12-15, item 8): the broker's GBPUSD close of 2026-12-14,
# read on the brain from icm-probe's live 1m bars (bid_close 1.28480, ask_close 1.28489); cross-checked against that
# day's icm-probe fills, fx_acct_per_usd 0.7766-0.7782 (about 1.285).
GBPUSD_2026_12_14: float | None = 1.284845
GBPUSD_SOURCE = ("icm-probe bars_1m_live GBPUSD, 2026-12-14 21:58 UTC bar, mid of bid/ask close "
                 "(last bar before the 17:00 NY roll)")
# section A4: BXL15 / BXL1H / BXL4H per-trade max_loss; 1d (round 2) is a research feasibility cap, not an arm limit:
# 2 x ATR(1d) $87.63 at 0.01 lot is about GBP 136, below the demo day limit
MAX_LOSS_GBP = {"15m": 25.0, "1h": 40.0, "4h": 65.0, "1d": 150.0}
DAY_LIMIT_DEMO_GBP = 220.0                                  # icm-probe daily_loss_limit_abs (config/accounts.yaml)
DAY_LIMIT_1K_GBP = 50.0                                     # section A2 (b): a GBP 1,000 account with a GBP 50 day
DT_EPS = 1e-9                                                  # $/oz: float slack of the D_T comparison
# entry statuses
FILLED, NO_RETEST, NO_BAR, TRUNCATED, EK_NONE, EK_FAR = "FILLED", "NO_RETEST", "NO_BAR", "TRUNCATED", "EK_NONE", "EK_FAR"
# template statuses (beyond the entry's own)
OK, NA_STOP, NA_EXIT, STOP_NOT_BEYOND = "OK", "NA_STOP", "NA_EXIT", "STOP_NOT_BEYOND"


SHORT_SWAP_USD_PER_LOT = -20.0      # v2: shorts pay the item-43 rate at ref 3900 on every T (v1 charged them nothing)


def _research_swap() -> SwapSpec:
    return SwapSpec.research_shipped().model_copy(update={"short_usd_per_lot": SHORT_SWAP_USD_PER_LOT})


class LabelSpec(FrozenRecord):
    """Every constant a label depends on; `label_hash` covers all of them (the cost factors are frozen into it)."""
    spec_id: str = "box-learn-v2-labels"
    card_sha: str = BC.CARD_SHA
    spread_bp: float = Field(W2_SPREAD_BP, gt=0)  # W2's quoted spread (bp); h = spread_bp / 2 x session factor
    spread_source: str = "W2 $0.12 p90 spread both legs of the $0.23 round trip (cost-model-1m-2026-10-25.md)"
    gbpusd: float | None = Field(GBPUSD_2026_12_14, gt=0)
    gbpusd_source: str = GBPUSD_SOURCE
    lot: float = BC.LOT
    contract_oz: float = 100.0
    max_loss_gbp: dict[str, float] = Field(default_factory=lambda: dict(MAX_LOSS_GBP))
    day_limit_demo_gbp: float = DAY_LIMIT_DEMO_GBP
    day_limit_1k_gbp: float = DAY_LIMIT_1K_GBP
    tick: float = Field(0.01, gt=0)              # XAUUSD: 2 digits (config/instruments.yaml)
    rt_bp: float = 0.575                         # W2 round trip (history_replay.RT_BP)
    overshoot_bp: float = 1.75                   # W2 stop-exit overshoot (history_replay.OVERSHOOT_BP)
    session_factor: dict[str, float] = Field(default_factory=lambda: {"newyork": 2.5, "london": 1.65, "asia": 1.25})
    factor_source: str = "scorecard 2026-12-15 (max(1, realised/charged)); COST-DEFAULT-REPIN not published"
    stress: float = 1.5                          # reported: net at stress x cost = gross_usd - stress x cost_usd
    swap: SwapSpec = Field(default_factory=_research_swap)
    clip_r: float = 10.0
    entry_ttl_bars: int = 4
    ek_max_atr: float = 2.0
    buffer_atr: float = 0.1
    kz80_pct: float = 80.0
    x2_r: float = 2.0
    run_be_r: float = 1.0
    hold_bars: dict[str, int] = Field(default_factory=lambda: dict(BC.HOLD_BARS))
    disaster_atr: dict[str, float] = Field(default_factory=lambda: dict(BC.DISASTER_ATR))

    def label_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()


def factor(spec: LabelSpec, session: str) -> float:
    return float(spec.session_factor[session])


def half_spread(spec: LabelSpec, level: float, session: str) -> float:
    """h at `level` for a fill minute in `session`: half W2's quoted spread x the session's cost factor."""
    return 0.5 * spec.spread_bp * factor(spec, session) * 1e-4 * level


# ------------------------------------------------------------------------------------------------ levels
def _arr(row: Any, col: str) -> np.ndarray:
    v = row[col]
    return np.asarray([] if v is None else list(v), dtype=float)


def ek_level(row: Any, spec: LabelSpec) -> tuple[float, str]:
    """(zone price, status) of EK: the nearest support zone below the close (long) / resistance above (short)."""
    side, close, a = int(row["side"]), float(row["close"]), float(row["atr_t"])
    p, role = _arr(row, "kz_price"), _arr(row, "kz_role")
    sel = (role == -1) & (p < close) if side > 0 else (role == 1) & (p > close)
    if not sel.any():
        return float("nan"), EK_NONE
    z = float(p[sel].max() if side > 0 else p[sel].min())
    if abs(close - z) > spec.ek_max_atr * a:
        return z, EK_FAR
    return z, FILLED


def stop_levels(row: Any, entry: float, spec: LabelSpec) -> dict[str, float]:
    """Each menu stop's price for an entry at `entry` (NaN where the stop is undefined; S_none is NaN)."""
    side, a, b = int(row["side"]), float(row["atr_t"]), spec.buffer_atr
    lvl, h = float(row["level"]), float(row["box_height"])
    far = float(row["box_bottom"]) if side > 0 else float(row["box_top"])
    out = {"S_box": far - side * b * a}
    piv = _arr(row, "swing_lo" if side > 0 else "swing_hi")
    beyond = piv[piv < entry] if side > 0 else piv[piv > entry]
    out["S_swing"] = float(beyond[0]) - side * b * a if len(beyond) else float("nan")   # newest first
    for k, m in STOP_ATR.items():
        out[k] = entry - side * m * a
    for k, m in STOP_BH.items():
        out[k] = lvl - side * m * h
    p, zlo, zhi = _arr(row, "kz_price"), _arr(row, "kz_lo"), _arr(row, "kz_hi")
    behind = np.flatnonzero(p < entry) if side > 0 else np.flatnonzero(p > entry)
    if len(behind):
        j = behind[np.argmax(p[behind])] if side > 0 else behind[np.argmin(p[behind])]
        out["S_kz"] = float(zlo[j]) - b * a if side > 0 else float(zhi[j]) + b * a
    else:
        out["S_kz"] = float("nan")
    d_t = float(row["d_t_dist"])
    out["S_D"] = entry - side * d_t if np.isfinite(d_t) else float("nan")
    out["S_none"] = float("nan")
    return out


def exit_levels(row: Any, entry: float, spec: LabelSpec) -> dict[str, float]:
    """X_next / X_htf / X_kz / X_kz80 target prices for an entry at `entry` (NaN = none). X_2R and X_run follow the
    stop (`_walk`)."""
    side = int(row["side"])
    tops, bots = _arr(row, "box_tops"), _arr(row, "box_bots")
    out = {"X_next": next_edge(tops, bots, entry, side, int(row["broken_k"]))}
    ht, hb = _arr(row, "htf_tops"), _arr(row, "htf_bots")
    out["X_htf"] = next_edge(ht, hb, entry, side, -1) if len(ht) else float("nan")
    role, pct = _arr(row, "kz_role"), _arr(row, "kz_strength_pct")
    near = _arr(row, "kz_lo") if side > 0 else _arr(row, "kz_hi")        # the edge a move reaches first
    ahead = near > entry if side > 0 else near < entry
    opp = ahead & (role == (1 if side > 0 else -1))
    out["X_kz"] = float((near[opp].min() if side > 0 else near[opp].max())) if opp.any() else float("nan")
    with np.errstate(invalid="ignore"):
        strong = ahead & np.isfinite(pct) & (pct >= spec.kz80_pct)
    out["X_kz80"] = float((near[strong].min() if side > 0 else near[strong].max())) if strong.any() else float("nan")
    return out


# ------------------------------------------------------------------------------------------------ the 1m path
class Minutes(NamedTuple):
    """The 1m rows file as arrays (mid OHLC; ts = open, vis = close, int64 ns), plus per-row calendar lookups."""
    ts: np.ndarray
    vis: np.ndarray
    o: np.ndarray
    h: np.ndarray
    lo: np.ndarray
    c: np.ndarray
    sday_ts: np.ndarray          # server day of each open (an entry at the open)
    sday_vis: np.ndarray         # server day of each close (an entry at the close)
    sday_end: np.ndarray         # server day of (close - 1 ns) (an exit at the close)
    sess_ts: np.ndarray
    sess_vis: np.ndarray


def minutes(rows_1m: pd.DataFrame, swap: SwapSpec) -> Minutes:
    """`rows_1m`: ts_utc, visible_at and mid open/high/low/close (`rows_file`), in time order."""
    ts = utc_index(rows_1m["ts_utc"])
    vis = utc_index(rows_1m["visible_at"])
    return Minutes(ts=epoch_ns(ts), vis=epoch_ns(vis), o=rows_1m["open"].to_numpy(float),
                   h=rows_1m["high"].to_numpy(float), lo=rows_1m["low"].to_numpy(float),
                   c=rows_1m["close"].to_numpy(float), sday_ts=_server_days(ts, swap.server_tz),
                   sday_vis=_server_days(vis, swap.server_tz),
                   sday_end=_server_days(vis - pd.Timedelta(1, "ns"), swap.server_tz),
                   sess_ts=np.asarray(DEFAULT_SESSIONS.session_label(ts)).astype(str),
                   sess_vis=np.asarray(DEFAULT_SESSIONS.session_label(vis)).astype(str))


def rows_file(bars_1m: pd.DataFrame) -> pd.DataFrame:
    """The 1m rows file the path index points into: ts_utc, visible_at, mid OHLC (bid/ask mean), in time order."""
    out = pd.DataFrame({"ts_utc": utc_index(bars_1m["ts_utc"]), "visible_at": utc_index(bars_1m["visible_at"])})
    for k in ("open", "high", "low", "close"):
        out[k] = (bars_1m[f"bid_{k}"].to_numpy(float) + bars_1m[f"ask_{k}"].to_numpy(float)) / 2.0
    return out.reset_index(drop=True)


def nights(m: Minutes, entry_day: Any, exit_rows: np.ndarray, swap: SwapSpec) -> np.ndarray:
    """Rollover nights from an entry (its server day) to the close of each exit row: `rollover_nights`' count."""
    d1 = np.maximum(np.asarray(m.sday_end[exit_rows]), entry_day)
    d0 = np.full(len(d1), entry_day)
    if swap.seven_night:
        return (d1 - d0).astype(int)
    mask = ["0"] * 7
    mask[swap.triple_weekday] = "1"
    return (np.busday_count(d0, d1, weekmask="1111100") + 2 * np.busday_count(d0, d1, weekmask="".join(mask))).astype(int)


def touches(m: Minutes, a: int, z: int, side: int, level: float, spec: LabelSpec) -> int:
    """The first row in [a, z) whose ask (long) / bid (short) trades at least one tick through `level`, h at each
    minute's own session factor; -1 for none."""
    if z <= a:
        return -1
    f = np.array([factor(spec, x) for x in m.sess_ts[a:z]])
    h = 0.5 * spec.spread_bp * f * 1e-4 * level
    hit = m.lo[a:z] <= level - h - spec.tick if side > 0 else m.h[a:z] >= level + h + spec.tick
    j = int(np.argmax(hit))
    return a + j if hit[j] else -1


class Walk(NamedTuple):
    pos: int            # exit row (absolute)
    price: float        # exit mid
    reason: str         # stop / target / time


def walk(m: Minutes, a: int, z: int, side: int, entry: float, stop: float, target: float, *, trail: float = np.nan,
         target_from: int = 0) -> Walk:
    """Replay rows [a, z) (z - 1 = the time-exit row): `stop` / `target` prices (NaN = none); `trail` > 0: X_run
    (break-even once the best high of the bars before reaches run_be_r stop distances, then that high minus `trail`);
    the target is not looked at before row a + target_from. A bar touching both is a stop."""
    o, hi, lo = m.o[a:z], m.h[a:z], m.lo[a:z]
    fav_hi = side * ((hi if side > 0 else lo) - entry)            # oriented: up is favourable
    fav_lo = side * ((lo if side > 0 else hi) - entry)
    fav_o = side * (o - entry)
    n = z - a
    if np.isfinite(stop):
        d = side * (entry - stop)
        if np.isfinite(trail):
            best = np.maximum.accumulate(np.concatenate(([0.0], fav_hi[:-1])))
            best = np.maximum(best, 0.0)
            st = np.where(best >= trail, best - trail, -d)        # trail = d: break-even at +1 R, then trail d
        else:
            st = np.full(n, -d)
        s_hit = fav_lo <= st
    else:
        st = np.full(n, -np.inf)
        s_hit = np.zeros(n, dtype=bool)
    if np.isfinite(target):
        g = side * (target - entry)
        t_hit = fav_hi >= g
        t_hit[:target_from] = False
    else:
        t_hit = np.zeros(n, dtype=bool)
    js = int(np.argmax(s_hit)) if s_hit.any() else n
    jt = int(np.argmax(t_hit)) if t_hit.any() else n
    if js < n and js <= jt:
        px = min(st[js], fav_o[js]) if js > 0 or target_from == 0 else st[js]
        return Walk(a + js, entry + side * px, "stop")
    if jt < n:
        return Walk(a + jt, float(target), "target")
    return Walk(z - 1, float(m.c[z - 1]), "time")


# ------------------------------------------------------------------------------------------------ labelling
ENTRY_COLS = ("event_id", "tf", "entry", "status", "level_px", "fill_row", "entry_utc", "entry_mid", "session",
              "path_start", "path_end", "exit_deadline_utc", "mfe_usd", "mae_usd")
LABEL_COLS = ("event_id", "entry", "stop", "exit", "status", "servable", "stop_px", "stop_dist", "target_px",
              "target_r", "beyond_dt", "risk_usd_lot", "feasible_demo", "feasible_1k", "no_target", "exit_row", "exit_reason", "nights", "gross_usd", "cost_usd",
              "swap_usd", "net_usd", "net_atr", "net_r")


class TBars(NamedTuple):
    open_ns: np.ndarray
    vis_ns: np.ndarray


def tbars(bars_1m: pd.DataFrame, tf: str, shift_h: int = 0) -> TBars:
    b = BC.decision_bars(bars_1m, tf, shift_h)
    return TBars(open_ns=epoch_ns(utc_index(b["ts_utc"])), vis_ns=epoch_ns(utc_index(b["visible_at"])))


def _entry(m: Minutes, tb: TBars, row: Any, name: str, spec: LabelSpec, cut_ns: int) -> dict[str, Any]:
    """Fill of one entry: status, fill row, entry instant, entry mid, the path [start, end) and the target start."""
    side, tf = int(row["side"]), str(row["tf"])
    dec = pd.Timestamp(row["decision_utc"])
    dec_ns = int(epoch_ns(pd.DatetimeIndex([dec]))[0])
    delay_ns = int(round(A.send_delay_s(f"BXL{tf}", tf, dec) * 1e9))
    t = int(np.searchsorted(tb.vis_ns, dec_ns, side="left"))
    out: dict[str, Any] = {"status": FILLED, "level_px": float("nan"), "fill_row": -1, "entry_ns": None,
                           "entry_mid": float("nan"), "path_start": -1, "path_end": -1, "deadline_ns": None,
                           "target_from": 0, "entry_day": None, "session": ""}
    if name == "E0":
        want = (dec_ns + delay_ns) // 60_000_000_000 * 60_000_000_000
        k = int(np.searchsorted(m.ts, want, side="left"))
        if k >= len(m.ts) or int(m.ts[k]) != want:
            out["status"] = NO_BAR if want < cut_ns else TRUNCATED
            return out
        out.update(fill_row=k, entry_ns=int(m.ts[k]), entry_mid=float(m.o[k]), path_start=k, target_from=0,
                   entry_day=m.sday_ts[k], session=str(m.sess_ts[k]))
    else:
        if name in ("E1", "E1m"):
            lvl = float(row["level"])
        else:
            lvl, st = ek_level(row, spec)
            out["level_px"] = lvl
            if st != FILLED:
                out["status"] = st
                return out
        out["level_px"] = lvl
        a = int(np.searchsorted(m.ts, dec_ns + delay_ns, side="left"))      # opens at or after decision + delay
        ttl = t + spec.entry_ttl_bars
        ttl_ns = int(tb.vis_ns[ttl]) if ttl < len(tb.vis_ns) else None
        z_ns = cut_ns if ttl_ns is None else min(ttl_ns, cut_ns)
        z = int(np.searchsorted(m.vis, z_ns, side="right"))                 # closes by the TTL end (and the cut)
        j = touches(m, a, z, side, lvl, spec)
        if j < 0:
            complete = ttl_ns is not None and ttl_ns <= cut_ns and len(m.vis) and int(m.vis[-1]) >= ttl_ns
            out["status"] = NO_RETEST if complete else TRUNCATED
            return out
        if name in ("E1", "EK"):
            out.update(fill_row=j, entry_ns=int(m.ts[j]), entry_mid=lvl - side * half_spread(spec, lvl, str(m.sess_ts[j])),
                       path_start=j, target_from=1,
                       entry_day=m.sday_ts[j], session=str(m.sess_ts[j]))
        else:
            if j + 1 >= len(m.ts):
                out["status"] = TRUNCATED
                return out
            out.update(fill_row=j, entry_ns=int(m.vis[j]), entry_mid=float(m.c[j]), path_start=j + 1, target_from=0,
                       entry_day=m.sday_vis[j], session=str(m.sess_vis[j]))
    jt = int(np.searchsorted(tb.open_ns, out["entry_ns"], side="right")) - 1   # the T bar holding the entry
    end_t = jt + int(spec.hold_bars[tf]) - 1
    if end_t >= len(tb.vis_ns) or int(tb.vis_ns[end_t]) > cut_ns:
        out["status"] = TRUNCATED
        return out
    deadline = int(tb.vis_ns[end_t])
    z = int(np.searchsorted(m.vis, deadline, side="right"))
    if z <= out["path_start"]:
        out["status"] = TRUNCATED
        return out
    out.update(path_end=z, deadline_ns=deadline)
    return out


def label_candidates(cands: pd.DataFrame, rows_1m: pd.DataFrame, bars_1m: pd.DataFrame, spec: LabelSpec,
                     cut: pd.Timestamp, *, shift_h: int = 0) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(entries, labels) of every candidate (module docstring). `rows_1m` = `rows_file(bars_1m)`, the record the path
    index points into; `bars_1m` gives T's bars (TTL and hold clocks); `cut`: no label reads a minute closing after
    it (the window's end: a path that needs one is TRUNCATED, never labelled). `shift_h`: the candidates' bar origin (synthetic rows)."""
    bad = sorted(set(cands["tf"]) - set(spec.hold_bars))
    if bad:
        raise ValueError(f"no hold / disaster stop frozen for {bad} (card section A1 freezes 15m / 1h / 4h only)")
    m = minutes(rows_1m, spec.swap)
    cut_ns = int(epoch_ns(pd.DatetimeIndex([pd.Timestamp(cut)]))[0])
    tbs = {tf: tbars(bars_1m, tf, shift_h) for tf in sorted(set(cands["tf"]))}
    e_rows: list[dict[str, Any]] = []
    l_rows: list[dict[str, Any]] = []
    for _, row in cands.iterrows():
        side, a_t = int(row["side"]), float(row["atr_t"])
        d_t = float(row["d_t_dist"])
        for name in ENTRIES:
            en = _entry(m, tbs[str(row["tf"])], row, name, spec, cut_ns)
            st = en["status"]
            mfe = mae = float("nan")
            if st == FILLED:
                p0, p1, e = en["path_start"], en["path_end"], en["entry_mid"]
                fav_hi = side * ((m.h[p0:p1] if side > 0 else m.lo[p0:p1]) - e)
                fav_lo = side * ((m.lo[p0:p1] if side > 0 else m.h[p0:p1]) - e)
                mae = float(min(0.0, fav_lo.min()))
                seen = fav_hi[en["target_from"]:]                  # a limit's fill bar: its high may predate the fill
                mfe = float(max(0.0, seen.max())) if len(seen) else 0.0
            e_rows.append({"event_id": row["event_id"], "tf": row["tf"], "entry": name, "status": st,
                           "level_px": en["level_px"], "fill_row": en["fill_row"],
                           "entry_utc": pd.Timestamp(en["entry_ns"], unit="ns", tz="UTC") if en["entry_ns"] else pd.NaT,
                           "entry_mid": en["entry_mid"], "session": en["session"], "path_start": en["path_start"],
                           "path_end": en["path_end"],
                           "exit_deadline_utc": pd.Timestamp(en["deadline_ns"], unit="ns", tz="UTC")
                           if en["deadline_ns"] else pd.NaT, "mfe_usd": mfe, "mae_usd": mae})
            l_rows.extend(_template_rows(m, row, name, en, spec, side, a_t, d_t))
    entries = pd.DataFrame(e_rows, columns=list(ENTRY_COLS))
    labels = pd.DataFrame(l_rows, columns=list(LABEL_COLS))
    return entries, labels


def _template_rows(m: Minutes, row: Any, name: str, en: dict[str, Any], spec: LabelSpec, side: int, a_t: float,
                   d_t: float) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    st = en["status"]
    base = {"event_id": row["event_id"], "entry": name}
    nan = float("nan")
    if st != FILLED:
        zero = 0.0 if st == NO_RETEST else nan
        for s in STOPS:
            for x in EXITS:
                out.append({**base, "stop": s, "exit": x, "status": st, "servable": _servable(name, s),
                            "stop_px": nan, "stop_dist": nan, "target_px": nan, "target_r": nan,
                            "beyond_dt": None, "risk_usd_lot": nan, "feasible_demo": None, "feasible_1k": None,
                            "no_target": None, "exit_row": -1, "exit_reason": "", "nights": 0,
                            "gross_usd": zero, "cost_usd": zero, "swap_usd": zero, "net_usd": zero,
                            "net_atr": zero, "net_r": zero})
        return out
    e, p0, p1 = float(en["entry_mid"]), int(en["path_start"]), int(en["path_end"])
    target_from = int(en["target_from"])
    stops = stop_levels(row, e, spec)
    exits = exit_levels(row, e, spec)
    f_in = factor(spec, en["session"])
    ov_usd = spec.overshoot_bp * 1e-4 * e
    swap_rate = float(np.abs(spec.swap.usd_per_oz_at(np.array([side]), e))[0])
    for s in STOPS:
        sp = stops[s]
        d = side * (e - sp) if np.isfinite(sp) else nan
        for x in EXITS:
            r: dict[str, Any] = {**base, "stop": s, "exit": x, "servable": _servable(name, s), "stop_px": sp,
                                 "stop_dist": d}
            if s != "S_none" and not np.isfinite(sp):
                out.append(_na(r, NA_STOP))
                continue
            if s != "S_none" and not d > 0:
                out.append(_na(r, STOP_NOT_BEYOND))
                continue
            trail = nan
            no_target = False
            if x == "X_2R":
                tp = e + side * spec.x2_r * d if s != "S_none" else nan
            elif x == "X_run":
                tp, trail = nan, (d if s != "S_none" else nan)
            else:
                tp = exits[x]
            if x in ("X_2R", "X_run") and s == "S_none":
                out.append(_na(r, NA_EXIT))
                continue
            if not np.isfinite(tp) and x != "X_run":
                if x != "X_next":
                    out.append(_na(r, NA_EXIT))
                    continue
                no_target = True                                   # NO_NEXT_BOX: the hold alone
            w = walk(m, p0, p1, side, e, sp if s != "S_none" else nan, tp, trail=trail, target_from=target_from)
            n_nights = int(nights(m, en["entry_day"], np.array([w.pos]), spec.swap)[0])
            gross = side * (w.price - e)
            sw = n_nights * swap_rate
            f_out = factor(spec, str(m.sess_ts[w.pos]))                 # the exit minute's session
            rt_usd = spec.rt_bp * 1e-4 * e * (0.5 * f_in + 0.5 * f_out)
            cost = rt_usd + (ov_usd if w.reason == "stop" else 0.0) + sw
            net = gross - cost
            r.update(status=OK, target_px=tp, target_r=(side * (tp - e) / d) if np.isfinite(tp) and d > 0 else nan,
                     beyond_dt=beyond_dt(s, d, d_t), **_masks(spec, str(row["tf"]), s, d), no_target=no_target,
                     exit_row=w.pos, exit_reason=w.reason, nights=n_nights, gross_usd=gross, cost_usd=cost,
                     swap_usd=sw, net_usd=net, net_atr=net / a_t,
                     net_r=float(np.clip(net / d, -spec.clip_r, spec.clip_r)) if s != "S_none" else nan)
            out.append(r)
    return out


def beyond_dt(stop: str, d: float, d_t: float) -> bool:
    """Section B2: a stop farther from the entry than the disaster stop D_T is infeasible for serving (S_D itself is
    not; S_none always is; no D_T frozen: every stop is)."""
    if stop == "S_D":
        return not np.isfinite(d_t)
    return not (np.isfinite(d) and np.isfinite(d_t) and d <= d_t + DT_EPS)


def _masks(spec: LabelSpec, tf: str, stop: str, d: float) -> dict[str, Any]:
    """Section A2 feasibility at the fixed lot (label-free): the stop's risk at the lot, in $, and in GBP at the frozen
    GBPUSD against (a) the arm's max_loss and icm-probe's day (binding) and (b) the arm's max_loss and a GBP 1,000
    account's GBP 50 day (reported). None without a stop or without a frozen GBPUSD."""
    if stop == "S_none" or not np.isfinite(d):
        return {"risk_usd_lot": float("nan"), "feasible_demo": None, "feasible_1k": None}
    usd = d * spec.lot * spec.contract_oz
    if spec.gbpusd is None:
        return {"risk_usd_lot": usd, "feasible_demo": None, "feasible_1k": None}
    gbp, cap = usd / spec.gbpusd, spec.max_loss_gbp[tf]
    return {"risk_usd_lot": usd, "feasible_demo": bool(gbp <= min(cap, spec.day_limit_demo_gbp)),
            "feasible_1k": bool(gbp <= min(cap, spec.day_limit_1k_gbp))}


def _servable(entry: str, stop: str) -> bool:
    return entry in SERVABLE_ENTRIES and stop in SERVABLE_STOPS


def _na(r: dict[str, Any], status: str) -> dict[str, Any]:
    nan = float("nan")
    r.update(status=status, target_px=nan, target_r=nan, beyond_dt=None, risk_usd_lot=nan, feasible_demo=None,
             feasible_1k=None, no_target=None, exit_row=-1,
             exit_reason="", nights=0, gross_usd=nan, cost_usd=nan, swap_usd=nan, net_usd=nan, net_atr=nan,
             net_r=nan)
    return r
