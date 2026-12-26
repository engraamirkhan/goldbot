"""Weekly Dukascopy XAUUSD 1m pull on an always-on host, straight into the brain's bar inbox (ADR 0048 storage,
ADR 0118: the brain runs it because goldbot-ops does not exist).

Root cause it fixes (2026-12-02): the weekly refresh was `scripts/local_bars.sh weekly` run by hand on the owner's Mac
(the launchd job ADR 0048 called "the next step" was never built). The last run was 2026-11-07 (bars to 11-06); the
Mac jobs were retired 2026-11-23 and no host took the pull over, so the brain's Saturday load had nothing new to load.

What it does, per year due (`years_due`: this UTC year, and last year in January's first week):

1. builds the year with the existing builder, scripts/dukascopy_year.py, with the inbox file as --existing (complete
   months kept bar for bar, open months downloaded again, never shrinking a day), archive only (--no-node-fallback:
   no npx code on the brain), a polite --pause before every request, and its HTTP 429/503 backoff;
2. checks day coverage (scripts/check_coverage.py; gap days are reported, not fatal: the loader records them);
3. delivers the file into <data_root>/_inbox/bars: refused if it has fewer bars or ends earlier than the inbox copy;
   copied to `.<name>.part`, fsynced, sha256 verified, then renamed (the loader's glob never sees a half file); a
   `<name>.sha256` sidecar and one MANIFEST.jsonl line (when, sha256, previous sha256, rows, first/last bar) record
   the delivery. An unchanged file is skipped (idempotent: a re-run delivers nothing and writes no line);
4. `--mirror DIR` (repeatable) delivers the same file into DIR the same way. On the brain that is
   research.discovery.bars_path, /opt/goldbot/data/_raw/bars: the old data-v1 download folder, which discovery and
   the cost-of-record refresh read and which froze at 2026-10-18 when the inbox took over (2026-12-02).

The brain's Saturday retrain (06:00 UTC, goldbot.data.release.sync_release) loads the inbox, runs the quality checks on
the new minutes (bars_quarantine, dq_events) and resamples. This script never touches the store or a service.

  python scripts/dukascopy_pull.py --data-root /opt/goldbot/data [--years 2026] [--pause 1.0] [--scripts-dir DIR]

Exit 0 when every due year was delivered or unchanged (or not ready in January's first week), 1 when a build failed
or timed out, a delivery was refused (the inbox keeps its file) or the builder left a MISSING month out (exit 2: what it
built is still delivered when it passes the shrink check), 2 on bad arguments. Runs as the unit goldbot-dukascopy-pull.service (timer: Saturday 04:20 UTC).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import http.client
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NamedTuple

import pandas as pd

INBOX = Path("_inbox") / "bars"
WORK = Path("_work") / "dukascopy_pull"
PROBE_FILE = WORK / "last_probe.json"      # {"asked_utc", "refused": "" or why}: the last run's probe
MANIFEST = "MANIFEST.jsonl"
PREFIX = "xauusd_1m_dukascopy_"
DEFAULT_PAUSE_S = 1.0          # one archive request a second at most (about 60 requests for an open month a side)
DEFAULT_TIMEOUT_S = 90.0      # per request: the datafeed throttles the brain by answering slowly (2026-12-02: 32-134 s)
# per year: January builds two years, and both with their coverage checks end inside the unit's TimeoutStartSec (3 h)
BUILD_TIMEOUT_S = 80 * 60
COVERAGE_TIMEOUT_S = 5 * 60
# Probe before building (ADR 0118 amendment 2026-12-09): the datafeed answered the brain and the Mac with an instant HTTP
# 429 and a pointer to the requester-pays bucket. The builder's per-request backoff would spend the unit's 3 h on a
# refused host and end build_failed; one asked file, one wait, and the run says `throttled` instead.
PROBE_DATAFEED = "https://datafeed.dukascopy.com/datafeed/XAUUSD"
PROBE_RETRY_WAIT_S = 60.0
PROBE_MAX_BYTES = 1 << 20
REFUSED_CODES = frozenset({403, 429, 503})
THROTTLED_DETAIL = ("the free datafeed refuses this host; nothing built, the inbox and mirrors keep their files "
                    "(ADR 0118 amendment 2026-12-09: requester-pays bucket or a new free route)")


class Refused(Exception):
    """The built file would shrink the inbox copy; nothing was delivered."""


class Delivery(NamedTuple):
    year: int
    action: str                 # delivered | unchanged | refused | build_failed | not_ready | throttled
    sha256: str | None = None
    previous_sha256: str | None = None
    rows: int = 0
    last_bar_utc: str | None = None
    detail: str = ""
    mirrored: list[str] = []      # mirror folders (--mirror) this run brought up to date
    incomplete: bool = False      # the builder exited 2 (a MISSING month left out): delivered, but the run fails


def run_failed(res: Delivery) -> bool:
    """Whether this year makes the run exit 1 (the unit fails visibly)."""
    return res.action in ("build_failed", "refused", "throttled") or res.incomplete


def _early_january(now: pd.Timestamp) -> bool:
    return now.month == 1 and now.day <= 7


def years_due(today: dt.date) -> list[int]:
    """This UTC year; last year too in January's first week (its December closes after the new year starts)."""
    return [today.year - 1, today.year] if today.month == 1 and today.day <= 7 else [today.year]


def file_name(year: int) -> str:
    return f"{PREFIX}{year}.parquet"


def probe_url(today: dt.date) -> str:
    """The BID file of the newest Wednesday at least 2 days before `today` (closed and published; Dukascopy's month in
    the path is zero-based)."""
    day = today - dt.timedelta(days=2)
    day -= dt.timedelta(days=(day.weekday() - 2) % 7)
    return f"{PROBE_DATAFEED}/{day.year:04d}/{day.month - 1:02d}/{day.day:02d}/BID_candles_min_1.bi5"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None     # a redirect surfaces as an HTTPError: the probe never follows the datafeed elsewhere


def _probe_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "goldbot-data/1"})
    opener = urllib.request.build_opener(_NoRedirect())
    with opener.open(req, timeout=DEFAULT_TIMEOUT_S) as r:
        return bytes(r.read(PROBE_MAX_BYTES))


def probe_datafeed(today: dt.date, *, get: Callable[[str], bytes] = _probe_get,
                   sleep: Callable[[float], None] = time.sleep) -> str:
    """"" when the datafeed serves this host, else why not ("HTTP 429 ...", "TimeoutError ..."). A refusal (403/429/
    503), a redirect (never followed: the build would sit in its 3 h backoff), a network error or timeout (the
    datafeed throttles by answering slowly) or a broken answer is asked once more after PROBE_RETRY_WAIT_S; any other
    HTTP status (404: a closure day) means the host serves."""
    url = probe_url(today)
    why = ""
    for attempt in range(2):
        try:
            get(url)
            return ""
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                where = exc.headers.get("Location", "?") if exc.headers is not None else "?"
                why = f"HTTP {exc.code} {exc.reason}, redirected to {where} for {url}"
            elif exc.code in REFUSED_CODES:
                why = f"HTTP {exc.code} {exc.reason} for {url}"
            else:
                return ""
        except (OSError, http.client.HTTPException) as exc:
            why = f"{type(exc).__name__}: {exc} for {url}"
        if attempt == 0:
            sleep(PROBE_RETRY_WAIT_S)
    return why


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _span(path: Path) -> tuple[int, pd.Timestamp | None, pd.Timestamp | None]:
    ts = pd.to_datetime(pd.read_parquet(path, columns=["ts_utc"])["ts_utc"], utc=True)
    return len(ts), (ts.min() if len(ts) else None), (ts.max() if len(ts) else None)


def _fsync_dir(d: Path) -> None:
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_text_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.part")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def deliver(built: Path, inbox: Path, name: str, *, now: pd.Timestamp) -> Delivery:
    """Install `built` as inbox/`name` (module docstring, step 3). Raises Refused when it would shrink the inbox copy."""
    year = int(name.removeprefix(PREFIX).removesuffix(".parquet"))
    inbox.mkdir(parents=True, exist_ok=True)
    dest = inbox / name
    new_sha = sha256_of(built)
    rows, first, last = _span(built)
    prev_sha = sha256_of(dest) if dest.exists() else None
    if prev_sha == new_sha:
        return Delivery(year, "unchanged", new_sha, prev_sha, rows, last.isoformat() if last is not None else None)
    if dest.exists():
        old_rows, _old_first, old_last = _span(dest)
        if rows < old_rows:
            raise Refused(f"{name}: the build has fewer bars ({rows:,}) than the inbox copy ({old_rows:,})")
        if old_last is not None and (last is None or last < old_last):
            raise Refused(f"{name}: the build ends earlier ({last}) than the inbox copy ({old_last})")
    part = inbox / f".{name}.part"
    with open(built, "rb") as src, open(part, "wb") as dst:
        for chunk in iter(lambda: src.read(1 << 20), b""):
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
    if sha256_of(part) != new_sha:
        part.unlink(missing_ok=True)
        raise OSError(f"{name}: the copied file's sha256 differs from the build's; nothing delivered")
    os.chmod(part, 0o640)
    os.replace(part, dest)
    _fsync_dir(inbox)
    _write_text_atomic(inbox / f"{name}.sha256", f"{new_sha}  {name}\n")
    last_iso = last.isoformat() if last is not None else None
    row = {"delivered_utc": now.isoformat(), "name": name, "sha256": new_sha, "previous_sha256": prev_sha,
           "rows": rows, "first_bar_utc": first.isoformat() if first is not None else None,
           "last_bar_utc": last_iso, "source": "dukascopy",
           "host": os.uname().nodename}
    with open(inbox / MANIFEST, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return Delivery(year, "delivered", new_sha, prev_sha, rows, last_iso)


def build_command(scripts_dir: Path, year: int, *, existing: Path, out: Path, report: Path, tmp: Path,
                  pause: float, timeout: float = DEFAULT_TIMEOUT_S) -> list[str]:
    return [sys.executable, str(scripts_dir / "dukascopy_year.py"), str(year), "--existing", str(existing),
            "--out", str(out), "--report", str(report), "--tmp", str(tmp), "--pause", str(pause),
            "--timeout", str(timeout), "--no-node-fallback"]


BUILD_TIMED_OUT = -1


def _build(cmd: list[str]) -> int:
    try:
        return subprocess.run(cmd, timeout=BUILD_TIMEOUT_S, check=False).returncode
    except subprocess.TimeoutExpired:
        return BUILD_TIMED_OUT


def _coverage(scripts_dir: Path, path: Path, report: Path) -> int:
    cmd = [sys.executable, str(scripts_dir / "check_coverage.py"), str(path), "--report", str(report)]
    try:
        return subprocess.run(cmd, timeout=COVERAGE_TIMEOUT_S, check=False).returncode
    except subprocess.TimeoutExpired:
        return BUILD_TIMED_OUT


def run_year(year: int, *, data_root: Path, scripts_dir: Path, pause: float, now: pd.Timestamp,
             mirrors: Sequence[Path] = ()) -> Delivery:
    inbox, work = data_root / INBOX, data_root / WORK
    work.mkdir(parents=True, exist_ok=True)
    name = file_name(year)
    out = work / f"{name}.new"
    out.unlink(missing_ok=True)
    rc = _build(build_command(scripts_dir, year, existing=inbox / name, out=out, report=work / f"coverage-{year}.md",
                              tmp=work / "tmp", pause=pause))
    written = out.exists() and out.stat().st_size > 0
    # only a new year's first days may have no month yet (exit 1) or a short one (exit 2): not ready, the inbox stays
    # (as local_bars.sh). Any other week an exit 2 is a MISSING month (throttling): the file it wrote, that month left
    # out and every other kept, is delivered if it passes the shrink check, and the run exits 1 (review of afda82e0)
    if rc in (1, 2) and year == now.year and _early_january(now):
        out.unlink(missing_ok=True)
        return Delivery(year, "not_ready", detail=f"build exit {rc}")
    if rc == BUILD_TIMED_OUT or not written or rc not in (0, 2):
        out.unlink(missing_ok=True)
        why = f"build timed out after {BUILD_TIMEOUT_S // 60} min" if rc == BUILD_TIMED_OUT else f"build exit {rc}"
        return Delivery(year, "build_failed", detail=why)
    incomplete = rc == 2
    cov = _coverage(scripts_dir, out, work / f"daycov-{year}.md")
    note = "" if cov == 0 else f"coverage exit {cov}: see {work / f'daycov-{year}.md'}"
    if incomplete:
        note = (f"build exit 2: a MISSING month is left out (see {work / f'coverage-{year}.md'})"
                + (f"; {note}" if note else ""))
    try:
        landed = pd.Timestamp.now(tz="UTC")     # the manifest stamps the delivery, not the run start
        res = deliver(out, inbox, name, now=landed)
        mirrored = []
        for m in mirrors:
            # the same file, the same guard, its own manifest; a mirror that refuses is reported, the inbox stands
            try:
                if deliver(out, Path(m), name, now=landed).action == "delivered":
                    mirrored.append(str(m))
            except Refused as exc:
                note = (note + "; " if note else "") + f"mirror {m} refused: {exc}"
    except Refused as exc:
        return Delivery(year, "refused", detail=str(exc), incomplete=incomplete)
    finally:
        out.unlink(missing_ok=True)
    return res._replace(detail=note, mirrored=mirrored, incomplete=incomplete)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dukascopy_pull.py", description=__doc__.splitlines()[0])
    ap.add_argument("--data-root", required=True, help="the store root; the inbox is <data-root>/_inbox/bars")
    ap.add_argument("--years", default=None, help="comma-separated years (default: years_due)")
    ap.add_argument("--pause", type=float, default=DEFAULT_PAUSE_S, help="seconds before each archive request")
    ap.add_argument("--scripts-dir", default=str(Path(__file__).resolve().parent),
                    help="where dukascopy_year.py and check_coverage.py are (default: next to this file)")
    ap.add_argument("--mirror", action="append", default=[],
                    help="also keep this folder's copy of the year in step (the brain: research.discovery.bars_path, "
                         "/opt/goldbot/data/_raw/bars); repeatable")
    ap.add_argument("--no-probe", action="store_true",
                    help="skip the one-file datafeed probe before building (a manual backfill that wants the backoff)")
    a = ap.parse_args(argv)
    now = pd.Timestamp.now(tz="UTC")
    try:
        years = [int(y) for y in a.years.split(",")] if a.years else years_due(now.date())
    except ValueError:
        ap.error(f"--years must be YYYY[,YYYY]: {a.years}")
    if a.pause < 0.5:
        ap.error("--pause below 0.5 s is not polite to the free datafeed")
    root = Path(a.data_root)
    if not root.is_dir():
        ap.error(f"{root} is not a directory")
    why = "" if a.no_probe else probe_datafeed(now.date())
    if not a.no_probe:                          # health bars:dukascopy names it beside the age of the bars
        (root / WORK).mkdir(parents=True, exist_ok=True)
        _write_text_atomic(root / PROBE_FILE, json.dumps({"asked_utc": now.isoformat(), "refused": why}) + "\n")
    if why:
        for y in years:
            print(json.dumps({"dukascopy_pull": Delivery(y, "throttled", detail=f"{why}; {THROTTLED_DETAIL}")._asdict()}),
                  flush=True)
        return 1
    bad = False
    for y in years:
        res = run_year(y, data_root=root, scripts_dir=Path(a.scripts_dir), pause=a.pause, now=now,
                       mirrors=[Path(m) for m in a.mirror])
        print(json.dumps({"dukascopy_pull": res._asdict()}), flush=True)
        bad |= run_failed(res)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
