"""EXITS-PER-POSITION-TRY (trading-safety review 2026-12-24): one exploration position whose exit check raises on every
pass never keeps a later one from its hold, time or orphan exit. The failure is journalled once per position until it
changes or clears, at most once in EXIT_FAILED_EVERY_S, and the position is judged again on every pass."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import exploration, exploration_exits
from tests.test_exploration_engine import (  # noqa: F401 - `_rules` is the fixture of its test arms' rules
    CLOSE,
    _actions,
    _arm,
    _at,
    _engine,
    _rules,
)

LATER = CLOSE + pd.Timedelta(hours=2)
FAILED = exploration.EXIT_FAILED
EVERY = pd.Timedelta(seconds=300)       # EXIT_FAILED_EVERY_S


@pytest.fixture
def held(tmp_path: Path) -> tuple[Any, Any, dict[str, int]]:
    """An engine holding one position of each of the arms `a` and `b`, and their position ids."""
    eng, pb = _engine(tmp_path, [_arm("a"), _arm("b")])
    tick = _at(eng, pb, CLOSE)
    for _ in range(3):
        exploration.on_pass(eng, tick)
    pids = {tr.agent_id.removeprefix(exploration.PREFIX): pid for pid, tr in eng.open.items()}
    assert set(pids) == {"a", "b"}, eng.decisions
    return eng, pb, pids


def _due(monkeypatch: pytest.MonkeyPatch, bad: str, error: dict[str, Exception | None], good_due: bool = True) -> list[str]:
    """The wall-clock exit check raises `error["e"]` for the arm `bad` (due without one), the other's is `good_due`."""
    asked: list[str] = []

    def week_due(eng: Any, arm: Any, tr: Any, at: Any) -> bool:
        asked.append(arm.arm_id)
        if arm.arm_id == bad:
            if (e := error["e"]) is not None:
                raise e
            return True
        return good_due
    monkeypatch.setattr(exploration_exits, "_week_due", week_due)
    return asked


@pytest.mark.parametrize("kind", ["time_exit", exploration.HOLD_EXIT, exploration.ORPHAN_EXIT])
@pytest.mark.parametrize(("bad", "good"), [("a", "b"), ("b", "a")])
def test_a_position_whose_exit_check_raises_never_blocks_the_exit_of_another(held, monkeypatch, bad, good, kind) -> None:
    eng, pb, pids = held
    _due(monkeypatch, bad, {"e": ValueError("bad row")}, good_due=kind == "time_exit")
    if kind == exploration.ORPHAN_EXIT:
        del eng.exploration.arms[good]
    elif kind == exploration.HOLD_EXIT:
        eng.exploration.arms[good] = _arm(good, tf="1m")
    exploration.exits(eng, LATER)
    assert set(eng.open) == {pids[bad]} and {p.position_id for p in pb.positions()} == {pids[bad]}
    [closed] = [d for d in eng.decisions if d.get("action") == kind]
    assert closed["position"] == pids[good] and closed["ok"]
    [row] = _actions(eng, FAILED)
    assert row["position"] == pids[bad] and row["arm"] == bad and row["error"] == "ValueError"


def test_a_failing_exit_check_is_journalled_once_until_it_changes_or_clears_and_is_retried_every_pass(
        held, monkeypatch) -> None:
    eng, _, pids = held
    error: dict[str, Exception | None] = {"e": ValueError("1")}
    asked = _due(monkeypatch, "a", error, good_due=False)
    for i in range(5):
        exploration.exits(eng, LATER + pd.Timedelta(seconds=i))
    assert asked.count("a") == 5 and len(_actions(eng, FAILED)) == 1
    error["e"] = KeyError("another fault")
    for i in range(5):
        exploration.exits(eng, LATER + EVERY + pd.Timedelta(seconds=i))
    assert [d["error"] for d in _actions(eng, FAILED)] == ["ValueError", "KeyError"]
    error["e"] = None                                                       # the check works again: it is due, it closes
    exploration.exits(eng, LATER + EVERY + pd.Timedelta(seconds=20))
    assert pids["a"] not in eng.open and pids["b"] in eng.open
    assert [error for error, _ in eng._exit_faults.values()] == [None]


def test_a_failure_that_cleared_and_came_back_is_journalled_again(held, monkeypatch) -> None:
    eng, _, _ = held
    fail = [True]

    def week_due(eng: Any, arm: Any, tr: Any, at: Any) -> bool:
        if arm.arm_id == "a" and fail[0]:
            raise ValueError
        return False
    monkeypatch.setattr(exploration_exits, "_week_due", week_due)
    for n, state in enumerate((True, False, True)):
        fail[0] = state
        for i in range(3):
            exploration.exits(eng, LATER + n * EVERY + pd.Timedelta(seconds=i))
    assert len(_actions(eng, FAILED)) == 2


@pytest.mark.parametrize("alternates", ["with a clean check", "between two errors"])
def test_a_failure_that_changes_on_every_pass_is_journalled_at_most_once_per_interval_and_retried_every_pass(
        held, monkeypatch, alternates) -> None:
    """Trading-safety L-3: a check failing every other pass wrote a journal row every other pass."""
    eng, _, pids = held
    asked = []

    def week_due(eng: Any, arm: Any, tr: Any, at: Any) -> bool:
        if arm.arm_id == "a":
            asked.append(at)
            if len(asked) % 2:
                raise ValueError
            if alternates == "between two errors":
                raise KeyError
        return False
    monkeypatch.setattr(exploration_exits, "_week_due", week_due)
    for i in range(1_200):                                                  # 20 minutes of 1 s passes
        exploration.exits(eng, LATER + pd.Timedelta(seconds=i))
    rows = _actions(eng, FAILED)
    assert len(asked) == 1_200 and 3 <= len(rows) <= 4 and {r["position"] for r in rows} == {pids["a"]}
    at = [pd.Timestamp(r["ts"]) for r in rows]
    assert all(b - a >= EVERY for a, b in zip(at, at[1:], strict=False))


def test_a_fault_that_changed_inside_the_interval_is_journalled_when_it_ends(held, monkeypatch) -> None:
    eng, _, _ = held
    error: dict[str, Exception | None] = {"e": ValueError()}
    _due(monkeypatch, "a", error, good_due=False)
    exploration.exits(eng, LATER)
    error["e"] = KeyError()
    exploration.exits(eng, LATER + EVERY / 2)
    assert [d["error"] for d in _actions(eng, FAILED)] == ["ValueError"]
    exploration.exits(eng, LATER + EVERY)
    assert [d["error"] for d in _actions(eng, FAILED)] == ["ValueError", "KeyError"]


def test_the_interval_of_one_position_never_hides_the_failure_of_another(held, monkeypatch) -> None:
    eng, _, pids = held

    def week_due(*a: Any) -> bool:
        raise ValueError
    monkeypatch.setattr(exploration_exits, "_week_due", week_due)
    exploration.exits(eng, LATER)
    assert {r["position"] for r in _actions(eng, FAILED)} == set(pids.values())


def test_the_note_of_a_failing_position_goes_with_the_position(held, monkeypatch) -> None:
    eng, _, pids = held
    _due(monkeypatch, "a", {"e": ValueError()}, good_due=False)
    exploration.exits(eng, LATER)
    assert set(eng._exit_faults) == {pids["a"]}
    del eng.open[pids["a"]]                                                 # closed at the broker's stop
    exploration.exits(eng, LATER)
    assert not eng._exit_faults


def test_a_close_that_raises_is_tried_again_and_the_other_position_still_closes(held, monkeypatch) -> None:
    eng, _, pids = held
    monkeypatch.setattr(exploration_exits, "_week_due", lambda *a: True)
    real, tries = eng._try_close, []

    def close(pid: int, why: str, now: Any, **kw: Any) -> Any:
        tries.append(pid)
        if pid == pids["a"] and len(tries) < 3:
            raise RuntimeError("after the send")
        return real(pid, why, now, **kw)
    monkeypatch.setattr(eng, "_try_close", close)
    exploration.exits(eng, LATER)
    assert set(eng.open) == {pids["a"]}
    exploration.exits(eng, LATER)
    assert not eng.open


def test_a_failure_before_the_positions_are_judged_is_logged_never_raised_and_tried_again(held, monkeypatch,
                                                                                         caplog) -> None:
    eng, _, _ = held
    monkeypatch.setattr(exploration_exits, "_week_due", lambda *a: True)
    eng.cfg = eng.cfg.model_copy(update={"live_clock": True})
    clock = eng.clock

    def broken() -> pd.Timestamp:
        raise RuntimeError("clock")
    eng.clock = broken
    exploration.exits(eng, LATER)
    assert len(eng.open) == 2 and "exploration exits failed; retried next pass" in caplog.text
    eng.clock = clock
    exploration.exits(eng, LATER)
    assert not eng.open
