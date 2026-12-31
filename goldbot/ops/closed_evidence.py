"""Why the closed-trade record (state/closed_trades*.jsonl) holds nothing of an account, read from what other records
show (finding CLOSED-TRADES-ABSENT). `gates_phase.load_closed_trades` gives the same empty list for a new account and
for a record that is gone, and ADR 0031's design rule is "Fail closed: missing/corrupt evidence ... -> floors +
dq_event", so a reader that decides on the record asks here which of the two it has:

  no_close_yet  no record of any kind shows a close: a new account, a fresh install. Legitimate and silent.
  elsewhere     the record has nothing, but aux.db shows closes: exploration trades and cost probes (never in the
                record, by design), or a position the broker ledger saw closed that no record holds. The record is not
                damaged; a reader taking it for all of the account's trading (the limits controller) has no evidence.
  lost          a broker-ledger report once counted more closed-trade records than there are now: the file was
                removed, truncated or not restored. Still true once the next close starts a new file.
  unknown       aux.db cannot be read, so none of the above can be told.

A record that was lost before any broker-ledger report counted it cannot be told from `no_close_yet`. Read-only
(`mode=ro`): aux.db is never created here.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from goldbot.base import FrozenRecord
from goldbot.db.connection import db_path
from goldbot.telegram.entry_text import account_name

if TYPE_CHECKING:
    from goldbot.ops.gates_phase import ClosedTrade

ABSENT = "closed_trades_absent"          # the dq_event check, and the limits job's problem code
LEARNING_TABLES = ("exploration_trades", "cost_probes")


class RecordGap(FrozenRecord):
    state: Literal["no_close_yet", "elsewhere", "lost", "unknown"]
    detail: str

    @property
    def absent(self) -> bool:
        """Evidence is missing, or cannot be shown not to be: everything but `no_close_yet`."""
        return self.state != "no_close_yet"


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _reports(conn: sqlite3.Connection, account_id: str) -> tuple[int, bool]:
    """(the most closed-trade records a broker-ledger report of the account saw, whether one saw a close that no record
    held). A report from before the count (`LedgerReport.records`) shows a record only by a closed one that differed."""
    most, missing = 0, False
    for (body,) in conn.execute("SELECT body FROM ledger_reports WHERE account_id = ?", (account_id,)):
        rep = json.loads(body)
        closed = [d["kind"] for d in rep.get("diffs", []) if d["where"] == "closed"]
        most = max(most, rep.get("records") or 0, sum(k != "missing" for k in closed))
        missing = missing or "missing" in closed
    return most, missing


def record_gap(state_dir: str | Path, trades: Iterable[ClosedTrade], account_id: str) -> RecordGap | None:
    """What is missing of `account_id` in `trades` (a record read without an error); None when nothing is known to be."""
    rows = [t for t in trades if t.account_id == account_id]
    name, aux = account_name(account_id), db_path(state_dir, "aux")
    most, elsewhere = 0, False
    if aux.exists():
        try:
            conn = sqlite3.connect(f"file:{aux}?mode=ro", uri=True, timeout=5)
            try:
                tables = _tables(conn)
                if "ledger_reports" in tables:
                    most, elsewhere = _reports(conn, account_id)
                elsewhere = elsewhere or any(
                    conn.execute(f"SELECT 1 FROM {t} WHERE account_id = ? AND closed = 1 LIMIT 1",   # noqa: S608
                                 (account_id,)).fetchone() for t in LEARNING_TABLES if t in tables)
            finally:
                conn.close()
        except (sqlite3.Error, ValueError, KeyError, TypeError, AttributeError) as exc:
            return RecordGap(state="unknown", detail=f"{name}: aux.db unreadable ({type(exc).__name__}): whether closed "
                                                     "trades are missing from the record cannot be told")
    if len(rows) < most:
        return RecordGap(state="lost", detail=f"{name}: closed-trade record lost: {len(rows)} trades, a broker-ledger "
                                              f"report counted {most} (restore closed_trades_*.jsonl from the backup)")
    if rows:
        return None
    if elsewhere:
        return RecordGap(state="elsewhere", detail=f"{name}: no closed-trade record, but closes in the exploration, "
                                                   "probe or broker ledger")
    return RecordGap(state="no_close_yet", detail=f"{name}: no trade closed yet")


def lost_note(state_dir: str | Path, trades: Iterable[ClosedTrade]) -> str | None:
    """For a report over every account: the accounts whose record is lost, None when none is. An unreadable aux.db is
    left to the readers and checks that own it."""
    aux, rows = db_path(state_dir, "aux"), list(trades)
    if not aux.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{aux}?mode=ro", uri=True, timeout=5)
        try:
            ids = [str(a) for (a,) in conn.execute("SELECT DISTINCT account_id FROM ledger_reports ORDER BY 1")]
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    gaps = [g for a in ids if (g := record_gap(state_dir, rows, a)) is not None and g.state == "lost"]
    return "; ".join(g.detail for g in gaps) or None


__all__ = ["ABSENT", "RecordGap", "lost_note", "record_gap"]
