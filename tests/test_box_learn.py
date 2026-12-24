"""box-learn-v1 Stage A candidates and labels (docs/research/prereg-2026-12-15-box-learn-v1.md, frozen 4e7a3261):
the fill leg, per-event prefix truncation, costs and swap, the D_T infeasibility rule, NO_RETEST (section B4 leak
suite legs that bind before any label)."""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.data.resample import ticks_to_1m
from goldbot.data.synthetic import synthetic_ticks
from goldbot.labels.triple_barrier import rollover_nights
from goldbot.research import box_learn_candidates as BC
from goldbot.research import box_learn_labels as BL

SPEC = BL.LabelSpec(hold_bars={"15m": 4, "1h": 48, "4h": 24}, gbpusd=1.25, gbpusd_source="test")
DEC = pd.Timestamp("2012-03-05 10:00", tz="UTC")                  # a Monday, London session
L = 100.0
H = BL.half_spread(SPEC, L, "london")                       # the fill minutes below are London
TICK = SPEC.tick


# ------------------------------------------------------------------------------------------- handmade minutes
def _minutes(start: str, n: int, px: float = 101.0) -> pd.DataFrame:
    ts = pd.date_range(start, periods=n, freq="1min", tz="UTC")
    b = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1)})
    for side in ("bid", "ask"):
        b[f"{side}_open"], b[f"{side}_close"] = px, px
        b[f"{side}_high"], b[f"{side}_low"] = px + 0.05, px - 0.05
    b["tick_count"], b["spread_mean"], b["spread_max"] = 10.0, 0.0, 0.0
    return b


def _set(b: pd.DataFrame, t: str, *, o: float | None = None, h: float | None = None, lo: float | None = None,
         c: float | None = None) -> None:
    i = int(np.flatnonzero(b["ts_utc"] == pd.Timestamp(t, tz="UTC"))[0])
    for k, v in (("open", o), ("high", h), ("low", lo), ("close", c)):
        if v is not None:
            b.loc[i, [f"bid_{k}", f"ask_{k}"]] = v


def _cand(**kw: Any) -> pd.DataFrame:
    row = {"event_id": "e1", "tf": "15m", "decision_utc": DEC, "side": 1, "level": L, "box_top": L,
           "box_bottom": 98.0, "box_height": 2.0, "broken_k": 0, "box_tops": [L, 106.0], "box_bots": [98.0, 104.0],
           "close": 101.0, "atr_t": 1.0, "d_t_dist": 3.0, "htf_tops": [110.0], "htf_bots": [108.0],
           "swing_lo": [99.0, 97.0], "swing_hi": [103.0], "kz_price": [99.5, 105.0], "kz_lo": [99.4, 104.9],
           "kz_hi": [99.6, 105.1], "kz_strength_pct": [50.0, 85.0], "kz_role": [-1, 1]}
    row.update(kw)
    return pd.DataFrame([row])


def _label(b: pd.DataFrame, cand: pd.DataFrame, spec: BL.LabelSpec = SPEC,
           cut: str = "2030-01-01") -> tuple[pd.DataFrame, pd.DataFrame]:
    return BL.label_candidates(cand, BL.rows_file(b), b, spec, pd.Timestamp(cut, tz="UTC"))


def _entry(entries: pd.DataFrame, name: str) -> pd.Series:
    return entries[entries["entry"] == name].iloc[0]


def _lab(labels: pd.DataFrame, e: str, s: str, x: str) -> pd.Series:
    return labels[(labels["entry"] == e) & (labels["stop"] == s) & (labels["exit"] == x)].iloc[0]


def test_the_menu_is_180_servable_templates():
    assert len(BL.TEMPLATES) == 180
    assert set(BL.SERVABLE_ENTRIES) == {"E1m", "EKm", "E0"} and "S_none" not in BL.SERVABLE_STOPS


# ------------------------------------------------------------------------------------------- fill leg (B4)
def test_no_fill_at_or_before_the_decision_and_none_when_only_the_mid_reaches_the_level():
    b = _minutes("2012-03-05 09:00", 240)
    _set(b, "2012-03-05 09:59", lo=90.0)                       # before the decision: never a fill
    _set(b, "2012-03-05 10:03", lo=L)                          # the mid reaches L: the ask is h above it
    _set(b, "2012-03-05 10:05", lo=L - H)                      # the ask touches L, not a tick through
    _set(b, "2012-03-05 10:07", lo=L - H - TICK, c=100.5)      # one tick through: the fill
    entries, _ = _label(b, _cand())
    e1 = _entry(entries, "E1")
    assert e1["status"] == BL.FILLED
    assert e1["entry_utc"] == pd.Timestamp("2012-03-05 10:07", tz="UTC")
    assert e1["entry_mid"] == pytest.approx(L - H)              # fill at L (the ask): mid L - h
    e1m = _entry(entries, "E1m")
    assert e1m["entry_utc"] == pd.Timestamp("2012-03-05 10:08", tz="UTC")     # the touching bar's close
    assert e1m["entry_mid"] == pytest.approx(100.5)
    assert e1m["path_start"] == e1m["fill_row"] + 1


def test_a_short_fills_on_the_bid_one_tick_through_and_a_gap_never_improves_the_fill():
    b = _minutes("2012-03-05 09:00", 240, px=99.0)
    _set(b, "2012-03-05 10:02", h=L + H)                       # bid touches L only
    _set(b, "2012-03-05 10:04", o=103.0, h=103.5, c=103.0)     # gapped far through
    entries, _ = _label(b, _cand(side=-1, level=L, box_top=102.0, box_bottom=L, close=99.0,
                                 box_tops=[102.0, 96.0], box_bots=[L, 94.0]))
    e1 = _entry(entries, "E1")
    assert e1["entry_utc"] == pd.Timestamp("2012-03-05 10:04", tz="UTC")
    assert e1["entry_mid"] == pytest.approx(L + H)              # at L (the bid), not at the gapped open


def test_no_touch_within_four_bars_is_no_retest_labelled_zero_with_no_cost():
    b = _minutes("2012-03-05 09:00", 400)
    _set(b, "2012-03-05 11:01", lo=90.0)                       # after the 4-bar life (10:00 + 4 x 15m = 11:00)
    entries, labels = _label(b, _cand())
    assert _entry(entries, "E1")["status"] == BL.NO_RETEST
    assert _entry(entries, "E1m")["status"] == BL.NO_RETEST
    nr = labels[labels["entry"].isin(["E1", "E1m"])]
    assert (nr["status"] == BL.NO_RETEST).all()
    assert (nr[["net_usd", "net_atr", "net_r", "cost_usd", "gross_usd"]] == 0.0).all().all()
    assert _entry(entries, "E0")["status"] == BL.FILLED        # E0 is labelled on every event


def test_a_window_cut_before_the_retest_life_ends_is_truncated_not_no_retest():
    b = _minutes("2012-03-05 09:00", 400)
    entries, _ = _label(b, _cand(), cut="2012-03-05 10:30")
    assert _entry(entries, "E1")["status"] == BL.TRUNCATED


def test_ek_needs_a_support_zone_within_two_atr_below_the_close():
    b = _minutes("2012-03-05 09:00", 400)
    entries, _ = _label(b, _cand(kz_price=[95.0, 105.0]))      # 6 ATR below
    assert _entry(entries, "EK")["status"] == BL.EK_FAR
    entries, _ = _label(b, _cand(kz_price=[105.0], kz_role=[1], kz_lo=[104.9], kz_hi=[105.1], kz_strength_pct=[1.0]))
    assert _entry(entries, "EKm")["status"] == BL.EK_NONE


# ------------------------------------------------------------------------------------------- replay rules
def test_a_bar_touching_stop_and_target_is_a_stop_and_a_gapped_stop_fills_at_the_open():
    b = _minutes("2012-03-05 09:00", 400)
    _set(b, "2012-03-05 10:00", o=101.0)
    _set(b, "2012-03-05 10:10", h=107.0, lo=97.0)              # E0 long at 101: S_atr1 100, X_next 104: both
    _, labels = _label(b, _cand())
    r = _lab(labels, "E0", "S_atr1", "X_next")
    assert r["exit_reason"] == "stop" and r["gross_usd"] == pytest.approx(-1.0)
    b2 = _minutes("2012-03-05 09:00", 400)
    _set(b2, "2012-03-05 10:10", o=98.5, h=98.6, lo=98.4, c=98.5)   # gaps through S_atr1 (100)
    _, labels2 = _label(b2, _cand())
    r2 = _lab(labels2, "E0", "S_atr1", "X_next")
    assert r2["exit_reason"] == "stop" and r2["gross_usd"] == pytest.approx(98.5 - 101.0)


def test_a_limit_fill_bar_touching_the_stop_is_a_stop():
    b = _minutes("2012-03-05 09:00", 400)
    _set(b, "2012-03-05 10:07", lo=L - 1.5)                    # fills E1 at L, and reaches S_atr1 (L - h - 1)
    _, labels = _label(b, _cand())
    r = _lab(labels, "E1", "S_atr1", "X_next")
    fill = int(np.flatnonzero(b["ts_utc"] == pd.Timestamp("2012-03-05 10:07", tz="UTC"))[0])
    assert r["exit_reason"] == "stop" and r["exit_row"] == fill


def test_no_next_box_runs_to_the_time_exit_at_the_last_close():
    b = _minutes("2012-03-05 09:00", 400)
    _, labels = _label(b, _cand(box_tops=[L], box_bots=[98.0]))
    r = _lab(labels, "E0", "S_none", "X_next")
    assert r["status"] == BL.OK and bool(r["no_target"]) and r["exit_reason"] == "time"
    # 15m hold 4 (test spec): the entry's T bar 10:00-10:15, exit at the close of 10:45-11:00
    assert BL.rows_file(b)["visible_at"].iloc[int(r["exit_row"])] == pd.Timestamp("2012-03-05 11:00", tz="UTC")
    assert np.isnan(r["net_r"]) and np.isfinite(r["net_atr"])


# ------------------------------------------------------------------------------------------- costs and swap
def test_net_is_gross_less_the_session_round_trip_the_stop_overshoot_and_the_swap():
    b = _minutes("2012-03-05 09:00", 400)
    _set(b, "2012-03-05 10:20", lo=99.9)                       # E0 at 101: S_atr1 = 100 hit
    _, labels = _label(b, _cand())
    r = _lab(labels, "E0", "S_atr1", "X_next")
    e = 101.0
    want_cost = 0.575 * 1.65 * 1e-4 * e + 1.75 * 1e-4 * e       # London factor; overshoot on a stop exit; no night
    assert r["nights"] == 0 and r["cost_usd"] == pytest.approx(want_cost)
    assert r["net_usd"] == pytest.approx(-1.0 - want_cost)
    assert r["net_r"] == pytest.approx((-1.0 - want_cost) / 1.0) and r["net_atr"] == pytest.approx(-1.0 - want_cost)
    t = _lab(labels, "E0", "S_none", "X_next")
    assert t["exit_reason"] == "time" and t["cost_usd"] == pytest.approx(0.575 * 1.65 * 1e-4 * e)


def test_the_new_york_factor_applies_to_a_new_york_entry():
    b = _minutes("2012-03-05 15:00", 400)
    dec = pd.Timestamp("2012-03-05 16:00", tz="UTC")
    _, labels = _label(b, _cand(decision_utc=dec))
    t = _lab(labels, "E0", "S_none", "X_next")
    assert t["cost_usd"] == pytest.approx(0.575 * 2.5 * 1e-4 * 101.0)


def test_swap_counts_every_rollover_crossed_with_wednesday_triple():
    m = BL.minutes(BL.rows_file(_minutes("2012-03-05 00:00", 60 * 24 * 12)), SPEC.swap)
    entries = [0, 600, 60 * 24 * 2 + 30, 60 * 24 * 4 + 1000]
    exits = np.arange(0, len(m.ts), 97)
    for a in entries:
        got = BL.nights(m, m.sday_ts[a], exits, SPEC.swap)
        ok = exits >= a
        want = rollover_nights(pd.DatetimeIndex(np.full(ok.sum(), m.ts[a]).astype("datetime64[ns]")).tz_localize("UTC"),
                               pd.DatetimeIndex(m.vis[exits[ok]].astype("datetime64[ns]")).tz_localize("UTC"),
                               SPEC.swap.server_tz, SPEC.swap.triple_weekday)
        assert got[ok].tolist() == want.tolist()
    assert SPEC.swap.triple_weekday == 2                        # Wednesday x 3


def test_a_hold_across_the_wednesday_rollover_pays_three_nights():
    b = _minutes("2012-03-07 18:00", 60 * 30)                   # Wednesday 18:00 UTC onward
    dec = pd.Timestamp("2012-03-07 20:00", tz="UTC")
    spec = SPEC.model_copy(update={"hold_bars": {"15m": 96}})
    _, labels = _label(b, _cand(decision_utc=dec), spec=spec)
    t = _lab(labels, "E0", "S_none", "X_next")
    assert t["nights"] == 3
    rate = abs(float(spec.swap.usd_per_oz_at(np.array([1]), 101.0)[0]))
    assert t["swap_usd"] == pytest.approx(3 * rate)
    assert t["cost_usd"] == pytest.approx(0.575 * 2.5 * 1e-4 * 101.0 + 3 * rate)


def test_the_cost_factors_are_in_the_label_hash():
    other = SPEC.model_copy(update={"session_factor": {"newyork": 2.6, "london": 1.65, "asia": 1.25}})
    assert other.label_hash() != SPEC.label_hash()
    assert BL.LabelSpec(hold_bars=dict(SPEC.hold_bars), gbpusd=1.25, gbpusd_source="test").label_hash() == \
        SPEC.label_hash()
    assert SPEC.model_copy(update={"gbpusd": 1.26}).label_hash() != SPEC.label_hash()
    assert SPEC.model_copy(update={"gbpusd_source": "x"}).label_hash() != SPEC.label_hash()


# ------------------------------------------------------------------------------------------- quant 2026-12-15 changes
def test_h_is_half_the_quoted_spread_of_the_w2_round_trip_at_the_fill_minutes_session_factor():
    assert BL.W2_SPREAD_BP == pytest.approx(0.575 * 0.12 / 0.23)               # $0.12 of the $0.23 at $4,000
    assert BL.LabelSpec().spread_bp == BL.W2_SPREAD_BP
    for sess, f in (("london", 1.65), ("newyork", 2.5), ("asia", 1.25)):
        assert BL.half_spread(SPEC, 2000.0, sess) == pytest.approx(0.5 * 0.30 * f * 1e-4 * 2000.0)


def test_a_new_york_fill_minute_needs_the_new_york_half_spread():
    b = _minutes("2012-03-05 12:00", 400)
    dec = pd.Timestamp("2012-03-05 13:30", tz="UTC")
    h_ny = BL.half_spread(SPEC, L, "newyork")
    _set(b, "2012-03-05 13:35", lo=L - BL.half_spread(SPEC, L, "london") - TICK)   # through at London h, not NY h
    _set(b, "2012-03-05 13:40", lo=L - h_ny - TICK)
    entries, _ = _label(b, _cand(decision_utc=dec))
    e1 = _entry(entries, "E1")
    assert e1["entry_utc"] == pd.Timestamp("2012-03-05 13:40", tz="UTC")
    assert e1["entry_mid"] == pytest.approx(L - h_ny)


def test_the_round_trip_is_half_at_the_entry_sessions_factor_and_half_at_the_exits():
    b = _minutes("2012-03-05 11:00", 400)
    spec = SPEC.model_copy(update={"hold_bars": {"15m": 8}})
    _, labels = _label(b, _cand(decision_utc=pd.Timestamp("2012-03-05 12:00", tz="UTC")), spec=spec)
    t = _lab(labels, "E0", "S_none", "X_next")                  # London entry, time exit in the 13:59 minute (NY)
    assert t["exit_reason"] == "time"
    assert t["cost_usd"] == pytest.approx(0.575 * 1e-4 * 101.0 * (0.5 * 1.65 + 0.5 * 2.5))


def test_key_zone_exits_target_the_zones_near_edge():
    b = _minutes("2012-03-05 09:00", 400)
    _, labels = _label(b, _cand())                              # long at 101: resistance zone 104.9-105.1, pct 85
    assert _lab(labels, "E0", "S_atr1", "X_kz")["target_px"] == 104.9
    assert _lab(labels, "E0", "S_atr1", "X_kz80")["target_px"] == 104.9
    _, sl = _label(_minutes("2012-03-05 09:00", 400, px=99.0),
                   _cand(side=-1, level=L, box_top=102.0, box_bottom=L, close=99.0, box_tops=[102.0, 96.0],
                         box_bots=[L, 94.0], kz_price=[95.0, 100.5], kz_lo=[94.9, 100.4], kz_hi=[95.1, 100.6],
                         kz_role=[-1, 1], kz_strength_pct=[90.0, 10.0]))
    assert _lab(sl, "E0", "S_atr1", "X_kz")["target_px"] == 95.1


def test_the_atr_label_is_unclipped_while_r_is_clipped_at_ten():
    b = _minutes("2012-03-05 09:00", 400)
    _set(b, "2012-03-05 10:30", h=140.0)                       # a +39 move: X_2R on S_atr1 caps it, X_htf (110) not
    _, labels = _label(b, _cand(atr_t=1.0))
    r = _lab(labels, "E0", "S_atr1", "X_htf")
    assert r["net_r"] == pytest.approx(min(10.0, r["net_usd"] / 1.0))
    assert r["net_atr"] == pytest.approx(r["net_usd"] / 1.0) and r["net_atr"] < 10.0
    b2 = _minutes("2012-03-05 09:00", 400)
    _set(b2, "2012-03-05 10:30", h=140.0)
    _, l2 = _label(b2, _cand(atr_t=1.0, htf_tops=[130.0], htf_bots=[128.0]))
    r2 = _lab(l2, "E0", "S_atr1", "X_htf")
    assert r2["net_r"] == 10.0 and r2["net_atr"] > 10.0        # the model lane trains on net_atr (Huber 1 ATR_T)


def test_feasibility_at_the_fixed_lot_uses_the_frozen_gbpusd_and_both_limit_sets():
    b = _minutes("2012-03-05 09:00", 400)
    big = _cand(atr_t=40.0, d_t_dist=120.0, level=2000.0, box_top=2000.0, box_bottom=1990.0, close=2001.0,
                box_tops=[2000.0, 2100.0], box_bots=[1990.0, 2090.0])
    _, labels = _label(_minutes("2012-03-05 09:00", 400, px=2001.0), big)
    rows = labels[(labels["entry"] == "E0") & (labels["exit"] == "X_next")].set_index("stop")
    # risk at 0.01 lot = stop distance x 1 oz; GBP at 1.25; 15m max_loss 25, icm-probe day 220, the 1k account 50
    for s in ("S_box", "S_atr1", "S_atr2", "S_D"):
        gbp = rows.loc[s, "stop_dist"] * 1.0 / 1.25
        assert rows.loc[s, "risk_usd_lot"] == pytest.approx(rows.loc[s, "stop_dist"])
        assert bool(rows.loc[s, "feasible_demo"]) == (gbp <= 25.0)
        assert bool(rows.loc[s, "feasible_1k"]) == (gbp <= 25.0 and gbp <= 50.0)
    assert not bool(rows.loc["S_atr1", "feasible_demo"]) and bool(rows.loc["S_box", "feasible_demo"])   # $40 = GBP 32 > 25; $15 fits
    _, l0 = _label(b, _cand(), spec=SPEC.model_copy(update={"gbpusd": None}))
    assert l0["feasible_demo"].isna().all()                                     # no frozen GBPUSD: no mask
    assert BL.GBPUSD_2026_12_14 == 1.284845 and BL.LabelSpec().gbpusd == 1.284845
    assert "2026-12-14 21:58 UTC" in BL.LabelSpec().gbpusd_source


def test_s_swing_pivots_are_confirmed_strictly_before_the_break_bar(bars_1m):
    """The decision bar is the break bar: its own close cannot confirm a pivot the same decision uses."""
    from goldbot.features import smc_replica as smc
    c = BC.build_candidates(bars_1m, "1h")
    bars = BC.decision_bars(bars_1m, "1h")
    ph, pl = smc.pivot_points(bars["high"].to_numpy(float), bars["low"].to_numpy(float), BC.SWING_LEN)
    vis = pd.DatetimeIndex(pd.to_datetime(bars["visible_at"], utc=True))
    for _, r in c.iterrows():
        t = int(vis.get_loc(r["decision_utc"]))
        for piv, col in ((ph, "swing_hi"), (pl, "swing_lo")):
            seg = piv[max(0, t - 1 - BC.SWING_LOOKBACK):t][::-1]
            assert r[col] == [float(x) for x in seg[np.isfinite(seg)]]


# ------------------------------------------------------------------------------------------- D_T rule (B2)
def test_a_stop_beyond_the_disaster_stop_is_infeasible_for_serving():
    assert BL.beyond_dt("S_D", 3.0, 3.0) is False
    assert BL.beyond_dt("S_atr3", 3.0 + 1e-6, 3.0) is True
    assert BL.beyond_dt("S_atr2", 2.0, 3.0) is False
    assert BL.beyond_dt("S_none", float("nan"), 3.0) is True
    b = _minutes("2012-03-05 09:00", 400)
    _, labels = _label(b, _cand(d_t_dist=2.5))                  # 1h-like D_T = 2.5 ATR
    ok = labels[(labels["entry"] == "E0") & (labels["exit"] == "X_next")].set_index("stop")
    assert bool(ok.loc["S_atr3", "beyond_dt"]) and not bool(ok.loc["S_atr2", "beyond_dt"])
    assert not bool(ok.loc["S_D", "beyond_dt"]) and bool(ok.loc["S_none", "beyond_dt"])
    assert ok.loc["S_D", "stop_dist"] == pytest.approx(2.5)


def test_secondary_timeframes_are_not_labelled_without_a_frozen_hold():
    b = _minutes("2012-03-05 09:00", 400)
    with pytest.raises(ValueError, match="no hold"):
        _label(b, _cand(tf="2h"))


# ------------------------------------------------------------------------------------------- per-event prefix (B4)
@pytest.fixture(scope="module")
def bars_1m() -> pd.DataFrame:
    return ticks_to_1m(synthetic_ticks("2025-01-06", "2025-03-22", ticks_per_minute=1, seed=5))


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, list | np.ndarray) or isinstance(b, list | np.ndarray):
        x, y = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
        return x.shape == y.shape and bool(np.array_equal(x, y, equal_nan=True))
    if isinstance(a, float) and isinstance(b, float) and np.isnan(a) and np.isnan(b):
        return True
    if a is pd.NaT or b is pd.NaT:
        return a is b
    return bool(a == b)


@pytest.mark.parametrize("tf", ["15m", "1h"])
def test_every_decision_time_column_and_level_is_bit_identical_when_minutes_after_the_decision_are_cut(bars_1m, tf):
    full = BC.build_candidates(bars_1m, tf)
    assert len(full) >= 8
    late = full[full["decision_utc"] >= full["decision_utc"].iloc[0] + pd.Timedelta(days=25)]
    pick = late.iloc[np.random.default_rng(20261215).choice(len(late), size=4, replace=False)]
    vis = pd.to_datetime(bars_1m["visible_at"], utc=True)
    for _, row in pick.iterrows():
        head = bars_1m[vis <= row["decision_utc"]].reset_index(drop=True)
        cut = BC.build_candidates(head, tf)
        twin = cut[cut["event_id"] == row["event_id"]]
        assert len(twin) == 1, "the event must be decided on the cut history too"
        t = twin.iloc[0]
        for col in BC.DECISION_COLS:
            assert _same(row[col], t[col]), col
        for entry in (row["level"], row["close"], row["level"] - row["side"] * 0.3 * row["atr_t"]):
            assert BL.stop_levels(row, entry, SPEC) == pytest.approx(BL.stop_levels(t, entry, SPEC), nan_ok=True)
            assert BL.exit_levels(row, entry, SPEC) == pytest.approx(BL.exit_levels(t, entry, SPEC), nan_ok=True)
        assert BL.ek_level(row, SPEC)[1] == BL.ek_level(t, SPEC)[1]
    swings = [BL.stop_levels(r, r["level"], SPEC)["S_swing"] for _, r in pick.iterrows()]
    assert np.isfinite(swings).any()                           # the S_swing leg is not vacuous
    assert late["kz_price"].map(len).gt(0).all()               # the zone leg is not vacuous
    if tf == "15m":
        assert late["htf_tops"].map(len).gt(0).any()           # nor the higher-rung leg


def test_a_break_bar_whose_last_minute_had_no_tick_is_rebuilt_when_the_decision_clock_is_given(bars_1m):
    """The B4 rebuild of 2026-12-16 lost every event whose bar ended in a tickless minute: no minute is visible at
    the close itself, so the cut history alone cannot say the bar is over. `as_of` (the decision clock) does."""
    row = BC.build_candidates(bars_1m, "1h").iloc[-1]
    dec = row["decision_utc"]
    vis = pd.to_datetime(bars_1m["visible_at"], utc=True)
    quiet = bars_1m[vis != dec].reset_index(drop=True)                        # the bar's last minute never traded
    full = BC.build_candidates(quiet, "1h", dec, dec + pd.Timedelta(1, "ns"))
    assert len(full) == 1, "the fixture must still break without its last minute"
    head = quiet[pd.to_datetime(quiet["visible_at"], utc=True) <= dec].reset_index(drop=True)
    assert BC.build_candidates(head, "1h", dec, dec + pd.Timedelta(1, "ns")).empty        # no clock: unknown
    cut = BC.build_candidates(head, "1h", dec, dec + pd.Timedelta(1, "ns"), as_of=dec)
    assert list(cut["event_id"]) == list(full["event_id"])
    for col in BC.DECISION_COLS:
        assert _same(full[col].iloc[0], cut[col].iloc[0]), col
    early = BC.build_candidates(head, "1h", dec, None, as_of=dec - pd.Timedelta(1, "ns"))
    assert early.empty                                                        # the clock never completes a bar early


def test_candidates_are_box_body_closes_through_the_broken_edge(bars_1m):
    c = BC.build_candidates(bars_1m, "1h")
    long_, short = c[c["side"] > 0], c[c["side"] < 0]
    assert len(long_) and len(short)
    assert (long_["prev_close"] <= long_["level"]).all() and (long_["close"] > long_["level"]).all()
    assert (short["prev_close"] >= short["level"]).all() and (short["close"] < short["level"]).all()
    assert (c["lot"] == 0.01).all() and c["event_id"].is_unique
    assert np.allclose(c["d_t_dist"], 2.5 * c["atr_t"])


def test_the_holdout_is_refused(bars_1m):
    b = bars_1m.copy()
    b["ts_utc"] = pd.to_datetime(b["ts_utc"], utc=True) + pd.Timedelta(days=270)
    with pytest.raises(Exception, match="(?i)holdout"):
        BC.build_candidates(b, "1h")


# ------------------------------------------------------------------------------------------- the build's windows
def _stage_a() -> Any:
    import importlib.util
    from pathlib import Path
    p = Path(__file__).resolve().parents[1] / "scripts" / "research" / "box_learn_stage_a.py"
    spec = importlib.util.spec_from_file_location("box_learn_stage_a", p)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(("window", "lo", "hi"), [("test_old", "2007-01-01", "2007-02-01"),
                                                  ("confirm", "2019-01-01", "2019-02-01"),
                                                  ("holdout", "2025-11-01", "2025-12-01"),
                                                  ("learn", "2017-12-01", "2018-01-02")])
def test_the_build_runs_on_fit_windows_only(window, lo, hi):
    sa = _stage_a()
    with pytest.raises(sa.Refused):
        sa.span(window, lo, hi)
    assert sa.span("learn", "2012-03-01", "2012-04-01")[2] == pd.Timestamp("2018-01-01", tz="UTC")
    assert sa.span("learn_old", "2004-03-01", "2004-04-01")[2] == pd.Timestamp("2006-01-01", tz="UTC")


def test_warm_up_events_before_the_fit_window_never_reach_the_rows():
    sa = _stage_a()
    c = pd.DataFrame({"decision_utc": pd.to_datetime(["2009-12-31 20:00", "2010-01-04 10:00"], utc=True)})
    kept = sa.fit_events(c, "learn")
    assert kept["decision_utc"].min() >= pd.Timestamp("2010-01-01", tz="UTC") and len(kept) == 1


def test_a_short_pays_the_v2_swap_and_a_long_keeps_the_v1_rate():
    swap = BL.LabelSpec().swap
    assert swap.usd_per_oz_at(np.array([1, -1]), 3900.0).tolist() == pytest.approx([-0.60, -0.20])
    assert swap.usd_per_oz_at(np.array([-1]), 1300.0)[0] == pytest.approx(-0.20 / 3)


def test_v2_never_writes_under_the_v1_identity():
    from goldbot.research import box_learn_candidates as BC
    from goldbot.research import box_learn_model as BM
    from goldbot.research import windows as WN
    assert BC.SPEC_ID == BM.SPEC_ID == "box-learn-v2" and BL.LabelSpec().spec_id == "box-learn-v2-labels"
    assert BC.CARD == BM.CARD == "docs/research/prereg-2026-12-24-box-learn-v2.md"
    for f in (BM.FAMILY_MODEL, BM.FAMILY_RULES):
        assert f.startswith("box_learn_v2/") and f in WN.READ_ONCE_FAMILIES
