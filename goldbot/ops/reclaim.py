"""P9-RECLAIM-EXPECTED: the operator's record that an MT5 box was reclaimed by the provider (RUNBOOK 0.3f).

The owner declined the paid plan (2026-12-15), so the paid MT5 boxes may be reclaimed at any time. Health must then
read the account as `reclaimed:<account>`, not as a FAIL that pages every few minutes (goldbot/ops/checks/reclaim.py).

Why a marker and not detection: the brain holds no provider credentials (by design: a key that can list instances can
usually stop them too), and an unreachable bridge alone is a crash as often as a reclaim. The provider's state is read
read-only from the operator machine (RUNBOOK 0.3f "Detection"); this record carries the conclusion to the brain, and
health requires it AND the bridge not answering, so a marker on a box that answers can never hide it.

The record is one row per account in state/health_outages.db (`host_reclaim`; beside bridge:<account>'s outage record,
created 0600). It holds only fixed words: the account id (one accounts.yaml lists), a cause from CAUSES and,
optionally, the box's short alias (the `goldbot-drift-<name>` name, never an address), so nothing identifying can be
written through it. Nothing here touches an order, a stop, the RiskGate or a unit.

CLI, as the service user on the brain (in /opt/goldbot):
  python -m goldbot.ops.reclaim mark <account> --cause provider-terminated [--box <name>]
  python -m goldbot.ops.reclaim show
  python -m goldbot.ops.reclaim clear <account>        # once the rebuilt bridge answers and its engine is re-enabled
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from pathlib import Path
from typing import Literal, get_args

import pandas as pd

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.db.connection import create_private

RECLAIM_FILE = "health_outages.db"          # the bridge outage record's file (goldbot/ops/checks/bridge.py)
Cause = Literal["provider-terminated", "provider-stopped", "provider-reclaimed"]
CAUSES: tuple[str, ...] = get_args(Cause)
BOX_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")   # checkout_drift.DRIFT_ALIAS's name part
_DDL = ("CREATE TABLE IF NOT EXISTS host_reclaim (account TEXT PRIMARY KEY, cause TEXT NOT NULL, box TEXT, "
        "marked_ns INTEGER NOT NULL)")


class Reclaim(FrozenRecord):
    account: str
    cause: Cause
    box: str | None = None
    marked: UtcTimestamp


def _check(cause: str, box: str | None) -> None:
    if cause not in CAUSES:
        raise ValueError(f"cause must be one of {', '.join(CAUSES)}")
    if box is not None and not BOX_RE.match(box):
        raise ValueError("box must be the short alias name (lowercase letters, digits, '-'; at most 32), never an "
                         "address")


def _rw(state_dir: Path) -> sqlite3.Connection:
    path = Path(state_dir) / RECLAIM_FILE
    create_private(path)
    con = sqlite3.connect(path, timeout=5.0)
    con.execute(_DDL)
    return con


def mark(state_dir: str | Path, account: str, cause: str, *, box: str | None = None,
         now: pd.Timestamp | None = None) -> Reclaim:
    """Record (or replace) the account's reclaim. Raises ValueError on a cause or box outside the fixed forms."""
    _check(cause, box)
    at = pd.Timestamp.now("UTC") if now is None else pd.Timestamp(now).tz_convert("UTC")
    con = _rw(Path(state_dir))
    try:
        with con:
            con.execute("INSERT OR REPLACE INTO host_reclaim (account, cause, box, marked_ns) VALUES (?, ?, ?, ?)",
                        (account, cause, box, int(at.value)))
    finally:
        con.close()
    return Reclaim(account=account, cause=cause, box=box, marked=at)   # type: ignore[arg-type]


def clear(state_dir: str | Path, account: str) -> bool:
    """Remove the account's reclaim; True when there was one."""
    if not (Path(state_dir) / RECLAIM_FILE).exists():
        return False
    con = _rw(Path(state_dir))
    try:
        with con:
            return con.execute("DELETE FROM host_reclaim WHERE account = ?", (account,)).rowcount > 0
    finally:
        con.close()


def marked(state_dir: str | Path) -> dict[str, Reclaim]:
    """Every recorded reclaim, read-only (the file is never created here). Raises sqlite3.Error on a torn file."""
    path = Path(state_dir) / RECLAIM_FILE
    if not path.exists():
        return {}
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    try:
        if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'host_reclaim'").fetchone() is None:
            return {}
        rows = con.execute("SELECT account, cause, box, marked_ns FROM host_reclaim ORDER BY account").fetchall()
    finally:
        con.close()
    out: dict[str, Reclaim] = {}
    for account, cause, box, ns in rows:
        if cause in CAUSES and (box is None or BOX_RE.match(str(box))):
            out[str(account)] = Reclaim(account=str(account), cause=cause, box=box,
                                        marked=pd.Timestamp(int(ns), unit="ns", tz="UTC"))
    return out


def _listed() -> set[str]:
    from goldbot.ops import accounts
    return set(accounts.load_accounts(logins=False))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m goldbot.ops.reclaim")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("mark", help="record a provider reclaim of the account's MT5 box")
    m.add_argument("account")
    m.add_argument("--cause", required=True, choices=CAUSES)
    m.add_argument("--box", help="the box's short alias name (goldbot-drift-<name>), never an address")
    c = sub.add_parser("clear", help="remove the record once the rebuilt bridge answers")
    c.add_argument("account")
    s = sub.add_parser("show")
    for p in (m, c, s):
        p.add_argument("--state-dir", default="state")
    a = ap.parse_args(argv)
    if a.cmd == "mark":
        if a.account not in _listed():
            print(f"refused: {a.account} is not an account in config/accounts.yaml", file=sys.stderr)
            return 2
        try:
            r = mark(a.state_dir, a.account, a.cause, box=a.box)
        except ValueError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
        print(f"marked {r.account} reclaimed ({r.cause}{f', box {r.box}' if r.box else ''}); health reads "
              f"reclaimed:{r.account} while its bridge does not answer")
        return 0
    if a.cmd == "clear":
        print(f"cleared {a.account}" if clear(a.state_dir, a.account) else f"no reclaim recorded for {a.account}")
        return 0
    rows = marked(a.state_dir)
    for r in rows.values():
        print(f"{r.account}: {r.cause}, box {r.box or '-'}, marked {r.marked:%Y-%m-%d %H:%M} UTC")
    if not rows:
        print("no reclaim recorded")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
