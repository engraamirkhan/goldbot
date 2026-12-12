"""geo-v1 labels: the net R of every candidate under each of the eight fixed exit templates, and its MFE / MAE in R
(architecture plan geo-v1 2026-12-11 §2: "`template_labels(entries, bars_1m, costs) -> DataFrame` gives net R for
G0..G7 plus mfe_r and mae_r. It reuses `rl_exits.episodes_from_bars` and `fixed_template` ... and calls
`history_rows.assert_sealed`"). Research only: nothing here imports the engine, the RiskGate or an order path (tested).

The templates (reading 2: "G0 is the arm's own bracket. G1..G7 are the {1.0, 1.5}×ATR stop × {1.5, 2.5}R target ×
{BE@+1R, ATR trail} grid minus the (1.5, 2.5, trail) cell. The hold is the arm's own, never longer. ATR comes from the
decision vector"):
- Every quantity is in R of the arm's own stop distance d0 (`stop_dist`), the unit rl_exits' episodes carry. At a fixed
  lot that is money, so templates with different stops compare on one scale.
- ATR in price is the decision vector's `atr14_pct` x the entry price (features.technical: atr14_pct = ATR14 / close).
- G1..G7: stop = m·ATR, target = r x that stop (R of the template's own stop), break-even once an earlier high reached
  +1 R of the template's stop, or a trail at the template's own stop multiple (m·ATR) under the best earlier high
  (quant LOW 7: G2 trails at 1.0 ATR, G6 at 1.5 ATR, so no two templates coincide). The card freezes the table.
- A template is labelled even when it is infeasible (wider than d0); the mask is applied at training and serving
  (`geo_v1.feasible`), so labels stay facts and the action set is decided in one place.

Replay conventions are rl_exits' (`fixed_template`): a gapped stop fills at the open, a bar touching stop and target is
a stop, the time exit is the last bar's close, swap per rollover night, exit costs from `SimCosts` or the row's cost of
record. MFE / MAE follow labels.excursion over the G0 trade: gross, from 0 at entry, the exit bar stop first (a stop
exit counts the adverse side to the stop and none of the bar's favourable side; a target exit the favourable side to
the target).

Windows: history rows only (`history_rows.assert_sealed`: decided in learn 2010-17 with horizon and label exit before
2018, the holdout refused first) and `rl_exits.episodes_from_bars` refuses anything outside learn again. Rows must carry
`usable` (True after the caller's tier drop, `sr_v4.drop_tiered`), as rl_exits requires.
"""
from __future__ import annotations

from typing import Literal

import numpy as np
import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.data.timeutil import epoch_ns
from goldbot.research import history_rows as HR
from goldbot.research import rl_exits as X
from goldbot.research.dense_labels import Template
from goldbot.research.rl_sim import SimCosts

ATR_COL = "atr14_pct"               # ATR14 / close at the decision (the decision vector's ATR)
ENTRY_COLS: tuple[str, ...] = ("side", "decision_utc", "horizon_end_utc", "label_exit_utc", "entry_price",
                               "stop_dist", "target_dist", ATR_COL, "usable")
PASS_COLS: tuple[str, ...] = ("tier", "w", "cost_version", "cost_rt_bp", "swap_rate")


class GeoTemplate(FrozenRecord):
    """One exit template: the stop in ATR (None = the arm's own stop d0), the target in R of the template's stop
    (None = the arm's own target) and the stop mover."""
    name: str
    stop_atr: float | None
    target_r: float | None
    exit: Literal["own", "be", "trail"]


TEMPLATES: tuple[GeoTemplate, ...] = (
    GeoTemplate(name="G0", stop_atr=None, target_r=None, exit="own"),
    GeoTemplate(name="G1", stop_atr=1.0, target_r=1.5, exit="be"),
    GeoTemplate(name="G2", stop_atr=1.0, target_r=1.5, exit="trail"),
    GeoTemplate(name="G3", stop_atr=1.0, target_r=2.5, exit="be"),
    GeoTemplate(name="G4", stop_atr=1.0, target_r=2.5, exit="trail"),
    GeoTemplate(name="G5", stop_atr=1.5, target_r=1.5, exit="be"),
    GeoTemplate(name="G6", stop_atr=1.5, target_r=1.5, exit="trail"),
    GeoTemplate(name="G7", stop_atr=1.5, target_r=2.5, exit="be"),
)
NET_COLS: list[str] = [f"net_{t.name}" for t in TEMPLATES]


def atr_d0(rows: pd.DataFrame) -> np.ndarray:
    """ATR at the decision in R of d0 (NaN when the vector has no ATR or d0 is not positive)."""
    atr = rows[ATR_COL].to_numpy(dtype=float) * rows["entry_price"].to_numpy(dtype=float)
    d0 = rows["stop_dist"].to_numpy(dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(d0 > 0, atr / d0, np.nan)
    return np.where(np.isfinite(out) & (out > 0), out, np.nan)


def stop_d0(rows: pd.DataFrame) -> np.ndarray:
    """(n, 8): every template's initial stop in d0 (G0 = 1; NaN without an ATR)."""
    a = atr_d0(rows)
    return np.column_stack([np.ones(len(rows)) if t.stop_atr is None else t.stop_atr * a for t in TEMPLATES])


def dense_template(t: GeoTemplate, a_d0: float, own_target_d0: float) -> Template | None:
    """`t` as an rl_exits / dense_labels template in d0 for one row (None when a G template has no ATR)."""
    if t.stop_atr is None:
        return Template(name=t.name, stop_k=1.0, target_k=own_target_d0)
    if not np.isfinite(a_d0):
        return None
    s = t.stop_atr * a_d0
    return Template(name=t.name, stop_k=s, target_k=None if t.target_r is None else t.target_r * s,
                    be_at_r=s if t.exit == "be" else None, trail_k=s if t.exit == "trail" else None)


def g0_excursion(ep: X.Episode, target_d0: float) -> tuple[float, float, str]:
    """(mfe_r, mae_r, exit) of the G0 trade under labels.excursion's convention (module docstring); the exit is
    "stop", "target" or "time" as `fixed_template` decides it."""
    mfe, mae = 0.0, 0.0
    for j in range(len(ep)):
        o, h, lo = float(ep.open_r[j]), float(ep.high_r[j]), float(ep.low_r[j])
        if o <= -1.0 or lo <= -1.0:
            return mfe, min(mae, -1.0), "stop"
        if h >= target_d0:
            return max(mfe, target_d0), min(mae, lo), "target"
        mfe, mae = max(mfe, h), min(mae, lo)
    return mfe, mae, "time"


def _stepped(entries: pd.DataFrame, bars: pd.DataFrame) -> np.ndarray:
    """The rows `episodes_from_bars` keeps: a bar opening at or after the decision closes by the horizon end (the
    same searchsorted arithmetic, so the episodes align with their rows)."""
    b = bars.sort_values("ts_utc", kind="stable")
    ts, vis = epoch_ns(pd.DatetimeIndex(b["ts_utc"])), epoch_ns(pd.DatetimeIndex(b["visible_at"]))
    dec = epoch_ns(pd.DatetimeIndex(pd.to_datetime(entries["decision_utc"], utc=True)))
    end = epoch_ns(pd.DatetimeIndex(pd.to_datetime(entries["horizon_end_utc"], utc=True)))
    return np.searchsorted(vis, end, side="right") > np.searchsorted(ts, dec, side="left")


def template_labels(entries: pd.DataFrame, bars_1m: pd.DataFrame, *, costs: SimCosts) -> pd.DataFrame:
    """Per entry (same index): net_G0..net_G7 in R of d0, mfe_r, mae_r, g0_exit and `replayed` (False, all NaN, for a
    row with no bar inside its hold). `entries`: ENTRY_COLS (history_rows' row shape), optional PASS_COLS (tier, weight
    and the D-3 cost of record, charged as rl_exits charges it). `bars_1m`: one instrument's bars, ts_utc / visible_at
    and mid or bid/ask OHLC. Refused (WindowBreach / HoldoutSealed / ValueError) outside learn 2010-17."""
    HR.assert_sealed(entries)                        # first: no seal column, or a row outside learn, raises
    missing = [c for c in ENTRY_COLS if c not in entries.columns]
    if missing:
        raise ValueError(f"geo-v1 labels need {missing}")
    ent = entries.reset_index(drop=True)
    ep_in = pd.DataFrame({"side": ent["side"].astype(int), "decision_utc": ent["decision_utc"],
                          "entry": ent["entry_price"].astype(float), "risk_usd": ent["stop_dist"].astype(float),
                          "horizon_end_utc": ent["horizon_end_utc"], "usable": ent["usable"]})
    for c in PASS_COLS:
        if c in ent.columns:
            ep_in[c] = ent[c]
    eps = X.episodes_from_bars(ep_in, bars_1m, costs=costs)
    keep = _stepped(ent, bars_1m)
    if int(keep.sum()) != len(eps):
        raise RuntimeError("geo-v1 labels: episodes do not align with their rows")
    a = atr_d0(ent)
    own = ent["target_dist"].to_numpy(dtype=float) / ent["stop_dist"].to_numpy(dtype=float)
    net = np.full((len(ent), len(TEMPLATES)), np.nan)
    mfe, mae = np.full(len(ent), np.nan), np.full(len(ent), np.nan)
    how = np.full(len(ent), None, dtype=object)
    for i, ep in zip(np.flatnonzero(keep), eps, strict=True):
        for j, t in enumerate(TEMPLATES):
            tpl = dense_template(t, float(a[i]), float(own[i]))
            if tpl is not None:
                net[i, j] = X.fixed_template(ep, tpl, costs=costs)
        mfe[i], mae[i], how[i] = g0_excursion(ep, float(own[i]))
    out = pd.DataFrame(net, columns=NET_COLS)
    out["mfe_r"], out["mae_r"], out["g0_exit"], out["replayed"] = mfe, mae, how, keep
    out.index = entries.index
    return out
