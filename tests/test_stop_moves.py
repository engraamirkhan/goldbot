"""`tighten_stop` never widens (trading-safety review of PR #540): the level it is given is judged against the tightest
of the engine's stop, the broker's stop and the initial stop, per side (a long's lower stop is looser, a short's higher
one is). A looser, NaN or None level is refused with a `widen_refused` journal row and moves no stop; when the
broker's stop is missing the tightest known stop is sent again, never the caller's level."""
from __future__ import annotations

import ast
import math
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.engine.store import OpenTrade
from goldbot.execution.broker import OrderResult, Position, Tick
from goldbot.execution.stop_moves import tighten_stop

T0 = pd.Timestamp("2025-03-04 12:00", tz="UTC")
PID = 7


class _Eng:
    """The parts of `Engine` that `tighten_stop` touches: the quote, `modify`, the journal and the policy close."""

    def __init__(self, bid: float, ask: float) -> None:
        self.cfg = SimpleNamespace(symbol="XAUUSD")
        self.sent: list[tuple[int, float | None, float | None]] = []
        self.closed: list[tuple[int, str]] = []
        self.decisions: list[dict[str, Any]] = []
        tick = Tick(ts_utc=T0, bid=bid, ask=ask)
        self.broker = SimpleNamespace(last_tick=lambda _s: tick, modify=self._modify)

    def _modify(self, pid: int, sl: float | None, tp: float | None) -> OrderResult:
        self.sent.append((pid, sl, tp))
        return OrderResult(ok=True, retcode=10009, order_id=None, position_id=pid, filled_lots=0.0, price=None)

    def _policy_close(self, pid: int, tr: OpenTrade, reason: str) -> None:
        self.closed.append((pid, reason))


def _trade(side: int, sl: float | None, initial: float | None) -> OpenTrade:
    return OpenTrade(position_id=PID, agent_id="explore:BXR", side=side, lots=0.1, entry_bar_ts=T0, max_bars=16,
                     sl=sl, initial_sl=initial)


def _pos(side: int, sl: float | None, tp: float | None = None) -> Position:
    return Position(position_id=PID, symbol="XAUUSD", side=side, lots=0.1, open_price=2000.0, sl=sl, tp=tp, magic=1,
                    comment="", open_time_utc=T0, profit=0.0)


def _quote(side: int) -> _Eng:
    """A price well inside every stop of these tests: 2010 for a long (stops below), 1990 for a short (above)."""
    return _Eng(2010.0, 2010.2) if side > 0 else _Eng(1989.8, 1990.0)


def _refusals(eng: _Eng) -> list[dict[str, Any]]:
    return [d for d in eng.decisions if d["action"] == "widen_refused"]


@pytest.mark.parametrize("side,engine_sl,broker_sl,initial_sl,level", [
    (1, 1995.0, 1995.0, 1990.0, 1994.5),     # long, engine stop tightest, the broker holds it
    (1, 1997.0, 1997.0, 1997.0, 1996.5),     # long, initial stop tightest, the broker holds it
    (-1, 2005.0, 2005.0, 2010.0, 2005.5),    # short, engine stop tightest, the broker holds it
    (-1, 2003.0, 2003.0, 2003.0, 2003.5),    # short, initial stop tightest, the broker holds it
])
def test_a_level_looser_than_the_tightest_known_stop_is_refused_and_no_stop_moves(side, engine_sl, broker_sl,
                                                                                  initial_sl, level):
    """The broker already holds the tightest known stop, so nothing moves (a broker stop looser than the floor is
    moved to it: the next test)."""
    eng, tr = _quote(side), _trade(side, engine_sl, initial_sl)
    tighten_stop(eng, PID, tr, _pos(side, broker_sl), level)  # type: ignore[arg-type]
    assert eng.sent == [] and eng.closed == [] and tr.sl == engine_sl
    (row,) = _refusals(eng)
    floor = max(engine_sl, broker_sl, initial_sl) if side > 0 else min(engine_sl, broker_sl, initial_sl)
    assert row["position"] == PID and row["sl"] == level and row["floor"] == floor


@pytest.mark.parametrize("side,engine_sl,broker_sl,initial_sl,level,floor", [
    (1, 1990.0, 1990.0, 1996.0, 1994.0, 1996.0),     # code review of #544: the broker holds a stop looser than initial
    (-1, 2010.0, 2010.0, 2004.0, 2006.0, 2004.0),    # the same, short
    (1, 1995.0, 1994.0, 1990.0, 1994.5, 1995.0),     # long: the broker's stop lags the engine's (a modify not stuck)
    (-1, 2005.0, 2006.0, 2010.0, 2005.5, 2005.0),    # short: the same
])
def test_a_refused_level_moves_the_broker_to_the_floor_when_the_broker_holds_a_looser_stop(side, engine_sl, broker_sl,
                                                                                            initial_sl, level, floor):
    """Moving to the floor is always the more protective choice: the broker never keeps a stop looser than the tightest
    known one because a caller's level was refused (code review of #544, MEDIUM)."""
    eng, tr = _quote(side), _trade(side, engine_sl, initial_sl)
    tighten_stop(eng, PID, tr, _pos(side, broker_sl), level)  # type: ignore[arg-type]
    assert eng.sent == [(PID, floor, None)] and tr.sl == floor and eng.closed == []
    assert len(_refusals(eng)) == 1


@pytest.mark.parametrize("side,engine_sl,broker_sl,initial_sl,level", [
    (1, 1994.0, 1996.0, 1990.0, 1995.0),     # long: the broker's stop is tighter than the engine's lagging copy
    (-1, 2006.0, 2004.0, 2010.0, 2005.0),    # short: the same
])
def test_a_level_looser_only_than_the_broker_stop_syncs_the_engine_copy_without_a_refusal(side, engine_sl, broker_sl,
                                                                                         initial_sl, level):
    """A caller ratcheting against a lagging engine copy (a restart, an adoption, the pyramid's confirm) is not a
    widen attempt: the copy follows the broker's tighter stop, nothing is sent and no `widen_refused` row is written
    (code review of #544, LOW)."""
    eng, tr = _quote(side), _trade(side, engine_sl, initial_sl)
    tighten_stop(eng, PID, tr, _pos(side, broker_sl), level)  # type: ignore[arg-type]
    assert eng.sent == [] and eng.closed == [] and eng.decisions == [] and tr.sl == broker_sl


@pytest.mark.parametrize("side,engine_sl,initial_sl,level,floor", [
    (1, 1995.0, 1990.0, 1993.0, 1995.0),     # long: the engine stop is the tightest known
    (1, 1992.0, 1996.0, 1993.0, 1996.0),     # long: the initial stop is the tightest known
    (-1, 2005.0, 2010.0, 2007.0, 2005.0),    # short: the engine stop is the tightest known
    (-1, 2008.0, 2004.0, 2007.0, 2004.0),    # short: the initial stop is the tightest known
])
def test_with_the_broker_stop_missing_a_looser_level_resends_the_tightest_known_stop(side, engine_sl, initial_sl,
                                                                                     level, floor):
    eng, tr = _quote(side), _trade(side, engine_sl, initial_sl)
    tighten_stop(eng, PID, tr, _pos(side, None), level)  # type: ignore[arg-type]
    assert eng.sent == [(PID, floor, None)]
    assert tr.sl == floor                                 # reconciliation keeps sending the same, tightest level
    assert len(_refusals(eng)) == 1


@pytest.mark.parametrize("level", [None, math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("side", [1, -1])
def test_a_none_or_non_finite_level_is_refused(side, level):
    eng = _quote(side)
    tr = _trade(side, 1995.0 if side > 0 else 2005.0, 1990.0 if side > 0 else 2010.0)
    broker = 1995.0 if side > 0 else 2005.0
    tighten_stop(eng, PID, tr, _pos(side, broker), level)  # type: ignore[arg-type]
    assert eng.sent == [] and eng.closed == [] and tr.sl == broker
    (row,) = _refusals(eng)
    assert row["sl"] is None                              # a NaN is journalled as None: the journal stays valid JSON


@pytest.mark.parametrize("side", [1, -1])
def test_a_none_level_with_the_broker_stop_missing_resends_the_engine_stop(side):
    eng, sl = _quote(side), 1995.0 if side > 0 else 2005.0
    tr = _trade(side, sl, None)
    tighten_stop(eng, PID, tr, _pos(side, None), None)  # type: ignore[arg-type]
    assert eng.sent == [(PID, sl, None)] and tr.sl == sl and len(_refusals(eng)) == 1


def test_an_invalid_level_with_no_known_stop_is_refused_and_sends_nothing():
    eng, tr = _quote(1), _trade(1, None, None)
    tighten_stop(eng, PID, tr, _pos(1, None), math.nan)  # type: ignore[arg-type]
    assert eng.sent == [] and tr.sl is None and len(_refusals(eng)) == 1


@pytest.mark.parametrize("side", [1, -1])
def test_a_level_equal_to_every_known_stop_is_not_refused_and_sends_nothing(side):
    sl = 1995.0 if side > 0 else 2005.0
    eng, tr = _quote(side), _trade(side, sl, sl)
    tighten_stop(eng, PID, tr, _pos(side, sl), sl)  # type: ignore[arg-type]
    assert eng.sent == [] and _refusals(eng) == [] and tr.sl == sl


@pytest.mark.parametrize("side", [1, -1])
def test_a_level_equal_to_the_engine_stop_with_the_broker_stop_missing_is_sent_again(side):
    sl = 1995.0 if side > 0 else 2005.0
    eng, tr = _quote(side), _trade(side, sl, sl)
    tighten_stop(eng, PID, tr, _pos(side, None), sl)  # type: ignore[arg-type]
    assert eng.sent == [(PID, sl, None)] and _refusals(eng) == [] and tr.sl == sl


@pytest.mark.parametrize("side", [1, -1])
def test_a_tighter_level_is_sent_and_becomes_the_engine_stop(side):
    eng = _quote(side)
    tr = _trade(side, 1995.0 if side > 0 else 2005.0, 1990.0 if side > 0 else 2010.0)
    level = 1998.0 if side > 0 else 2002.0
    tighten_stop(eng, PID, tr, _pos(side, tr.sl), level)  # type: ignore[arg-type]
    assert eng.sent == [(PID, level, None)] and tr.sl == level and _refusals(eng) == []
    assert eng.decisions[-1]["action"] == "trail"


@pytest.mark.parametrize("side", [1, -1])
def test_with_the_broker_stop_missing_and_the_price_through_the_tightest_known_stop_the_trade_closes(side):
    eng = _Eng(1994.0, 1994.2) if side > 0 else _Eng(2005.8, 2006.0)
    tr = _trade(side, 1995.0 if side > 0 else 2005.0, 1990.0 if side > 0 else 2010.0)
    tighten_stop(eng, PID, tr, _pos(side, None), 1993.0 if side > 0 else 2007.0)  # type: ignore[arg-type]
    assert eng.closed == [(PID, "trail_close")] and eng.sent == []


@pytest.mark.parametrize("side", [1, -1])
def test_modify_always_carries_sl_and_tp(side):
    """Every modify `tighten_stop` sends carries the broker's current target with the stop: a tighter level, the same
    level re-sent with the broker's stop missing, and the tightest known stop re-sent after a refusal."""
    tp = 2030.0 if side > 0 else 1970.0
    engine_sl, tighter, looser = (1995.0, 1998.0, 1993.0) if side > 0 else (2005.0, 2002.0, 2007.0)
    sent: list[tuple[int, float | None, float | None]] = []
    for broker_sl, level in [(engine_sl, tighter), (None, engine_sl), (None, looser)]:
        eng, tr = _quote(side), _trade(side, engine_sl, engine_sl)
        tr.tp = tp
        tighten_stop(eng, PID, tr, _pos(side, broker_sl, tp), level)  # type: ignore[arg-type]
        sent += eng.sent
    assert sent == [(PID, tighter, tp), (PID, engine_sl, tp), (PID, engine_sl, tp)]


# Every direct `.modify(` call in goldbot, by file and enclosing function, at today's count (trading-safety review of
# #544). A stop is moved through `tighten_stop`; each site below carries its own tighten-only guard. A new site, or a
# second call inside a listed function, fails here: route it through `tighten_stop`, or get a trading-safety review
# and list it. A stale entry fails too, so the list only shrinks.
MODIFY_ALLOWED: Counter[tuple[str, str]] = Counter({
    ("goldbot/execution/stop_moves.py", "_move"): 1,               # tighten_stop itself
    # `_reconcile`'s orphan stop and reinstated lost or loose stop/target, sent through this never-raising wrapper (P1 of
    # the fix/bridge-backoff review): the guards stay in `_reconcile`, the wrapper only catches a raise
    ("goldbot/engine/runner.py", "Engine._reconcile_modify"): 1,
    ("goldbot/engine/weekend_lane.py", "weekday_rule.handle"): 1,  # the weekend rule, never looser than the engine stop
    ("goldbot/engine/exploration_pyramid.py", "confirm_move"): 1,  # pyramid group stop, confirmed at the broker
    ("goldbot/engine/unconfirmed.py", "_opened"): 1,              # recovered send: never looser than the broker's (TS 6)
    ("goldbot/execution/bridge.py", "GuardedBroker.modify"): 1,   # the broker wrapper delegating, not a stop decision
})


def _modify_sites() -> Counter[tuple[str, str]]:
    """Calls of any `.modify(...)` in goldbot/, by repo-relative file and enclosing function (Class.method)."""
    root = Path(__file__).parents[1]
    found: Counter[tuple[str, str]] = Counter()

    def visit(node: ast.AST, rel: str, scope: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, rel, [*scope, child.name])
                continue
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) and child.func.attr == "modify":
                found[(rel, ".".join(scope))] += 1
            visit(child, rel, scope)

    for path in sorted((root / "goldbot").rglob("*.py")):
        visit(ast.parse(path.read_text()), path.relative_to(root).as_posix(), [])
    return found


def test_only_the_allowlisted_sites_call_broker_modify_directly():
    assert _modify_sites() == MODIFY_ALLOWED
