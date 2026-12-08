"""MT5 box backup through the brain's restic (red-team 2026-12-07 F10, P9-grace-fallback; RUNBOOK "Bridge host
reclaimed"). The paid MT5 bridge hosts may be reclaimed; what takes days to rebuild by hand is the Wine prefix (the
Windows Python with its pinned packages, the MetaTrader 5 terminals, their broker server lists and chart settings),
the root-owned goldbot scripts and the systemd units with their drop-ins. Those are sent to the SAME encrypted,
off-host restic repository as the brain's own backups (Oracle Object Storage, never GitHub; ADR 0002), with the
brain's append-only key: no new credential anywhere, and a compromised box or operator machine cannot delete history.

Flow (scripts/mt5_box_backup.sh, run on the operator machine): the box streams a plain (uncompressed) tar to the
operator, so restic deduplicates unchanged files between runs (security M1 2026-12-07: a gzip stream changes end to
end); the operator verifies it whole (`tar -tf`), checks it for credential names and a Wine credential store, and only
then pipes it here over ssh with its byte count and SHA-256. This module spools stdin to a private (0600) file in the
backup work dir, refuses it unless both match (code review MED 2026-12-07: ssh can end a pipe early with exit 0, and
`restic backup --stdin` would store the truncated stream), and only then hands the file to `restic backup --stdin`
under `--host mt5-box-<box>` and tag `mt5-box`, so the brain's own retention (host goldbot-brain, tag goldbot) never
touches it; scripts/backup_retention.sh thins tag mt5-box per box and part. Credentials are never in the stream: the
tar side excludes the goldbot secret store, the terminal's saved logins (accounts.dat), keyrings, ssh and VNC files
(EXCLUDES in the script, pinned by tests/test_box_backup.py).

The snapshots are identifier-bearing all the same (security L2): the terminals' settings name the broker accounts
(MT5 login numbers, server names). They live only in the private restic repository; a `dump` is never written
anywhere public (the repo, an issue, a chat, a shared folder).

CLI (as the service user on the brain, in /opt/goldbot):
  python -m goldbot.ops.box_backup put  --box <alias> --part wine|system --bytes N --sha256 HEX   < verified.tar
  python -m goldbot.ops.box_backup dump --box <alias> --part wine|system [--snapshot ID]   > part.tar
  python -m goldbot.ops.box_backup list
Each `put` appends its outcome to state/box_backup_last.json ({box: {part: {ts, ok, snapshot_id, error}}}).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import IO, Any, Callable

from goldbot.base import write_atomic
from goldbot.ops.backup import BackupError, Restic, host_lock

TAG = "mt5-box"
PARTS = ("wine", "system")
BOX = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")      # an ssh alias, never an address
LAST_FILE = "box_backup_last.json"
PUT_TIMEOUT_S = 3600.0
SPOOL_PREFIX = ".box-"           # the verified stream's private spool in the backup work dir, removed after the put
SHA256 = re.compile(r"^[0-9a-f]{64}$")


def restic_host(box: str) -> str:
    return f"mt5-box-{box}"


def filename(box: str, part: str) -> str:
    return f"{box}-{part}.tar"


def _check(box: str, part: str) -> None:
    if not BOX.fullmatch(box):
        raise BackupError("box must be an ssh alias ([a-z0-9-], at most 40 characters)")
    if part not in PARTS:
        raise BackupError(f"part must be one of {', '.join(PARTS)}")


def put_args(box: str, part: str) -> list[str]:
    _check(box, part)
    return ["backup", "--json", "--stdin", "--stdin-filename", filename(box, part), "--host", restic_host(box),
            "--tag", TAG, "--tag", f"part-{part}"]


def dump_args(box: str, part: str, snapshot: str = "latest") -> list[str]:
    _check(box, part)
    if snapshot != "latest" and not re.fullmatch(r"[0-9a-f]{8,64}", snapshot):
        raise BackupError("snapshot must be 'latest' or a restic snapshot id")
    return ["dump", "--host", restic_host(box), "--tag", f"part-{part}", snapshot, "/" + filename(box, part)]


def snapshot_id(restic_json: str) -> str | None:
    for line in restic_json.splitlines()[::-1]:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict) and msg.get("message_type") == "summary":
            sid = msg.get("snapshot_id")
            return str(sid) if sid else None
    return None


def record(state_dir: Path, box: str, part: str, rec: dict[str, Any]) -> None:
    p = state_dir / LAST_FILE
    try:
        doc = json.loads(p.read_text()) if p.exists() else {}
        doc = doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        doc = {}
    doc.setdefault(box, {})[part] = rec
    write_atomic(p, json.dumps(doc, indent=1, sort_keys=True))


def spool(source: IO[bytes], work_dir: Path, expect_bytes: int, expect_sha256: str) -> Path:
    """`source` copied to a new 0600 file in `work_dir` (mkstemp), checked against the operator's byte count and
    SHA-256; the file's path. A short or altered stream raises BackupError and leaves no file."""
    if expect_bytes < 0 or not SHA256.fullmatch(expect_sha256):
        raise BackupError("--bytes must be a byte count and --sha256 a SHA-256 hex digest")
    work_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=SPOOL_PREFIX, dir=work_dir)     # 0600, never an existing file
    path = Path(name)
    h, n = hashlib.sha256(), 0
    try:
        with os.fdopen(fd, "wb") as out:
            for chunk in iter(lambda: source.read(1 << 20), b""):
                h.update(chunk)
                n += len(chunk)
                out.write(chunk)
        if n != expect_bytes:
            raise BackupError(f"stream truncated or padded: {n} bytes, the operator sent {expect_bytes}; not stored")
        if h.hexdigest() != expect_sha256:
            raise BackupError("stream altered: its sha256 differs from the operator's; not stored")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def put(restic: Restic, work_dir: Path, state_dir: Path, box: str, part: str, *, source: IO[bytes],
        expect_bytes: int, expect_sha256: str, clock: Callable[[], float] = time.time) -> dict[str, Any]:
    """Spool `source` (the operator's verified stream) and check it (`spool`), then `restic backup --stdin` of that
    file under the host lock the nightly backup and the drill take. The outcome is recorded either way; raises
    BackupError."""
    args = put_args(box, part)
    rec: dict[str, Any] = {"ts": clock(), "ok": False, "snapshot_id": None, "error": None}
    path: Path | None = None
    try:
        path = spool(source, work_dir, expect_bytes, expect_sha256)
        with host_lock(work_dir), path.open("rb") as fh:
            rec["snapshot_id"] = snapshot_id(restic.run(args, timeout_s=PUT_TIMEOUT_S, stdin=fh))
        rec["ok"] = rec["snapshot_id"] is not None
        if not rec["ok"]:
            rec["error"] = "restic printed no snapshot id"
    except BackupError as exc:
        rec["error"] = str(exc)[:300]
        raise
    finally:
        if path is not None:
            path.unlink(missing_ok=True)
        record(state_dir, box, part, rec)
    return rec


def main(argv: list[str], *, get_secret: Callable[[str], str | None] | None = None,
         settings: Any = None) -> int:  # pragma: no cover - thin CLI over put/dump_args (tested)
    ap = argparse.ArgumentParser(prog="python -m goldbot.ops.box_backup")
    ap.add_argument("cmd", choices=("put", "dump", "list"))
    ap.add_argument("--box")
    ap.add_argument("--part", choices=PARTS)
    ap.add_argument("--snapshot", default="latest")
    ap.add_argument("--bytes", type=int, help="put: the byte count the operator verified")
    ap.add_argument("--sha256", help="put: the SHA-256 the operator verified")
    ap.add_argument("--state-dir", default="state")
    a = ap.parse_args(argv)
    from goldbot.config import load_settings
    if get_secret is None:
        from goldbot.ops.accounts import get_secret as _gs
        get_secret = _gs
    settings = settings or load_settings()
    b = settings.backup
    try:
        restic = Restic.from_secrets(get_secret, host=b.host, timeout_s=b.timeout_s)
        if a.cmd == "list":
            print(restic.run(["snapshots", "--tag", TAG, "--compact"]))
            return 0
        if not a.box or not a.part:
            ap.error("--box and --part are required")
        if a.cmd == "put":
            if a.bytes is None or not a.sha256:
                ap.error("put needs --bytes and --sha256 (what the operator verified)")
            rec = put(restic, Path(b.work_dir).expanduser(), Path(a.state_dir), a.box, a.part,
                      source=sys.stdin.buffer, expect_bytes=a.bytes, expect_sha256=a.sha256)
            print(json.dumps({"box": a.box, "part": a.part, **rec}))
            return 0 if rec["ok"] else 1
        # dump: the raw stream to stdout (binary), so not through Restic.run (text capture)
        p = subprocess.run([restic.binary, "--no-lock", *dump_args(a.box, a.part, a.snapshot)], env=restic.env,
                           stderr=subprocess.PIPE, timeout=PUT_TIMEOUT_S, check=False)
        if p.returncode != 0:
            print(f"error: restic dump exited {p.returncode}: {restic.redact(p.stderr.decode(errors='replace'))[-300:]}",
                  file=sys.stderr)
        return p.returncode
    except BackupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
