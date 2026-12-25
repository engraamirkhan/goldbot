"""box-learn-v1 Stage A feature pool (docs/research/prereg-2026-12-15-box-learn-v1.md §B1, frozen at 4e7a3261): the 97
columns, the multi-TF rung ladder joined asof on `available_utc`, group F key zones, and the leak legs of §B4 that
the features own (higher-rung `available_utc` shift, per-event prefix truncation). Synthetic bars only."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from goldbot.data.resample import mid, resample_bars, ticks_to_1m
from goldbot.data.synthetic import synthetic_ticks
from goldbot.data.timeutil import epoch_ns
from goldbot.features import key_levels as kl
from goldbot.features import smc_replica as smc
from goldbot.features.technical import atr
from goldbot.research import arm_rules_redbox as rb
from goldbot.research import box_learn_features as F
from goldbot.research import history_rows as HR
from goldbot.research import self_retrain as sr


@pytest.fixture(scope="module")
def minutes() -> pd.DataFrame:
    b = ticks_to_1m(synthetic_ticks("2024-01-08", "2024-03-30", ticks_per_minute=1, seed=11))
    b["available_utc"] = pd.to_datetime(b["visible_at"], utc=True)
    return b


def standin_candidates(minutes: pd.DataFrame, tf: str, n: int) -> pd.DataFrame:
    """The card's event (`redbox_break`'s break and close on the own-T replica boxes), a stand-in for the labels
    lane's candidate list: decision_utc, side, tf, level (the broken edge), box_top, box_bottom."""
    bars = mid(resample_bars(minutes, tf))
    trace: list[tuple[np.ndarray, np.ndarray]] = []
    p = smc.DEFAULT_PARAMS
    o, h, lo, c = (bars[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    smc.sr_channel_breaks(o, h, lo, c, p.sr_pivot_len, p.sr_width_pct, p.sr_max_channels, p.sr_lookback,
                          p.sr_range_window, trace)
    ev = rb.events(o, c, atr(bars, 14).to_numpy(float), trace, 96)
    ev = ev.tail(n).reset_index(drop=True)
    dec = pd.DatetimeIndex(pd.to_datetime(bars["visible_at"], utc=True))[ev["idx"].to_numpy(int)]
    return pd.DataFrame({"decision_utc": dec,
                         "side": ev["side"].astype(int), "tf": tf,
                         "level": np.where(ev["side"] > 0, ev["box_top"], ev["box_bottom"]),
                         "box_top": ev["box_top"], "box_bottom": ev["box_bottom"]})


@pytest.fixture(scope="module")
def calendar(minutes: pd.DataFrame) -> pd.DataFrame:
    t0 = pd.Timestamp("2024-01-10 13:30", tz="UTC")
    return pd.DataFrame({"event_id": ["nfp:a", "cpi:b", "t2:c"], "tier": [1, 1, 2], "status": ["scheduled"] * 3,
                         "event_utc": [t0, pd.Timestamp("2024-03-12 12:30", tz="UTC"), t0],
                         "available_utc": [t0 - pd.Timedelta(days=7)] * 3})


@pytest.fixture(scope="module")
def cands(minutes: pd.DataFrame) -> pd.DataFrame:
    return pd.concat([standin_candidates(minutes, "15m", 6), standin_candidates(minutes, "1h", 3)],
                     ignore_index=True)


@pytest.fixture(scope="module")
def built(cands: pd.DataFrame, minutes: pd.DataFrame, calendar: pd.DataFrame) -> pd.DataFrame:
    return F.build_features(cands, minutes, calendar=calendar)


# ------------------------------------------------------------------------------------------------ the pool
def test_the_pool_is_the_cards_97_columns_in_its_eight_groups():
    assert len(F.POOL) == 97 and len(set(F.POOL)) == 97
    assert [len(g) for g in F.GROUPS.values()] == [10, 13, 12, 12, 3, 37, 1, 9]
    assert list(F.GROUPS) == ["A", "B", "B'", "C", "C'", "D", "E", "F"]
    assert F.POOL == tuple(c for g in F.GROUPS.values() for c in g)
    # D: the 37 market columns of the sr-v2 rows (self_retrain.FEATURES less the structural-NaN pair)
    assert F.GROUPS["D"] == tuple(c for c in sr.FEATURES if c not in HR.STRUCTURAL_NAN)


def test_a_model_input_set_is_at_most_40_columns_of_the_pool_plus_side_tf_and_template():
    F.assert_model_inputs([*F.POOL[:37], "side", "tf", "template_id"])           # LightGBM: 37 + 3 = 40
    F.assert_model_inputs([*F.POOL[:37], "side", "tf"])                          # NN: 39
    with pytest.raises(ValueError, match="40"):
        F.assert_model_inputs([*F.POOL[:38], "side", "tf", "template_id"])
    with pytest.raises(ValueError, match="not in the box-learn-v1 pool"):
        F.assert_model_inputs(["side", "cot_z52"])
    with pytest.raises(ValueError, match="twice"):
        F.assert_model_inputs(["side", "side"])


def test_the_rung_ladder_is_own_rung_and_the_next_three_up_with_4h_and_1d_ending_in_constants():
    assert F.ladder("15m") == ("15m", "1h", "4h", "1d")
    assert F.ladder("1h") == ("1h", "4h", "1d", "1w")
    assert F.ladder("4h") == ("4h", "1d", "1w", None)
    assert F.ladder("1d") == ("1d", "1w", None, None)
    for tf in ("5m", "2h", "1w"):
        with pytest.raises(ValueError, match="primary"):
            F.ladder(tf)


def test_build_returns_the_97_columns_per_candidate_in_candidate_order(built: pd.DataFrame, cands: pd.DataFrame):
    assert list(built.columns) == list(F.POOL)
    assert built.index.equals(cands.index)
    assert (built.dtypes == np.float64).all()
    # break geometry is defined on every candidate (a finite ATR is part of the event)
    for c in ("box_height_atr", "struct_stop_atr", "n_boxes_crossed", "box_touches", "box_age_bars"):
        assert np.isfinite(built[c]).all(), c
    # a one-pivot channel has zero height: break depth in box heights is then undefined (NaN), never infinite
    flat = built["box_height_atr"] == 0
    assert np.isfinite(built.loc[~flat, "break_depth_h"]).all() and built.loc[flat, "break_depth_h"].isna().all()
    assert (built["struct_stop_atr"] > 0).all() and (built["n_boxes_crossed"] >= 1).all()


def test_a_4h_candidates_missing_fourth_rung_is_nan(minutes: pd.DataFrame, calendar: pd.DataFrame):
    """Quant ruling 2: a missing rung is NaN (LightGBM native; the NN imputes the training-fold mean, tf flags it)."""
    c4 = standin_candidates(minutes, "4h", 50)
    if c4.empty:
        pytest.skip("no 4h break in the synthetic window")
    out = F.build_features(c4.tail(1), minutes, calendar=calendar)
    k3 = [c for c in F.POOL if c.endswith("_k3")]
    assert len(k3) == 6
    assert out[k3].isna().all().all()
    assert not hasattr(F, "MISSING_RUNG")


def test_a_row_that_is_not_a_break_and_close_is_refused(cands: pd.DataFrame, minutes: pd.DataFrame,
                                                         calendar: pd.DataFrame):
    bad = cands.head(1).assign(side=-cands["side"].iloc[0])
    with pytest.raises(ValueError, match="not a break and close"):
        F.build_features(bad, minutes, calendar=calendar)
    off = cands.head(1).assign(decision_utc=cands["decision_utc"].iloc[0] + pd.Timedelta(minutes=1))
    with pytest.raises(ValueError, match="bar close"):
        F.build_features(off, minutes, calendar=calendar)


# ------------------------------------------------------------------------------------------------ leak legs (§B4)
def _k1_cols() -> list[str]:
    return [c for c in F.POOL if c.endswith("_k1")]


def test_a_higher_rung_bar_made_available_later_is_not_seen_earlier(cands: pd.DataFrame, minutes: pd.DataFrame,
                                                                     calendar: pd.DataFrame):
    """§B4 'higher-rung available_utc shifted one bar': the k1 rung's last closed bar is moved past the decision;
    the k1 columns must then be the previous bar's, exactly as if that bar did not exist yet."""
    one = cands[cands["tf"] == "15m"].head(1)
    dec = pd.Timestamp(one["decision_utc"].iloc[0])
    rungs = F.rung_frames(minutes, ("15m", "1h", "4h", "1d"))
    base = F.build_features(one, minutes, calendar=calendar, rungs=rungs)
    h1 = rungs["1h"]
    avail = pd.to_datetime(h1.bars["available_utc"], utc=True)
    p = int(np.flatnonzero(np.asarray(avail <= dec))[-1])
    shifted_bars = h1.bars.copy()
    shifted_bars.loc[p, "available_utc"] = dec + pd.Timedelta(hours=1)
    shifted = F.build_features(one, minutes, calendar=calendar,
                               rungs={**rungs, "1h": h1._replace(bars=shifted_bars)})
    # what the k1 rung gives when its last bar is the previous one: the rung built on minutes up to bar p's open
    cut = minutes[pd.to_datetime(minutes["ts_utc"], utc=True) < pd.Timestamp(h1.bars["ts_utc"].iloc[p])]
    prev = F.build_features(one, minutes, calendar=calendar, rungs={**rungs, "1h": F.rung_frame(cut, "1h")})
    k1 = _k1_cols()
    assert not np.array_equal(base[k1].to_numpy(), shifted[k1].to_numpy(), equal_nan=True)
    np.testing.assert_array_equal(shifted[k1].to_numpy(), prev[k1].to_numpy())
    assert shifted["mfi_k1"].iloc[0] == pytest.approx(h1.mfi[p - 1], nan_ok=True)


def _planted(minutes: pd.DataFrame, dec: pd.Timestamp, *, duplicate: bool) -> pd.DataFrame:
    """A corrected minute inside the decision's history (in the own 15m bar before t and the k1 1h bar), written 5 min
    after the decision: a revised copy of an existing minute (`duplicate`) or a minute that only arrives then."""
    ts = pd.to_datetime(minutes["ts_utc"], utc=True)
    h1_open = dec.floor("1h") - pd.Timedelta(hours=1)                # the k1 bar: the last 1h bar closed at dec
    j = int(np.flatnonzero(np.asarray((ts >= h1_open) & (ts < h1_open + pd.Timedelta(hours=1))))[-1])
    row = minutes.iloc[[j]].copy()
    for c in ("bid_high", "ask_high"):
        row[c] = row[c] + 25.0                                       # a correction big enough to move every rung
    for c in ("bid_close", "ask_close"):
        row[c] = row[c] + 20.0
    row["visible_at"] = row["available_utc"] = dec + pd.Timedelta(minutes=5)
    rest = minutes if duplicate else minutes.drop(index=minutes.index[j])
    return pd.concat([rest, row], ignore_index=True)


@pytest.mark.parametrize("duplicate", [True, False])
def test_a_minute_corrected_after_the_decision_never_changes_its_features(cands: pd.DataFrame, minutes: pd.DataFrame,
                                                                          calendar: pd.DataFrame, duplicate: bool):
    """Quant ruling 7: features are computed from the minutes as known at decision_utc (serving's view). A revision
    written after the decision changes nothing; a minute that only arrives after it is absent at the decision."""
    one = cands[cands["tf"] == "15m"].head(1)
    dec = pd.Timestamp(one["decision_utc"].iloc[0])
    planted = _planted(minutes, dec, duplicate=duplicate)
    got = F.build_features(one, planted, calendar=calendar)
    if duplicate:
        want = F.build_features(one, minutes, calendar=calendar)
    else:
        known = planted[pd.to_datetime(planted["visible_at"], utc=True) <= dec]
        want = F.build_features(one, known, calendar=calendar)
    assert got.to_numpy().tobytes() == want.to_numpy().tobytes()


def test_a_decision_after_the_correction_reads_the_corrected_minute(cands: pd.DataFrame, minutes: pd.DataFrame,
                                                                    calendar: pd.DataFrame):
    """The other side of ruling 7: a later decision sees the revision (its rung bars carry the corrected values)."""
    c15 = cands[cands["tf"] == "15m"]
    first, later = c15.head(1), c15.tail(1)
    dec = pd.Timestamp(first["decision_utc"].iloc[0])
    planted = _planted(minutes, dec, duplicate=True)
    both = pd.concat([first, later])
    got = F.build_features(both, planted, calendar=calendar)
    plain = F.build_features(both, minutes, calendar=calendar)
    assert got.iloc[[0]].to_numpy().tobytes() == plain.iloc[[0]].to_numpy().tobytes()
    revised = planted.sort_values("visible_at", kind="stable").drop_duplicates("ts_utc", keep="last")
    want = F.build_features(later, revised.sort_values("ts_utc").reset_index(drop=True), calendar=calendar)
    np.testing.assert_array_equal(got.iloc[[1]].to_numpy(), want.to_numpy())


def test_prebuilt_rungs_are_refused_when_the_minutes_hold_revisions(cands: pd.DataFrame, minutes: pd.DataFrame,
                                                                    calendar: pd.DataFrame):
    one = cands[cands["tf"] == "15m"].head(1)
    planted = _planted(minutes, pd.Timestamp(one["decision_utc"].iloc[0]), duplicate=True)
    with pytest.raises(ValueError, match="revised"):
        F.build_features(one, planted, calendar=calendar, rungs=F.rung_frames(minutes, ("15m",)))


# ------------------------------------------------------------------------------------------------ C5 parity (card L264)
def _feed(dec: pd.DatetimeIndex, rng: np.random.Generator, noise: float) -> pd.DataFrame:
    base = np.random.default_rng(0).normal(size=(len(dec), len(F.GROUPS["D"])))
    df = pd.DataFrame(base + noise * rng.normal(size=base.shape), columns=list(F.GROUPS["D"]))
    return df.assign(decision_utc=dec)


def _feeds(bad: dict[tuple[str, str], str] | None = None, *, drop: tuple[str, str] | None = None,
           tsmom_4h: str = "nan") -> dict[str, dict[str, tuple[pd.DataFrame, pd.DataFrame]]]:
    rng = np.random.default_rng(1)
    dec = pd.date_range("2026-10-01", periods=60, freq="1h", tz="UTC")
    out: dict[str, dict[str, tuple[pd.DataFrame, pd.DataFrame]]] = {}
    for broker in HR.PARITY_BROKERS:
        out[broker] = {}
        for tf in F.PRIMARY_TFS:
            if (broker, tf) == drop:
                continue
            duk, brk = _feed(dec, rng, 0.0), _feed(dec, rng, 0.01)
            col = (bad or {}).get((broker, tf))
            if col:
                brk[col] = rng.normal(size=len(dec))                   # unrelated on the broker feed
            if tf == "4h" and tsmom_4h == "nan":
                duk["tsmom_score"] = brk["tsmom_score"] = np.nan        # structural: the engine's 4h memory
            elif tf == "4h" and tsmom_4h == "one_feed":
                duk["tsmom_score"] = np.nan
            out[broker][tf] = (duk, brk)
    return out


def test_pool_parity_passes_agreeing_feeds_with_tsmom_structural_at_4h():
    rep = F.pool_parity(_feeds())
    assert F.parity_failures(rep) == ()
    assert rep["brokers"]["icm"]["4h"]["tsmom_score"]["pass"] is None      # structural, not judged, not a failure


def test_a_column_failing_parity_at_one_tf_and_broker_is_nan_everywhere(built: pd.DataFrame):
    rep = F.pool_parity(_feeds({("vantage", "1h"): "rsi14"}))
    assert F.parity_failures(rep) == ("rsi14",)
    masked = F.mask_parity(built, F.parity_failures(rep))
    assert masked["rsi14"].isna().all()                                    # every T, not only 1h
    keep = [c for c in F.POOL if c != "rsi14"]
    np.testing.assert_array_equal(masked[keep].to_numpy(), built[keep].to_numpy())


def test_parity_fails_closed_on_a_missing_cell_or_a_structural_column_with_values():
    assert set(F.parity_failures(F.pool_parity(_feeds(drop=("icm", "15m"))))) == set(F.GROUPS["D"])
    assert F.parity_failures(F.pool_parity(_feeds(tsmom_4h="one_feed"))) == ("tsmom_score",)


@pytest.mark.parametrize("mature_days", [kl.MATURE_DAYS, 30])
def test_prefix_truncation_per_candidate_is_bit_identical(cands: pd.DataFrame, minutes: pd.DataFrame,
                                                          calendar: pd.DataFrame, mature_days: int,
                                                          monkeypatch: pytest.MonkeyPatch):
    """§B4 per-event prefix truncation: every minute after decision_utc cut, the candidate's 97 values are the same
    bits (with the key-zone book counted mature after 30 days too, so group F's values are compared, not NaNs)."""
    monkeypatch.setattr(F, "KZ_MATURE_DAYS", mature_days)
    built = F.build_features(cands, minutes, calendar=calendar)
    if mature_days == 30:
        assert np.isfinite(built[list(F.GROUPS["F"])].to_numpy()).sum() >= 5 * len(cands)
    vis = pd.to_datetime(minutes["visible_at"], utc=True)
    for i in (0, 3, len(cands) - 1):
        row = cands.iloc[[i]]
        dec = pd.Timestamp(row["decision_utc"].iloc[0])
        cut = minutes[np.asarray(vis <= dec)].reset_index(drop=True)
        again = F.build_features(row, cut, calendar=calendar)
        assert again.to_numpy().tobytes() == built.iloc[[i]].to_numpy().tobytes(), i


# ------------------------------------------------------------------------------------------------ groups
def test_side_signed_columns_flip_with_the_side(built: pd.DataFrame, cands: pd.DataFrame):
    trend = built["trend_swing_s_k0"].to_numpy()
    assert set(np.unique(trend[np.isfinite(trend)])) <= {-1.0, 0.0, 1.0}
    assert set(np.unique(built["trend_not_against"])) <= {0.0, 1.0}
    assert ((built["trend_not_against"] == 1) == (built["trend_swing_s_k0"] >= 0)).all()


def test_the_event_flag_is_a_scheduled_tier1_event_within_two_hours_known_at_decision():
    dec = pd.DatetimeIndex([pd.Timestamp(x, tz="UTC") for x in ("2024-02-01 11:00", "2024-02-01 12:00",
                                                                 "2024-02-01 15:31", "2024-02-05 12:00",
                                                                 "2023-12-01 12:00")])
    cal = pd.DataFrame({"event_id": ["a", "b"], "tier": [1, 1], "status": ["scheduled", "scheduled"],
                        "event_utc": [pd.Timestamp("2024-02-01 13:30", tz="UTC"), pd.Timestamp("2024-02-05 13:00", tz="UTC")],
                        "available_utc": [pd.Timestamp("2024-01-01", tz="UTC"), pd.Timestamp("2024-02-05 12:30", tz="UTC")]})
    out = F.event_flag(dec, cal)
    # 11:00 is 2.5 h before; 12:00 within; 15:31 past +2 h; 02-05 12:00 not yet known; 2023 before coverage
    np.testing.assert_array_equal(out, [0.0, 1.0, 0.0, 0.0, np.nan])


def test_key_zone_group_is_missing_until_the_book_is_mature(built: pd.DataFrame):
    assert built[list(F.GROUPS["F"])].isna().all().all()          # 12 weeks of history < MATURE_DAYS 540


def test_key_zone_group_reads_the_book_at_decision_re_signed_to_the_side(cands: pd.DataFrame, minutes: pd.DataFrame,
                                                                         calendar: pd.DataFrame,
                                                                         monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(F, "KZ_MATURE_DAYS", 30)
    out = F.build_features(cands, minutes, calendar=calendar)
    dec = pd.DatetimeIndex(pd.to_datetime(cands["decision_utc"], utc=True))
    order = np.argsort(epoch_ns(dec), kind="stable")
    fr = kl.key_level_frame(minutes, at=dec[order])                  # `at` must increase
    fr = fr.set_axis(order).sort_index()
    side = cands["side"].to_numpy()
    long = side > 0
    np.testing.assert_allclose(out["kz_with_dist_atr"], np.where(long, fr["sup_dist_atr"], fr["res_dist_atr"]))
    np.testing.assert_allclose(out["kz_against_dist_atr"], np.where(long, fr["res_dist_atr"], fr["sup_dist_atr"]))
    np.testing.assert_allclose(out["kz_with_strength_pct"],
                               np.where(long, fr["sup_strength_pct"], fr["res_strength_pct"]))
    assert set(np.unique(out["kz_edge_confluence"])) <= {0.0, 1.0}
    assert (out["kz_ahead_tf_rank"].between(0, len(kl.LEVEL_TFS))).all()
    assert (out["kz_ahead_touches"] >= 0).all()
    assert np.isfinite(out["kz_with_dist_atr"]).all() and np.isfinite(out["kz_edge_confluence"]).all()
    ok = np.isfinite(out["room_next_box_atr"]) & np.isfinite(out["kz_against_dist_atr"])
    assert np.isfinite(out.loc[ok, "kz_room_minus_box_atr"]).all()


def test_group_d_is_masked_at_1d_even_when_the_memory_would_fill_it(monkeypatch):
    dec = pd.DatetimeIndex(["2012-03-01 22:00", "2012-03-02 22:00"], tz="UTC")

    def rows(_m, _tf, d):
        return pd.DataFrame({"decision_utc": d, **{c: 1.0 for c in F.GROUPS["D"]}})
    monkeypatch.setattr(F.HR, "engine_rows", rows)
    side = np.array([1, -1])
    assert F._market(pd.DataFrame(), dec, np.array(["1d", "1d"]), side).isna().all().all()
    assert F._market(pd.DataFrame(), dec, np.array(["4h", "4h"]), side).notna().all().all()
