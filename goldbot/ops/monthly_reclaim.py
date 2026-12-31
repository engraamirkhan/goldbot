"""A month without a broker box in the monthly review (docs/finance/ruling-2026-12-31-reclaimed-accounts.md, finding
MONTHLY-RECLAIMED-ACCOUNTS).

An account whose MT5 box the provider took has no balance reads, so its month can never read reconciled. A standing flag
for it every month would hide a new one. `judge` reads such a month as "box gone" (`BoxGone` on the tie-out: no
flag, status still `no_data`), only when every condition of the ruling's section 2 holds; the first that fails is named
in the reasons and the account flags as before. The month of the reclaim itself stays unreconciled.

The reclaim record's time is when an operator wrote it, after the loss: it decides whether the month counts, and is never
shown as the time of the loss. Reads only.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterable, Mapping
from pathlib import Path

import pandas as pd

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.db.connection import Database
from goldbot.execution.broker import DEFINITE_REJECT_RETCODES
from goldbot.ops import ledger
from goldbot.ops.reclaim import Reclaim, marked

log = logging.getLogger("goldbot.monthly_review")

UNREADABLE = "the reclaim record cannot be read"
STILL_STANDING = "reclaim record still standing: clear it"
SETTLED = frozenset({"filled", "rejected", "unfilled"})      # engine/store.py SentOrder.status; any other is unsure
REMINDER_MONTHS = (3, 6, 9, 12)


class BoxGone(FrozenRecord):
    marked_utc: UtcTimestamp                       # when an operator recorded the loss, not when it happened
    last_read_utc: UtcTimestamp                    # the newest balance snapshot of any date
    last_balance: float                            # never in the public issue
    currency: str


class OpenRow(FrozenRecord):
    """An exploration, control or probe position without a recorded exit, or a send nobody ever confirmed or refused."""
    account_id: str
    sent_utc: UtcTimestamp


def read_records(state_dir: str | Path) -> dict[str, Reclaim] | None:
    """The reclaim record by account; None when it cannot be read (it then excuses no account)."""
    try:
        return marked(state_dir)
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        log.warning("monthly review: %s (%s)", UNREADABLE, type(exc).__name__)
        return None


def _unsettled(position_id: int | None, exit_utc: pd.Timestamp | None, retcode: int | None,
               resolution: str | None) -> bool:
    """The broker may hold this trade: a position without an exit, or a send without a fill, a definite reject or a
    look-up's answer (the box was lost while it was on its way)."""
    if exit_utc is not None:
        return False
    return position_id is not None or (resolution is None and retcode not in DEFINITE_REJECT_RETCODES)


def read_open_rows(state_dir: str | Path) -> list[OpenRow] | None:
    """Every learning position without an exit; None when they cannot be read (never "none open")."""
    from goldbot.engine import cost_probe
    from goldbot.telegram import labs
    try:
        with labs.aux(Path(state_dir)) as conn:
            arms = labs.trades(conn) if conn is not None else []
        out = [OpenRow(account_id=t.account_id, sent_utc=t.sent_utc) for t in arms
               if _unsettled(t.position_id, t.exit_utc, t.retcode, t.resolution)]
        return out + [OpenRow(account_id=p.account_id, sent_utc=p.sent_utc)
                      for p in cost_probe.probes(state_dir, migrate=False)
                      if _unsettled(p.position_id, p.exit_utc, p.retcode, p.resolution)]
    except Exception as exc:                       # noqa: BLE001 - reporting only: named by the caller, never zero
        log.warning("monthly review: open trade rows unreadable (%s)", type(exc).__name__)
        return None


def _orders_problem(state_dir: Path, account_id: str) -> str | None:
    """The gold book's orders file, as the ruling reads it. A symbol book's stale open trade is condition 8's note."""
    try:
        d = json.loads((state_dir / f"orders_{account_id}.json").read_text(encoding="utf-8"))
        busy = [k for k in ("open", "closing", "records_lost") if len(d[k])]
        unsure = sum(v["status"] not in SETTLED for v in d["sent"].values())
    except FileNotFoundError:
        return "the engine's orders file is missing"
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return "the engine's orders file cannot be read"
    if busy:
        return f"the engine's orders file still holds a trade ({', '.join(busy)})"
    return "an order in the engine's orders file was never confirmed or refused" if unsure else None


def _first_failure(*, mode: str | None, record: Reclaim | None, records_ok: bool, last: ledger.BalanceSnapshot | None,
                   start: pd.Timestamp, ledger_days: int, events: Iterable[pd.Timestamp], state_dir: Path,
                   account_id: str, open_rows: list[OpenRow] | None, sources_ok: bool) -> str | None:
    """The first condition of the ruling's section 2 that does not hold, in words; None when all nine do."""
    if mode != "demo":
        return "not known to be a demo account"
    if not records_ok:
        return UNREADABLE
    if record is None:
        return "no broker box is recorded as gone"
    if record.marked > start:
        return "the broker box was recorded as gone only after the month began"
    if last is None:
        return "no balance was ever read"
    if last.ts_utc >= start or last.ts_utc >= record.marked:
        return "a balance was read after the broker box was recorded as gone"
    if ledger_days:
        return "a daily ledger report is dated in the month"
    if last.margin != 0 or last.equity != last.balance:
        return "a position was open at the last balance read"
    if any(t > last.ts_utc for t in events):
        return "a close or balance deal is recorded after the last balance read"
    if problem := _orders_problem(state_dir, account_id):
        return problem
    if open_rows is not None and any(r.account_id == account_id and r.sent_utc > last.ts_utc for r in open_rows):
        return "a trade sent after the last balance read has no exit or no answer"
    if open_rows is None or not sources_ok:
        return "the trade records cannot all be read"
    return None


def judge(*, state_dir: str | Path, account_id: str, mode: str | None, records: Mapping[str, Reclaim] | None,
          snaps: list[ledger.BalanceSnapshot], start: pd.Timestamp, ledger_days: int, events: Iterable[pd.Timestamp],
          open_rows: list[OpenRow] | None, sources_ok: bool) -> tuple[BoxGone | None, str | None, list[str]]:
    """(box gone, the first failed condition, notes) for a month with nothing to tie out."""
    record = records.get(account_id) if records is not None else None
    last = max(snaps, key=lambda s: s.ts_utc) if snaps else None
    why = _first_failure(mode=mode, record=record, records_ok=records is not None, last=last, start=start,
                         ledger_days=ledger_days, events=events, state_dir=Path(state_dir), account_id=account_id,
                         open_rows=open_rows, sources_ok=sources_ok)
    if why is not None or record is None or last is None:
        return None, why, []
    old = sum(r.account_id == account_id for r in open_rows or [])
    notes = [f"{old} older trade{'s' if old != 1 else ''} without a recorded exit; the account was flat at the last "
             "balance read"] if old else []
    return BoxGone(marked_utc=record.marked, last_read_utc=last.ts_utc, last_balance=last.balance,
                   currency=last.currency), None, notes


def event_times(db: Database, account_id: str, exits: Iterable[pd.Timestamp]) -> list[pd.Timestamp]:
    """Every close and every balance deal (credit included) of the account."""
    return [*exits, *(d.ts_utc for d in ledger.balance_deals(db, account_id))]


def gone_text(b: BoxGone) -> str:
    return (f"not tied out: broker box gone (recorded {b.marked_utc:%Y-%m-%d}), last balance read "
            f"{b.last_read_utc:%Y-%m-%d}, not verified since")


def reminder(month: str, gone: Mapping[str, BoxGone]) -> str | None:
    """The quarter-end flag for every "box gone" account together (`gone`: by shown name)."""
    if not gone or int(month[5:7]) not in REMINDER_MONTHS:
        return None
    since = min(b.last_read_utc for b in gone.values())
    return f"last balance not verified since {since:%Y-%m-%d}: {', '.join(sorted(gone))}; rebuild, verify or retire them"


__all__ = ["REMINDER_MONTHS", "STILL_STANDING", "UNREADABLE", "BoxGone", "OpenRow", "event_times", "gone_text", "judge",
           "read_open_rows", "read_records", "reminder"]
