"""One position's failing exit never stops another's (trading-safety H-1, 2026-12-24). Every loop of the engine that
closes a position or moves its stop goes through `each`, or is one try per position (EXITS-PER-POSITION-TRY, 2026-12-26;
`tests/test_exit_loops_per_position.py` refuses a bare one). Exits are never gated: nothing here decides whether a close is sent, only that each one gets its try.

EXIT-FAULT-ESCALATION (trading-safety review 2026-12-26): "the entry block holds until that position's step succeeds". Each
failure is kept per position and step (`Engine._exit_stuck`, one table per book, saved with the open trades, so a restart
neither ends the block nor its age). While any stands, in any book, no clean bar ends the engine's `tick_error`
(`end_block`), which the RiskGate refuses every entry on. It is over when the same step ran for that position without
raising, or a step that takes its place did (STEPS), or the position is gone; a round the position took no part in, or a
check that found it due before the close went out, is no success. `published` tells health, which FAILs on a position that
has had one standing for five minutes."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Container, Mapping
from typing import TYPE_CHECKING, Any, TypeVar

import pandas as pd

from goldbot.config import tf_seconds
from goldbot.engine.store import ExitFault

if TYPE_CHECKING:
    from goldbot.engine.runner import Engine

log = logging.getLogger("goldbot.engine")
T = TypeVar("T")
K = TypeVar("K", int, str)        # a position id, or an order's client id

# Every exit step, and the other steps whose failure its success also ends: those it does the same work as, or (the close
# retry) those that skip a position whose close is due. Never a slower step by a faster one that does less: a 15m
# check does not answer for a policy that runs at the 1h close.
STEPS: dict[str, tuple[str, ...]] = {
    "stop check": ("engine stop close",),
    "engine stop close": ("stop check",),
    "close retry": ("stop check", "engine stop close", "kill switch close", "probe yield", "exploration exit",
                    "pyramid stops", "runner trail", "geo-v1 level", "geo-v1 trail"),
    "kill switch close": (),
    "scale-out check": (),
    "reconciliation": (),
    # a stop or target sent outside a trail (`Engine._reconcile_modify`, the weekend rule) that raised: only the reconcile
    # that sees both at the broker ends it, never the send itself
    "stop move": (),
    "scheduled probe hold": (),
    "probe yield": (),
    "exploration exit": (),
    "pyramid stops": (),
    "time barrier": (),
    "bar count and time exit": ("time exit of a held close",),
    "time exit of a held close": (),
    "exit policy": ("hard flat check", "hard flat", "missed hard flat check"),
    "hard flat check": ("hard flat", "missed hard flat check"),
    "hard flat": ("hard flat check", "missed hard flat check"),
    "missed hard flat check": (),
    "runner trail": (),
    "geo-v1 level": ("geo-v1 trail",),
    "geo-v1 trail": ("geo-v1 level",),
    "weekend rule": ("weekend flatten",),
    "weekend flatten": ("weekend rule",),
    # no step: a fault saved before a restart that cannot be read (`restore`). Only the position's end ends it
    "saved exit faults": (),
}


class UnreadableFault(ValueError):
    """The saved exit fault of an open position cannot be read: which step failed, and since when, is not known."""


def each(eng: Engine, what: str, positions: Mapping[K, T], step: Callable[[T], object], due: Container[K] = ()) -> bool:
    """`step` for each position on its own: one that raises never stops the others. The first failure of the round is one
    tick error, noted after the last position was tried; each failing position is logged by its id at most every
    TICK_ERROR_LOG_S. The position keeps its state, so the next pass tries it again. `due`: the positions a check found due,
    whose close or stop move is still to go out (no success yet). True when none raised."""
    first: Exception | None = None
    for pid, x in list(positions.items()):
        try:
            step(x)
        except Exception as exc:        # noqa: BLE001 - exits: whatever it is, the next position still gets its own
            first = first or exc
            _log_failed(eng, what, pid, exc)
            if isinstance(pid, int):
                failed(eng, what, pid, exc, getattr(x, "symbol", None))
        else:
            if isinstance(pid, int) and pid not in due:
                ok(eng, what, pid)
    if first is not None:
        eng.note_tick_error(first)
    return first is None


def failed(eng: Engine, what: str, pid: int, exc: Exception, symbol: str | None = None) -> None:
    """The exit step `what` of position `pid` raised. The caller notes the tick error. Never raises."""
    try:
        now, tr, f = eng._error_now(), eng.open.get(pid), eng._exit_stuck.get(pid)
        if f is None:
            f = eng._exit_stuck[pid] = ExitFault(since=now, last=now, symbol=symbol or eng.cfg.symbol)
        f.steps[what], f.last = type(exc).__name__, now
        if tr is not None:
            f.agent, f.tracked = tr.agent_id, True
    except Exception:       # noqa: BLE001 - the tick error stands; the other positions still get their exits
        log.exception("exit fault of position %s not kept", pid)


class RoundNotRun(RuntimeError):
    """A round of an exit step could not start: the broker's positions could not be read."""


def not_run(eng: Engine, what: str, positions: Mapping[int, Any]) -> None:
    """The round of the exit step `what` did not run for these positions: a fault of each, and one tick error."""
    if positions:
        exc = RoundNotRun(what)
        for pid in positions:
            failed(eng, what, pid, exc)
        eng.note_tick_error(exc)


def failing(eng: Engine, what: str, pid: int) -> bool:
    """Whether the exit step `what` of position `pid` raised and has not succeeded since."""
    f = eng._exit_stuck.get(pid)
    return f is not None and what in f.steps


def ok(eng: Engine, what: str, pid: int) -> None:
    """The exit step `what` ran for position `pid` without raising."""
    f = eng._exit_stuck.get(pid)
    if f is not None:
        for step in (what, *STEPS.get(what, ())):
            f.steps.pop(step, None)


def pass_done(eng: Engine) -> None:
    """The end of the active book's pass: positions gone, or with every step succeeded, are forgotten. Only here, so a
    fault that moves from one step of a position to another within a pass stays one run with one start."""
    if eng._exit_stuck:
        eng._exit_stuck = {pid: f for pid, f in eng._exit_stuck.items() if _stands(f, pid, eng.open)}


def gone(eng: Engine, live: Container[int]) -> None:
    """After a whole read of the active book (`Engine._reconcile`): a failing position the engine does not track (an orphan
    it could not adopt, one of another engine) that the broker no longer lists is gone. One of another symbol (the kill
    switch closes the whole account) once the account was seen flat."""
    eng._exit_stuck = {pid: f for pid, f in eng._exit_stuck.items()
                       if f.tracked or (pid in live if f.symbol == eng.cfg.symbol else eng._kill_everything)}


def _stands(f: ExitFault, pid: int, open_: Container[int]) -> bool:
    return bool(f.steps) and (not f.tracked or pid in open_)


def _all(eng: Engine) -> dict[int, ExitFault]:
    """Every fault that stands, in every book."""
    return {pid: f for b in eng.books.values() for pid, f in b.__dict__["_exit_stuck"].items()
            if _stands(f, pid, b.__dict__["open"])}


def standing(eng: Engine) -> bool:
    return bool(_all(eng))


def end_block(eng: Engine, due: pd.Timestamp) -> None:
    """The bar closing at `due` was processed: the entry block of the tick errors ends when that whole decision bar had no
    error in it (on the tick clock, as `_error_tick_ts` is, never the host clock) and no exit fault stands."""
    bar_open = due - pd.Timedelta(seconds=tf_seconds(eng.cfg.decision_tf))
    if eng.state.tick_error and not eng._error_awaits_tick and eng._error_tick_ts is not None \
            and eng._error_tick_ts < bar_open and not standing(eng):
        eng.state.tick_error, eng._tick_error_detail, eng._tick_error_since = False, None, None
        eng._write_state()


def restore(eng: Engine, saved: Mapping[int, ExitFault], unread: tuple[str, ...] = ()) -> None:
    """At start (`Engine._load_orders`, after the closes missed while down were taken out): the active book's faults as they
    were saved, and the entry block with them. A step this release does not have can never succeed: dropped. A saved fault that
    cannot be read (`unread`, its ids as saved) becomes one of the open position it names, or of every open position when it
    names none: no step can be known to have succeeded for it, so it ends with the position."""
    for f in saved.values():
        if unknown := sorted(set(f.steps) - set(STEPS)):
            log.warning("restart: exit fault of a step this release does not have dropped: %s", ", ".join(unknown))
            f.steps = {k: v for k, v in f.steps.items() if k in STEPS}
    eng._exit_stuck = {pid: f for pid, f in saved.items() if _stands(f, pid, eng.open)}
    if unread:
        named = {int(k) for k in unread if k.isdecimal()}
        pids = sorted(named & set(eng.open) if len(named) == len(unread) else eng.open)
        log.error("restart: saved exit faults cannot be read (%d); entries blocked until %d open position(s) are gone",
                  len(unread), len(pids))
        for pid in pids:
            failed(eng, "saved exit faults", pid, UnreadableFault())
    if not (faults := list(eng._exit_stuck.values())):
        return
    since, last = min(f.since for f in faults), max(f.last for f in faults)
    log.error("restart: %d position(s) with an exit step that has not succeeded since it raised; entries blocked until it "
              "does", len(faults))
    eng.state.tick_error, eng._error_awaits_tick = True, True
    eng._tick_error_detail = next(iter(faults[0].steps.values()))
    eng._tick_error_since = min(eng._tick_error_since or since, since)
    eng._last_tick_error_at = max(eng._last_tick_error_at or last, last)


def published(eng: Engine) -> dict[str, Any]:
    """`exit_faults` of the engine's state file, for health (`check_engine`): each position with a failing exit step, in
    every book, and since when. No key while there is none, None when it could not be told. Reporting only, never raises."""
    try:
        rows = [{"position": pid, "symbol": f.symbol, "agent": f.agent, "steps": dict(f.steps),
                 "since": f.since.isoformat(), "last": f.last.isoformat()} for pid, f in sorted(_all(eng).items())]
        return {"exit_faults": rows} if rows else {}
    except Exception:       # noqa: BLE001 - reporting only: never stops the state write
        log.exception("exit faults not published")
        return {"exit_faults": None}


def _log_failed(eng: Engine, what: str, pid: int | str, exc: Exception) -> None:
    from goldbot.engine.runner import TICK_ERROR_LOG_S
    now = time.monotonic()
    said = {k: at for k, at in eng.__dict__.get("_exit_errors", {}).items() if now - at < TICK_ERROR_LOG_S}
    if (what, pid) not in said:
        said[(what, pid)] = now
        log.error("%s of position %s raised %s: %s; tried again next pass, the other positions go on", what, pid,
                  type(exc).__name__, exc)
    eng.__dict__["_exit_errors"] = said
