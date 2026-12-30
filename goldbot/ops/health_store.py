"""Small operational tables in state/health_outages.db, the private file (0600, in the nightly backup) that already holds
the bridge outages and the reclaim records. Each table is created by its first write; reading never creates anything."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from goldbot.db.connection import create_private

FILE = "health_outages.db"


@contextmanager
def writing(state_dir: str | Path, *ddl: str) -> Iterator[sqlite3.Connection]:
    """One write transaction, after the `CREATE ... IF NOT EXISTS` statements of `ddl`. Raises sqlite3.Error, OSError."""
    path = Path(state_dir) / FILE
    create_private(path)
    con = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    try:
        con.execute("BEGIN IMMEDIATE")
        try:
            for statement in ddl:
                con.execute(statement)
            yield con
        except BaseException:
            con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")
    finally:
        con.close()


def rows(state_dir: str | Path, table: str, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    """The rows of `sql`, read-only; [] while the file or `table` does not exist. Raises sqlite3.Error."""
    path = Path(state_dir) / FILE
    if not path.exists():
        return []
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    try:
        if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is None:
            return []
        return con.execute(sql, params).fetchall()
    finally:
        con.close()
