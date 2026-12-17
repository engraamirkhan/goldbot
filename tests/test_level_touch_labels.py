"""The replay labels of box-learn-v1's level-touch candidates (docs/research/prereg-2026-12-15-box-learn-v1.md sections
A1 and A4; quant F1, 2026-12-17). A candidate is decided at its break's close and entered at its touch, so r1, r2 and the
excursions start at the minute after the touch bar's close, hold from there and exit at the next box's edge; "If there
is no retest, the event is recorded NO_RETEST, labelled 0 R and charged no cost". Every row without a touch anchor (each
row written before aux migration 61, and every other arm's) replays from its decision exactly as before."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.db.migrations import AUX, compat_back_to, migrate
from goldbot.engine import exploration, level_touch
from goldbot.research import exploration_data as ex
from tests.test_box_level_break import (
    _armed,
    _boxes_at_last_close,
    _engine_arm,
    _minute,
    _through,
)
from tests.test_eval2_replay_v2 import _fixed, _v2
from tests.test_exploration_data import COSTS, T0, _m1
from tests.test_exploration_engine import CLOSE, _at, _engine

pytestmark = pytest.mark.usefixtures("unknown_arms_are_gold")
MIN = pd.Timedelta(minutes=1)
TOUCH = T0 + 2 * MIN                                        # the close of the touch bar [T0+1m, T0+2m)


def _cand(db: Database, cid: str, *, side: int = 1, ref: pd.Timestamp | None = TOUCH, price: float | None = 2004.0,
          blocked: str | None = None, hold_s: int = 600, tf: str = "15m") -> None:
    assert ex.record_candidate(db, candidate_id=cid, account_id="icm-probe", broker="icm", arm_id="BXL15",
                               family="box_level", style="intraday", tf=tf, side=side, decision_utc=T0, stop_dist=5.0,
                               target_dist=3.9, max_hold_s=hold_s, taken=blocked is None, blocked_reason=blocked,
                               mu=0.0 if blocked else 0.5, entry_ref_utc=ref, target_price=price)


def _path(peak: float = 2005.0) -> pd.DataFrame:
    """Break close 2003, back through the level (2000) in the minute [T0+1m, T0+2m), 2000.5 after it, then `peak` in the
    sixth minute after the touch."""
    flat = (2000.5, 2000.5, 2000.5)
    return _m1(T0, [(2003.0, 2003.0, 2003.0), (2003.0, 2003.0, 1999.0), *[flat] * 5, (2000.5, peak, 2000.5), *[flat] * 60])


def _r2(db: Database, bars: pd.DataFrame, cutoff: pd.Timestamp = T0 + pd.Timedelta(hours=1)) -> pd.DataFrame:
    ex.label_candidates_v2(db, bars, _fixed(_v2()), broker="icm", cutoff=cutoff)
    with db.connection() as conn:
        return pd.read_sql_query("SELECT * FROM exploration_replay", conn).set_index("candidate_id")


def test_a_level_touch_candidate_replays_from_its_touch_close_not_its_break(tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    _cand(db, "touch")
    bars = _path()
    assert ex.label_candidates(db, bars, COSTS, cutoff=T0 + pd.Timedelta(hours=1)) == 1
    row = _r2(db, bars).loc["touch"]
    assert row["entry_price"] == pytest.approx(2000.6)            # ask_open of minute T0+2m, not 2003.1 at the break
    assert row["barrier"] == "target" and row["exit_price"] == pytest.approx(2004.0, abs=0.011)    # the box edge
    assert row["label_exit_ns"] == (TOUCH + 6 * MIN).value
    r1 = ex.read_obs(db).iloc[0]
    assert r1["label_barrier"] == "target" and r1["label_exit_utc"] == TOUCH + 6 * MIN
    assert r1["label_sim_r"] == pytest.approx((2004.0 - 2000.6 - 2 * 0.15 - 0.07) / 5.0)
    assert r1["label_rule"] == row["label_rule"] == ex.LEVEL_LABEL_RULE


def test_a_short_level_touch_exits_at_the_box_edge_below_it(tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    _cand(db, "s", side=-1, price=1996.0)
    flat = (2000.0, 2000.0, 2000.0)
    row = _r2(db, _m1(T0, [flat] * 5 + [(2000.0, 2000.0, 1995.0)] + [flat] * 60)).loc["s"]
    assert row["entry_price"] == pytest.approx(1999.9) and row["exit_price"] == pytest.approx(1996.0, abs=0.011)


def test_a_level_touch_hold_counts_from_the_touch(tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    _cand(db, "held", hold_s=900)
    bars = _path(peak=2001.0)                                   # never reaches the box: the time exit
    ex.label_candidates(db, bars, COSTS, cutoff=T0 + pd.Timedelta(hours=1))
    row = _r2(db, bars).loc["held"]
    assert row["barrier"] == "time" and row["label_exit_ns"] == (TOUCH + pd.Timedelta(minutes=15)).value
    assert ex.read_obs(db)["label_exit_utc"].iloc[0] == TOUCH + pd.Timedelta(minutes=15)


@pytest.mark.parametrize("why", [level_touch.NO_RETEST, level_touch.TARGET_PASSED])
def test_a_no_retest_row_is_labelled_zero_r_without_cost(tmp_path: Path, why: str) -> None:
    """Both breaks that never became a trade: 0 R, no charge, each under its own barrier so they are counted apart."""
    db = Database.open(tmp_path, "aux")
    _cand(db, "none", blocked=why)
    bars = _path()                                              # the path a replay would win on
    cutoff = T0 + pd.Timedelta(hours=1)
    assert ex.label_candidates(db, bars, COSTS, cutoff=cutoff) == 1
    row = _r2(db, bars, cutoff).loc["none"]
    assert (row["sim_r"], row["mid_r"], row["entry_charge_usd"], row["exit_charge_usd"]) == (0.0, 0.0, 0.0, 0.0)
    for version in ex.REPLAY_VERSIONS:
        got = ex.read_obs(db, replay_version=version).iloc[0]
        assert got["label_sim_r"] == 0.0 and got["label_barrier"] == why and got["label_exit_utc"] == TOUCH
        assert got["label_rule"] == ex.LEVEL_LABEL_RULE
    assert ex.label_excursions(db, bars, broker="icm", cutoff=cutoff) == {"written": 0, "mismatch": 0, "no_path": 0}


def test_a_no_retest_row_is_not_labelled_before_its_entry_window_closed(tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    _cand(db, "none", blocked="no_retest")
    assert ex.label_candidates(db, _path(), COSTS, cutoff=TOUCH - MIN) == 0
    assert _r2(db, _path(), TOUCH - MIN).empty


def test_an_entry_already_past_the_box_edge_is_target_passed_not_a_trade(tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    _cand(db, "past", price=2000.4)                             # the entry's ask open is 2000.6
    _r2(db, _path())
    got = ex.read_obs(db, replay_version="r2").iloc[0]
    assert got["label_barrier"] == "target_passed" and got["label_sim_r"] == 0.0


@pytest.mark.parametrize("rule", [None, "touch-anchor-0"])
def test_a_level_row_labelled_under_another_rule_reads_unlabelled(tmp_path: Path, monkeypatch: Any, rule: str | None) -> None:
    """Quant R1 (2026-12-17): labels are written once, so a rollback release (no rule name: the entry at the break's
    close again, +0.05 to +0.2 R on fill minus replay) or a later rule would leave two label rules under one replay
    version. Only touch-anchor-1 is read on a row with a touch anchor; every other row reads as before."""
    db = Database.open(tmp_path, "aux")
    bars, cutoff = _path(), T0 + pd.Timedelta(hours=1)
    _cand(db, "level")
    with monkeypatch.context() as other_release:
        other_release.setattr(ex, "LEVEL_LABEL_RULE", rule)
        assert ex.label_candidates(db, bars, COSTS, cutoff=cutoff) == 1 and len(_r2(db, bars)) == 1
    _cand(db, "kept")
    _cand(db, "plain", ref=None, price=None)
    ex.label_candidates(db, bars, COSTS, cutoff=cutoff)
    assert len(_r2(db, bars)) == 3
    labels = ["label_sim_r", "label_mid_r", "label_barrier", "label_exit_utc", "cost_model_version"]
    for version in ex.REPLAY_VERSIONS:
        got = ex.read_obs(db, replay_version=version).set_index("candidate_id")
        assert len(got) == 3 and got.loc["level", labels].isna().all()
        assert got.loc[["kept", "plain"], "label_sim_r"].notna().all()
        assert set(ex.read_obs(db, replay_version=version, as_of=cutoff)["candidate_id"]) == {"kept", "plain"}


def test_a_fill_whose_replay_never_entered_has_no_entry_leg_gap(tmp_path: Path) -> None:
    """Quant R1: a row that never traded in the replay stores entry price 0, which read as an entry leg of about -180 R
    against a real fill at 15m."""
    db = Database.open(tmp_path, "aux")
    _cand(db, "past", price=2000.4)                             # target_passed in the replay, filled at the broker
    _cand(db, "both")
    bars = _path()
    assert set(_r2(db, bars)["no_entry"].dropna()) == {"target_passed"}
    for cid in ("past", "both"):
        assert ex.record_fill(db, candidate_id=cid, entry_utc=TOUCH, exit_utc=TOUCH + MIN, entry_price=2000.6,
                              exit_price=2001.6, cost_per_oz=0.07, censored=False)
    p = ex.fill_replay_pairs(db, broker="icm").set_index("candidate_id")
    assert pd.isna(p.loc["past", "entry_fill_minus_replay_r"]) and p.loc["past", "label_barrier"] == "target_passed"
    assert abs(p.loc["both", "entry_fill_minus_replay_r"]) < 0.2


def test_a_row_without_a_touch_anchor_replays_from_its_decision_as_before_even_when_blocked_under_a_level_reason(
        tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    _cand(db, "old", ref=None, price=None, blocked="no_retest")
    _cand(db, "level")
    bars = _path()
    ex.label_candidates(db, bars, COSTS, cutoff=T0 + pd.Timedelta(hours=1))
    row = _r2(db, bars).loc["old"]
    assert row["entry_price"] == pytest.approx(2003.1) and pd.isna(row["label_rule"]) and pd.isna(row["no_entry"])
    was = ex.replay_label_v2(bars, side=1, decision_utc=T0, stop_dist=5.0, target_dist=3.9, max_hold_s=600, tf="15m",
                             costs=_v2())
    assert was is not None and row["sim_r"] == was.sim_r and row["label_exit_ns"] == was.exit_utc.value
    r1 = ex.read_obs(db).set_index("candidate_id").loc["old"]
    assert r1["label_barrier"] == was.barrier and pd.isna(r1["label_rule"])


def test_the_forward_replay_frame_starts_a_level_touch_at_its_touch_and_accepts_a_frame_without_the_new_columns(
        tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    _cand(db, "touch")
    rows = ex.read_obs(db)
    cutoff = T0 + pd.Timedelta(hours=1)
    assert ex.replay_frame_v2(_path(), rows, _fixed(_v2()), cutoff=cutoff)["entry_price"].iloc[0] == pytest.approx(2000.6)
    plain = rows.drop(columns=["entry_ref_utc", "target_price", "blocked_reason"])
    assert ex.replay_frame_v2(_path(), plain, _fixed(_v2()), cutoff=cutoff)["entry_price"].iloc[0] == pytest.approx(2003.1)


def test_the_excursion_of_a_level_touch_follows_its_labels_path(tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    _cand(db, "touch")
    bars, cutoff = _path(), T0 + pd.Timedelta(hours=1)
    _r2(db, bars, cutoff)
    assert ex.label_excursions(db, bars, broker="icm", cutoff=cutoff) == {"written": 1, "mismatch": 0, "no_path": 0}


def test_a_missing_entry_bar_is_counted_at_the_touch_and_never_for_a_break_that_did_not_trade(tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    _cand(db, "touch")
    _cand(db, "none", blocked="no_retest")
    bars = _path()
    assert ex.entry_bar_missing(bars, ex.read_obs(db)) == 0
    assert ex.entry_bar_missing(bars[bars["ts_utc"] != TOUCH], ex.read_obs(db)) == 1


def test_an_entry_anchor_before_the_decision_is_quarantined(tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    _cand(db, "bad", ref=T0 - MIN)
    assert ex.read_obs(db).empty


def test_a_lifecycle_day_waits_for_a_level_touch_hold_counted_from_its_touch(tmp_path: Path) -> None:
    """`arm_lifecycle.freeze` voids a settled day whose candidates are unlabelled: a 4h touch comes up to 16 h after its
    break, so its day settles that much later."""
    from goldbot.research import arm_lifecycle as L
    from goldbot.research.arms import Arm
    from tests.test_box_level_break import _params
    db = Database.open(tmp_path, "aux")
    _cand(db, "touch", ref=T0 + pd.Timedelta(hours=16), hold_s=3600, tf="4h")
    ex.label_candidates_v2(db, _path(), _fixed(_v2()), broker="icm", cutoff=T0)
    arm = Arm(id="BXL15", rule="box_level_break", timeframe="4h", params=_params("4h"))
    terms, _ = L.day_terms(ex.read_obs(db, replay_version="r2"), arm, control="BXLC15", day="2026-10-05")
    assert terms["hold_s"].tolist() == [17 * 3600.0]


# ---------------------------------------------------------------------------------------------- the engine writes them
def test_the_engine_records_the_touch_close_and_the_box_edge_and_the_label_enters_there(tmp_path: Path,
                                                                                       monkeypatch: Any) -> None:
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = _armed(eng)
    side, lv = armed["side"], armed["level"]
    _minute(eng, pb, CLOSE, mid=lv + side * 0.5)
    _minute(eng, pb, CLOSE + MIN, mid=lv + side * 0.2, touch=_through(side, lv))
    assert eng.exploration is not None
    db = eng.exploration.db
    row = ex.read_obs(db).iloc[0]
    assert row["decision_utc"] == CLOSE and row["entry_ref_utc"] == CLOSE + 2 * MIN
    assert row["target_price"] == pytest.approx(armed["target_level"]) and row["taken"]
    past = armed["target_level"] + side * 0.5
    after = _m1(CLOSE + 2 * MIN, [(lv, lv, lv), (lv, max(lv, past), min(lv, past)), *[(lv, lv, lv)] * 10])
    f = ex.replay_frame_v2(after, ex.read_obs(db), _fixed(_v2().model_copy(
        update={"effective_utc": CLOSE - pd.Timedelta(days=3)})), cutoff=CLOSE + pd.Timedelta(hours=1))
    assert f["entry_price"].iloc[0] == pytest.approx(lv + side * 0.1)              # the open of minute CLOSE + 2m
    assert f["exit_price"].iloc[0] == pytest.approx(armed["target_level"], abs=0.011)


def test_the_engine_records_a_break_never_retested_with_the_end_of_its_window(tmp_path: Path, monkeypatch: Any) -> None:
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(tmp_path, [_engine_arm("BXL15")], caps={"BXL15": 100.0})
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = _armed(eng)
    _minute(eng, pb, CLOSE + pd.Timedelta(minutes=59), mid=armed["level"] + armed["side"] * 3.0)
    assert eng.exploration is not None
    row = ex.read_obs(eng.exploration.db).iloc[0]
    assert row["entry_ref_utc"] == CLOSE + pd.Timedelta(hours=1) and row["blocked_reason"] == "no_retest"
    assert ex.no_entry_reason(row.to_dict()) == "no_retest"


def test_the_labeller_knows_exactly_the_engines_no_entry_reasons() -> None:
    assert ex.NO_ENTRY == {level_touch.NO_RETEST, level_touch.TARGET_PASSED}


# ---------------------------------------------------------------------------------------------- schema
def test_migration_61_only_adds_nullable_columns_and_a_rollback_still_writes_candidates(tmp_path: Path) -> None:
    m = next(x for x in AUX if x.version == 61)
    assert m.name == "exploration_level_anchor" and m.additive and m.statements == ()
    assert all(d in ("INTEGER", "REAL", "TEXT") for _, _, d in m.add_columns)
    assert compat_back_to(AUX, 61) == compat_back_to(AUX, 60)
    with sqlite3.connect(tmp_path / "aux.db") as conn:
        migrate(conn, "aux", migrations=AUX[:60])
        old = ("INSERT INTO exploration_obs (candidate_id, account_id, arm_id, family, style, tf, side, is_control, "
               "decision_ns, session_day, taken, recorded_ns) VALUES (?, 'a', 'S1a', 'f', 'scalp', '1m', 1, 0, 1, 'd', 1, 1)")
        conn.execute(old, ("before",))
        conn.commit()
        assert migrate(conn, "aux") == [61]
        conn.execute(old, ("after a rollback",))
        conn.commit()
        assert migrate(conn, "aux", migrations=AUX[:60]) == []      # the older code accepts the newer file
        assert conn.execute("SELECT COUNT(*), COUNT(entry_ref_ns), COUNT(target_price), COUNT(label_rule) "
                            "FROM exploration_obs").fetchone() == (2, 0, 0, 0)


def test_a_level_lost_on_a_restart_is_kept_but_never_gets_a_label(tmp_path: Path) -> None:
    """Its touch was never seen (the engine was down), so a replay from the restart would be an invented trade."""
    db = Database.open(tmp_path, "aux")
    _cand(db, "lost", blocked="lost_on_restart")
    _cand(db, "failed", blocked="level_error")                   # its touch was seen: labelled from it like any refusal
    bars = _path()
    assert ex.label_candidates(db, bars, COSTS, cutoff=T0 + pd.Timedelta(hours=1)) == 1
    assert list(_r2(db, bars).index) == ["failed"]
    assert list(ex.read_obs(db)["candidate_id"]) == ["failed"]
    kept = ex.read_obs(db, include_quarantined=True).set_index("candidate_id").loc["lost"]
    assert "lost_on_restart" in kept["quarantine"] and kept["blocked_reason"] == "lost_on_restart"
