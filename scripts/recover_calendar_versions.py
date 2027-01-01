"""Recover the calendar versions `calendar_events` overwrote, from the brain's own daily backups (finding
CALENDAR-LAST-COPY-WINS). Dry run by default.

Run on the brain as the service user, from the repo, before the first backup prune (RUNBOOK 0.6):

  cd /opt/goldbot
  sudo -u goldbot .venv/bin/python scripts/recover_calendar_versions.py             # what it would add; writes nothing
  sudo -u goldbot .venv/bin/python scripts/recover_calendar_versions.py --apply     # add it

It restores ONLY data/calendar_events of each snapshot, one at a time, into a private scratch folder that it removes,
and adds the versions it finds to `calendar_event_versions` (goldbot/data/calendar_versions.py). Repeating it adds
nothing. It never writes `calendar_events`. On the backup repository it runs only `restic snapshots` and
`restic restore`, without a lock: nothing is written, forgotten or pruned there. Do not run it while the monthly
retention prunes. A snapshot that cannot be read is named and the exit code is 1; what the others held is kept, and the
next run fills the gap.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from goldbot.data import calendar_versions as cv  # noqa: E402
from goldbot.data.store import Store  # noqa: E402
from goldbot.ops import backup as bk  # noqa: E402

CURRENT = "calendar_events"
RESTORE_TIMEOUT_S = 600.0


def snapshots(restic: bk.Restic) -> list[dict[str, Any]]:
    """This brain's snapshots, oldest first: id, short_id, time and the staged folder each holds."""
    out = restic.run(["snapshots", "--json", "--host", restic.host, "--tag", bk.TAG])
    return sorted(json.loads(out or "[]") or [], key=lambda s: pd.Timestamp(s["time"]))


def copies_of(restic: bk.Restic, snap: dict[str, Any], work_dir: Path) -> pd.DataFrame:
    """The calendar rows one snapshot holds (empty before the calendar was archived); its scratch folder is removed."""
    stage = str(snap["paths"][0])
    with tempfile.TemporaryDirectory(prefix="calendar-", dir=work_dir) as tmp:
        restic.run(["restore", str(snap["id"]), "--target", tmp, "--include", f"{stage}/data/{CURRENT}"],
                   timeout_s=RESTORE_TIMEOUT_S)
        return cv.copies_in(Path(tmp) / stage.lstrip("/") / "data" / CURRENT)


def recover(restic: bk.Restic, data_root: Path, work_dir: Path, *, apply: bool) -> int:
    if apply and os.stat(data_root).st_uid != os.geteuid():
        print(f"refused: {data_root} belongs to another user; run as the service user, or its files become unreadable "
              "to the services")
        return 1
    snaps = snapshots(restic)
    span = f", {snaps[0]['time'][:10]} to {snaps[-1]['time'][:10]}" if snaps else ""
    print(f"{len(snaps)} snapshots{span}", flush=True)
    bk.private_dir(work_dir)
    found, bad = [cv.copies_in(data_root / CURRENT)], []          # the current rows end what the last snapshot held
    for n, s in enumerate(snaps, 1):
        try:
            found.append(copies_of(restic, s, work_dir))
        except (bk.BackupError, OSError, ValueError, KeyError) as exc:
            bad.append(str(s.get("short_id") or s["id"]))
            print(f"snapshot {bad[-1]} ({s['time'][:10]}) not read: {type(exc).__name__}: {exc}", flush=True)
        if n % 10 == 0:
            print(f"  {n}/{len(snaps)} read", flush=True)
    copies, store = cv.date_copies(found), Store(data_root)
    add = cv.pending(store, copies)
    later = add["event_id"].duplicated().sum()
    print(f"{sum(not f.empty for f in found[1:])} snapshots hold the calendar; {copies['received_utc'].nunique()} fetches, "
          f"{copies['event_id'].nunique()} events")
    print(f"{cv.rerun_rows(found)} rows dated differently per row than per slot (over a minute; above 0: a slot was run "
          "again with new values, and each is dated by its own file)")
    print(f"{len(add)} versions to add: {add['event_id'].nunique()} events, {later} later versions of one of them")
    if apply:
        print(f"added {cv.record(store, copies)}")
        print(f"{len(cv.held_before_release(store))} events now have the copy held before their release")
    else:
        print("dry run: nothing written (--apply writes)")
    if bad:
        print(f"{len(bad)} snapshots not read: run it again")
    return 1 if bad else 0


def main(argv: list[str] | None = None, *, get_secret: Callable[[str], str | None] | None = None,
         runner: bk.Runner = subprocess.run, data_root: Path | None = None, work_dir: Path | None = None,
         host: str | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--apply", action="store_true", help="add the versions (default: dry run)")
    args = ap.parse_args(argv)
    from goldbot.config import load_settings
    settings = load_settings()
    if get_secret is None:
        from goldbot.ops.accounts import get_secret as _gs
        get_secret = _gs
    try:
        restic = bk.Restic.from_secrets(get_secret, host=host or settings.backup.host, runner=runner)
        return recover(restic, data_root or Path(settings.data_root),
                       work_dir or Path(settings.backup.work_dir).expanduser(), apply=args.apply)
    except (bk.BackupError, OSError, ValueError, KeyError) as exc:
        print(f"error: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
