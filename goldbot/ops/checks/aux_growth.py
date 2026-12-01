"""aux.db growth (BACKLOG 288 (1)): the size of aux.db and the growth of `exploration_feature_vectors`, the one
append-only table in it with no trim (migration 32 triggers refuse UPDATE and DELETE). Since quant F4 (2026-12-01) the
engine's shadow scorer writes its scored vectors there next to the nightly snapshot job's, so it grows for as long as
both run. The `compaction` check covers the Parquet store only and `disk` fails only near a full volume: this line is
the early sign, weeks ahead.

  aux_growth  absent without an aux.db or before the table has a row (a fresh or test host)
              warn  aux.db (with its WAL) above AUX_WARN_BYTES, or more than VECTORS_DAY_WARN vectors recorded in the
                    last 24 h
              ok    the size, the table's rows, the last 24 h and the 7-day mean per day

Budgets (SRE, from the brain read-only on 2026-12-01): aux.db 78 MB on a 48 GB disk with 33 GB free; the vectors are
52 MB of it (6,292 rows, about 8 KB each). The nightly job wrote 354-600 a day; the engine's scorer writes at most one
per distinct (timeframe, decision), measured at <= 365 a day on gold, so the worst case is ~1,000 a day (~8 MB/day,
~3 GB/year). VECTORS_DAY_WARN is twice that; AUX_WARN_BYTES (1 GB, ~115 days at the worst case) keeps the nightly
encrypted backup small and the restore inside its hour, and leaves time for a trim decision (data-engineer + quant:
the vectors back the parity audit and the harm watch's third g-hat source). Re-measure a week after the scorer deploys.

Never FAIL and not in NOTIFY_ON_WARN: weeks of headroom, so it is a dashboard and daily-review line; the `disk` check
fails, and pages, near a full volume. Reads aux.db read-only: a binary search on rowid (inserts carry `now_ns()` and
nothing is ever deleted, so recorded_ns rises with rowid) and a rowid-range count, so the 8 KB JSON bodies are never
scanned. No order path.
"""
from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "aux_growth"
TABLE = "exploration_feature_vectors"
AUX_WARN_BYTES = 1_000_000_000
VECTORS_DAY_WARN = 2_000
DAY_NS = 86_400 * 10**9


def _connect(ctx: HealthContext) -> sqlite3.Connection:
    from goldbot.db.connection import db_path
    return sqlite3.connect(f"file:{db_path(ctx.state_dir, 'aux')}?mode=ro", uri=True, timeout=5)


def vectors_stored(ctx: HealthContext) -> bool:
    """aux.db exists and the table has at least one row."""
    from goldbot.db.connection import db_path
    if not db_path(ctx.state_dir, "aux").exists():
        return False
    try:
        con = _connect(ctx)
        try:
            if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (TABLE,)).fetchone() is None:
                return False
            return con.execute(f"SELECT 1 FROM {TABLE} LIMIT 1").fetchone() is not None
        finally:
            con.close()
    except sqlite3.Error:
        return True                      # unreadable: let the check say so


def rows_since(con: sqlite3.Connection, since_ns: int) -> int:
    """Rows recorded at or after `since_ns`: the first such rowid by binary search, then a rowid-range count."""
    lo, hi = con.execute(f"SELECT MIN(rowid), MAX(rowid) FROM {TABLE}").fetchone()
    if lo is None:
        return 0
    lo, hi = int(lo), int(hi) + 1            # answer in [lo, hi]; hi: none recorded since
    while lo < hi:
        mid = (lo + hi) // 2
        row = con.execute(f"SELECT rowid, recorded_ns FROM {TABLE} WHERE rowid >= ? ORDER BY rowid LIMIT 1",
                          (mid,)).fetchone()
        if row is None or int(row[1]) >= since_ns:
            hi = mid
        else:
            lo = int(row[0]) + 1
    return int(con.execute(f"SELECT COUNT(*) FROM {TABLE} WHERE rowid >= ?", (lo,)).fetchone()[0])


def _size(ctx: HealthContext) -> int:
    from goldbot.db.connection import db_path
    p = db_path(ctx.state_dir, "aux")
    return sum(f.stat().st_size for f in (p, p.with_name(p.name + "-wal")) if f.exists())


@register_check("global", block=BLOCK_TAIL, pos=178, when=vectors_stored)
def check_aux_growth(ctx: HealthContext) -> Check:
    """aux.db size and exploration_feature_vectors rows per day against their budgets (module docstring)."""
    now_ns = int(ctx.now.value)
    try:
        size = _size(ctx)
        con = _connect(ctx)
        try:
            total = int(con.execute(f"SELECT MAX(rowid) FROM {TABLE}").fetchone()[0] or 0)
            day = rows_since(con, now_ns - DAY_NS)
            week = rows_since(con, now_ns - 7 * DAY_NS)
        finally:
            con.close()
    except (sqlite3.Error, OSError) as exc:
        return Check(name=NAME, status="warn", reason=f"can't check: aux.db unreadable ({type(exc).__name__})")
    text = (f"aux.db {size / 1e6:.1f} MB (budget {AUX_WARN_BYTES / 1e9:.1f} GB); {TABLE} {total:,} rows, {day:,} in 24 h "
            f"(budget {VECTORS_DAY_WARN:,}/day), {week / 7:.0f}/day over 7 days")
    if size > AUX_WARN_BYTES or day > VECTORS_DAY_WARN:
        return Check(name=NAME, status="warn", reason=f"{text}: over budget; see RUNBOOK 'aux.db growth' (a trim "
                                                      "needs data-engineer + quant sign-off)")
    return Check(name=NAME, status="ok", reason=text)
