"""What is left of the hot-loaded arm registry (owner directive 2026-11-18, build 3): a report, never a load.

docs/research/ruling-2026-12-15-focus.md section 5 (HOTLOAD-LEARNING-EVIDENCE) and ADR 0125 W3 removed the hot-load:
an engine's arms are the ones its configuration gave it at its start (`exploration.config_for`, where every sending row
is held to EVIDENCE-ONLY-ORDERS), and nothing adds one while it runs. The aux.db table `arm_registry` and core.db
`arm_registry_seen` stay, because migrations are additive; nothing writes them and they hold 0 rows. Rows found at a
start came from outside this code (a restored aux.db, a hand edit, an older release): they are journalled once
(NOT_LOADED) and named in the engine state file, where health WARNs, and no arm loads from them.

Exits never depended on this table and still do not: a position of an arm this engine does not know is closed at the
exits' first look (`exploration.exits`, ORPHAN_EXIT) and retried until it closes. The old hold of that close while the
registry was unread went with the load it waited for."""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from goldbot.base import FrozenRecord
from goldbot.instruments import GOLD

if TYPE_CHECKING:
    from goldbot.db import Database
    from goldbot.engine.runner import Engine

log = logging.getLogger(__name__)

NOT_LOADED = "arm_registry_rows_not_loaded"


class Leftover(FrozenRecord):
    """What a start found in the table: its rows and the arm ids they name, or the error that hid them."""
    rows: int | None
    arms: tuple[str, ...] = ()
    error: str | None = None


def arm_ids(db: Database) -> list[str]:
    """The arm id of every row, any account, in one deferred read (never a migration, never the write lock)."""
    with db.read() as conn:
        return [str(a) for (a,) in conn.execute("SELECT arm_id FROM arm_registry ORDER BY seq").fetchall()]


def report(eng: Engine, db: Database) -> Leftover | None:
    """At a block's start, on gold's book (one report an engine): the rows no arm was loaded from, journalled and
    logged; None when there are none. Never raises: an unreadable table is reported as such and stops nothing (raised
    out of `Exploration.__init__` it would stop the engine's start, and the exits the engine runs)."""
    if eng.cfg.instrument != GOLD:
        return None
    try:
        ids = arm_ids(db)
        found = Leftover(rows=len(ids), arms=tuple(sorted(set(ids))))
    except Exception as exc:                        # noqa: BLE001 - sqlite3, the disk, StateDbError (no WAL): a report only
        found = Leftover(rows=None, error=type(exc).__name__)
    if found.rows == 0:
        return None
    log.error("arm_registry: %s; no arm is loaded from it (HOTLOAD-LEARNING-EVIDENCE)",
              f"{found.rows} rows ({', '.join(found.arms)})" if found.error is None else f"unreadable ({found.error})")
    eng.decisions.append({"ts": time.time(), "agent": None, "action": NOT_LOADED, "rows": found.rows,
                          "arms": list(found.arms), "error": found.error})
    return found


def published(eng: Engine) -> dict[str, Any]:
    """For the engine state file: what the start found (health WARNs on it); nothing when the table was empty."""
    found: Leftover | None = getattr(getattr(getattr(eng, "primary", None), "exploration", None), "registry_leftover",
                                     None)
    return {} if found is None else {"arm_registry_not_loaded": found.model_dump(mode="json")}


__all__ = ["NOT_LOADED", "Leftover", "arm_ids", "published", "report"]
