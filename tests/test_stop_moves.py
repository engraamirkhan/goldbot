"""`tighten_stop` never widens (trading-safety review of PR #540): the level it is given is judged against the tightest
of the engine's stop, the broker's stop and the initial stop, per side (a long's lower stop is looser, a short's higher
one is). A looser, NaN or None level is refused with a `widen_refused` journal row and moves no stop; when the
broker's stop is missing the tightest known stop is sent again, never the caller's level."""
from __future__ import annotations

import math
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


def _pos(side: int, sl: float | None) -> Position:
    return Position(position_id=PID, symbol="XAUUSD", side=side, lots=0.1, open_price=2000.0, sl=sl, tp=None, magic=1,
                    comment="", open_time_utc=T0, profit=0.0)


def _quote(side: int) -> _Eng:
    """A price well inside every stop of these tests: 2010 for a long (stops below), 1990 for a short (above)."""
    return _Eng(2010.0, 2010.2) if side > 0 else _Eng(1989.8, 1990.0)


def _refusals(eng: _Eng) -> list[dict[str, Any]]:
    return [d for d in eng.decisions if d["action"] == "widen_refused"]


# (side, engine stop, broker stop, initial stop, caller's looser level): the looser level is below the tightest
# stop for a long, above it for a short; each of the three in turn is the tightest
LOOSER = [
    (1, 1995.0, 1994.0, 1990.0, 1994.5),     # long, engine stop tightest
    (1, 1994.0, 1996.0, 1990.0, 1995.0),     # long, broker stop tightest
    (1, 1994.0, 1994.0, 1997.0, 1995.0),     # long, initial stop tightest
    (-1, 2005.0, 2006.0, 2010.0, 2005.5),    # short, engine stop tightest
    (-1, 2006.0, 2004.0, 2010.0, 2005.0),    # short, broker stop tightest
    (-1, 2006.0, 2006.0, 2003.0, 2005.0),    # short, initial stop tightest
]


@pytest.mark.parametrize("side,engine_sl,broker_sl,initial_sl,level", LOOSER)
def test_a_level_looser_than_the_tightest_known_stop_is_refused_and_no_stop_moves(side, engine_sl, broker_sl,
                                                                                  initial_sl, level):
    eng, tr = _quote(side), _trade(side, engine_sl, initial_sl)
    tighten_stop(eng, PID, tr, _pos(side, broker_sl), level)  # type: ignore[arg-type]
    assert eng.sent == [] and eng.closed == []
    # the engine's copy only ever follows the broker's stop up to it (review MEDIUM-2 (c)), never to the caller's level
    assert tr.sl == (max(engine_sl, broker_sl) if side > 0 else min(engine_sl, broker_sl))
    (row,) = _refusals(eng)
    floor = max(engine_sl, broker_sl, initial_sl) if side > 0 else min(engine_sl, broker_sl, initial_sl)
    assert row["position"] == PID and row["sl"] == level and row["floor"] == floor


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
