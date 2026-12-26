"""EXITS-PER-POSITION-TRY (trading-safety review 2026-12-24): "Exits are never gated", and one position whose exit
raises never stops the exit, the stop move or the stop reinstatement of the positions after it. Every loop of the engine
that closes a position or moves its stop is driven here with two positions, the first of which raises, and a structure
test refuses a loop that closes or moves stops without a try per position."""
from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import (
    below_floor,
    broker_bars,
    cost_probe,
    downtime,
    exploration,
    exploration_pyramid,
    weekend_lane,
)
from goldbot.engine.runner import Engine
from goldbot.execution.paper import PaperBroker
from goldbot.labels.exit_policy import ExitPolicy
from tests.test_kill_switch_everything import OWN_MAGIC, T0, _engine, _open, _tick

ENGINE = Path(__file__).parents[1] / "goldbot" / "engine"
BOOM = "bookkeeping fault"


@pytest.fixture
def held(tmp_path: Path) -> tuple[Engine, PaperBroker, int, int]:
    """An engine holding two of its own positions: the id of the one that will raise, and of the one after it."""
    pb = PaperBroker(equity=10_000)
    pb.on_tick(_tick(T0))
    eng = _engine(tmp_path, pb)
    eng._last_tick = _tick(T0)
    bad, good = (_open(pb, f"p{i}", OWN_MAGIC, lots=0.02) for i in range(2))
    eng._reconcile(T0)
    assert list(eng.open) == [bad, good] and eng.tick_errors_total == 0
    return eng, pb, bad, good


def _raise_on(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str, bad: int) -> None:
    """`owner.name(pid, ...)` raises for the position `bad` and works for every other."""
    real = getattr(owner, name)

    def call(pid: int, *a: Any, **kw: Any) -> Any:
        if pid == bad:
            raise RuntimeError(BOOM)
        return real(pid, *a, **kw)
    monkeypatch.setattr(owner, name, call)


def _expect_closed(eng: Engine, pb: PaperBroker, bad: int, good: int) -> None:
    assert set(eng.open) == {bad} and {p.position_id for p in pb.positions()} == {bad}
    assert eng.tick_errors_total == 1 and eng.state.tick_error        # entries blocked, and health sees it


def _hold_exits(eng: Engine) -> None:
    for tr in eng.open.values():
        tr.agent_id, tr.opened_utc = cost_probe.SCHEDULED_ID, T0
    cost_probe.hold_exits(eng, T0 + pd.Timedelta(days=1))


def _time_barrier(eng: Engine) -> None:
    for tr in eng.open.values():
        tr.max_bars, tr.opened_utc, tr.entry_bar_ts, tr.bars_held, tr.bars_through = 1, T0, T0, 0, T0
    downtime.time_barrier(eng, T0 + pd.Timedelta(hours=2), T0 + pd.Timedelta(hours=2))


def _age(eng: Engine) -> None:
    for tr in eng.open.values():
        tr.max_bars, tr.bars_held = 1, 0
    downtime.age(eng, set(eng.open))


def _held_close(eng: Engine) -> None:
    for tr in eng.open.values():
        tr.max_bars, tr.bars_held = 1, 0
    broker_bars._held_exits(eng, _tick(T0))


def _hard_flats(eng: Engine) -> None:
    for tr in eng.open.values():
        tr.policy, tr.flat_at = ExitPolicy(flat_before_min=60), T0
    below_floor.hard_flats(eng, T0, set(eng.open))


def _policies(eng: Engine) -> None:
    for tr in eng.open.values():
        tr.policy, tr.flat_at, tr.timeframe = ExitPolicy(flat_before_min=60), T0, "1h"
    eng._manage_policies("1h", pd.DataFrame(), T0)


def _lane_flatten(eng: Engine) -> None:
    assert weekend_lane.flatten(eng, T0) is False                         # not done: tried again


def _friday_cut(eng: Engine) -> None:
    object.__setattr__(eng.cfg, "demo_weekend_flat", True)
    assert weekend_lane.weekday_rule(eng, _tick(T0)) is False


def _make_way(eng: Engine) -> None:
    for tr in eng.open.values():
        tr.agent_id = cost_probe.SCHEDULED_ID
    cost_probe._make_way(eng, None)


CLOSERS: list[Callable[[Engine], None]] = [_hold_exits, _time_barrier, _age, _held_close, _hard_flats, _policies,
                                           _lane_flatten, _friday_cut, _make_way]


@pytest.mark.parametrize("run", CLOSERS, ids=lambda f: f.__name__.strip("_"))
def test_a_position_that_raises_never_blocks_the_close_of_the_next(held, monkeypatch, run) -> None:
    eng, pb, bad, good = held
    monkeypatch.setattr(eng, "_refresh_account", lambda *a, **k: None)    # not the subject: it may close too
    _raise_on(monkeypatch, eng, "_try_close", bad)
    run(eng)
    _expect_closed(eng, pb, bad, good)


def test_the_no_quote_friday_flatten_closes_the_next_position_and_stays_due(held, monkeypatch) -> None:
    eng, pb, bad, good = held
    _raise_on(monkeypatch, eng, "_try_close", bad)
    friday = pd.Timestamp("2025-03-07 21:45", tz="UTC")
    srv = friday.tz_convert(eng.cfg.server_tz) if "/" in eng.cfg.server_tz else friday
    assert srv.dayofweek in (4, 5)
    monkeypatch.setattr("goldbot.engine.runner.server_wall", lambda now, tz: (pd.Timestamp("2025-03-07 23:30"), 0))
    monkeypatch.setattr(downtime, "time_barrier", lambda *a, **k: None)
    eng._quote_invalid_since = friday - pd.Timedelta(hours=1)
    done = eng._weekend_done
    eng._host_clock_exits(friday)
    _expect_closed(eng, pb, bad, good)
    assert eng._weekend_done == done                                      # one is left: flattened again next pass


def test_a_bad_deadline_on_one_trade_never_hides_the_hard_flat_of_the_next(held) -> None:
    eng, pb, bad, good = held
    for tr in eng.open.values():
        tr.policy, tr.flat_at = ExitPolicy(flat_before_min=60), T0
    eng.open[bad].__dict__["flat_at"] = T0.tz_localize(None)              # compares with nothing: raises
    below_floor.hard_flats(eng, T0, set(eng.open))
    _expect_closed(eng, pb, bad, good)


def test_a_failing_sweep_of_broker_closes_never_stops_the_time_exits(held, monkeypatch) -> None:
    eng, pb, _, _ = held
    for tr in eng.open.values():
        tr.max_bars, tr.bars_held = 1, 0

    def boom(*a: Any) -> None:
        raise RuntimeError(BOOM)
    monkeypatch.setattr(eng, "_sweep_closed", boom)
    eng._manage_open(pd.DataFrame())
    assert not eng.open and not pb.positions() and eng.tick_errors_total == 1


def test_reconciliation_reinstates_the_next_positions_stop(held, monkeypatch) -> None:
    eng, pb, bad, good = held
    for p in pb.positions():
        eng.open[p.position_id].sl = p.open_price - 5.0
        assert pb.modify(p.position_id, p.open_price - 50.0, p.tp).ok
    _raise_on(monkeypatch, eng, "_reconcile_modify", bad)
    eng._reconcile(T0 + pd.Timedelta(minutes=5))
    sl = {p.position_id: p.sl for p in pb.positions()}
    assert sl[good] == eng.open[good].sl and sl[bad] != eng.open[bad].sl
    assert eng.tick_errors_total == 1


def test_a_scale_out_check_that_raises_never_blocks_the_next_scale_out(held, monkeypatch) -> None:
    eng, pb, bad, good = held
    real = ExitPolicy.scale_level

    def level(self: ExitPolicy, side: int, entry: float, atr: float) -> float | None:
        if self.scale_fraction == 0.4:                                    # the bad position's policy
            raise RuntimeError(BOOM)
        return real(self, side, entry, atr)
    monkeypatch.setattr(ExitPolicy, "scale_level", level)
    monkeypatch.setattr(eng, "_save_orders", lambda: None)
    for pid, tr in eng.open.items():
        tr.entry, tr.atr_usd, tr.scaled = 2390.0, 1.0, False              # bid 2400: a long is past entry + 1 ATR
        tr.policy = ExitPolicy(scale_atr=1.0, scale_fraction=0.4 if pid == bad else 0.5)
    eng._scale_out(_tick(T0))
    assert eng.open[good].scaled and not eng.open[bad].scaled
    assert {p.position_id: p.lots for p in pb.positions()} == {bad: 0.02, good: 0.01}
    assert eng.tick_errors_total == 1


def _tightened(eng: Engine, monkeypatch: pytest.MonkeyPatch, bad: int) -> list[int]:
    moved: list[int] = []

    def tighten(pid: int, *a: Any) -> None:
        if pid == bad:
            raise RuntimeError(BOOM)
        moved.append(pid)
    monkeypatch.setattr(eng, "_tighten_stop", tighten)
    return moved


def test_a_runner_trail_that_raises_never_blocks_the_next_trail(held, monkeypatch) -> None:
    from goldbot.research import arm_rules_clock_box as K
    eng, _, bad, good = held
    moved = _tightened(eng, monkeypatch, bad)
    arm = SimpleNamespace(tf="15m")
    for tr in eng.open.values():
        tr.agent_id, tr.sl = exploration.PREFIX + "x", None
    monkeypatch.setattr(exploration, "_is_runner", lambda a: True)
    monkeypatch.setattr(exploration.exit_policy, "may_move_stop", lambda *a: True)
    monkeypatch.setattr(exploration, "_runner_terms", lambda *a: (T0, 2400.0, 10.0))
    monkeypatch.setattr(K, "mid_path", lambda *a: None)
    monkeypatch.setattr(K, "decision_closes", lambda *a: None)
    monkeypatch.setattr(K, "runner_stop_at", lambda *a: 2400.0)
    exploration._trail_runners(eng, SimpleNamespace(arms={"x": arm}), pd.DataFrame({"a": [1]}), T0.floor("1h"))  # type: ignore[arg-type]
    assert moved == [good] and eng.tick_errors_total == 1


def test_a_pyramid_group_that_raises_never_blocks_the_stops_of_the_next(held, monkeypatch) -> None:
    eng, _, _, _ = held
    healed: list[str] = []
    monkeypatch.setattr(exploration_pyramid, "open_units", lambda *a, **k: {"g1": [], "g2": []})
    monkeypatch.setattr(exploration_pyramid, "group", lambda e, x, arm, gid, now: SimpleNamespace(group_id=gid))

    def heal(e: Any, x: Any, arm: Any, g: Any, now: Any, force: bool = False) -> None:
        if g.group_id == "g1":
            raise RuntimeError(BOOM)
        healed.append(g.group_id)
    monkeypatch.setattr(exploration_pyramid, "heal", heal)
    ex = SimpleNamespace(arms={"x": SimpleNamespace(adds=1, arm_id="x")}, retired={"x"}, queue=[], groups={}, ladder={})
    exploration_pyramid.pyramid(eng, ex, T0, _tick(T0))                   # type: ignore[arg-type]
    assert healed == ["g2"] and eng.tick_errors_total == 1 and not ex.queue


def test_a_hold_clock_that_raises_is_a_tick_error_and_never_escapes(held, monkeypatch) -> None:
    eng, _, _, _ = held

    def boom(*a: Any) -> pd.Timestamp:
        raise RuntimeError(BOOM)
    monkeypatch.setattr(cost_probe, "_hold_clock", boom)
    cost_probe.hold_exits(eng, T0)
    assert eng.tick_errors_total == 1


# ------------------------------------------------------------------------------------------------ structure
CLOSING = {"_try_close", "_policy_close", "_tighten_stop", "tighten_stop", "_reconcile_modify", "modify", "close",
           "heal", "rescore"}
BROKER = {"modify", "close"}            # only as `broker.<name>`: `conn.close()` is no exit


def _exit_calls(node: ast.AST) -> list[str]:
    out = []
    for n in ast.walk(node):
        if not isinstance(n, ast.Call):
            continue
        name = n.func.attr if isinstance(n.func, ast.Attribute) else n.func.id if isinstance(n.func, ast.Name) else ""
        on = n.func.value if isinstance(n.func, ast.Attribute) else None
        if name in BROKER and not (isinstance(on, ast.Attribute) and on.attr == "broker"):
            continue
        if name in CLOSING:
            out.append(name)
    return out


def _bare_loops(source: str) -> list[tuple[int, list[str]]]:
    """Loops and comprehensions with an exit call whose whole body is not one try (of `Exception`) per position."""
    bad = []
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            if calls := _exit_calls(n):
                bad.append((n.lineno, calls))
        elif isinstance(n, (ast.For, ast.While)) and (calls := _exit_calls(ast.Module(body=n.body, type_ignores=[]))):
            body = n.body
            guarded = len(body) == 1 and isinstance(body[0], ast.Try) and any(
                h.type is None or (isinstance(h.type, ast.Name) and h.type.id in ("Exception", "BaseException"))
                for h in body[0].handlers)
            inner = any(isinstance(b, (ast.For, ast.While)) for b in body)    # judged at the inner loop, below
            if not guarded and not inner:
                bad.append((n.lineno, calls))
    return bad


def test_no_loop_of_the_engine_closes_or_moves_a_stop_without_a_try_per_position() -> None:
    found = {f"{p.name}:{line}": calls for p in sorted(ENGINE.glob("*.py")) for line, calls in _bare_loops(p.read_text())}
    assert not found, f"bare exit loops: {found}; use goldbot.engine.exit_guard.each"


@pytest.mark.parametrize("source", [
    "for pid in eng.open:\n    eng._try_close(pid, 'x', None)",
    "for pid in eng.open:\n    if pid in due:\n        continue\n    try:\n        eng._try_close(pid, 'x', None)\n    except Exception:\n        pass",
    "for pid in eng.open:\n    try:\n        eng.broker.modify(pid, 1.0, None)\n    except KeyError:\n        pass",
    "done = [eng._try_close(p, 'x', None).ok for p in eng.open]",
])
def test_the_structure_test_refuses_a_bare_loop(source: str) -> None:
    assert _bare_loops(source)


def test_the_structure_test_accepts_a_try_per_position_and_other_closes() -> None:
    assert not _bare_loops("for pid in eng.open:\n    try:\n        eng._try_close(pid, 'x', None)\n    except Exception:\n        pass")
    assert not _bare_loops("for c in conns:\n    c.close()")
