"""One-off re-snapshot of the old-rule feature snapshots that fail the nominal audit (goldbot/research/resnapshot.py,
aux migration 57; quant ruling 2026-12-11). Must run before the next self-retrain run (Sunday 15:00 UTC): once an ok
run is recorded after the first re-snapshot row, the job refuses (ScoredReadBooked).

Dry run (default): reads a COPY of aux.db taken through the SQLite backup API from a `mode=ro` connection (the live
file is never opened for writing), runs the old-rule audit, prints the affected rows by account and read rule and
builds them on the copy, then prints the copy's audit and coverage. `--apply` writes to the live aux.db (after the
deploy that adds migration 57; never during the 00:45-04:05 UTC research window).

  sudo -u goldbot /opt/goldbot/.venv/bin/python /opt/goldbot/scripts/research/resnapshot_old_rule.py \\
      --state-dir /opt/goldbot/state [--apply]
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import tempfile
from pathlib import Path
from urllib.parse import quote

import pandas as pd


def copy_ro(src: Path, dst_dir: Path) -> Path:
    dst = dst_dir / "aux.db"
    with sqlite3.connect(f"file:{quote(str(src))}?mode=ro", uri=True, timeout=30) as s, sqlite3.connect(dst) as d:
        s.backup(d)
    return dst


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--state-dir", default="state")
    ap.add_argument("--data-root", default=None, help="the store root (default: settings data_root)")
    ap.add_argument("--apply", action="store_true", help="write to the live aux.db (default: a dry run on a copy)")
    a = ap.parse_args()
    from goldbot.config import load_settings
    from goldbot.data.store import Store
    from goldbot.db.connection import Database
    from goldbot.ops.accounts import load_accounts
    from goldbot.ops.jobs import gold_symbols
    from goldbot.research import feature_snapshots as fs
    from goldbot.research import resnapshot as rs
    from goldbot.research.snapshot_audit import audit
    accounts = list(load_accounts(logins=False).values())
    broker_of = {acc.account_id: acc.broker for acc in accounts}
    symbol_of = gold_symbols(accounts)
    store = Store(a.data_root or load_settings().data_root)
    work = Path(tempfile.mkdtemp(prefix="resnapshot-"))
    try:
        state = Path(a.state_dir)
        db = Database.open(state, "aux", migrate=False) if a.apply else Database(copy_ro(state / "aux.db", work), "aux")
        rs.guard(db)
        now = pd.Timestamp.now(tz="UTC")
        before = audit(db, store, since=rs.SINCE, symbol_of=symbol_of)
        rep = rs.resnapshot_old_rule(db, store, broker_of=broker_of, symbol_of=symbol_of, as_of=now,
                                     excluded=before["excluded"])
        after = audit(db, store, since=rs.SINCE, symbol_of=symbol_of)
        print(json.dumps({"applied": a.apply, "audit_before": before["counts"], "resnapshot": rep,
                          "audit_after": after["counts"], "coverage": fs.coverage(db, since=rs.SINCE)},
                         indent=1, default=str))
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
