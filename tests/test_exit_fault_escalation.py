"""EXIT-FAULT-ESCALATION (trading-safety review 2026-12-26): an exit step that keeps failing for one position is told by
name after five minutes, and entries stay blocked until that step succeeds for that position, or the position is gone. A
1h policy that raises only at its 1h close is not cleared by the 15m closes in between. Exits are never gated."""
from __future__ import annotations

import ast
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import (
    Engine,
    books,
    close_retry,
    downtime,
    exit_guard,
    exploration,
    exploration_pyramid,
    geo_serve,
)
from goldbot.engine.store import ExitFault
from goldbot.execution.paper import PaperBroker
from goldbot.labels.exit_policy import ExitPolicy
from goldbot.ops import health
from goldbot.ops.alert_log import REASON_WITHHELD, short_reason
from goldbot.ops.checks.engine import EXIT_FAULT_FAIL_S
from tests.test_health import NOW, engine, make_ctx
from tests.test_kill_switch_everything import OWN_MAGIC, T0, _engine, _open, _tick
from tests.test_multi_symbol_engine import SILVER, MultiPaper, _enter, _quote
from tests.test_multi_symbol_engine import _engine as _multi

HOUR = T0.floor("h") + pd.Timedelta(hours=1)        # 11:00: the 1h policies' next close
BAD = pd.Timestamp("2025-03-05")                    # a deadline without a time zone: comparing it raises


def _at(minutes: float) -> pd.Timestamp:
    return HOUR + pd.Timedelta(minutes=minutes)


def _hourly(eng: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bar closes that only run the 1h policies at a whole hour (the engine's own cadence, without 400 bars)."""
    def close(due: pd.Timestamp, t: Any) -> list[dict]:
        if due.minute == 0:
            eng._manage_policies("1h", pd.DataFrame(), due)
        return []
    monkeypatch.setattr(eng, "on_bar_close", close)


@pytest.fixture
def held(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Engine, PaperBroker, int, int]:
    """An engine holding two positions under a 1h policy; the deadline of the first cannot be read."""
    pb = PaperBroker(equity=10_000)
    pb.on_tick(_tick(T0))
    eng = _engine(tmp_path, pb)
    bad, good = (_open(pb, f"p{i}", OWN_MAGIC, lots=0.02) for i in range(2))
    eng.on_tick(_tick(T0))
    for tr in eng.open.values():
        tr.policy, tr.timeframe, tr.max_bars, tr.agent_id = ExitPolicy(flat_before_min=60), "1h", 10_000, "trend_1h"
    eng.open[bad].__dict__["flat_at"] = BAD
    _hourly(eng, monkeypatch)
    _run(eng, -10)                                          # in the last 15m bar of the hour
    return eng, pb, bad, good


def _run(eng: Engine, *minutes: float) -> None:
    for m in minutes:
        eng.on_tick(_tick(_at(m), 2400.0 + m / 100))


def _blocked(eng: Engine) -> bool:
    return "tick_error" in eng.gate.account_reasons(eng.state)


# ------------------------------------------------------------------------------------ the block holds until it succeeds
def test_a_1h_policy_that_raises_at_its_close_blocks_entries_until_it_succeeds_at_the_next(held) -> None:
    eng, _, bad, _ = held
    _run(eng, 1)
    assert _blocked(eng) and eng.tick_errors_total == 1
    _run(eng, 16, 31, 46)                                   # three clean 15m bars, none of which tried the policy
    assert _blocked(eng) and eng.tick_errors_total == 1
    eng.open[bad].flat_at = None                            # the policy can be read again
    _run(eng, 59)
    assert _blocked(eng)
    _run(eng, 61)
    assert not _blocked(eng) and bad in eng.open


def test_the_block_ends_at_a_clean_bar_when_the_position_is_gone(held) -> None:
    eng, pb, bad, _ = held
    _run(eng, 1, 16)
    assert _blocked(eng)
    assert eng._try_close(bad, "time_exit", None).ok
    _run(eng, 31, 46)
    assert not _blocked(eng) and not exit_guard.published(eng)


def test_the_success_of_another_position_or_of_another_step_never_ends_the_block(held) -> None:
    eng, pb, bad, good = held
    _run(eng, 1)
    exit_guard.ok(eng, "exit policy", good)
    for step in exit_guard.STEPS:
        if step != "exit policy":
            exit_guard.ok(eng, step, bad)
    _run(eng, 16, 31, 46)
    assert _blocked(eng)


def test_an_error_that_is_no_positions_exit_still_clears_at_a_clean_bar(held) -> None:
    eng, _, bad, _ = held
    eng.open[bad].flat_at = None
    _run(eng, 1)
    eng.note_tick_error(RuntimeError("bridge hiccup"))
    _run(eng, 2, 16, 31)
    assert not _blocked(eng)


def test_a_position_that_is_due_and_not_closed_is_not_cleared_by_the_check_that_found_it_due(held, monkeypatch) -> None:
    """The stop check runs on every tick; only its close going out, or the price coming back, is a success."""
    eng, _, bad, _ = held
    eng.open[bad].sl = 2500.0                               # a long far below its stop, the broker's looser
    real = eng._try_close

    def boom(pid: int, *a: Any, **k: Any) -> Any:
        raise RuntimeError("bookkeeping")
    monkeypatch.setattr(eng, "_try_close", boom)
    close_retry.stop_check(eng, _tick(_at(2)))
    monkeypatch.setattr(eng, "_read_positions", lambda *a, **k: None)
    close_retry.stop_check(eng, _tick(_at(3)))              # found due again, the book unreadable: nothing was tried
    assert exit_guard.standing(eng)
    monkeypatch.setattr(eng, "_try_close", real)
    eng.open[bad].sl = 2300.0                               # the price is back inside the stop: nothing is due
    close_retry.stop_check(eng, _tick(_at(4)))
    assert not exit_guard.standing(eng)


def _fault(eng: Engine, pid: int) -> dict[str, Any] | None:
    return next((x for x in exit_guard.published(eng).get("exit_faults", []) if x["position"] == pid), None)


def test_a_stop_close_that_raises_on_every_try_keeps_its_age_across_the_retry_wait_and_the_block(held, monkeypatch) -> None:
    """Review M1: a position waiting CLOSE_RETRY_MIN_S for its next try was counted as a success of the stop check."""
    eng, pb, bad, _ = held
    eng.open[bad].flat_at, eng.open[bad].sl = None, 2500.0

    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("x")
    monkeypatch.setattr(pb, "close", boom)
    monkeypatch.setattr(pb, "modify", boom)                 # the broker's stop stays looser
    monkeypatch.setattr(close_retry, "refused", boom)
    for i in range(60 * 60 // 5):                           # an hour, four passes in each retry second
        for part in (0.0, 0.25, 0.5, 0.75):
            if part and i % 60:
                continue
            eng.on_tick(_tick(_at(1) + pd.Timedelta(seconds=5 * i + part)))
            row = _fault(eng, bad)
            assert row is not None and row["since"] == _at(1).isoformat() and _blocked(eng)


@pytest.mark.parametrize("due", [True, False])
def test_a_position_through_its_stop_whose_close_backs_off_keeps_its_fault(held, due) -> None:
    eng, _, bad, _ = held
    eng.open[bad].flat_at, eng.open[bad].sl = None, 2500.0
    eng._last_tick = _tick(_at(0))
    exit_guard.failed(eng, "engine stop close", bad, ValueError())
    if due:
        eng._close_due[bad] = ("engine_stop_close", {"symbol": "XAUUSD"}, _at(0))
    for s in range(1, 60):
        eng._close_backoff[bad] = (5, _at(90))
        close_retry.stop_check(eng, _tick(_at(s)))
        exit_guard.pass_done(eng)
        exit_guard.end_block(eng, _at(s))
        row = _fault(eng, bad)
        assert row is not None and row["since"] == _at(0).isoformat()


def test_a_position_through_its_stop_missing_from_one_book_read_keeps_its_fault(held, monkeypatch) -> None:
    """Safety F3: nothing was closed and no stop was seen."""
    eng, pb, bad, good = held
    eng.open[bad].flat_at, eng.open[bad].sl = None, 2500.0
    exit_guard.failed(eng, "engine stop close", bad, ValueError())
    monkeypatch.setattr(eng, "_read_positions", lambda *a, **k: [p for p in pb.positions() if p.position_id == good])
    close_retry.stop_check(eng, _tick(_at(2)))
    assert exit_guard.standing(eng)
    monkeypatch.undo()
    close_retry.stop_check(eng, _tick(_at(3)))              # listed again: closed
    assert bad not in eng.open and not exit_guard.standing(eng)


def test_a_position_missing_from_one_book_read_does_not_count_as_a_success_of_its_policy(held, monkeypatch) -> None:
    eng, pb, bad, good = held
    _run(eng, 1)
    monkeypatch.setattr(eng, "_read_positions", lambda *a, **k: [p for p in pb.positions() if p.position_id == good])
    eng._manage_policies("1h", pd.DataFrame(), _at(60))
    assert exit_guard.standing(eng)


def test_an_orphan_that_cannot_be_adopted_blocks_until_the_broker_no_longer_lists_it(held, monkeypatch) -> None:
    eng, pb, bad, _ = held
    eng.open[bad].flat_at = None
    orphan = _open(pb, "o", OWN_MAGIC)

    def boom(p: Any) -> Any:
        raise RuntimeError("no row")
    monkeypatch.setattr(eng, "_adopt", boom)
    _run(eng, 1)
    monkeypatch.setattr(eng, "_reconcile", lambda now: None)
    _run(eng, 16, 31, 46)
    assert _blocked(eng) and [r["position"] for r in exit_guard.published(eng)["exit_faults"]] == [orphan]
    monkeypatch.undo()
    assert pb.close(orphan).ok
    eng._reconcile(_at(47))
    assert not exit_guard.standing(eng)


# ------------------------------------------------------------------------------------------------ how long, in a row
def _raise() -> None:
    raise ValueError("x")


def _pass(eng: Engine, minute: float, steps: dict[str, bool], pid: int) -> None:
    def step(fails: bool) -> None:
        if fails:
            raise ValueError("x")
    eng._last_tick = _tick(_at(minute))
    for what, fails in steps.items():
        exit_guard.each(eng, what, {pid: fails}, step)
    exit_guard.pass_done(eng)


def test_a_fault_that_alternates_between_the_steps_of_one_position_is_one_run(held) -> None:
    eng, _, bad, _ = held
    a, b = "stop check", "time barrier"
    for m in range(7):
        _pass(eng, m, {a: m % 2 == 0, b: m % 2 == 1}, bad)
        [row] = exit_guard.published(eng)["exit_faults"]
        assert row["since"] == _at(0).isoformat() and exit_guard.standing(eng)
    _pass(eng, 8, {a: False, b: False}, bad)
    assert not exit_guard.published(eng)
    _pass(eng, 9, {a: True}, bad)                           # a whole clean pass ended the run: a new one
    assert exit_guard.published(eng)["exit_faults"][0]["since"] == _at(9).isoformat()


def test_the_engine_state_names_the_position_its_symbol_its_arm_and_the_step(held, tmp_path) -> None:
    eng, _, bad, _ = held
    assert exit_guard.published(eng) == {}                  # an idle engine's state file is unchanged
    _run(eng, 1)
    eng._write_state()
    [row] = json.loads((tmp_path / "engine_icm-demo.json").read_text())["exit_faults"]
    assert row == {"position": bad, "symbol": "XAUUSD", "agent": "trend_1h", "steps": {"exit policy": "TypeError"},
                   "since": _at(1).isoformat(), "last": _at(1).isoformat()}


# ---------------------------------------------------------------------------------------------------------- restart
def _restarted(tmp_path: Path, pb: PaperBroker, monkeypatch: pytest.MonkeyPatch) -> Engine:
    eng = _engine(tmp_path, pb)
    _hourly(eng, monkeypatch)
    return eng


def test_a_restart_keeps_the_block_and_the_age_of_the_fault_until_the_step_succeeds(held, tmp_path, monkeypatch) -> None:
    eng, pb, bad, _ = held
    _run(eng, 1)
    eng.open[bad].flat_at = None                            # what a fixed release reads
    eng._save_orders()
    again = _restarted(tmp_path, pb, monkeypatch)
    assert _blocked(again) and again.tick_errors_total == 0
    assert exit_guard.published(again)["exit_faults"][0]["since"] == _at(1).isoformat()
    _run(again, 16, 31, 46)
    assert _blocked(again)
    _run(again, 61)
    assert not _blocked(again)
    again._save_orders()
    assert "exit_faults" not in json.loads((tmp_path / "orders_icm-demo.json").read_text())


@pytest.mark.parametrize("kind", ["null", "list", "text", "bad row", "bad id"])
def test_saved_faults_that_cannot_be_read_never_stop_the_start_and_block_until_the_position_is_gone(
        held, tmp_path, monkeypatch, kind) -> None:
    """Safety F5: an engine that does not start runs no exit at all."""
    eng, pb, bad, good = held
    eng.open[bad].flat_at = None
    eng._save_orders()
    path = tmp_path / "orders_icm-demo.json"
    saved = json.loads(path.read_text())
    saved["exit_faults"] = {"null": None, "list": [], "text": "x", "bad row": {str(bad): {"steps": {"stop check": "X"}}},
                            "bad id": {"x": {}}}[kind]
    path.write_text(json.dumps(saved))
    again = _restarted(tmp_path, pb, monkeypatch)
    named = {bad} if kind == "bad row" else {bad, good}      # which position is not known: each that is open
    rows = exit_guard.published(again)["exit_faults"]
    assert {x["position"] for x in rows} == named and _blocked(again)
    assert {step for x in rows for step in x["steps"]} == {"saved exit faults"} and rows[0]["agent"] == "trend_1h"
    _run(again, 1, 16, 31, 46, 61, 76)                      # no step can answer for what is not known
    assert _blocked(again)
    third = _restarted(tmp_path, pb, monkeypatch)
    assert _blocked(third) and {x["position"] for x in exit_guard.published(third)["exit_faults"]} == named
    for pid in named:
        assert third._try_close(pid, "time_exit", None).ok
    _run(third, 91, 106, 121)
    assert not _blocked(third)


def test_one_saved_fault_that_cannot_be_read_never_hides_another(held, tmp_path, monkeypatch) -> None:
    eng, pb, bad, good = held
    _run(eng, 1)
    eng._save_orders()
    path = tmp_path / "orders_icm-demo.json"
    saved = json.loads(path.read_text())
    saved["exit_faults"][str(good)] = {"steps": 3}
    path.write_text(json.dumps(saved))
    again = _restarted(tmp_path, pb, monkeypatch)
    assert {x["position"]: list(x["steps"]) for x in exit_guard.published(again)["exit_faults"]} == {
        bad: ["exit policy"], good: ["saved exit faults"]}


def test_saved_faults_that_cannot_be_read_with_nothing_open_block_nothing(tmp_path) -> None:
    pb = PaperBroker(equity=10_000)
    eng = _engine(tmp_path, pb)
    eng._save_orders()
    path = tmp_path / "orders_icm-demo.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "exit_faults": None}))
    assert not _blocked(_engine(tmp_path, pb))


def test_a_position_closed_while_the_engine_was_down_blocks_nothing(held, tmp_path, monkeypatch) -> None:
    eng, pb, bad, _ = held
    _run(eng, 1)
    eng._save_orders()
    assert pb.close(bad).ok
    again = _restarted(tmp_path, pb, monkeypatch)
    assert not exit_guard.standing(again) and not _blocked(again)


def test_a_saved_fault_of_a_step_this_release_no_longer_has_blocks_nothing(held, tmp_path, monkeypatch) -> None:
    eng, pb, bad, _ = held
    eng._exit_stuck = {bad: ExitFault(steps={"a retired step": "ValueError"}, since=T0, last=T0, symbol="XAUUSD")}
    eng._save_orders()
    assert not _blocked(_restarted(tmp_path, pb, monkeypatch))


# -------------------------------------------------------------------------------------------------------- two books
def test_a_fault_in_one_book_blocks_every_book_until_that_books_step_succeeds(tmp_path) -> None:
    pb = MultiPaper(equity=10_000)
    eng = _multi(tmp_path, pb)
    silver = eng.books["XAGUSD"]
    _quote(pb, "XAUUSD", 2400.0)
    _quote(pb, "XAGUSD", 30.0)
    pid = _enter(eng, "XAGUSD", 30.0, "s")
    with books.using(eng, silver):
        exit_guard.each(eng, "exit policy", {pid: pid}, lambda _: _raise())
    assert eng.book is eng.primary and exit_guard.standing(eng) and _blocked(eng)
    [row] = exit_guard.published(eng)["exit_faults"]
    assert (row["position"], row["symbol"]) == (pid, "XAGUSD")
    exit_guard.each(eng, "exit policy", {pid: pid}, lambda _: None)      # gold's book: not that position's step
    exit_guard.pass_done(eng)
    eng._error_awaits_tick, eng._error_tick_ts = False, T0 - pd.Timedelta(hours=2)
    exit_guard.end_block(eng, T0)
    assert _blocked(eng)
    with books.using(eng, silver):
        exit_guard.each(eng, "exit policy", {pid: pid}, lambda _: None)
    exit_guard.end_block(eng, T0)
    assert not _blocked(eng)


def test_a_restart_keeps_the_fault_of_each_book_in_that_books_own_file(tmp_path) -> None:
    pb = MultiPaper(equity=10_000)
    eng = _multi(tmp_path, pb)
    _quote(pb, "XAUUSD", 2400.0)
    _quote(pb, "XAGUSD", 30.0)
    pid = _enter(eng, "XAGUSD", 30.0, "s")
    with books.using(eng, eng.books["XAGUSD"]):
        exit_guard.each(eng, "exit policy", {pid: pid}, lambda _: _raise())
        eng._save_orders()
    again = _multi(tmp_path, pb)
    assert not again.primary.__dict__["_exit_stuck"] and set(again.books["XAGUSD"].__dict__["_exit_stuck"]) == {pid}
    assert _blocked(again)


def test_a_blocked_book_with_a_failing_exit_step_is_never_quiet_so_its_fault_can_end(tmp_path) -> None:
    pb = MultiPaper(equity=10_000)
    eng = _multi(tmp_path, pb, (SILVER.model_copy(update={"blocked": books.UNVERIFIED}),))
    assert books.quiet_books(eng) == {"XAGUSD"}
    with books.using(eng, eng.books["XAGUSD"]):
        exit_guard.failed(eng, "reconciliation", 7, ValueError())
    assert books.quiet_books(eng) == set()


def test_a_pyramid_unit_whose_stop_move_raises_is_named_until_it_moves(held, monkeypatch) -> None:
    eng, _, bad, good = held
    for pid in (bad, good):
        eng.open[pid].agent_id = exploration.PREFIX + "x"
    fails = [True]

    def units(e: Any, arm: Any, group_id: str | None = None) -> dict[str, list[Any]]:
        return {"g": [(SimpleNamespace(position_id=bad, add_no=1), eng.open[bad])]}

    def heal(*a: Any, **k: Any) -> None:
        if fails[0]:
            raise RuntimeError("x")
    monkeypatch.setattr(exploration_pyramid, "open_units", units)
    monkeypatch.setattr(exploration_pyramid, "group", lambda *a: SimpleNamespace(group_id="g"))
    monkeypatch.setattr(exploration_pyramid, "heal", heal)
    ex: Any = SimpleNamespace(arms={"x": SimpleNamespace(adds=1, arm_id="x")}, retired={"x"}, queue=[], groups={}, ladder={})
    exploration_pyramid.pyramid(eng, ex, _at(0), _tick(_at(0)))
    [row] = exit_guard.published(eng)["exit_faults"]
    assert row["position"] == bad and row["steps"] == {"pyramid stops": "RuntimeError"}
    fails[0] = False
    exploration_pyramid.pyramid(eng, ex, _at(1), _tick(_at(1)))
    assert not exit_guard.standing(eng)


def test_an_exploration_exit_that_raises_is_named_until_its_check_works(held, monkeypatch) -> None:
    from goldbot.engine import exploration_exits
    eng, _, bad, _ = held
    eng.open[bad].agent_id = exploration.PREFIX + "x"

    def due(*a: Any) -> str | None:
        raise ValueError
    monkeypatch.setattr(exploration_exits, "_exit_due", due)
    exploration.exits(eng, _at(0))
    [row] = exit_guard.published(eng)["exit_faults"]
    assert (row["position"], row["agent"], row["steps"]) == (bad, "explore:x", {"exploration exit": "ValueError"})
    monkeypatch.setattr(exploration_exits, "_exit_due", lambda *a: None)
    exploration.exits(eng, _at(1))
    assert not exit_guard.standing(eng)


# ------------------------------------------------------------------------------------------- the periodic reconcile
def test_a_periodic_reconcile_that_raises_never_skips_the_rest_of_the_pass(held, monkeypatch) -> None:
    eng, _, _, _ = held
    ran: list[str] = []

    def boom(now: Any) -> None:
        ran.append("reconcile")
        raise RuntimeError("x")
    monkeypatch.setattr(eng, "_reconcile", boom)
    monkeypatch.setattr(downtime, "valid_pass", lambda *a: ran.append("time barrier"))
    monkeypatch.setattr(books, "exploration_pass", lambda *a: ran.append("exploration"))
    before = eng.tick_errors_total
    _run(eng, -5)
    assert ran == ["reconcile", "time barrier", "exploration"]
    assert eng.tick_errors_total == before + 1 and _blocked(eng)


# --------------------------------------------------------------------------------------------- unreadable GEO decision
class _Ex:
    """An exploration block of one GEO arm, as the mover reads it."""
    arms = {"x": SimpleNamespace(spec=SimpleNamespace(geo_policy=True))}
    geo = None

    def __init__(self, store: Any) -> None:
        self.geo_store = store


def _geo(eng: Engine, store: Any) -> _Ex:
    for pid, tr in eng.open.items():
        tr.agent_id, tr.client_order_id, tr.sl = exploration.PREFIX + "x", str(pid), 2300.0
        tr.open_price, tr.opened_utc = 2400.0, T0
    return _Ex(store)


@pytest.mark.parametrize("kind", ["unreadable", "missing", "no store"])
def test_a_geo_ticket_whose_decision_cannot_be_read_blocks_entries_until_it_can(held, monkeypatch, kind) -> None:
    eng, _, bad, good = held
    monkeypatch.setattr(geo_serve.exit_policy, "may_move_stop", lambda *a: True)
    tpl = next(i for i, t in enumerate(geo_serve.TEMPLATES) if t.mover == "none")
    fine = SimpleNamespace(template=tpl, stop_usd=5.0, decision_ns=T0.value)
    broken = [True]

    def decision(cid: str) -> Any:
        if cid == str(good) or not broken[0]:
            return fine
        if kind == "missing":
            return None
        raise OSError("unreadable")
    store = SimpleNamespace(decision=decision)
    ex, bars = _geo(eng, None if kind == "no store" else store), pd.DataFrame({"ts_utc": [T0]})
    geo_serve.trail(eng, ex, bars, T0)          # type: ignore[arg-type]
    want = {bad, good} if kind == "no store" else {bad}
    assert {r["position"] for r in exit_guard.published(eng)["exit_faults"]} == want
    assert _blocked(eng) and eng.tick_errors_total == 1
    ex.geo_store, broken[0] = store, False
    geo_serve.trail(eng, ex, bars, T0)          # type: ignore[arg-type]
    assert not exit_guard.standing(eng)


# ----------------------------------------------------------------------------------------------------------- health
def _row(minutes: float, **kw: Any) -> dict[str, Any]:
    at = (NOW - pd.Timedelta(minutes=minutes)).isoformat()
    return {"position": 1234567890, "symbol": "XAUUSD", "agent": "explore:BXR1H", "steps": {"runner trail": "ValueError"},
            "since": at, "last": at, **kw}


def _check(tmp_path: Path, rows: Any, age_s: float = 0, **kw: Any) -> health.Check:
    engine(tmp_path, age_s, exit_faults=rows, **kw)
    return health.check_engine(make_ctx(tmp_path), "icm-demo")


def test_health_fails_after_five_minutes_and_names_the_position_by_its_last_four_digits(tmp_path) -> None:
    assert EXIT_FAULT_FAIL_S == 300
    assert _check(tmp_path, [_row(4.9)]).status == "ok"
    c = _check(tmp_path, [_row(5), _row(1, position=222)])
    assert c.status == "fail" and "...7890 XAUUSD BXR1H runner trail (ValueError)" in c.reason and "222" not in c.reason
    assert "1234567890" not in c.reason and "RUNBOOK, exit step failing" in c.reason
    kept = short_reason(c.reason)
    assert kept != REASON_WITHHELD and "...7890" in kept


def test_a_standing_exit_fault_is_never_said_to_clear_at_the_next_clean_bar(tmp_path) -> None:
    at = (NOW - pd.Timedelta(minutes=50)).isoformat()
    c = _check(tmp_path, [_row(50)], tick_error=True, tick_error_detail="ValueError", tick_error_since=at,
               last_tick_error_at=at)
    assert c.status == "fail" and "closes clean" not in c.reason and "repeating" not in c.reason
    assert "until that exit step succeeds" in c.reason


def test_the_fault_is_judged_at_the_state_write_and_a_state_no_engine_writes_says_nothing(tmp_path) -> None:
    assert _check(tmp_path, [_row(7)], age_s=4 * 60).status == "ok"
    assert _check(tmp_path, [_row(60)], age_s=6 * 60).status == "ok"        # stopped: engine_loop's to report


@pytest.mark.parametrize("bad", [None, "x", [None], [{"position": 1}], [_row(9, since="then")]])
def test_a_row_that_cannot_be_read_warns_and_never_hides_another(tmp_path, bad) -> None:
    c = _check(tmp_path, bad)
    assert c.status == "warn" and "cannot be read" in c.reason
    if isinstance(bad, list):
        assert _check(tmp_path, [*bad, _row(60)]).status == "fail"


# -------------------------------------------------------------------------------------------------------- structure
def _names(source: str, call: Callable[[ast.Call], bool]) -> set[str]:
    return {n.args[1].value for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call) and call(n)
            and len(n.args) > 1 and isinstance(n.args[1], ast.Constant) and isinstance(n.args[1].value, str)}


def test_every_exit_step_is_listed_and_every_listed_step_is_used() -> None:
    """A step not listed is dropped after a restart; a listed one nothing runs would hold the block for ever."""
    def step(n: ast.Call) -> bool:
        name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
        return name in ("each", "failed")
    used: set[str] = set()
    for p in (Path(__file__).parents[1] / "goldbot" / "engine").glob("*.py"):
        used |= _names(p.read_text(), step)
    used.discard("send look-up")                            # an order's look-up, by its client id: no position's exit
    assert used == set(exit_guard.STEPS)
    assert {s for answers in exit_guard.STEPS.values() for s in answers} <= set(exit_guard.STEPS)
