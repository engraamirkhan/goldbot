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
from goldbot.engine.exploration import ExplorationRecord
from goldbot.research import arm_rules_redbox as X
from goldbot.research import box_learn_net as BN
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
    replay_only = {a for a, arm in ex.arms.items() if arm.spec.control_mode == "replay_only"}
    assert ex.recording <= ex.retired | replay_only                          # trading-safety LOW 1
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
    # code review MEDIUM: a spec retirement ends both legs' recording and the contrast window (ruling item 7)
    assert not PAIR & eng.exploration.recording and not _replayed(eng), eng.decisions


def test_an_arm_refused_because_its_twin_does_not_match_records_neither_leg(tmp_path, monkeypatch) -> None:
    arm, twin = _arms()
    off = twin.model_copy(update={"spec": twin.spec.model_copy(
        update={"params": {**twin.spec.params, "disaster_atr": 2.0}})})
    eng = _pass(tmp_path, monkeypatch, [arm, off])
    assert any("does not match" in d.get("rule", "") for d in eng.decisions if d.get("arm") == "BXL15")
    assert PAIR <= eng.exploration.retired and not PAIR & eng.exploration.recording
    assert not _sent(eng) and not _replayed(eng)


def test_an_arm_past_its_until_day_stops_and_records_neither_leg(tmp_path, monkeypatch) -> None:
    """Code LOW: expiry is the row's end, not a runtime stop (EXPIRED is not in RECORDING_STOPS)."""
    assert exploration_learning.EXPIRED not in exploration_learning.RECORDING_STOPS
    from goldbot.research import arms as A
    monkeypatch.setattr(A, "_now", lambda: pd.Timestamp("2025-03-02", tz="UTC"))   # loaded before its until day
    arm, twin = _arms()
    old = arm.model_copy(update={"spec": arm.spec.model_copy(
        update={"learning": {**arm.spec.learning, "until": "2025-03-03"}})})
    eng = _pass(tmp_path, monkeypatch, [old, twin])
    assert [d["arm"] for d in _actions(eng, exploration_learning.EXPIRED)] == ["BXL15"], eng.decisions
    assert PAIR <= eng.exploration.retired and not PAIR & eng.exploration.recording and not _sent(eng)


def test_a_stopped_pair_is_never_held_by_the_refused_arms_daily_replay_cap(tmp_path, monkeypatch) -> None:
    """Trading-safety LOW 2: the shared bound of refused recording arms' rows never drops a stopped BXL leg's row."""
    monkeypatch.setattr(exploration, "REPLAY_RETIRED_DAILY_CAP", 0)
    for i, day in enumerate(DAYS):
        _close(tmp_path, f"s{i}", day)
    eng = _pass(tmp_path, monkeypatch)
    _assert_both_legs_record_replay_only(eng)
    assert not _actions(eng, "exploration_replay_cap")


# ------------------------------------------------------------------------------------------------ O3: fill minus replay
def _leg(**kw: Any) -> BN.ReplayLeg:
    """A replay row in Asia (03:01 to 03:31 UTC, one server day): factor 1.25 at both ends, no rollover."""
    base: dict[str, Any] = {"side": 1, "stop_dist": 3.0, "mid_r": 0.0, "entry_price": 2400.0, "barrier": "time",
                            "entry_utc": pd.Timestamp("2025-03-03 03:01", tz="UTC"),
                            "exit_utc": pd.Timestamp("2025-03-03 03:31", tz="UTC"), "no_entry": None}
    return BN.ReplayLeg(**{**base, **kw})


def _fills(state: Path, gaps: list[float], *, arm_id: str = "BXL15", broker: str = "icm", no_entry: str | None = None,
           day: str = "2025-03-03", pnl: float | None = 0.0, censored: bool = False, sim_r: float | None = None,
           mid_r: float | None = None) -> None:
    """Closed fills of `arm_id` (ledger and candidate rows) whose fill label minus the binding net R of its r2 replay
    (card item 31) is each of `gaps` (R): the replay's mid_r is set so its binding net R is 0, unless `mid_r` is given.
    `sim_r` (r2's own net) defaults to the binding net R. Labelled touch-anchor-1 as a level-touch row is."""
    db = Database.open(state, "aux")
    for k, gap in enumerate(gaps):
        cid = f"fill:{broker}:{arm_id}:{day}:{no_entry}:{censored}:{pnl}:{k}"
        at = pd.Timestamp(f"{day} 03:00", tz="UTC") + pd.Timedelta(seconds=k)
        entry, out = at + pd.Timedelta(minutes=1), at + pd.Timedelta(minutes=31)
        assert record_candidate(db, candidate_id=cid, account_id="icm-probe", broker=broker, arm_id=arm_id,
                                family="x", style="intraday", tf="15m", side=1, decision_utc=at, stop_dist=3.0,
                                target_dist=4.0, max_hold_s=3600, taken=True, branch="random", mu=1.0,
                                entry_ref_utc=entry, target_price=2404.0)
        leg = _leg(entry_utc=entry, exit_utc=out)
        mid = -BN.binding_net_r(leg, None) if mid_r is None else mid_r
        binding = BN.binding_net_r(leg.model_copy(update={"mid_r": mid}), None)
        rec = ExplorationRecord(
            client_order_id=cid, account_id="icm-probe", arm_id=arm_id, family="x", tf="15m", side=1, lots=0.01,
            signal_utc=at, sent_utc=at, atr_usd=3.0, stop_usd=3.0, target_usd=4.0, hold_s=3600, fill_price=2400.0,
            stop_loss=2.0, cost=0.5, exit_utc=out, exit_price=2400.0, exit_reason="time_exit", pnl=pnl,
            censored=censored)
        with db.write() as conn:
            exploration.LEDGER.upsert(conn, rec)
            conn.execute("UPDATE exploration_obs SET label_fill_r = ?, exit_ns = ?, censored = ? WHERE candidate_id = ?",
                         (None if censored else binding + gap, int(out.value), int(censored), cid))
            conn.execute("INSERT INTO exploration_replay (candidate_id, replay_version, label_exit_ns, sim_r, mid_r, "
                         "barrier, entry_price, exit_price, entry_charge_usd, exit_charge_usd, cost_model_version, "
                         "cost_effective_ns, labelled_ns, no_entry, label_rule) VALUES (?, 'r2', ?, ?, ?, 'time', "
                         "2400.0, 2400.0, 0.0, 0.0, 'c', 0, 0, ?, ?)",
                         (cid, int(out.value), binding if sim_r is None else sim_r, mid, no_entry, LEVEL_LABEL_RULE))


# ------------------------------------------------------------------------------------------------ binding net R
def test_the_binding_net_r_is_mid_r_less_the_frozen_session_round_trip_overshoot_and_paid_swap() -> None:
    """Card item 31: mid_r - [0.575 bp x P x (f_entry + f_exit)/2 + 1.75 bp x P on a stop + paid swap] / stop_dist."""
    from goldbot.labels.triple_barrier import SwapSpec
    from goldbot.research.history_replay import OVERSHOOT_BP, RT_BP
    assert (BN.RT_BP, BN.OVERSHOOT_BP) == (RT_BP, OVERSHOOT_BP) == (0.575, 1.75)      # one place, label hash cc164fad
    assert BN.SESSION_FACTOR == {"asia": 1.25, "london": 1.65, "newyork": 2.5}
    rt = 0.575e-4 * 2400.0 * 1.25
    assert BN.binding_net_r(_leg(mid_r=0.5), None) == pytest.approx(0.5 - rt / 3.0)
    assert BN.binding_net_r(_leg(mid_r=-1.0, barrier="stop"), None) == pytest.approx(-1.0 - (rt + 1.75e-4 * 2400) / 3)
    ny = _leg(entry_utc=pd.Timestamp("2025-03-03 18:00", tz="UTC"), exit_utc=pd.Timestamp("2025-03-04 01:00", tz="UTC"))
    swap = SwapSpec(long_usd_per_lot=-60.0, short_usd_per_lot=20.0)                 # 0.60 $/oz a night paid long
    nights = 1
    assert BN.binding_net_r(ny, swap) == pytest.approx(-(0.575e-4 * 2400 * (2.5 + 1.25) / 2 + 0.6 * nights) / 3)
    assert BN.binding_net_r(_leg(no_entry="target_passed", mid_r=0.7), swap) == 0.0     # no entry: 0 R, no cost


@pytest.mark.parametrize(("label", "mid_r", "sim_r", "killed"), [
    (-0.35, 0.0, 0.0, False),               # r2's own net breaches (-0.35), the binding net R does not (-0.2925)
    (-0.40, 0.0, -0.15, True),              # r2's own net does not (-0.25), the binding net R does (-0.3425)
], ids=["sim_breaches_binding_not", "binding_breaches_sim_not"])
def test_the_kill_reads_the_binding_net_r_not_r2s_own_net(tmp_path, monkeypatch, label, mid_r, sim_r, killed) -> None:
    """Quant 1 (review of 6d74b1b0): the Execution gap is the fill minus the replay's binding net R (card item 31)."""
    rt = BN.binding_net_r(_leg(), None)                     # -0.0575: the Asia round trip at P 2400 over 3.0
    assert rt == pytest.approx(-0.0575)
    _fills(tmp_path, [0.0] * 50, mid_r=mid_r, sim_r=sim_r)
    with Database.open(tmp_path, "aux").write() as conn:   # the fill label itself, the replay rows as written
        conn.execute("UPDATE exploration_obs SET label_fill_r = ? WHERE candidate_id LIKE 'fill:%'", (label,))
    assert bool(_actions(_pass(tmp_path, monkeypatch), K.FILL_BELOW_REPLAY)) is killed


def test_an_unreadable_fill_counts_as_minus_one_r_less_its_round_trip(tmp_path, monkeypatch) -> None:
    """Quant 2A, card item 23: a closed fill whose P&L is not readable is -1 R - round trip / stop (cost 0.5 over a
    stop loss of 2.0: -1.25 R), whatever its fill label says."""
    _fills(tmp_path, [0.0] * 50, pnl=None)
    [kill] = _actions(_pass(tmp_path, monkeypatch), K.FILL_BELOW_REPLAY)
    assert kill["fills"] == 50 and kill["unreadable"] == 50 and kill["mean_gap_r"] == pytest.approx(-1.25)


def test_a_censored_fill_stays_out_of_the_mean_and_is_counted(tmp_path, monkeypatch) -> None:
    """Quant 2B: a censored close has no fill label (exploration_data.record_fill): out of the mean, in the detail."""
    _fills(tmp_path, [-1.0] * 49)
    _fills(tmp_path, [-1.0] * 5, censored=True)
    assert not _actions(_pass(tmp_path, monkeypatch), K.FILL_BELOW_REPLAY)
    _fills(tmp_path, [-1.0], day="2025-03-04")
    [kill] = _actions(_pass(tmp_path, monkeypatch), K.FILL_BELOW_REPLAY)
    assert kill["fills"] == 50 and kill["censored"] == 5


def test_a_fill_excluded_from_the_cost_cells_still_counts(tmp_path, monkeypatch) -> None:
    """Quant 2B: a cost-cell exclusion voids a fill as cost evidence, never as evidence of broken execution."""
    _fills(tmp_path, [-1.0] * 50)
    with Database.open(tmp_path, "aux").write() as conn:
        for (cid,) in conn.execute("SELECT candidate_id FROM exploration_obs WHERE candidate_id LIKE 'fill:%'").fetchall():
            conn.execute("INSERT INTO evidence_exclusions VALUES (?, 'exploration', 'icm-probe', '[\"cost_cells\"]', "
                         "'x', 'x', 'x', 0, 1)", (cid,))
    assert _actions(_pass(tmp_path, monkeypatch), K.FILL_BELOW_REPLAY)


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


def test_each_leg_is_clipped_at_ten_r_so_one_wild_fill_does_not_fire_the_kill(tmp_path, monkeypatch) -> None:
    """Card A2 (erratum 15): labels are clipped at +-10 R. 49 zero gaps and one -25 R fill: mean -0.2 R clipped, not
    the -0.5 R unclipped."""
    assert BN.CLIP_R == 10.0
    assert BN.binding_net_r(_leg(mid_r=30.0), None) == 10.0 and BN.binding_net_r(_leg(mid_r=-30.0), None) == -10.0
    _fills(tmp_path, [0.0] * 49 + [-25.0])
    assert not _actions(_pass(tmp_path, monkeypatch), K.FILL_BELOW_REPLAY)


@pytest.mark.parametrize("known", [True, False])
def test_a_replay_leg_charged_no_swap_because_the_swap_is_unknown_is_flagged(tmp_path, monkeypatch, known) -> None:
    from goldbot.engine import rl_serve
    from goldbot.labels.triple_barrier import SwapSpec
    monkeypatch.setattr(rl_serve, "_swap_spec", lambda eng: SwapSpec.shipped() if known else None)
    _fills(tmp_path, [-1.0] * 50)
    [kill] = _actions(_pass(tmp_path, monkeypatch), K.FILL_BELOW_REPLAY)
    assert kill["swap_unknown"] is (not known)


def test_a_review_retirement_whose_read_fails_once_is_recorded_at_the_next_read(tmp_path, monkeypatch) -> None:
    """Code re-review of 490f0721: a transient aux.db error never leaves the pair stopped without recording until a
    restart; the stop of the replay-only twin waits for the next minute's read."""
    _retired_by_review(tmp_path, "BXL15")
    calls: list[int] = []
    real = K.reviewed

    def flaky(conn: Any, ex: Any) -> frozenset[str]:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("aux.db")
        return real(conn, ex)
    monkeypatch.setattr(K, "reviewed", flaky)
    from tests.test_exploration_engine import CLOSE
    eng = _pass(tmp_path, monkeypatch)                     # the first read fails: the twin's stop waits
    ex = eng.exploration
    assert calls == [1] and "BXLC15" not in ex.retired and not PAIR & ex.recording, eng.decisions
    exploration_learning.refresh(eng, ex, CLOSE + pd.Timedelta(minutes=5))      # the next minute reads again
    assert len(calls) == 2 and PAIR <= ex.retired and PAIR <= ex.recording and not _sent(eng), eng.decisions


def test_one_bad_ledger_row_is_counted_and_never_refuses_the_learning_entries(tmp_path, monkeypatch) -> None:
    """Code re-review of 490f0721: a row that cannot be read (a stop distance of 0) is pending and counted as
    `bad_rows`; the read goes on, so no arm's learning entries are refused for it."""
    _fills(tmp_path, [-1.0] * 51)
    with Database.open(tmp_path, "aux").write() as conn:
        conn.execute("UPDATE exploration_obs SET stop_dist = 0 WHERE candidate_id = "
                     "(SELECT MIN(candidate_id) FROM exploration_obs WHERE candidate_id LIKE 'fill:%')")
    eng = _pass(tmp_path, monkeypatch)
    [kill] = _actions(eng, K.FILL_BELOW_REPLAY)
    assert kill["fills"] == 50 and kill["bad_rows"] == 1 and kill["pending"] == 1
    assert eng.exploration.learning_ok and not _actions(eng, exploration_learning.UNREAD)
