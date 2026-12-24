"""box-learn-v2 synthetic rows (prereg-2026-12-24-box-learn-v2.md section 6; quant ruling 2026-12-24 section 6, the
eight conditions). Made-up minutes only."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from goldbot.data.resample import mid, resample_bars, ticks_to_1m
from goldbot.data.synthetic import synthetic_ticks
from goldbot.data.timeutil import utc_index
from goldbot.research import box_learn_candidates as BC
from goldbot.research import box_learn_features as BF
from goldbot.research import box_learn_labels as BL
from goldbot.research import box_learn_synth as BS

SPEC = BL.LabelSpec(gbpusd=1.25, gbpusd_source="test")
CAL = pd.DataFrame({"event_id": ["nfp:a"], "tier": [1], "status": ["scheduled"],
                    "event_utc": pd.to_datetime(["2024-02-02 13:30"], utc=True),
                    "available_utc": pd.to_datetime(["2024-01-20"], utc=True)})
LO, HI = pd.Timestamp("2024-01-01", tz="UTC"), pd.Timestamp("2024-06-01", tz="UTC")


@pytest.fixture(scope="module")
def minutes() -> pd.DataFrame:
    return ticks_to_1m(synthetic_ticks("2024-01-08", "2024-05-30", ticks_per_minute=1, seed=11))


def _all(m: pd.DataFrame, tf: str, s: int, cut: pd.Timestamp = HI) -> tuple[pd.DataFrame, ...]:
    c = BS.candidates(m, tf, s, LO, HI)
    ent, lab = BS.labels(c, BL.rows_file(m), m, SPEC, cut, s)
    return c, ent, lab, BS.features(c, m, CAL, tf, s)


@pytest.mark.parametrize(("tf", "shift"), [("4h", 1), ("4h", 3), ("1d", 4), ("1d", 20)])
def test_shifted_bars_are_real_minutes_on_a_moved_clock(minutes: pd.DataFrame, tf: str, shift: int) -> None:
    b, real = BC.decision_bars(minutes, tf, shift), BC.decision_bars(minutes, tf)
    opens = utc_index(b["ts_utc"])
    if tf == "4h":
        assert set(opens.hour % 4) == {shift} and set(opens.minute) == {0}
    assert not set(utc_index(b["visible_at"])) & set(utc_index(real["visible_at"]))
    m = mid(minutes)
    ts = pd.Series(utc_index(m["ts_utc"]))
    for r in b.iloc[[3, len(b) // 2, len(b) - 2]].itertuples():
        w = m[(ts >= pd.Timestamp(str(r.ts_utc))) & (ts < pd.Timestamp(str(r.visible_at)))]
        assert (r.open, r.close) == (w["open"].iloc[0], w["close"].iloc[-1])
        assert r.tick_count == w["tick_count"].sum()
    pd.testing.assert_frame_equal(BC.decision_bars(minutes, tf, 0), mid(resample_bars(minutes, tf)).reset_index(drop=True))


def test_only_the_cards_shifts_and_never_15m_or_1h(minutes: pd.DataFrame) -> None:
    assert BS.SHIFTS_H == {"4h": (1, 2, 3), "1d": (4, 8, 12, 16, 20)}
    for tf, s in (("15m", 1), ("1h", 1), ("4h", 4), ("4h", 0), ("1d", 24)):
        with pytest.raises(ValueError, match="no synthetic"):
            BS.candidates(minutes, tf, s, LO, HI)


def test_ids_are_new_no_group_d_and_the_shift_is_no_model_input(minutes: pd.DataFrame) -> None:
    ids = [set(BC.build_candidates(minutes, "4h", LO, HI)["event_id"])]
    for s in BS.SHIFTS_H["4h"]:
        c = BS.candidates(minutes, "4h", s, LO, HI)
        assert len(c) and (c["shift_h"] == s).all()
        ids.append(set(c["event_id"]))
    assert len(set.union(*ids)) == sum(map(len, ids))
    f = BS.features(c, minutes, CAL, "4h", s)
    assert list(f.columns) == list(BF.POOL) and "shift_h" not in BF.POOL
    assert f[list(BF.GROUPS["D"])].isna().all().all() and f["box_height_atr"].notna().all()
    assert BF.NO_MARKET == ("1d",)                                     # the real rows' setting is put back


@pytest.mark.parametrize(("tf", "shift"), [("4h", 2), ("1d", 8)])
def test_minutes_after_a_fold_cut_leave_its_rows_bit_identical(minutes: pd.DataFrame, tf: str, shift: int) -> None:
    """Conditions 1 and 8: a build on the whole window gives a fold the rows a build inside the fold would."""
    c, ent, lab, f = _all(minutes, tf, shift)
    done = ent.groupby("event_id")["exit_deadline_utc"].max()
    cut = pd.Timestamp("2024-04-20", tz="UTC")
    seen = minutes[utc_index(minutes["visible_at"]) <= cut].reset_index(drop=True)
    c2, ent2, lab2, f2 = _all(seen, tf, shift, cut)
    life = pd.Timedelta(days=30 if tf == "1d" else 7)                # entry life and hold over by the cut
    old = [i for i, d in zip(c["event_id"], c["decision_utc"], strict=True)
           if d + life < cut and not (done[i] >= cut)]
    if tf == "4h":
        assert len(old) >= 5
    for a, b in ((c, c2), (ent, ent2), (lab, lab2)):
        pd.testing.assert_frame_equal(a[a["event_id"].isin(old)].reset_index(drop=True),
                                      b[b["event_id"].isin(old)].reset_index(drop=True))
    f, f2 = f.set_axis(c["event_id"]), f2.set_axis(c2["event_id"])
    pd.testing.assert_frame_equal(f.loc[old], f2.loc[old])


def test_a_shifted_decision_never_sees_a_later_minute(minutes: pd.DataFrame) -> None:
    c = BS.candidates(minutes, "4h", 2, LO, HI)
    f = BS.features(c, minutes, CAL, "4h", 2)
    for i in (len(c) // 2, len(c) - 1):
        dec = c["decision_utc"].iloc[i]
        seen = minutes[utc_index(minutes["visible_at"]) <= dec].reset_index(drop=True)
        got = BS.features(c.iloc[[i]], seen, CAL, "4h", 2)
        assert np.array_equal(got.to_numpy(), f.iloc[[i]].to_numpy(), equal_nan=True)
