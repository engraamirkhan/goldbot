"""Encrypted, off-host backups of the brain's state with a restore drill (docs/proposals/2026-10-state-store.md, step 2
and section 7; decision record docs/decisions/0002-backup-scope-and-thresholds.md).

What a snapshot holds (built in a staging directory, then saved by restic):
* every SQLite file under the state directory, copied with the online backup API (`sqlite3.Connection.backup`, one
  step under one read transaction, so the copy is a consistent point in time while the services keep writing),
  switched to a single-file journal and checked with `PRAGMA integrity_check` before anything is uploaded;
* the rest of the state directory (JSON/JSONL state, approvals, reports), except secrets (`.secrets.json`),
  heartbeats, temp files and the live `*.db-wal`/`*.db-shm` files;
* the trial registry (when it lives outside the state directory) and the models directory (checksummed artefacts);
* the brain's own Parquet that cannot be downloaded again (every `source=` that is not a release source, e.g. the
  engine's ticks, fills, trades and decisions journal). Release-backed sources (Dukascopy, FRED) and derived tables
  (features, labels) are left out;
* `MANIFEST.json`: SHA-256 and size of every file, plus schema version and row counts of every database.

restic encrypts client-side and writes to Oracle Object Storage through its S3-compatible endpoint. Credentials come
from the keyring / secret store (`goldbot accounts set restic-repository|restic-password|restic-s3-access-key|
restic-s3-secret-key`) and reach restic only through its environment: never an argument, never a log line, and any
value that appears in restic's error output is masked before it is recorded. Never GitHub.

The brain only ever appends: it runs `restic backup`, never `forget` or `prune`, so a compromised brain cannot thin
out the history through restic. Retention runs monthly from the owner's Mac with a second key
(scripts/backup_retention.sh), which uploads a small marker snapshot (host and tag `goldbot-retention`) after each
prune; the brain reads the newest marker's time on each backup and health warns when it is older than 45 days. The
bucket keeps previous object versions for 30 days (RUNBOOK 0.6), so even a deleting key cannot remove history at once.
Because the brain's key cannot delete, restic cannot remove its own lock files either: every read-only command runs
with `--no-lock` and a host-local lock keeps a backup and a drill apart (ADR 0002 update of 2026-10-16; incident
docs/incidents/2026-10-16-restic-lock-no-delete-key.md).

Staging and restore directories are created 0700 under umask 077 (re-applied when they already exist): the staged
copies hold the order and auth databases in clear text. JSONL files are copied up to their last newline, so a line
being appended is never half in the snapshot. A month partition is staged as a whole: a store rewrite that deletes
the old parts mid-copy (dedupe) is retried and, if it keeps moving, the month is listed in `skipped_partitions`.

Each run records state/backup_last.json; the weekly drill restores the latest snapshot to a temporary directory,
re-checks every checksum, `integrity_check`, schema versions and row counts against the manifest, every model
artefact against models/registry.json, runs `restic check --read-data-subset`, and records
state/restore_drill_last.json. Health reads both (`backup_age`, `restore_drill`).

A brain with no record of a good backup refuses to back up into a repository that already holds this brain's snapshots:
it is a rebuilt one, and its almost empty snapshot would become the one `restore --latest` fetches (rebuild drill
2026-12-30). A restore brings the record along.

  python -m goldbot.ops.run backup [--init]           # one backup now (--init: create the repository once)
  python -m goldbot.ops.run backup --same-brain       # go on with the history when only backup_last.json was lost
  python -m goldbot.ops.run restore --list            # this brain's snapshots, newest first (ids for --snapshot)
  python -m goldbot.ops.run restore --latest --to DIR # restore into an empty DIR (never over live state)
  python -m goldbot.ops.run restore-drill             # the weekly drill, now
  scripts/backup_retention.sh [--dry-run]             # monthly, on the owner's Mac only: forget + prune, marker
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path
from typing import IO, Any, Callable, Iterator

import pandas as pd
from pydantic import Field

from goldbot.base import Record, UtcTimestamp, write_atomic

log = logging.getLogger("goldbot.backup")

# keyring / secret-store keys (values never leave the process except in restic's environment)
SECRET_KEYS: dict[str, str] = {
    "RESTIC_REPOSITORY": "restic-repository",       # s3:https://<namespace>.compat.objectstorage.<region>.oraclecloud.com/<bucket>/goldbot
    "RESTIC_PASSWORD": "restic-password",
    "AWS_ACCESS_KEY_ID": "restic-s3-access-key",    # OCI "Customer Secret Key" (access key)
    "AWS_SECRET_ACCESS_KEY": "restic-s3-secret-key",
}
LAST_FILE = "backup_last.json"
DRILL_FILE = "restore_drill_last.json"
MANIFEST = "MANIFEST.json"
TAG = "goldbot"
RETENTION_HOST = RETENTION_TAG = "goldbot-retention"   # marker snapshot the Mac's retention run uploads after a prune
PRIVATE_UMASK = 0o077
# The brain's key has no delete right (ADR 0002), so restic cannot remove the lock file a command creates: every
# lock it takes stays in the repository until the Mac's retention run (`restic unlock`). Read-only commands therefore
# run with restic's global `--no-lock` (restic >= 0.12, both Ubuntu releases the brain runs; `check` honours it too)
# and take no lock at all; only `backup` (a shared lock, which other shared locks never block) and `init` remain.
# What restic's exclusive lock used to guard (no `check` while a backup writes) is the host-local HOST_LOCK below.
READ_ONLY_COMMANDS = frozenset({"snapshots", "stats", "restore", "check", "ls", "cat", "dump", "find", "diff"})
HOST_LOCK = ".backup.lock"                       # fcntl lock in work_dir: one backup or drill at a time on this host
HOST_LOCK_WAIT_S = 1800.0                        # a drill started during the nightly backup waits for it this long
RELEASE_SOURCES = ("dukascopy", "fred")          # re-downloadable from releases data-v1 / macro-v1
DERIVED_TABLES = ("features", "labels")          # recomputed from bars
_STATE_EXCLUDE = (re.compile(r".*\.db(-wal|-shm|-journal)?$"), re.compile(r"^\.secrets\.json$"),
                  re.compile(r".*\.tmp$"), re.compile(r"^heartbeat_.*\.json$"))
_OCI_REGION = re.compile(r"compat\.objectstorage\.([a-z0-9-]+)\.oraclecloud\.com")

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


class BackupError(RuntimeError):
    pass


class ResticNotConfigured(BackupError):
    pass


# Every job error starts with the pointer: health shows only the first few hundred characters (found 2026-10-16,
# when a 160-character cut dropped a trailing pointer).
RUNBOOK = "RUNBOOK 0.6 'Backups and restore'"


# ------------------------------------------------------------------------------------------------ configuration
class Retention(Record):
    keep_daily: int = Field(14, ge=1)
    keep_weekly: int = Field(8, ge=0)
    keep_monthly: int = Field(12, ge=0)


class BackupPaths(Record):
    state_dir: Path
    models_dir: Path
    registry: Path                         # trial registry (JSONL)
    data_root: Path
    work_dir: Path                         # staging + drill scratch; on the same filesystem as data_root (hard links)
    exclude_sources: tuple[str, ...] = RELEASE_SOURCES
    exclude_tables: tuple[str, ...] = DERIVED_TABLES

    @classmethod
    def from_settings(cls, settings: Any, state_dir: str | Path = "state") -> "BackupPaths":
        b = settings.backup
        return cls(state_dir=Path(state_dir), models_dir=Path(settings.research.models_dir),
                   registry=Path(settings.research.registry), data_root=Path(settings.data_root),
                   work_dir=Path(b.work_dir).expanduser(), exclude_sources=tuple(b.data_exclude_sources),
                   exclude_tables=tuple(b.data_exclude_tables))


def retention_args(r: Retention, host: str) -> list[str]:
    """`restic forget` for this host's goldbot snapshots only, pruning unreferenced data in the same run. Run from the
    owner's Mac by scripts/backup_retention.sh with the retention key, never by the brain (a test keeps the script's
    flags equal to these)."""
    return ["forget", "--host", host, "--tag", TAG, "--keep-daily", str(r.keep_daily), "--keep-weekly",
            str(r.keep_weekly), "--keep-monthly", str(r.keep_monthly), "--prune"]


# ------------------------------------------------------------------------------------------------ restic
class Restic:
    """restic as a subprocess. Secrets live only in `env`; `run` logs the subcommand, never the environment, and masks
    any secret value in the error text it raises."""

    def __init__(self, env: dict[str, str], *, host: str, binary: str = "restic", runner: Runner = subprocess.run,
                 timeout_s: float = 3600):
        self.env, self.host, self.binary, self.runner, self.timeout_s = env, host, binary, runner, timeout_s
        self._secrets = [v for k, v in env.items() if k in SECRET_KEYS and v]

    @classmethod
    def from_secrets(cls, get_secret: Callable[[str], str | None], *, host: str, runner: Runner = subprocess.run,
                     timeout_s: float = 3600, binary: str = "restic") -> "Restic":
        values = {env: get_secret(key) for env, key in SECRET_KEYS.items()}
        missing = [SECRET_KEYS[e] for e, v in values.items() if not v]
        if missing:
            # at most 200 characters with every key missing (the backup_age check shows 200)
            raise ResticNotConfigured(f"{RUNBOOK}: backups not set up on the brain; run goldbot accounts set <key> "
                                      "for: " + ", ".join(missing))
        env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
               "HOME": os.environ.get("HOME", str(Path.home())), **{k: str(v) for k, v in values.items()}}
        m = _OCI_REGION.search(env["RESTIC_REPOSITORY"])
        if m:                                       # OCI's S3 endpoint needs its region in the request signature
            env["AWS_DEFAULT_REGION"] = m.group(1)
        return cls(env, host=host, runner=runner, timeout_s=timeout_s, binary=binary)

    def redact(self, text: str) -> str:
        for s in sorted(self._secrets, key=len, reverse=True):
            text = text.replace(s, "***")
        return text

    def run(self, args: list[str], *, timeout_s: float | None = None, stdin: IO[bytes] | None = None) -> str:
        """Run `restic <args>`; a read-only subcommand (READ_ONLY_COMMANDS) gets `--no-lock`, so it never leaves a
        lock the no-delete key cannot remove and never waits on one. `stdin`: an open binary file restic reads (a
        `backup --stdin` of a verified spool, `box_backup.put`); else stdin is inherited."""
        log.info("restic %s", args[0])               # the subcommand only: arguments carry paths, never secrets
        argv = ["--no-lock", *args] if args[0] in READ_ONLY_COMMANDS else list(args)
        extra: dict[str, Any] = {"stdin": stdin} if stdin is not None else {}
        try:
            p = self.runner([self.binary, *argv], env=self.env, capture_output=True, text=True,
                            timeout=timeout_s or self.timeout_s, check=False, **extra)
        except FileNotFoundError as exc:
            raise BackupError(f"{self.binary} is not installed (brain_bootstrap.sh installs it with apt)") from exc
        except subprocess.TimeoutExpired as exc:
            raise BackupError(f"restic {args[0]} timed out after {exc.timeout:.0f} s") from exc
        if p.returncode != 0:
            err = self.redact((p.stderr or p.stdout or "").strip())[-600:]
            raise BackupError(f"restic {args[0]} exited {p.returncode}: {err}")
        return p.stdout or ""


# ------------------------------------------------------------------------------------------------ snapshot set
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _tables(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                                       "ORDER BY name")]


def db_facts(path: Path) -> dict[str, Any]:
    """integrity_check, user_version and row counts of a (copied or restored) database file, opened read-only."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        integrity = "; ".join(str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall())
        rows = {t: int(conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]) for t in _tables(conn)}
        return {"integrity": integrity, "user_version": int(conn.execute("PRAGMA user_version").fetchone()[0]),
                "rows": rows}
    finally:
        conn.close()


def snapshot_sqlite(src: Path, dst: Path, *, busy_timeout_s: float = 30.0) -> dict[str, Any]:
    """A consistent copy of a live WAL database: the online backup API in one step (one read transaction, so writers
    keep committing to the WAL and the copy is the state at one instant), then a single-file journal mode on the copy.
    Raises BackupError when the copy fails integrity_check."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        source = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=busy_timeout_s)
        target = sqlite3.connect(dst)
        try:
            source.backup(target)                   # pages=-1: everything in one step
            target.execute("PRAGMA journal_mode=DELETE")
        finally:
            target.close()
            source.close()
        facts = db_facts(dst)
    except sqlite3.Error as exc:
        raise BackupError(f"{src.name}: online backup failed: {type(exc).__name__}: {exc}") from exc
    if facts["integrity"] != "ok":
        raise BackupError(f"{src.name}: integrity_check failed on the copy: {facts['integrity'][:300]}")
    return facts


def _parquet_complete(path: Path) -> bool:
    """A Parquet file starts and ends with b"PAR1"; a part still being written does not end with it yet."""
    try:
        size = path.stat().st_size
        if size < 12:
            return False
        with path.open("rb") as fh:
            head = fh.read(4)
            fh.seek(-4, os.SEEK_END)
            return head == b"PAR1" and fh.read(4) == b"PAR1"
    except OSError:
        return False


def _link_or_copy(src: Path, dst: Path) -> None:
    """Hard link when possible (no extra disk; writers replace files rather than editing them in place), else copy."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def private_dir(p: Path) -> Path:
    """Create `p` (and parents) for staged or restored state: mode 0700, re-applied when it already exists."""
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(p, 0o700)
    return p


def _copy_state_file(src: Path, dst: Path) -> None:
    """A whole copy; for append-only JSONL only up to the last newline, so a line being appended is not cut in half."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix != ".jsonl":
        shutil.copy2(src, dst)
        return
    raw = src.read_bytes()
    dst.write_bytes(raw[: raw.rfind(b"\n") + 1])
    shutil.copystat(src, dst)


def _stage_partition(pdir: Path, dest: Path, data_root: Path, *, attempts: int = 3, wait_s: float = 0.5,
                     ) -> tuple[list[str], str | None]:
    """Stage one month partition as a whole. Returns (incomplete parts skipped, reason the month was skipped or None).

    The store's dedupe rewrite deletes every part of the month, then writes the merged one, so a copy taken in between
    would silently miss the month (or half of it). A listing is accepted only when every part seen before the copy is
    still there afterwards and at least one complete part exists; otherwise the staged files are dropped and the copy
    retried, and after `attempts` the month is reported as skipped. Parts that only appeared later belong to the next
    snapshot."""
    reason: str | None = None
    for attempt in range(attempts):
        if attempt:
            time.sleep(wait_s)
        # backlog 170: parts an interrupted compaction already replaced (its new part is on disk) are not staged, so a
        # restore, by any version of the code, reads every row once
        from goldbot.data.store import MANIFEST, compacted_away
        replaced = compacted_away([pdir / MANIFEST])
        before = [f for f in sorted(pdir.glob("*.parquet")) if f not in replaced]
        complete = [f for f in before if _parquet_complete(f)]
        incomplete = [(Path("data") / f.relative_to(data_root)).as_posix() for f in before if f not in complete]
        if not complete:
            reason = "no complete part (a dedupe rewrite in progress)"
            continue
        staged: list[Path] = []
        try:
            for f in complete:
                out = dest / "data" / f.relative_to(data_root)
                _link_or_copy(f, out)
                staged.append(out)
        except FileNotFoundError:
            reason = "a part was deleted while copying (dedupe rewrite)"
        else:
            after = {f.name for f in pdir.glob("*.parquet")}
            if all(f.name in after for f in before):
                return incomplete, None
            reason = "parts were replaced while copying (dedupe rewrite)"
        for out in staged:
            out.unlink(missing_ok=True)
    return [], reason


def _excluded_state(rel: Path) -> bool:
    return any(p.match(rel.name) for p in _STATE_EXCLUDE)


def build_snapshot(paths: BackupPaths, dest: Path) -> dict[str, Any]:
    """Stage the snapshot set in `dest` (empty) and write MANIFEST.json; returns the manifest."""
    private_dir(dest)
    state, work = paths.state_dir.resolve(), paths.work_dir.resolve()
    dbs: dict[str, Any] = {}
    skipped: list[str] = []
    skipped_partitions: list[dict[str, str]] = []
    for db in sorted(state.rglob("*.db")):
        if work in db.resolve().parents or not db.is_file():
            continue
        rel = Path("state") / db.relative_to(state)
        dbs[rel.as_posix()] = snapshot_sqlite(db, dest / rel)
    for f in sorted(state.rglob("*")):
        rel_state = f.relative_to(state)
        if not f.is_file() or f.is_symlink() or work in f.resolve().parents or _excluded_state(rel_state):
            continue
        _copy_state_file(f, dest / "state" / rel_state)   # JSON written atomically; JSONL cut to whole lines
    reg = paths.registry
    if reg.is_file() and state not in reg.resolve().parents:
        _copy_state_file(reg, dest / "registry" / reg.name)
    if paths.models_dir.is_dir():
        for f in sorted(paths.models_dir.rglob("*")):
            if f.is_file() and not f.is_symlink() and not f.name.endswith(".tmp"):
                out = dest / "models" / f.relative_to(paths.models_dir)
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, out)
    if paths.data_root.is_dir():
        for sdir in sorted(paths.data_root.glob("*/source=*")):
            table, source = sdir.parent.name, sdir.name.split("=", 1)[1]
            if table in paths.exclude_tables or source in paths.exclude_sources:
                continue
            for pdir in sorted({f.parent for f in sdir.rglob("*.parquet")}):
                torn, why = _stage_partition(pdir, dest, paths.data_root)
                skipped += torn                     # parts being written right now: tomorrow's snapshot has them
                if why:
                    part_rel = (Path("data") / pdir.relative_to(paths.data_root)).as_posix()
                    skipped_partitions.append({"partition": part_rel, "reason": why})
                    log.warning("backup: partition %s skipped: %s", part_rel, why)
    files = {f.relative_to(dest).as_posix(): {"sha256": sha256_file(f), "bytes": f.stat().st_size}
             for f in sorted(dest.rglob("*")) if f.is_file()}
    manifest = {"created_utc": pd.Timestamp.now("UTC").isoformat(), "files": files, "dbs": dbs,
                "skipped_incomplete": skipped,
                "skipped_partitions": skipped_partitions, "model_problems": verify_models(dest / "models")}
    (dest / MANIFEST).write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


# ------------------------------------------------------------------------------------------------ verification
def verify_models(models_dir: Path) -> list[str]:
    """Every artefact in models/registry.json exists and matches its recorded SHA-256 (ModelRegistry.load's check),
    and every installed dp-v1 bundle's files match their bundle.json (goldbot/ops/dp_artifacts.py)."""
    out = _verify_dp_bundles(models_dir)
    reg = models_dir / "registry.json"
    if not reg.is_file():
        return out
    try:
        entries = json.loads(reg.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        return [*out, f"models/registry.json unreadable: {exc}"]
    for e in entries:
        f = models_dir / str(e.get("artefact", ""))
        if not f.is_file():
            out.append(f"model {e.get('version')}: artefact {e.get('artefact')} missing")
        elif sha256_file(f) != e.get("sha256"):
            out.append(f"model {e.get('version')}: artefact {e.get('artefact')} checksum mismatch")
    return out


def _verify_dp_bundles(models_dir: Path) -> list[str]:
    """models/dp-v1/<sha>/: each file listed in bundle.json exists and matches its SHA-256 (a restore that lost or
    changed one would leave a pinned DP off; the drill says so first)."""
    out: list[str] = []
    for b in sorted(models_dir.glob("dp-v1/*/bundle.json")):
        if b.parent.name.startswith("."):       # an interrupted promote's .staging-<rand>: not an installed bundle
            continue
        try:
            files = json.loads(b.read_text(encoding="utf-8"))["files"]
        except (ValueError, OSError, KeyError, TypeError) as exc:
            out.append(f"dp-v1 {b.parent.name[:12]}: bundle.json unreadable: {exc}")
            continue
        for name, sha in sorted(files.items()):
            f = b.parent / str(name)
            if not f.is_file():
                out.append(f"dp-v1 {b.parent.name[:12]}: {name} missing")
            elif sha256_file(f) != sha:
                out.append(f"dp-v1 {b.parent.name[:12]}: {name} checksum mismatch")
    return out


def verify_restore(root: Path) -> list[str]:
    """Problems found in a restored snapshot (empty: verified). Checks the manifest's checksums, every database's
    integrity_check, schema version and row counts, and every model artefact against the registry."""
    mf = root / MANIFEST
    if not mf.is_file():
        return [f"{MANIFEST} missing: not a goldbot snapshot"]
    try:
        manifest = json.loads(mf.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        return [f"{MANIFEST} unreadable: {exc}"]
    problems: list[str] = []
    if not manifest.get("files"):
        problems.append("the snapshot is empty: it holds no file. Pick an older one (`goldbot run restore --list`)")
    base = root.resolve()
    for link in sorted(p for p in root.rglob("*") if p.is_symlink()):
        problems.append(f"{link.relative_to(root).as_posix()}: symlink in the restored tree (refused)")
    unsafe: set[str] = set()
    for rel in [*manifest.get("files", {}), *manifest.get("dbs", {})]:
        p = Path(rel)
        target = root / p
        if p.is_absolute() or ".." in p.parts or target.is_symlink() or base not in target.resolve().parents:
            unsafe.add(rel)
            problems.append(f"{rel}: path escapes the restore directory or is a symlink (refused)")
    for rel, meta in manifest.get("files", {}).items():
        f = root / rel
        if rel in unsafe:
            continue
        if not f.is_file():
            problems.append(f"{rel}: missing")
        elif sha256_file(f) != meta.get("sha256"):
            problems.append(f"{rel}: checksum mismatch")
    for rel, want in manifest.get("dbs", {}).items():
        f = root / rel
        if rel in unsafe or not f.is_file():
            continue                                # reported above
        try:
            got = db_facts(f)
        except sqlite3.DatabaseError as exc:
            problems.append(f"{rel}: integrity_check failed: {exc}")
            continue
        if got["integrity"] != "ok":
            problems.append(f"{rel}: integrity_check failed: {got['integrity'][:200]}")
        if got["user_version"] != want.get("user_version"):
            problems.append(f"{rel}: user_version {got['user_version']} != {want.get('user_version')}")
        if got["rows"] != want.get("rows"):
            problems.append(f"{rel}: row counts differ from the manifest")
    problems += verify_models(root / "models")
    return problems


# ------------------------------------------------------------------------------------------------ records
class BackupRecord(Record):
    ts: UtcTimestamp                       # this attempt
    ok: bool
    last_ok_ts: UtcTimestamp | None = None
    first_ok_ts: UtcTimestamp | None = None        # first successful backup ever (health: prune age grace period)
    last_prune_ts: UtcTimestamp | None = None      # newest retention marker from the Mac (health: backup_prune)
    snapshot_id: str | None = None
    files: int = 0
    bytes: int = 0
    dbs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    skipped_incomplete: list[str] = Field(default_factory=list)
    skipped_partitions: list[dict[str, str]] = Field(default_factory=list)
    model_problems: list[str] = Field(default_factory=list)
    repo_bytes: int | None = None
    duration_s: float = 0.0
    error: str | None = None


class DrillRecord(Record):
    ts: UtcTimestamp
    ok: bool
    last_ok_ts: UtcTimestamp | None = None
    snapshot: str | None = None
    files: int = 0
    problems: list[str] = Field(default_factory=list)
    duration_s: float = 0.0
    error: str | None = None


def _previous_ok(path: Path, key: str = "last_ok_ts") -> pd.Timestamp | None:
    try:
        v = json.loads(path.read_text(encoding="utf-8")).get(key)
        return pd.Timestamp(v) if v else None
    except (ValueError, OSError, AttributeError):
        return None


def _record(path: Path, rec: Record) -> None:
    write_atomic(path, rec.model_dump_json(indent=1))


def _empty_dir(p: Path) -> None:
    if p.exists():
        shutil.rmtree(p)
    private_dir(p)


class _PrivateUmask:
    """umask 077 for the duration of a backup or restore (staged copies hold the databases in clear text)."""

    def __enter__(self) -> None:
        self.old = os.umask(PRIVATE_UMASK)

    def __exit__(self, *exc: object) -> None:
        os.umask(self.old)


@contextlib.contextmanager
def host_lock(work_dir: Path, wait_s: float = HOST_LOCK_WAIT_S, poll_s: float = 5.0) -> Iterator[None]:
    """One backup or restore drill at a time on this host: an fcntl lock on work_dir/HOST_LOCK, released by the
    kernel when the process ends (no stale lock after a crash). The read-only restic commands run with `--no-lock`,
    so this lock is what keeps a drill's `check` from reading a snapshot a backup is still writing. Waits up to
    `wait_s`, then raises BackupError. The scheduler runs jobs one after another; this covers a run started by hand."""
    import fcntl  # the brain is Linux; imported here so Windows can import the module

    private_dir(work_dir)
    with open(work_dir / HOST_LOCK, "a") as fh:
        deadline = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise BackupError(f"another backup or restore drill is running on this host (waited "
                                      f"{wait_s:.0f} s for {work_dir / HOST_LOCK}); run it again when that ends"
                                      ) from None
                time.sleep(poll_s)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


# ------------------------------------------------------------------------------------------------ backup
def init_repository(restic: Restic) -> str:
    """Create the encrypted repository once (`restic init`); refuses (restic error) when one already exists."""
    return restic.run(["init"])


def last_prune(restic: Restic) -> pd.Timestamp | None:
    """Time of the newest retention marker the Mac's run uploaded (None: never pruned, or unreadable)."""
    try:
        snaps = json.loads(restic.run(["snapshots", "--json", "--host", RETENTION_HOST, "--tag", RETENTION_TAG])
                           or "[]")
        times = [pd.Timestamp(s["time"]) for s in snaps if isinstance(s, dict) and s.get("time")]
    except (BackupError, ValueError, TypeError, KeyError):
        log.warning("restic snapshots failed: last prune time unknown")
        return None
    return max(times).tz_convert("UTC") if times else None


def list_snapshots(restic: Restic) -> list[tuple[str, pd.Timestamp]]:
    """(id, time) of this brain's snapshots, newest first. Raises BackupError when they cannot be read."""
    out = restic.run(["snapshots", "--json", "--host", restic.host, "--tag", TAG])
    try:
        rows = [(str(s.get("short_id") or s["id"][:8]), pd.Timestamp(s["time"]).tz_convert("UTC"))
                for s in json.loads(out or "[]") or []]
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise BackupError(f"restic snapshots: unreadable list ({type(exc).__name__})") from None
    return sorted(rows, key=lambda r: r[1], reverse=True)


def _refuse_over_old_history(restic: Restic) -> None:
    """For a host with no record of a good backup: raise when the repository already holds this brain's snapshots."""
    old = list_snapshots(restic)
    if old:                 # both cases first: health shows 200 characters of the record, RUNBOOK pointer included
        raise BackupError(f"no good backup recorded here but {len(old)} exist: rebuilt brain -> restore; same brain -> "
                          f"`goldbot run backup --same-brain` (newest {old[0][1]:%Y-%m-%d %H:%M} UTC)")


def run_backup(paths: BackupPaths, restic: Restic) -> BackupRecord:
    """Stage, upload, measure. Append only: never `forget` or `prune` (retention runs from the owner's Mac,
    scripts/backup_retention.sh). Raises BackupError; `backup_job` records the outcome."""
    t0 = time.monotonic()
    private_dir(paths.work_dir)
    stage = paths.work_dir / "snapshot"             # a fixed path, so restic finds its parent snapshot
    _empty_dir(stage)
    try:
        manifest = build_snapshot(paths, stage)
        if not manifest["files"]:                   # a brain just bootstrapped: never the newest snapshot
            raise BackupError("nothing to back up: no state, model or data file found")
        # no `restic unlock`: the brain's key cannot delete locks (ADR 0002). `backup` takes a shared lock, which the
        # shared locks earlier backups left never block; the Mac's retention run clears them (backup_retention.sh).
        out = restic.run(["backup", "--json", "--host", restic.host, "--tag", TAG, str(stage.resolve())])
        snap = None
        for line in out.splitlines()[::-1]:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("message_type") == "summary":
                snap = msg.get("snapshot_id")
                break
        repo_bytes = None
        try:
            stats = json.loads(restic.run(["stats", "--json", "--mode", "raw-data"]) or "{}")
            repo_bytes = int(stats["total_size"]) if "total_size" in stats else None
        except (BackupError, ValueError, TypeError):
            log.warning("restic stats failed: repository size unknown")   # informational only
        files = manifest["files"]
        return BackupRecord(ts=pd.Timestamp.now("UTC"), ok=True, snapshot_id=snap, files=len(files),
                            bytes=sum(int(m["bytes"]) for m in files.values()), dbs=manifest["dbs"],
                            skipped_incomplete=manifest["skipped_incomplete"],
                            skipped_partitions=manifest["skipped_partitions"], last_prune_ts=last_prune(restic),
                            model_problems=manifest["model_problems"], repo_bytes=repo_bytes,
                            duration_s=round(time.monotonic() - t0, 1))
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _job_error(exc: Exception) -> str:
    """`RUNBOOK ...: <what failed>`. ResticNotConfigured is the owner's own text (it starts with the pointer, no class
    name); any other failure keeps its class name after the pointer."""
    if isinstance(exc, ResticNotConfigured):
        return str(exc)
    return f"{RUNBOOK}: {type(exc).__name__}: {exc}"


def backup_job(paths: BackupPaths, get_secret: Callable[[str], str | None], *, host: str,
               runner: Runner = subprocess.run, timeout_s: float = 3600,
               wait_s: float = HOST_LOCK_WAIT_S, same_brain: bool = False) -> dict[str, Any]:
    """The scheduler job: one backup, recorded in state/backup_last.json whatever happens; raises on failure so the
    scheduler records it too (health: backup_age, scheduler job check). Never runs beside a drill (host_lock)."""
    path = paths.state_dir / LAST_FILE
    prev_ok = _previous_ok(path)
    first_ok = _previous_ok(path, "first_ok_ts") or prev_ok
    prev_prune = _previous_ok(path, "last_prune_ts")
    t0 = time.monotonic()
    restic: Restic | None = None
    try:
        restic = Restic.from_secrets(get_secret, host=host, runner=runner, timeout_s=timeout_s)
        with _PrivateUmask(), host_lock(paths.work_dir, wait_s):
            if prev_ok is None and not same_brain:
                _refuse_over_old_history(restic)
            rec = run_backup(paths, restic)
        rec.last_ok_ts = rec.ts
        rec.first_ok_ts = first_ok or rec.ts
        rec.last_prune_ts = rec.last_prune_ts or prev_prune
    except Exception as exc:
        msg = _job_error(exc)
        rec = BackupRecord(ts=pd.Timestamp.now("UTC"), ok=False, last_ok_ts=prev_ok, first_ok_ts=first_ok,
                           last_prune_ts=prev_prune, duration_s=round(time.monotonic() - t0, 1),
                           error=(restic.redact(msg) if restic else msg)[:800])
        _record(path, rec)
        log.error("backup failed: %s", rec.error)
        raise BackupError(rec.error) from None
    _record(path, rec)
    log.info("backup ok: snapshot %s, %d files, %d bytes", rec.snapshot_id, rec.files, rec.bytes)
    return {"snapshot": rec.snapshot_id, "files": rec.files, "bytes": rec.bytes, "repo_bytes": rec.repo_bytes,
            "skipped_incomplete": len(rec.skipped_incomplete),
            "skipped_partitions": rec.skipped_partitions, "model_problems": rec.model_problems}


# ------------------------------------------------------------------------------------------------ restore
def restore(restic: Restic, target: Path, snapshot: str = "latest") -> Path:
    """Restore a snapshot into `target`, which must be empty or absent: a restore never writes over live state (the
    owner stops the services and moves the files into place, RUNBOOK 0.6 'Backups and restore'). Returns `target`, holding
    MANIFEST.json, state/, models/ and data/."""
    target = target.resolve()
    if target.exists() and any(target.iterdir()):
        raise BackupError(f"{target} is not empty: restore only into an empty directory")
    private_dir(target)                             # restored databases in clear text: owner only
    scratch = private_dir(target / ".restic-restore")
    try:
        args = ["restore", snapshot, "--target", str(scratch)]
        if snapshot == "latest":
            args[2:2] = ["--host", restic.host, "--tag", TAG]
        restic.run(args)
        # restic recreates the staging directory's absolute path under the target; the manifest marks the root
        found = sorted(scratch.rglob(MANIFEST), key=lambda p: len(p.parts))
        if not found:
            raise BackupError(f"restored snapshot has no {MANIFEST}: not a goldbot snapshot")
        for child in found[0].parent.iterdir():
            shutil.move(str(child), str(target / child.name))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return target


def _contents(root: Path) -> str:
    """One line on what a restored snapshot is: `verified` says nothing about its age or size."""
    try:
        m = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
        size = sum(int(f["bytes"]) for f in m["files"].values())
        return (f"snapshot taken {pd.Timestamp(m['created_utc']):%Y-%m-%d %H:%M} UTC: {len(m['files'])} files, "
                f"{size / 1e9:.2f} GB, {len(m['dbs'])} databases; {len(m.get('skipped_partitions', []))} partitions skipped, "
                f"{len(m.get('skipped_incomplete', []))} incomplete files skipped, "
                f"{len(m.get('model_problems', []))} model problems")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return f"snapshot contents unreadable ({type(exc).__name__})"


def restore_drill(paths: BackupPaths, restic: Restic, *, check_subset: str = "5%") -> DrillRecord:
    t0 = time.monotonic()
    private_dir(paths.work_dir)
    tmp = Path(tempfile.mkdtemp(prefix="drill-", dir=paths.work_dir))
    try:
        root = restore(restic, tmp / "restored")
        problems = verify_restore(root)
        manifest = json.loads((root / MANIFEST).read_text(encoding="utf-8")) if (root / MANIFEST).is_file() else {}
        restic.run(["check", f"--read-data-subset={check_subset}"])
        return DrillRecord(ts=pd.Timestamp.now("UTC"), ok=not problems, snapshot=manifest.get("created_utc"),
                           files=len(manifest.get("files", {})), problems=problems[:50],
                           duration_s=round(time.monotonic() - t0, 1))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def drill_job(paths: BackupPaths, get_secret: Callable[[str], str | None], *, host: str, check_subset: str = "5%",
              runner: Runner = subprocess.run, timeout_s: float = 3600,
              wait_s: float = HOST_LOCK_WAIT_S) -> dict[str, Any]:
    """The weekly scheduler job: restore the latest snapshot to a temp dir and verify it; recorded in
    state/restore_drill_last.json; raises when the drill fails (health: restore_drill). Every restic call is read-only
    with `--no-lock` (the no-delete key, ADR 0002); host_lock keeps a backup from writing meanwhile."""
    path = paths.state_dir / DRILL_FILE
    prev_ok = _previous_ok(path)
    t0 = time.monotonic()
    restic: Restic | None = None
    try:
        restic = Restic.from_secrets(get_secret, host=host, runner=runner, timeout_s=timeout_s)
        with _PrivateUmask(), host_lock(paths.work_dir, wait_s):
            rec = restore_drill(paths, restic, check_subset=check_subset)
    except Exception as exc:
        msg = _job_error(exc)
        rec = DrillRecord(ts=pd.Timestamp.now("UTC"), ok=False, duration_s=round(time.monotonic() - t0, 1),
                          error=(restic.redact(msg) if restic else msg)[:800])
    rec.last_ok_ts = rec.ts if rec.ok else prev_ok
    _record(path, rec)
    if not rec.ok:
        why = (rec.error or "; ".join(rec.problems)[:800]).removeprefix(f"{RUNBOOK}: ")
        log.error("restore drill failed: %s", why)
        raise BackupError(f"{RUNBOOK}: restore drill failed: {why}")
    log.info("restore drill ok: %d files verified", rec.files)
    return {"files": rec.files, "snapshot": rec.snapshot}


# ------------------------------------------------------------------------------------------------ CLI
def main(argv: list[str], *, get_secret: Callable[[str], str | None] | None = None, settings: Any = None,
         runner: Runner = subprocess.run, state_dir: str | Path = "state") -> int:
    """`run.py backup [--init|--same-brain]`, `run.py restore --list`, `run.py restore --latest|--snapshot ID --to DIR`,
    `run.py restore-drill`."""
    import argparse

    from goldbot.config import load_settings
    if get_secret is None:
        from goldbot.ops.accounts import get_secret as _gs
        get_secret = _gs
    settings = settings or load_settings()
    b = settings.backup
    paths = BackupPaths.from_settings(settings, state_dir)
    cmd, rest = (argv[0], argv[1:]) if argv else ("", [])
    try:
        if cmd == "backup":
            if rest[:1] == ["--init"]:
                try:
                    init_repository(Restic.from_secrets(get_secret, host=b.host, runner=runner, timeout_s=b.timeout_s))
                except BackupError as exc:
                    # a local repository says "already exists", the S3 backend "already initialized"
                    if not any(w in str(exc) for w in ("already exists", "already initialized")):
                        raise
                    raise BackupError("the repository already exists, nothing was changed. On a rebuilt brain, restore "
                                      f"from it before the first backup ({RUNBOOK})") from None
                print("restic repository created (keep the restic password in your password manager)")
                return 0
            print(json.dumps(backup_job(paths, get_secret, host=b.host, runner=runner, timeout_s=b.timeout_s,
                                        same_brain=rest[:1] == ["--same-brain"]), indent=1))
            return 0
        if cmd == "restore":
            ap = argparse.ArgumentParser(prog="python -m goldbot.ops.run restore")
            g = ap.add_mutually_exclusive_group(required=True)
            g.add_argument("--latest", action="store_true")
            g.add_argument("--snapshot", help="an id from --list")
            g.add_argument("--list", action="store_true", help="this brain's snapshots, newest first; restores nothing")
            ap.add_argument("--to", help="an empty directory")
            a = ap.parse_args(rest)
            restic = Restic.from_secrets(get_secret, host=b.host, runner=runner, timeout_s=b.timeout_s)
            if a.list:
                for sid, at in list_snapshots(restic):
                    print(f"{sid}  {at:%Y-%m-%d %H:%M} UTC")
                return 0
            if not a.to:
                raise BackupError("--to DIR is needed: an empty directory")
            with _PrivateUmask():
                root = restore(restic, Path(a.to), "latest" if a.latest else a.snapshot)
            problems = verify_restore(root)
            print(_contents(root))
            for p in problems:
                print(f"PROBLEM {p}")
            print(f"restored to {root}: {'verified' if not problems else f'{len(problems)} problem(s)'}")
            return 1 if problems else 0
        if cmd == "restore-drill":
            print(json.dumps(drill_job(paths, get_secret, host=b.host, check_subset=b.check_subset, runner=runner,
                                       timeout_s=b.timeout_s), indent=1))
            return 0
    except BackupError as exc:
        print(f"error: {exc}")
        return 1
    print(__doc__)
    return 1


__all__ = ["BackupError", "ResticNotConfigured", "Retention", "BackupPaths", "Restic", "retention_args", "host_lock", "last_prune", "list_snapshots", "private_dir",
           "snapshot_sqlite", "build_snapshot", "verify_restore", "verify_models", "run_backup", "backup_job",
           "restore", "restore_drill", "drill_job", "BackupRecord", "DrillRecord", "main"]
