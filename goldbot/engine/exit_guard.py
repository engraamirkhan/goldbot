"""One position's failing exit never stops another's (trading-safety H-1, 2026-12-24). Every loop of the engine that
closes a position or moves its stop goes through `each`, or is one try per position (EXITS-PER-POSITION-TRY, 2026-12-26;
`tests/test_exit_loops_per_position.py` refuses a bare one). Exits are never gated: nothing here decides whether a close is sent, only that each one gets its try."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from goldbot.engine.runner import Engine

log = logging.getLogger("goldbot.engine")
T = TypeVar("T")
K = TypeVar("K", int, str)        # a position id, or an order's client id


def each(eng: Engine, what: str, positions: Mapping[K, T], step: Callable[[T], object]) -> bool:
    """`step` for each position on its own: one that raises never stops the others. The first failure of the round is one
    tick error, noted after the last position was tried; each failing position is logged by its id at most every
    TICK_ERROR_LOG_S. The position keeps its state, so the next pass tries it again. True when none raised."""
    failed: Exception | None = None
    for pid, x in list(positions.items()):
        try:
            step(x)
        except Exception as exc:        # noqa: BLE001 - exits: whatever it is, the next position still gets its own
            failed = failed or exc
            _log_failed(eng, what, pid, exc)
    if failed is not None:
        eng.note_tick_error(failed)
    return failed is None


def _log_failed(eng: Engine, what: str, pid: int | str, exc: Exception) -> None:
    from goldbot.engine.runner import TICK_ERROR_LOG_S
    now = time.monotonic()
    said = {k: at for k, at in eng.__dict__.get("_exit_errors", {}).items() if now - at < TICK_ERROR_LOG_S}
    if (what, pid) not in said:
        said[(what, pid)] = now
        log.error("%s of position %s raised %s: %s; tried again next pass, the other positions go on", what, pid,
                  type(exc).__name__, exc)
    eng.__dict__["_exit_errors"] = said
