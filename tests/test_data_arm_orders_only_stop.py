"""The box-learn-v1 data arms' runtime stops end ORDERS only (quant re-review 2026-12-17, BXL-ORDERS-PRECONDITIONS O1:
"a disaster-stop, loss-cap or 300-fill stop ends orders only, and the arm and its twin keep recording replay-only to
end_utc and across a restart"); retiring either leg stops the pair's orders together (quant LOW); and the card's
fill-minus-replay kill (prereg-2026-12-15-box-learn-v1.md section A4, BXL-FILL-REPLAY-KILL-READER, O3) is read
beside the other two kills (goldbot/engine/data_arm_kills.py)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.db import Database
from goldbot.engine import data_arm_kills as K
from goldbot.engine import exploration, exploration_learning
from goldbot.research import arm_rules_redbox as X
from goldbot.research.exploration_data import LEVEL_LABEL_RULE, record_candidate
from tests.test_box_level_break import _spy
from tests.test_data_arm_kills import (  # noqa: F401 - _booked: autouse fixture
    DAYS,
    _arms,
    _booked,
    _close,
    _pass,
)
from tests.test_exploration_engine import _actions, _sent

PAIR = {"BXL15", "BXLC15"}


@pytest.fixture(autouse=True)
def _same_ladder(monkeypatch: pytest.MonkeyPatch) -> None:
    """The twin's random ladder is the arm's own boxes, so both legs break and touch at the same close and minute."""
    monkeypatch.setattr(X, "random_ladder", lambda arm_id, tops, bots: (tops, bots))


def _replayed(eng: Any) -> dict[str, list[tuple[Any, ...]]]:
    """Each leg's candidate rows at the test's break: (blocked reason, taken, entry_ref_ns)."""
    with eng.exploration.db.connection() as conn:
        rows = conn.execute("SELECT arm_id, blocked_reason, taken, entry_ref_ns FROM exploration_obs "
                            "WHERE arm_id IN ('BXL15', 'BXLC15') AND candidate_id NOT LIKE 'fill:%' ORDER BY arm_id").fetchall()
    out: dict[str, list[tuple[Any, ...]]] = {}
    for arm_id, why, taken, ref in rows:
        out.setdefault(str(arm_id), []).append((why, bool(taken), ref))
    return out


def _assert_both_legs_record_replay_only(eng: Any) -> None:
    ex = eng.exploration
    assert PAIR <= ex.retired and PAIR <= ex.recording                       # no order, the rule still running
    assert not any(exploration.silent(ex, a) for a in PAIR)
    assert not _sent(eng), eng.decisions
    refused = {d["arm"] for d in eng.decisions if d.get("action") == "exploration_refused:replay_only"}
    assert refused == PAIR, eng.decisions
    rows = _replayed(eng)
    for a in PAIR:
        [(why, taken, ref)] = rows[a]
        assert why == "replay_only" and not taken and ref is not None        # labelled from the touch (level_touch)


# ------------------------------------------------------------------------------------------------ O1: orders only
def test_a_disaster_stop_ends_orders_and_both_legs_keep_recording_across_a_restart(tmp_path, monkeypatch) -> None:
    for i, day in enumerate(DAYS):
        _close(tmp_path, f"s{i}", day)
    for start in range(2):                                   # the second engine knows nothing of the first in memory
        eng = _pass(tmp_path, monkeypatch)
        [kill] = _actions(eng, K.DISASTER_STOP)
        assert kill["arm"] == "BXL15"
        assert {d["arm"] for d in _actions(eng, K.REPLAY_ONLY)} == PAIR
        ex = eng.exploration
        assert PAIR <= ex.retired and PAIR <= ex.recording and not _sent(eng), (start, eng.decisions)
        refused = {d["arm"] for d in eng.decisions if d.get("action") == "exploration_refused:replay_only"}
        assert refused == PAIR, (start, eng.decisions)
        rows = _replayed(eng)                                # one row per break and leg, written by the first start
        assert {a: [(w, t) for w, t, _ in r] for a, r in rows.items()} == {a: [("replay_only", False)] for a in PAIR}
        assert all(ref is not None for r in rows.values() for _, _, ref in r)


@pytest.mark.parametrize("stop", [exploration_learning.LOSS_CAP, exploration_learning.READ_DUE])
def test_a_loss_cap_or_a_300_fill_stop_ends_orders_and_both_legs_keep_recording(tmp_path, monkeypatch, stop) -> None:
    if stop == exploration_learning.LOSS_CAP:
        for i in range(160):
            _close(tmp_path, f"x{i}", "2025-03-03", "target")                 # 160 x -1.0 against a cap of 150
    else:
        for i in range(300):
            _close(tmp_path, f"x{i}", "2025-03-03", "target", pnl=0.1)        # 300 admissible fills, no loss
    eng = _pass(tmp_path, monkeypatch)
    assert [d["arm"] for d in _actions(eng, stop)] == ["BXL15"]
    _assert_both_legs_record_replay_only(eng)


def test_a_stopped_data_arm_never_reaches_the_risk_gate(tmp_path, monkeypatch) -> None:
    for i, day in enumerate(DAYS):
        _close(tmp_path, f"s{i}", day)
    from tests.test_box_level_break import _boxes_at_last_close, _minute, _through
    from tests.test_exploration_demo_limits import _engine
    from tests.test_exploration_engine import CLOSE, _at
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(tmp_path, _arms(), caps={"BXL15": 100.0, "BXLC15": 100.0})
    seen = _spy(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = [d for d in eng.decisions if d.get("action") == "exploration_level_armed" and d["arm"] == "BXL15"]
    _minute(eng, pb, CLOSE, mid=armed[0]["level"], touch=_through(armed[0]["side"], armed[0]["level"]))
    assert not seen and not _sent(eng)


def test_a_stop_of_either_leg_records_both_and_a_stop_of_any_other_arm_records_neither(tmp_path, monkeypatch) -> None:
    eng = _pass(tmp_path, monkeypatch)
    assert K.recording_after_stop(eng, eng.exploration, {"BXL15"}) == PAIR
    assert K.recording_after_stop(eng, eng.exploration, {"BXLC15"}) == PAIR
    assert K.recording_after_stop(eng, eng.exploration, {"NOPE"}) == frozenset()


def test_an_arm_refused_because_its_twin_is_not_configured_here_records_nothing_alone(tmp_path, monkeypatch) -> None:
    """Both legs or neither: one leg is no contrast."""
    eng = _pass(tmp_path, monkeypatch, [a for a in _arms() if a.arm_id == "BXL15"])
    assert "BXL15" in eng.exploration.retired and "BXL15" not in eng.exploration.recording
    assert not _sent(eng) and not _replayed(eng)


# ------------------------------------------------------------------------------------------------ retire both together
def _retired_by_review(state: Path, arm_id: str) -> None:
    with Database.open(state, "aux").write() as conn:
        conn.execute("INSERT INTO exploration_arm_status (broker, arm_id, status, day, rule, recorded_ns) "
                     "VALUES ('icm', ?, 'retired', '2025-03-03', 'daily review', 0)", (arm_id,))


def test_a_runtime_retirement_of_the_twin_stops_the_arms_orders_and_both_keep_recording(tmp_path,
                                                                                       monkeypatch) -> None:
    _retired_by_review(tmp_path, "BXLC15")
    eng = _pass(tmp_path, monkeypatch)
    [kill] = _actions(eng, K.TWIN_RETIRED)
    assert kill["arm"] == "BXL15" and kill["twin"] == "BXLC15"
    _assert_both_legs_record_replay_only(eng)


def test_a_runtime_retirement_of_the_arm_stops_its_twin_and_both_keep_recording(tmp_path, monkeypatch) -> None:
    _retired_by_review(tmp_path, "BXL15")
    eng = _pass(tmp_path, monkeypatch)
    assert any(d.get("arm") == "BXLC15" and d.get("action") == "exploration_arm_unqualified" for d in eng.decisions)
    _assert_both_legs_record_replay_only(eng)


@pytest.mark.parametrize("leg", ["BXL15", "BXLC15"])
def test_retiring_either_leg_in_the_spec_stops_the_orders_of_both(tmp_path, monkeypatch, leg) -> None:
    gone = {"retired_day": "2025-03-01", "retired_rule": "a reviewed retirement"}
    arms = [a.model_copy(update={"spec": a.spec.model_copy(update=gone)}) if a.arm_id == leg else a for a in _arms()]
    eng = _pass(tmp_path, monkeypatch, arms)
    assert PAIR <= eng.exploration.retired and not _sent(eng), eng.decisions


# ------------------------------------------------------------------------------------------------ O3: fill minus replay
def _fills(state: Path, gaps: list[float], *, arm_id: str = "BXL15", broker: str = "icm", no_entry: str | None = None,
           day: str = "2025-03-03") -> None:
    """Closed fills of `arm_id` whose fill label minus its r2 replay label is each of `gaps` (R), labelled
    touch-anchor-1 as a level-touch row is."""
    db = Database.open(state, "aux")
    for k, gap in enumerate(gaps):
        cid = f"fill:{broker}:{arm_id}:{day}:{no_entry}:{k}"
        at = pd.Timestamp(f"{day} 08:00", tz="UTC") + pd.Timedelta(minutes=k)
        assert record_candidate(db, candidate_id=cid, account_id="icm-probe", broker=broker, arm_id=arm_id,
                                family="x", style="intraday", tf="15m", side=1, decision_utc=at, stop_dist=3.0,
                                target_dist=4.0, max_hold_s=3600, taken=True, branch="random", mu=1.0,
                                entry_ref_utc=at + pd.Timedelta(minutes=1), target_price=2404.0)
        exit_ns = int((at + pd.Timedelta(minutes=30)).value)
        with db.write() as conn:
            conn.execute("UPDATE exploration_obs SET label_fill_r = ?, exit_ns = ? WHERE candidate_id = ?",
                         (gap, exit_ns, cid))
            conn.execute("INSERT INTO exploration_replay (candidate_id, replay_version, label_exit_ns, sim_r, mid_r, "
                         "barrier, entry_price, exit_price, entry_charge_usd, exit_charge_usd, cost_model_version, "
                         "cost_effective_ns, labelled_ns, no_entry, label_rule) VALUES (?, 'r2', ?, 0.0, 0.0, 'time', "
                         "2400.0, 2400.0, 0.0, 0.0, 'c', 0, 0, ?, ?)", (cid, exit_ns, no_entry, LEVEL_LABEL_RULE))


@pytest.mark.parametrize(("n", "gap", "killed"), [
    (49, -1.0, False),                 # 49 fills: never judged, whatever the gap
    (50, -1.0, True),
    (50, -0.31, True),
    (50, -0.30, False),                # the card: "below -0.3 R"; at it is not below
    (50, -0.29, False),
], ids=["49_fills", "50_fills", "below_threshold", "at_threshold", "above_threshold"])
def test_a_mean_fill_minus_replay_below_minus_0_3_r_over_50_fills_stops_the_arms_orders(tmp_path, monkeypatch, n, gap,
                                                                                       killed) -> None:
    _fills(tmp_path, [gap] * n)
    eng = _pass(tmp_path, monkeypatch)
    kills = _actions(eng, K.FILL_BELOW_REPLAY)
    assert bool(kills) is killed, eng.decisions
    if killed:
        assert kills[0]["arm"] == "BXL15" and kills[0]["fills"] == 50 and kills[0]["broker"] == "icm"
        _assert_both_legs_record_replay_only(eng)
    else:
        assert [d["arm"] for d in _sent(eng)] == ["BXL15"]


def test_the_fill_minus_replay_kill_is_a_latch_on_the_first_50_fills(tmp_path, monkeypatch) -> None:
    """Fifty fills a full R short, then fifty a full R long: the read at fill 50 had fired; a later restart still
    refuses the arm (the mean over all 100 is 0)."""
    _fills(tmp_path, [-1.0] * 50)
    _fills(tmp_path, [1.0] * 50, day="2025-03-04")
    assert K.gap_breach([-1.0] * 50 + [1.0] * 50) == (50, -1.0)
    assert _actions(_pass(tmp_path, monkeypatch), K.FILL_BELOW_REPLAY)


def test_a_fill_whose_replay_never_entered_is_left_out_of_the_mean_and_counted(tmp_path, monkeypatch) -> None:
    """Card erratum 40: "A fill whose replay is target_passed is left out of the Execution mean and counted"."""
    _fills(tmp_path, [-1.0] * 49)
    _fills(tmp_path, [-1.0] * 5, no_entry="target_passed")
    eng = _pass(tmp_path, monkeypatch)
    assert not _actions(eng, K.FILL_BELOW_REPLAY)
    _fills(tmp_path, [-1.0], day="2025-03-04")
    [kill] = _actions(_pass(tmp_path, monkeypatch), K.FILL_BELOW_REPLAY)
    assert kill["fills"] == 50 and kill["replay_no_entry"] == 5


def test_the_fill_minus_replay_kill_reads_this_arm_on_this_hosts_broker_only(tmp_path, monkeypatch) -> None:
    """Evidence is keyed (broker, arm) (card section A4): another broker's fills and another arm's never count."""
    _fills(tmp_path, [-1.0] * 50, broker="vantage")
    _fills(tmp_path, [-1.0] * 50, arm_id="BXL1H")
    assert not _actions(_pass(tmp_path, monkeypatch), K.FILL_BELOW_REPLAY)


def test_the_fill_minus_replay_kill_never_fires_while_the_arm_is_replay_only(tmp_path, monkeypatch) -> None:
    """The shipped rows send nothing: no fill, so no read can fire, and both legs record as they do today."""
    arms = [a.model_copy(update={"spec": a.spec.model_copy(update={"control_mode": "replay_only"})})
            if a.arm_id == "BXL15" else a for a in _arms()]
    eng = _pass(tmp_path, monkeypatch, arms)
    assert not _actions(eng, K.FILL_BELOW_REPLAY) and not _sent(eng)
    assert {a for a, rows in _replayed(eng).items() if rows} == PAIR
