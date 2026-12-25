"""The automated kill rules of the box-learn-v1 data arms (goldbot/engine/data_arm_kills.py; ADR 0125 section 7,
trading-safety M2, quant F5): 3 disaster-stop exits in 5 session days, and the twin not recording."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import yaml

from goldbot.data.store import Store
from goldbot.db import Database
from goldbot.engine import data_arm_kills as K
from goldbot.engine import exploration, exploration_learning, level_touch
from goldbot.engine.exploration import ExplorationRecord
from goldbot.research import arms as A
from goldbot.research.exploration_data import record_candidate
from tests.test_box_level_break import _boxes_at_last_close, _minute, _through
from tests.test_exploration_demo_limits import _engine
from tests.test_exploration_engine import CLOSE, _actions, _at, _sent

SPEC = Path(__file__).resolve().parents[1] / "config" / "exploration_arms.yaml"
# CLOSE is Tuesday 2025-03-04: its five session days are Wed 02-26 .. Tue 03-04
DAYS = ("2025-02-26", "2025-02-28", "2025-03-03")


@pytest.fixture(autouse=True)
def _booked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The K rows booked in a registry of the test's own, the loader's clock in March."""
    reg = tmp_path / "research_registry.jsonl"
    reg.write_text("".join(json.dumps({"config_hash": k, "family": A.LEARNING_FAMILY}) + "\n"
                           for k in A.EVIDENCE_EXEMPT_DATA_ARMS.values()))
    monkeypatch.setattr(A, "REGISTRY_PATH", reg)
    monkeypatch.setattr(A, "_now", lambda: pd.Timestamp("2025-03-04", tz="UTC"))


def _arms(since: str = "2025-02-05") -> list[exploration.Arm]:
    """BXL15 and its twin as config/exploration_arms.yaml carries them, their window moved to the tests' March and the
    arm sending (`control_mode: broker`): the kills are about its orders."""
    rows = {r["id"]: r for r in yaml.safe_load(SPEC.read_text())["arms"] if r["id"] in ("BXL15", "BXLC15")}
    arm = {**rows["BXL15"], "learning": {**rows["BXL15"]["learning"], "since": since, "until": "2025-03-20"},
           "control_mode": "broker"}
    return [exploration.Arm(spec=A.Arm(**arm), style="intraday"),
            exploration.Arm(spec=A.Arm(**rows["BXLC15"]), style="intraday", control_share=0.1)]


def _close(state: Path, cid: str, day: str, reason: str = "stop", *, arm_id: str = "BXL15",
           pnl: float | None = -1.0) -> None:
    sent = pd.Timestamp(f"{day} 10:00", tz="UTC")
    rec = ExplorationRecord(
        client_order_id=cid, account_id="icm-probe", arm_id=arm_id, family="x", tf="15m", side=1, lots=0.01,
        signal_utc=sent, sent_utc=sent, atr_usd=5.0, stop_usd=5.0, target_usd=10.0, hold_s=3600, fill_price=2400.0,
        stop_loss=2.0, cost=0.5, exit_utc=sent + pd.Timedelta(minutes=30), exit_price=2399.0, exit_reason=reason,
        pnl=pnl, censored=False)
    with Database.open(state, "aux").write() as conn:
        exploration.LEDGER.upsert(conn, rec)


def _break(state: Path, arm_id: str, day: str, n: int = 1, *, account: str = "icm-probe") -> None:
    db = Database.open(state, "aux")
    for k in range(n):
        assert record_candidate(db, candidate_id=f"{account}:{arm_id}:{day}:{k}", account_id=account, broker="icm",
                                arm_id=arm_id, family="x", style="intraday", tf="15m", side=1,
                                decision_utc=pd.Timestamp(f"{day} 08:00", tz="UTC") + pd.Timedelta(minutes=15 * k),
                                stop_dist=3.0, target_dist=4.0, max_hold_s=3600, taken=False, branch="blocked",
                                blocked_reason="no_retest", mu=0.0)


def _pass(state: Path, monkeypatch: pytest.MonkeyPatch, arms: list[exploration.Arm] | None = None) -> Any:
    """A fresh engine on `state` (nothing known in memory), a break at CLOSE and its touch: the arm enters if it may."""
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(state, arms or _arms(), caps={"BXL15": 100.0, "BXLC15": 100.0})
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    armed = [d for d in eng.decisions if d.get("action") == level_touch.ARMED and d["arm"] == "BXL15"]
    if armed:
        _minute(eng, pb, CLOSE, mid=armed[0]["level"], touch=_through(armed[0]["side"], armed[0]["level"]))
    return eng


# ------------------------------------------------------------------------------------------------ the disaster stops
def test_three_disaster_stop_exits_within_five_session_days_retire_the_arm_and_its_twin(tmp_path, monkeypatch) -> None:
    for i, day in enumerate(DAYS):
        _close(tmp_path, f"s{i}", day)
    eng = _pass(tmp_path, monkeypatch)
    assert not _sent(eng), eng.decisions
    [kill] = _actions(eng, K.DISASTER_STOP)
    assert kill["arm"] == "BXL15" and kill["days"] == list(DAYS) and "3 disaster-stop exits" in kill["rule"]
    assert {"BXL15", "BXLC15"} <= eng.exploration.retired                       # its twin stops with it
    assert {"BXL15", "BXLC15"} <= set(eng.exploration.arms)                    # configured: every exit kept


@pytest.mark.parametrize("closes", [
    [(d, "stop") for d in DAYS[:2]],                                            # two stops only
    [(DAYS[0], "stop"), (DAYS[1], "stop"), (DAYS[2], "target")],                # a target is no disaster stop
    [(DAYS[0], "stop"), (DAYS[1], "time_exit"), (DAYS[2], "stop")],
    [("2025-02-24", "stop"), ("2025-02-26", "stop"), ("2025-03-03", "stop")],   # six session days
], ids=["two", "a_target", "a_time_exit", "six_sessions"])
def test_fewer_or_wider_spread_stops_leave_the_arm_entering(tmp_path, monkeypatch, closes) -> None:
    for i, (day, reason) in enumerate(closes):
        _close(tmp_path, f"s{i}", day, reason)
    eng = _pass(tmp_path, monkeypatch)
    assert [d["arm"] for d in _sent(eng)] == ["BXL15"], eng.decisions
    assert not _actions(eng, K.DISASTER_STOP)


@pytest.mark.parametrize(("pnl", "killed"), [(None, True), (-1.0, False)], ids=["pnl_unread", "pnl_read"])
def test_a_broker_close_without_a_readable_pnl_counts_as_a_disaster_stop(tmp_path, monkeypatch, pnl, killed) -> None:
    """Trading-safety L2 2026-12-17: nobody can say the stop did not close it."""
    for i, day in enumerate(DAYS):
        _close(tmp_path, f"s{i}", day, "broker_close" if i == 1 else "stop", pnl=pnl if i == 1 else -1.0)
    assert bool(_actions(_pass(tmp_path, monkeypatch), K.DISASTER_STOP)) is killed


def test_the_disaster_stop_latch_holds_across_a_restart_after_its_window_has_passed(tmp_path, monkeypatch) -> None:
    """Three stops in one week of February, none since: a fresh process still refuses the arm in March (a latch, not a
    rolling refusal)."""
    for i, day in enumerate(("2025-02-10", "2025-02-11", "2025-02-12")):
        _close(tmp_path, f"s{i}", day)
    for _ in range(2):
        eng = _pass(tmp_path, monkeypatch)
        assert not _sent(eng) and _actions(eng, K.DISASTER_STOP)


def test_stops_before_the_arms_registration_day_never_count(tmp_path, monkeypatch) -> None:
    for i, day in enumerate(DAYS):
        _close(tmp_path, f"s{i}", day)
    eng = _pass(tmp_path, monkeypatch, _arms(since="2025-03-01"))
    assert [d["arm"] for d in _sent(eng)] == ["BXL15"] and not _actions(eng, K.DISASTER_STOP)


def test_an_arms_stops_never_retire_another_data_arm_or_an_ordinary_learning_arm(tmp_path, monkeypatch) -> None:
    for i, day in enumerate(DAYS):
        _close(tmp_path, f"s{i}", day, arm_id="BXL1H")
    eng = _pass(tmp_path, monkeypatch)
    assert [d["arm"] for d in _sent(eng)] == ["BXL15"]
    arm = _arms()[0]
    assert K.applies(arm)
    assert not K.applies(arm.model_copy(update={"spec": arm.spec.model_copy(update={"rule": "redbox_break"})}))


def test_session_days_skip_the_weekend_and_the_days_gold_does_not_trade() -> None:
    assert K.stop_cluster(["2026-12-21", "2026-12-24", "2026-12-28"]) is not None       # 21, 22, 23, 24, 28
    assert K.stop_cluster(["2026-12-21", "2026-12-24", "2026-12-29"]) is None
    assert K.stop_cluster(["2026-12-30", "2026-12-31", "2027-01-06"]) is not None       # 30, 31, 4, 5, 6
    assert K.stop_cluster(["2026-12-21", "2026-12-21", "2026-12-21"]) is not None       # one day is enough
    assert K.stop_cluster(["2026-12-01", "2026-12-21", "2026-12-22", "2026-12-23"]) == ("2026-12-21", "2026-12-22",
                                                                                       "2026-12-23")


# ------------------------------------------------------------------------------------------------ the twin
def test_an_arm_whose_twin_recorded_nothing_over_two_session_days_is_refused_entries(tmp_path, monkeypatch) -> None:
    _break(tmp_path, "BXL15", "2025-02-27", 3)
    _break(tmp_path, "BXL15", "2025-02-28", 2)
    _break(tmp_path, "BXLC15", "2025-02-26")                                     # before the silent window
    for _ in range(2):                                                           # and again after a restart
        eng = _pass(tmp_path, monkeypatch)
        assert not _sent(eng), eng.decisions
        [kill] = _actions(eng, K.TWIN_SILENT)
        assert kill["arm"] == "BXL15" and kill["twin"] == "BXLC15" and kill["breaks"] == 5
        assert (kill["from"], kill["to"]) == ("2025-02-27", "2025-02-28")


@pytest.mark.parametrize("rows", [
    [("BXL15", "2025-02-27", 2), ("BXL15", "2025-02-28", 2)],                             # four breaks
    [("BXL15", "2025-02-27", 5), ("BXLC15", "2025-02-28", 1)],                            # the twin recorded one
    [("BXL15", "2025-03-03", 2), ("BXL15", "2025-03-04", 5)],                             # the second day not over
], ids=["four_breaks", "one_twin_row", "window_not_over"])
def test_a_recording_twin_or_too_few_breaks_leave_the_arm_entering(tmp_path, monkeypatch, rows) -> None:
    for arm_id, day, n in rows:
        _break(tmp_path, arm_id, day, n)
    eng = _pass(tmp_path, monkeypatch)
    assert [d["arm"] for d in _sent(eng)] == ["BXL15"], eng.decisions
    assert not _actions(eng, K.TWIN_SILENT)


def test_another_accounts_twin_rows_do_not_count_as_this_accounts_twin_recording(tmp_path, monkeypatch) -> None:
    _break(tmp_path, "BXL15", "2025-02-27", 5)
    _break(tmp_path, "BXLC15", "2025-02-27", 5, account="vantage-demo")
    assert _actions(_pass(tmp_path, monkeypatch), K.TWIN_SILENT)


def test_a_silent_window_waits_for_a_level_the_twin_still_has_armed_from_it() -> None:
    W = K.TwinWindow(breaks=5, sessions=2)
    breaks = {"2025-02-27": (5, 0)}
    assert K.silent_window(breaks, "2025-03-04", W) == ("2025-02-27", "2025-02-28", 5)
    assert K.silent_window(breaks, "2025-03-04", W, frozenset({"2025-02-28"})) is None
    assert K.silent_window(breaks, "2025-03-04", W, frozenset({"2025-03-03"})) is not None
    assert K.silent_window(breaks, "2025-02-28", W) is None                       # its second day is not over
    assert K.silent_window({"2025-02-28": (5, 0)}, "2025-03-03", W) is None       # Friday, then Monday


def test_an_unreadable_ledger_refuses_the_data_arms_entries(tmp_path, monkeypatch) -> None:
    def broken(*a: Any, **k: Any) -> None:
        raise OSError("aux.db")
    monkeypatch.setattr(K, "verdict", broken)
    eng = _pass(tmp_path, monkeypatch)
    assert not _sent(eng) and _actions(eng, "exploration_learning_unread")


def test_the_twin_rule_is_set_per_timeframe_5_over_2_at_15m_5_over_5_at_1h_and_6_over_6_at_4h() -> None:
    """Quant re-review 2026-12-17: at 4h a working random ladder has no break on 24-27% of days, so 5 over 2 would stop
    28% of healthy twins within 30 sessions; 6 over 6 stops 1.3%."""
    assert K.TWIN_WINDOWS == {"15m": K.TwinWindow(breaks=5, sessions=2), "1h": K.TwinWindow(breaks=5, sessions=5),
                              "4h": K.TwinWindow(breaks=6, sessions=6)}
    rows = [r for r in yaml.safe_load(SPEC.read_text())["arms"] if r["rule"] == K.RULE]
    assert rows and {r["timeframe"] for r in rows} <= set(K.TWIN_WINDOWS)


def test_one_timeframes_twin_window_changes_that_timeframe_alone(tmp_path, monkeypatch) -> None:
    """Two silent days with six breaks in all: a 15m arm under a window of 3 session days and 7 breaks keeps running, the
    shipped window retires it; the 1h window is not read for it."""
    for day in ("2025-02-27", "2025-02-28", "2025-03-03"):
        _break(tmp_path, "BXL15", day, 3 if day != "2025-03-03" else 0)
    monkeypatch.setitem(K.TWIN_WINDOWS, "15m", K.TwinWindow(breaks=7, sessions=3))
    assert not _actions(_pass(tmp_path, monkeypatch), K.TWIN_SILENT)
    monkeypatch.setitem(K.TWIN_WINDOWS, "15m", K.TwinWindow(breaks=5, sessions=2))
    monkeypatch.setitem(K.TWIN_WINDOWS, "1h", K.TwinWindow(breaks=99, sessions=9))
    [kill] = _actions(_pass(tmp_path, monkeypatch), K.TWIN_SILENT)
    assert kill["arm"] == "BXL15" and kill["breaks"] == 6


# ------------------------------------------------------------------------------------------------ after a restart
def _twin_level_journalled(state: Path) -> Store:
    """The arm's five breaks over two closed days; the twin's only level of them still armed when the engine stopped."""
    _break(state, "BXL15", "2025-02-28", 2)
    _break(state, "BXL15", "2025-03-03", 3)
    at, store = pd.Timestamp("2025-03-03 21:30", tz="UTC"), Store(state / "store")
    detail = {"arm": "BXLC15", "tf": "15m", "candidate": "twin-1", "side": 1, "level": 2400.0, "target_level": 2410.0,
              "stop_usd": 3.0, "hold_bars": 96, "expires": (at + pd.Timedelta(hours=1)).isoformat(),
              "snapshot_ref": "x"}
    store.append("decisions", pd.DataFrame([{
        "ts_utc": at, "account_id": "icm-probe", "agent_id": "explore:BXLC15", "action": level_touch.ARMED, "p": None,
        "mult": None, "proposal_id": None, "detail": json.dumps(detail)}]), source="icm-probe", symbol="XAUUSD",
        dedupe=False)
    return store


def _boot(state: Path, store: Store, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    _boxes_at_last_close(monkeypatch)
    eng, pb = _engine(state, _arms(), caps={"BXL15": 100.0, "BXLC15": 100.0})
    eng.store = store
    return eng, pb


def test_a_restart_records_the_twins_lost_level_before_the_twin_is_judged_silent(tmp_path, monkeypatch) -> None:
    eng, pb = _boot(tmp_path, _twin_level_journalled(tmp_path), monkeypatch)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert eng.exploration.level_reads.recovered and not _actions(eng, K.TWIN_SILENT)
    assert "BXL15" not in eng.exploration.retired


def test_a_learning_read_before_the_lost_levels_are_read_leaves_the_twin_unjudged(tmp_path, monkeypatch) -> None:
    """The 1m/5m part of a pass can read the kills before the 15m+ part looks the lost levels up."""
    eng, pb = _boot(tmp_path, _twin_level_journalled(tmp_path), monkeypatch)
    tick = _at(eng, pb, CLOSE)
    exploration_learning.refresh(eng, eng.exploration, tick.ts_utc)
    assert not _actions(eng, K.TWIN_SILENT) and "BXL15" not in eng.exploration.retired


def test_a_twin_with_no_lost_level_is_still_judged_silent_on_the_first_pass_after_a_restart(tmp_path,
                                                                                             monkeypatch) -> None:
    _break(tmp_path, "BXL15", "2025-02-28", 2)
    _break(tmp_path, "BXL15", "2025-03-03", 3)
    eng, pb = _boot(tmp_path, Store(tmp_path / "store"), monkeypatch)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert [d["arm"] for d in _actions(eng, K.TWIN_SILENT)] == ["BXL15"]


@pytest.mark.parametrize("kill", [K.DISASTER_STOP, exploration_learning.LOSS_CAP])
def test_the_other_kills_work_while_the_lost_levels_stay_unreadable(tmp_path, monkeypatch, kill) -> None:
    store = _twin_level_journalled(tmp_path)
    if kill == K.DISASTER_STOP:
        for i, day in enumerate(DAYS):
            _close(tmp_path, f"s{i}", day)
    else:
        for i in range(160):
            _close(tmp_path, f"x{i}", "2025-03-03", "target")                     # 160 x -1.0 against a cap of 150

    def broken(*a: Any) -> None:
        raise OSError("journal")
    monkeypatch.setattr(level_touch, "_lost", broken)
    eng, pb = _boot(tmp_path, store, monkeypatch)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not eng.exploration.level_reads.recovered and not _actions(eng, K.TWIN_SILENT)
    assert [d["arm"] for d in _actions(eng, kill)] == ["BXL15"] and not _sent(eng)


def test_a_level_whose_order_was_sent_before_the_restart_is_not_recorded_lost(tmp_path, monkeypatch) -> None:
    """Trading-safety L4 2026-12-17: an order the ledger does not hold yet (unconfirmed) is still an order."""
    eng, pb = _boot(tmp_path, _twin_level_journalled(tmp_path), monkeypatch)
    tick = _at(eng, pb, CLOSE)
    eng.sent_ids.add("twin-1")
    assert level_touch._lost(eng, {"BXL15", "BXLC15"}, tick.ts_utc) == ([], 0, 0)
    eng.sent_ids.discard("twin-1")
    assert [w.arm_id for w in level_touch._lost(eng, {"BXL15", "BXLC15"}, tick.ts_utc)[0]] == ["BXLC15"]
