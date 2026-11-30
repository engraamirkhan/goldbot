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
    higher one). The engine's copy first follows a tighter broker stop (review MEDIUM-2 (c)); a level looser only than
    that broker stop, not than the engine's own or the initial stop, is the caller ratcheting against the lagging copy
    and leaves the broker's stop in place without a journal row. A looser, None or non-finite `sl` is refused with a
    `widen_refused` journal row, never sent; when the floor is tighter than the broker's stop (or the broker has lost
    it) the floor is sent instead, the more protective choice (code review of #544). An accepted level: when the price
    is already through it and the broker's stop is not there the trade is closed at market (`trail_close`); the
    broker's stop at or beyond it is the floor and is never loosened; otherwise `tr.sl` takes it (reconciliation
    re-sends it if the modify does not stick) and `modify` sends it, also when it equals `tr.sl` but the broker's stop
    is missing. Automatic, never gated."""
    own = _tightest(tr.side, tr.sl, tr.initial_sl)        # judged before the sync: the level the caller ratcheted on
    if pos.sl is not None and math.isfinite(pos.sl) and (tr.sl is None or tr.side * (pos.sl - tr.sl) > 1e-9):
        tr.sl = pos.sl                                    # review MEDIUM-2 (c): the engine's copy follows the broker's
    floor = _tightest(tr.side, tr.sl, pos.sl, tr.initial_sl)
    valid = sl is not None and math.isfinite(sl)
    if sl is not None and valid and (floor is None or tr.side * (sl - floor) >= -1e-9):
        _move(eng, pid, tr, pos, sl)
        return
    if sl is not None and valid and (own is None or tr.side * (sl - own) >= -1e-9):
        return                                            # looser only than the broker's stop: the copy lagged
    eng.decisions.append({"ts": time.time(), "agent": tr.agent_id, "action": "widen_refused", "position": pid,
                          "sl": sl if valid else None, "floor": floor, "engine_sl": tr.sl, "broker_sl": pos.sl,
                          "initial_sl": tr.initial_sl})
    if floor is not None and (pos.sl is None or tr.side * (floor - pos.sl) > 1e-9):
        _move(eng, pid, tr, pos, floor)                   # the broker's stop is missing or looser: the floor goes out


def _move(eng: Engine, pid: int, tr: OpenTrade, pos: Position, sl: float) -> None:
    """`tighten_stop`'s move to `sl`, already checked never looser than any known stop. Past the broker-floor check
    the broker's stop is missing or looser than `sl`, so `sl` is sent even when it equals `tr.sl` (a modify that did
    not stick is sent again at the next move, not only by reconciliation)."""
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
    tr.sl = sl                                    # reconciliation re-sends it if the modify did not stick
    res = eng.broker.modify(pid, sl, pos.tp)
    eng.decisions.append({"ts": time.time(), "agent": tr.agent_id, "action": "trail", "position": pid,
                          "sl": sl, "ok": res.ok, "retcode": res.retcode})
