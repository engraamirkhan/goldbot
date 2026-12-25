"""Trading-safety C-1 (2026-12-24): a trading pass never waits for, nor parses, the research registry (17 MB: 0.55 s a
parse, 6.2 s for a torn one). A registry that changed under a running engine is read by a background thread; until
that read is done no exploration entry goes out (journalled once), and what the read says binds the next pass."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import exploration, exploration_learning, level_touch
from goldbot.ops.accounts import DailyEntries
from goldbot.research import arms as A
from tests.test_box_level_break import _boxes_at_last_close, _minute, _through
from tests.test_exploration_engine import CLOSE, _actions, _sent
from tests.test_learning_since import (
    DAY,
    EVE,
    PAIR,
    SINCE,
    STARTED,
    _clock,
    _config,
    _pass,
    _registry,
    _start,
)

UNREAD = "exploration_refused:registry_unread"
K = tuple(A.EVIDENCE_EXEMPT_DATA_ARMS.values())
ROW = json.dumps({"config_hash": "f" * 12, "family": "tsmom"}) + "\n"
S = pd.Timedelta(seconds=1)


@pytest.fixture(autouse=True)
def _booked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(A, "_REREADS", {}, raising=False)
    _registry(tmp_path, monkeypatch, *K)
    _clock(monkeypatch, EVE)


class Watched:
    """The parses and the sleeps of the registry read, by thread; `hold` keeps the background read from finishing."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.me = threading.get_ident()
        self.parses: list[int] = []
        self.sleeps: list[int] = []
        self.hold = threading.Event()
        self.hold.set()
        real = A._parse_registry_lines

        def parse(*a: Any) -> Any:
            self.parses.append(threading.get_ident())
            if threading.get_ident() != self.me:
                assert self.hold.wait(20)
            return real(*a)
        monkeypatch.setattr(A, "_parse_registry_lines", parse)
        monkeypatch.setattr(A, "_sleep", lambda s: self.sleeps.append(threading.get_ident()))

    def in_pass(self) -> int:
        return self.parses.count(self.me) + self.sleeps.count(self.me)

    def read(self) -> None:
        """The background read finishes."""
        self.hold.set()
        for r in list(A._REREADS.values()):
            r.thread.join(20)
            assert not r.thread.is_alive()


def _touched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: Any) -> tuple[Any, Any, Any, Watched]:
    """BXL15 running, a level armed at CLOSE, then `change(registry)` and the pass of the touch, the background read
    held: the engine, its broker, the touch's tick and the watch."""
    _boxes_at_last_close(monkeypatch)
    cfg = _config(tmp_path).model_copy(update={"daily": DailyEntries(max_per_day=30)})     # icm-probe's shape
    eng, pb = _start(tmp_path, cfg)
    _pass(eng, pb, monkeypatch, CLOSE)
    [armed] = [d for d in _actions(eng, level_touch.ARMED) if d["arm"] == "BXL15"]
    w = Watched(monkeypatch)
    w.hold.clear()
    change(A.REGISTRY_PATH)
    tick = _minute(eng, pb, CLOSE, mid=armed["level"], touch=_through(armed["side"], armed["level"]))
    return eng, pb, tick, w


def _again(eng: Any, pb: Any, tick: Any, seconds: int) -> None:
    t = tick.model_copy(update={"ts_utc": tick.ts_utc + seconds * S})
    pb.on_tick(t)
    eng._last_tick = t
    exploration.on_pass(eng, t)


def _append(path: Path) -> None:
    with path.open("a") as f:
        f.write(ROW)


def _tear(path: Path) -> None:
    with path.open("a") as f:
        f.write(ROW[:20])


@pytest.mark.parametrize("change", [_append, _tear])
def test_a_pass_that_meets_a_changed_or_torn_registry_refuses_entries_at_once_and_enters_once_it_is_read(
        tmp_path, monkeypatch, change) -> None:
    eng, pb, tick, w = _touched(tmp_path, monkeypatch, change)
    for i in range(1, 4):                                       # the read is still running: no wait, one journal row
        _again(eng, pb, tick, i)
    assert w.in_pass() == 0 and not _sent(eng) and len(_actions(eng, UNREAD)) == 1
    w.read()
    _again(eng, pb, tick, 4)
    assert w.in_pass() == 0 and [d["arm"] for d in _sent(eng)] == ["BXL15"], eng.decisions
    assert len(w.parses) == 1 and len(w.sleeps) == (0 if change is _append else A.TORN_REREADS)


def test_an_arm_whose_k_row_a_fresh_read_no_longer_finds_sends_nothing(tmp_path, monkeypatch) -> None:
    eng, pb, tick, w = _touched(tmp_path, monkeypatch, lambda path: path.write_text(ROW))
    w.read()
    _again(eng, pb, tick, 1)
    assert w.in_pass() == 0 and not _sent(eng)
    [no] = _actions(eng, "exploration_refused:arm_unqualified")
    assert no["arm"] == "BXL15" and "does not resolve" in no["rule"]


def test_a_registry_that_is_gone_refuses_the_entry_at_once(tmp_path, monkeypatch) -> None:
    eng, _, _, w = _touched(tmp_path, monkeypatch, lambda path: path.unlink())
    assert w.in_pass() == 0 and not w.parses and not _sent(eng)
    assert [d["arm"] for d in _actions(eng, "exploration_refused:arm_unqualified")] == ["BXL15"]


def test_an_arm_due_to_start_waits_for_the_background_read_and_starts_the_minute_after(tmp_path, monkeypatch) -> None:
    """The registry grows between the load and the arm's first day (every night), so the pass that would start the arm
    is the one that meets the changed file."""
    eng, pb = _start(tmp_path, _config(tmp_path))
    w = Watched(monkeypatch)
    w.hold.clear()
    _append(A.REGISTRY_PATH)
    _pass(eng, pb, monkeypatch, SINCE)
    ex = eng.exploration
    assert w.in_pass() == 0 and ex.retired >= PAIR and not _actions(eng, STARTED) and len(_actions(eng, UNREAD)) == 1
    assert not _actions(eng, exploration_learning.START_FAILED)
    w.read()
    _pass(eng, pb, monkeypatch, SINCE + pd.Timedelta(minutes=1))
    assert w.in_pass() == 0 and not PAIR & ex.retired and len(_actions(eng, STARTED)) == 2


def test_a_registry_file_that_cannot_be_read_keeps_entries_refused_and_is_tried_again_once_a_minute(
        tmp_path, monkeypatch) -> None:
    eng, pb, tick, w = _touched(tmp_path, monkeypatch, lambda path: path.write_bytes(b"\xff\xfe\n"))
    now = [1000.0]
    monkeypatch.setattr(A, "_monotonic", lambda: now[0])
    monkeypatch.setattr(A, "_REREADS", {})
    starts: list[int] = []
    real = A._reread

    def reread(*a: Any) -> None:
        before = {id(r.thread) for r in A._REREADS.values()}
        real(*a)
        starts.extend(id(r.thread) for r in A._REREADS.values() if id(r.thread) not in before)
    monkeypatch.setattr(A, "_reread", reread)
    for i in range(1, 4):
        _again(eng, pb, tick, i)
        w.read()
    assert len(starts) == 1 and not _sent(eng) and w.in_pass() == 0 and len(_actions(eng, UNREAD)) == 1
    now[0] += A.REREAD_AGAIN_S
    _again(eng, pb, tick, 4)
    assert len(starts) == 2 and not _sent(eng)


def test_outside_a_pass_a_changed_registry_is_read_before_it_is_answered_from(tmp_path) -> None:
    """The load, the health pass and research read it themselves, as before."""
    assert A._registry_hashes(A.REGISTRY_PATH) == frozenset(K)
    _append(A.REGISTRY_PATH)
    with A.registry_from_memory(), pytest.raises(A.RegistryUnread):
        A._registry_hashes(A.REGISTRY_PATH)
    assert A._registry_hashes(A.REGISTRY_PATH) == frozenset({*K, "f" * 12})
    with A.registry_from_memory():
        assert A._registry_hashes(A.REGISTRY_PATH) == frozenset({*K, "f" * 12})


def test_a_torn_registry_is_parsed_once_however_often_its_last_line_is_looked_at_again(tmp_path, monkeypatch) -> None:
    w = Watched(monkeypatch)
    _tear(A.REGISTRY_PATH)
    assert A._registry_hashes(A.REGISTRY_PATH) == frozenset(K)
    assert len(w.parses) == 1 and len(w.sleeps) == A.TORN_REREADS


def test_exits_run_while_the_registry_is_unread(tmp_path, monkeypatch) -> None:
    """Exits are never gated: the hold of an open position ends whatever the registry says."""
    eng, pb, tick, w = _touched(tmp_path, monkeypatch, lambda path: None)
    w.read()
    [pid] = eng.open
    _tear(A.REGISTRY_PATH)
    w.hold.clear()
    del eng.exploration.arms["BXL15"]
    exploration.exits(eng, tick.ts_utc + DAY)
    assert pid not in eng.open and w.in_pass() == 0
    w.hold.set()


def test_a_control_dedicated_to_a_learning_arm_is_refused_with_it_once_the_arms_k_row_is_gone(tmp_path,
                                                                                              monkeypatch) -> None:
    """ADR 0061 amendment 2026-11-02: "a control of a refused or killed learning arm is refused with it"."""
    eng, pb = _start(tmp_path, _config(tmp_path))
    _pass(eng, pb, monkeypatch, CLOSE)
    ex = eng.exploration
    assert not PAIR & ex.retired and exploration._refused_now(ex, ex.arms["BXLC15"]) is None
    A.REGISTRY_PATH.write_text(ROW)
    assert "does not resolve" in str(exploration._refused_now(ex, ex.arms["BXL15"]))
    assert "BXL15 stops with them" in str(exploration._refused_now(ex, ex.arms["BXLC15"]))
