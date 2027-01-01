"""Whether closed trades are missing from an account's closed-trade record (state/closed_trades*.jsonl), read from what
aux.db shows (finding CLOSED-TRADES-ABSENT). `gates_phase.load_closed_trades` gives the same empty list for a new
account and for a record that is gone, and ADR 0031's design rule is "Fail closed: missing/corrupt evidence ... ->
floors + dq_event", so a reader that decides on the record asks here which of the two it has:

  no_close_yet  no record of any kind shows a close: a new account, a fresh install. Legitimate and silent.
  elsewhere     the record holds nothing, but the exploration or probe ledger shows closes (never in the record, by
                design); or the broker ledger saw a position closed that no record holds, whatever else the record has.
                A reader taking the record for all of the account's trading (the limits controller) lacks evidence.
  lost          a broker-ledger report counted more trades than the record now holds up to that count's time: the
                file was removed, truncated or not restored. Later closes never make up for them.
  unknown       aux.db is absent, has no ledger tables or cannot be read: none of the above can be told.

A record lost before any broker-ledger report counted it cannot be told from `no_close_yet`; a trade that closed before
a count but was recorded after it can stand in for one lost before the next report, and the count never shows that loss.
Read-only (`mode=ro`): aux.db is never created here.
"""
from __future__ import annotations

import json
import sqlite3
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.db.connection import db_path
from goldbot.telegram.entry_text import account_name

if TYPE_CHECKING:
    from goldbot.ops.gates_phase import ClosedTrade

ABSENT = "closed_trades_absent"          # the dq_event check, and the limits job's problem code
LEARNING_TABLES = ("exploration_trades", "cost_probes")
READ_TIMEOUT_S = 5.0                     # how long a read waits on a locked aux.db (an engine start passes less)
_READ_ERRORS = (sqlite3.Error, ValueError, KeyError, TypeError, AttributeError)


class RecordGap(FrozenRecord):
    state: Literal["no_close_yet", "elsewhere", "lost", "unknown"]
    detail: str
    broker: bool = False                 # `elsewhere` because of the broker ledger: a close that no record holds at all

    @property
    def absent(self) -> bool:
        """Evidence is missing, or cannot be shown not to be: everything but `no_close_yet`."""
        return self.state != "no_close_yet"


def _connect(aux: Path, timeout_s: float) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{aux}?mode=ro", uri=True, timeout=timeout_s)


def _has_ledgers(conn: sqlite3.Connection) -> bool:
    tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return {"ledger_reports", *LEARNING_TABLES} <= tables


def _learned(conn: sqlite3.Connection, account_id: str, position_id: int | None = None) -> bool:
    """Whether the exploration or probe ledger holds a close of the account (of one position when given)."""
    where, args = ("", []) if position_id is None else (" AND position_id = ?", [position_id])
    return any(conn.execute(f"SELECT 1 FROM {t} WHERE account_id = ? AND closed = 1{where} LIMIT 1",   # noqa: S608
                            [account_id, *args]).fetchone() for t in LEARNING_TABLES)


def _gap(conn: sqlite3.Connection, rows: Sequence[ClosedTrade], account_id: str) -> RecordGap | None:
    name = account_name(account_id)
    held = {t.position_id: pd.Timestamp(t.exit_utc) for t in rows if t.position_id is not None}
    exits = sorted(held.values())
    unrecorded: set[int] = set()                   # closed at the broker, in no record at that report
    for (body,) in conn.execute("SELECT body FROM ledger_reports WHERE account_id = ? ORDER BY ts_ns", (account_id,)):
        rep = json.loads(body)
        at = pd.Timestamp(rep.get("records_utc") or rep["ts_utc"])
        closed = [(int(d["position_id"]), d["kind"]) for d in rep.get("diffs", []) if d["where"] == "closed"]
        unrecorded |= {p for p, kind in closed if kind == "missing"}
        now, then = bisect_right(exits, at), rep.get("records") or 0
        # a report from before the count shows a record by a closed one that differed from the broker
        if now < then or any(kind != "missing" and p not in held for p, kind in closed):
            return RecordGap(state="lost", detail=f"{name}: closed-trade record lost trades: {now} left up to "
                                                  f"{at:%Y-%m-%d %H:%M} UTC, a broker-ledger report saw "
                                                  f"{then or 'more'} (restore closed_trades_*.jsonl from the backup)")
    if gone := [p for p in sorted(unrecorded - set(held)) if not _learned(conn, account_id, p)]:
        return RecordGap(state="elsewhere", broker=True, detail=f"{name}: {len(gone)} position(s) closed at the broker "
                                                                "are in no record")
    if rows:
        return None
    if _learned(conn, account_id):
        return RecordGap(state="elsewhere", detail=f"{name}: no closed-trade record, but closes in the exploration or "
                                                   "probe ledger")
    return RecordGap(state="no_close_yet", detail=f"{name}: no trade closed yet")


def record_gap(state_dir: str | Path, trades: Iterable[ClosedTrade], account_id: str, *,
               timeout_s: float = READ_TIMEOUT_S) -> RecordGap | None:
    """What is missing of `account_id` in `trades` (the record as far as it could be read: a trade on an unreadable line
    is missing too); None when nothing is known to be."""
    rows, aux, why = [t for t in trades if t.account_id == account_id], db_path(state_dir, "aux"), "absent"
    if aux.exists():
        try:
            conn = _connect(aux, timeout_s)
            try:
                if _has_ledgers(conn):
                    return _gap(conn, rows, account_id)
                why = "without its ledger tables"
            finally:
                conn.close()
        except _READ_ERRORS as exc:
            why = f"unreadable ({type(exc).__name__})"
    return RecordGap(state="unknown", detail=f"{account_name(account_id)}: aux.db {why}: whether closed trades are "
                                             "missing from the record cannot be told")


def _reported(aux: Path) -> list[str] | None:
    """The accounts that have a broker-ledger report; None when there is no aux.db, or none of its tables yet."""
    if not aux.exists():
        return None
    conn = _connect(aux, READ_TIMEOUT_S)
    try:
        if not _has_ledgers(conn):
            return None
        return [str(a) for (a,) in conn.execute("SELECT DISTINCT account_id FROM ledger_reports ORDER BY 1")]
    finally:
        conn.close()


def _every_account(state_dir: str | Path, trades: Iterable[ClosedTrade], *, uncounted: bool = False) -> list[str] | None:
    """What is missing of each account a broker-ledger report names: a lost record, a broker close that no record holds,
    ledger reports that cannot be read. Never an account that only explored or probed (its closes are in another ledger
    by design). `uncounted`: also each account with trades that no report names. None when there is no aux.db, or none
    of its tables yet, to ask."""
    rows = list(trades)
    try:
        ids = _reported(db_path(state_dir, "aux"))
    except sqlite3.Error as exc:
        return [f"aux.db unreadable ({type(exc).__name__}): whether closed trades are missing cannot be told"]
    if ids is None:
        return None
    never = sorted({t.account_id for t in rows} - set(ids)) if uncounted else []
    return [f"{account_name(a)}: trades in the record but no broker-ledger report ever counted them: whether others are "
            "missing cannot be told (the nightly broker_ledger job writes one)" for a in never] + [
            g.detail for a in ids if (g := record_gap(state_dir, rows, a)) is not None
            and (g.state in ("lost", "unknown") or g.broker)]


def lost_note(state_dir: str | Path, trades: Iterable[ClosedTrade]) -> str | None:
    """For a report over every account: what `_every_account` names; None when nothing is, and on a fresh install."""
    return "; ".join(_every_account(state_dir, trades) or []) or None


def record_errors(state_dir: str | Path, trades: Iterable[ClosedTrade], err: str | None) -> list[str]:
    """What a report says of the record it read: `load_closed_trades`' own error and `lost_note`, never one for the
    other (a torn line must not hide that trades are gone)."""
    return [e for e in (err, lost_note(state_dir, trades)) if e]


def evidence_gaps(state_dir: str | Path, trades: Iterable[ClosedTrade], err: str | None) -> list[str]:
    """Why the closed-trade record cannot carry a decision that needs all of it (the phase gates and the stop rule;
    finding GATE-LOST-RECORD): `record_errors`, and the state the reports leave silent, no aux.db (or none of its
    tables) to ask on an install that has traded or recorded a gate, and an account with trades that no broker-ledger
    report ever counted (an aux.db that was lost and made again reads like that; so does an account's first trade until
    the next nightly broker_ledger run). Empty: nothing is known to be missing, which includes a fresh install. Only
    ever a reason to refuse: nothing reads this list as evidence."""
    rows = list(trades)
    gaps = _every_account(state_dir, rows, uncounted=True)
    if gaps is None:
        used = rows or err or (Path(state_dir) / "phase_state.json").exists()
        gaps = ["no broker-ledger record in aux.db: whether closed trades are missing cannot be told"] if used else []
    return [*([err] if err else []), *gaps]


__all__ = ["ABSENT", "RecordGap", "evidence_gaps", "lost_note", "record_errors", "record_gap"]
