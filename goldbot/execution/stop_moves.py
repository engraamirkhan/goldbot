"""Stop moves that only tighten: the exit policies' trail and an exploration runner's (`exploration.trail`, H-80 BXR).

Moved out of `goldbot/engine/runner.py` (its line cap, tests/test_engine_structure.py): "move code out, never in".
`Engine._tighten_stop` is a one-line wrapper around `tighten_stop`.
"""
from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from goldbot.engine.runner import Engine, OpenTrade
    from goldbot.execution.broker import Position


def _tightest(side: int, *levels: float | None) -> float | None:
    """The tightest finite level for a position of `side` (a long's highest stop, a short's lowest); None when none."""
    ok = [x for x in levels if x is not None and math.isfinite(x)]
    if not ok:
        return None
    return max(ok) if side > 0 else min(ok)


def tighten_stop(eng: Engine, pid: int, tr: OpenTrade, pos: Position, sl: float | None) -> None:
    """Move one position's stop to `sl`. "A policy only tightens the stop", enforced here and not trusted to the caller
    (trading-safety review of PR #540): `sl` is judged against the floor, the tightest of the engine's stop (`tr.sl`),
    the broker's (`pos.sl`) and the initial stop (`tr.initial_sl`), per side (a long's lower stop is looser, a short's
    higher one). A looser, None or non-finite `sl` is refused with a `widen_refused` journal row and moves no stop;
    when the broker has lost its stop the floor is sent again instead, never the caller's level. An accepted level:
    when the price is already through it and the broker's stop is not there the trade is closed at market
    (`trail_close`); the broker's stop at or beyond it is the floor and is never loosened; otherwise `tr.sl` takes it
    (reconciliation re-sends it if the modify does not stick) and `modify` sends it, also when it equals `tr.sl` but
    the broker's stop is missing. Automatic, never gated."""
    floor = _tightest(tr.side, tr.sl, pos.sl, tr.initial_sl)
    if sl is None or not math.isfinite(sl) or (floor is not None and tr.side * (sl - floor) < -1e-9):
        eng.decisions.append({"ts": time.time(), "agent": tr.agent_id, "action": "widen_refused", "position": pid,
                              "sl": sl if sl is not None and math.isfinite(sl) else None, "floor": floor, "engine_sl": tr.sl, "broker_sl": pos.sl,
                              "initial_sl": tr.initial_sl})
        if pos.sl is None and floor is not None:
            _move(eng, pid, tr, pos, floor)               # the broker lost its stop: the tightest known one goes back
        elif pos.sl is not None and (tr.sl is None or tr.side * (pos.sl - tr.sl) > 1e-9):
            tr.sl = pos.sl                                # review MEDIUM-2 (c): the engine's copy follows the broker's
        return
    _move(eng, pid, tr, pos, sl)


def _move(eng: Engine, pid: int, tr: OpenTrade, pos: Position, sl: float) -> None:
    """`tighten_stop`'s move to `sl`, already checked never looser than any known stop."""
    tick = eng.broker.last_tick(eng.cfg.symbol)
    broker_looser = pos.sl is None or tr.side * (sl - pos.sl) > 1e-9
    if broker_looser and tr.side * ((tick.bid if tr.side > 0 else tick.ask) - sl) <= 0:
        # the price is through the stop the policy set but the broker's stop is not there (a new level, or a
        # modify that did not stick): close at market, as the labels exit at that stop
        eng._policy_close(pid, tr, "trail_close")
        return
    if pos.sl is not None and tr.side * (sl - pos.sl) <= 1e-9:
        # review MEDIUM-2 (c), defence in depth: the broker's stop is already at or beyond this one (a restart
        # or an adoption left the engine's copy loose): never send a looser stop; the broker's is the floor
        if tr.sl is None or tr.side * (pos.sl - tr.sl) > 1e-9:
            tr.sl = pos.sl
        return
    if sl == tr.sl and pos.sl is not None:
        return
    tr.sl = sl                                    # reconciliation re-sends it if the modify did not stick
    res = eng.broker.modify(pid, sl, pos.tp)
    eng.decisions.append({"ts": time.time(), "agent": tr.agent_id, "action": "trail", "position": pid,
                          "sl": sl, "ok": res.ok, "retcode": res.retcode})
