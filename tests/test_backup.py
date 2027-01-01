"""Encrypted off-host backups and the restore drill (goldbot/ops/backup.py; state-store proposal step 2).

restic is mocked by `FakeRestic`, which keeps one snapshot in a local folder with restic's restore layout (the staged
directory's absolute path recreated under --target). The integration test at the end uses a real local restic
repository when the binary is installed."""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.config import ROOT, load_settings
from goldbot.ops import backup as bk
from goldbot.ops import health
from goldbot.ops.health import HealthContext

SECRETS = {
    "restic-repository": "s3:https://nsSECRET.compat.objectstorage.eu-frankfurt-1.oraclecloud.com/bucketSECRET/goldbot",
    "restic-password": "pw-SECRET-correct-horse",
    "restic-s3-access-key": "AKSECRET0123",
    "restic-s3-secret-key": "sk/SECRET+abcdef",
}
RETENTION = bk.Retention(keep_daily=14, keep_weekly=8, keep_monthly=12)   # applied only by the Mac's script
HOST = "goldbot-brain"


EXCLUSIVE_LOCK = {"check", "prune", "forget", "rebuild-index", "repair"}    # restic's exclusive-lock commands
NO_LOCK = {"init", "unlock", "version"}                                    # commands that take no lock at all


class FakeRestic:
    """Stands in for the restic binary: records argv and env, keeps the last backed-up tree, restores it.

    It also models the brain's no-delete key (ADR 0002, incident 2026-10-16-restic-lock-no-delete-key): every command
    that locks leaves its lock file behind, because the key cannot delete it. As in restic, an exclusive lock (check)
    fails on any other lock, a shared lock (backup, restore, stats, snapshots) fails on an exclusive one, and the
    global `--no-lock` takes no lock at all. `unlock` needs delete rights and fails while locks are left."""

    def __init__(self, repo: Path, *, no_delete: bool = True):
        self.repo = repo
        self.no_delete = no_delete
        self.calls: list[list[str]] = []
        self.envs: list[dict[str, str]] = []
        self.fail: dict[str, str] = {}
        self.markers: list[dict[str, str]] = []       # retention marker snapshots (`snapshots --host goldbot-retention`)
        self.taken: list[dict[str, str]] = []         # the brain's own snapshots (`snapshots --host goldbot-brain`)
        self.locks: list[bool] = []                   # left-over lock files: True = exclusive

    @property
    def snap(self) -> Path:
        return self.repo / "snap"

    @staticmethod
    def sub_of(cmd: list[str]) -> str:
        return next(a for a in cmd[1:] if not a.startswith("-"))

    def _lock(self, cmd: list[str], sub: str) -> str | None:
        """None when the command may run; restic's error text otherwise."""
        if "--no-lock" in cmd or sub in NO_LOCK:
            if sub == "unlock" and self.no_delete and self.locks:
                return "Fatal: remove locks/0a1b2c: 403 Forbidden (the key has no OBJECT_DELETE)"
            return None
        exclusive = sub in EXCLUSIVE_LOCK
        if (exclusive and self.locks) or any(self.locks):
            return ("unable to create lock in backend: repository is already locked by PID 9005 on goldbot-brain "
                    "by goldbot (UID 997, GID 997)\nlock was created at 2026-10-16 20:01:02 (52s ago)")
        if self.no_delete:
            self.locks.append(exclusive)
        return None

    def __call__(self, cmd: list[str], *, env: dict[str, str], capture_output: bool, text: bool, timeout: float,
                 check: bool) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(cmd))
        self.envs.append(dict(env))
        sub = self.sub_of(cmd)
        if sub in self.fail:
            return subprocess.CompletedProcess(cmd, 1, "", self.fail[sub])
        locked = self._lock(cmd, sub)
        if locked:
            return subprocess.CompletedProcess(cmd, 1, "", locked)
        out = ""
        if sub == "backup":
            src = Path(cmd[-1])
            shutil.rmtree(self.snap, ignore_errors=True)
            shutil.copytree(src, self.snap / str(src).lstrip("/"))
            self.taken.append({"time": f"2026-12-{len(self.taken) + 1:02d}T22:19:08Z", "id": "abc123def" + "0" * 55,
                               "short_id": f"abc123d{len(self.taken)}"})
            out = "\n".join([json.dumps({"message_type": "status", "percent_done": 1}),
                             json.dumps({"message_type": "summary", "snapshot_id": "abc123def"})])
        elif sub == "restore":
            shutil.copytree(self.snap, Path(cmd[cmd.index("--target") + 1]), dirs_exist_ok=True)
        elif sub == "stats":
            out = json.dumps({"total_size": 123456})
        elif sub == "snapshots":
            out = json.dumps(self.markers if bk.RETENTION_HOST in cmd else self.taken)
        return subprocess.CompletedProcess(cmd, 0, out, "")

    def subcommands(self) -> list[str]:
        return [self.sub_of(c) for c in self.calls]


def _db(path: Path, rows: int = 50) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, isolation_level=None)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY, body TEXT NOT NULL)")
    c.execute("PRAGMA user_version=3")
    c.executemany("INSERT INTO t (body) VALUES (?)", [("x" * 200,) for _ in range(rows)])
    c.close()


def _parquet(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"ts_utc": pd.date_range("2026-10-01", periods=5, freq="min", tz="UTC"), "bid": 1.0}).to_parquet(path)


@pytest.fixture
def brain(tmp_path: Path) -> bk.BackupPaths:
    """A small brain: two databases, state JSON, secrets and heartbeats that must stay out, a model registry with one
    artefact, the brain's own Parquet and release Parquet that must stay out."""
    state, models, data = tmp_path / "state", tmp_path / "models", tmp_path / "data"
    _db(state / "core.db", 400)
    _db(state / "aux.db", 30)
    (state / "orders_icm-demo.json").write_text('{"orders": []}')
    (state / "approvals" / "decided").mkdir(parents=True)
    (state / "approvals" / "decided" / "p1.json").write_text('{"approve": true}')
    (state / "research_registry.jsonl").write_text('{"trial": 1}\n')
    (state / ".secrets.json").write_text(json.dumps(SECRETS))
    (state / "heartbeat_api.json").write_text('{"ts": 1}')
    (state / ".orders.json.123.tmp").write_text("partial")
    models.mkdir()
    art = models / "trend" / "v1.pkl"
    art.parent.mkdir()
    art.write_bytes(b"model-bytes" * 100)
    (models / "registry.json").write_text(json.dumps([{"version": "v1", "artefact": "trend/v1.pkl",
                                                       "sha256": bk.sha256_file(art)}]))
    _parquet(data / "ticks" / "source=icm-demo" / "symbol=XAUUSD" / "year=2026" / "month=10" / "part-a.parquet")
    _parquet(data / "decisions" / "source=icm-demo" / "symbol=XAUUSD" / "year=2026" / "month=10" / "part-b.parquet")
    _parquet(data / "bars_1m" / "source=dukascopy" / "symbol=XAUUSD" / "year=2026" / "month=10" / "part-c.parquet")
    _parquet(data / "features" / "source=icm-demo" / "symbol=XAUUSD" / "year=2026" / "month=10" / "part-d.parquet")
    torn = data / "ticks" / "source=icm-demo" / "symbol=XAUUSD" / "year=2026" / "month=10" / "part-e.parquet"
    torn.write_bytes(b"PAR1 half written")
    return bk.BackupPaths(state_dir=state, models_dir=models, registry=state / "research_registry.jsonl",
                          data_root=data, work_dir=tmp_path / "work")


def _job(brain: bk.BackupPaths, fake: FakeRestic, secrets: dict[str, str] | None = None) -> dict[str, Any]:
    s = SECRETS if secrets is None else secrets
    return bk.backup_job(brain, s.get, host=HOST, runner=fake)


def _record(brain: bk.BackupPaths, name: str = bk.LAST_FILE) -> dict[str, Any]:
    return json.loads((brain.state_dir / name).read_text())


# ------------------------------------------------------------------------------------------------ snapshot set
def test_snapshot_set_holds_state_models_and_own_parquet_but_no_secrets(brain, tmp_path):
    m = bk.build_snapshot(brain, tmp_path / "stage")
    files = set(m["files"])
    assert {"state/core.db", "state/aux.db", "state/orders_icm-demo.json", "state/approvals/decided/p1.json",
            "state/research_registry.jsonl", "models/registry.json", "models/trend/v1.pkl"} <= files
    assert any(f.startswith("data/ticks/source=icm-demo/") and f.endswith("part-a.parquet") for f in files)
    assert any(f.startswith("data/decisions/source=icm-demo/") for f in files)
    assert not any("dukascopy" in f or f.startswith("data/features/") for f in files)      # on releases / derived
    assert not any(".secrets" in f or "heartbeat_" in f or f.endswith(".tmp") or f.endswith("-wal") for f in files)
    assert m["skipped_incomplete"] == ["data/ticks/source=icm-demo/symbol=XAUUSD/year=2026/month=10/part-e.parquet"]
    assert m["dbs"]["state/core.db"] == {"integrity": "ok", "user_version": 3, "rows": {"t": 400}}
    assert m["model_problems"] == []
    assert json.loads((tmp_path / "stage" / bk.MANIFEST).read_text())["files"] == m["files"]


_WRITER = """
import sqlite3, sys
c = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=30)
c.execute("PRAGMA journal_mode=WAL")
i = 0
while True:                      # every transaction writes one row to a and one to b: a == b in any consistent view
    c.execute("BEGIN IMMEDIATE")
    c.execute("INSERT INTO a (v) VALUES (?)", (i,))
    c.execute("INSERT INTO b (v) VALUES (?)", (i,))
    c.execute("COMMIT")
    i += 1
"""


def _count(path: Path, table: str) -> int:
    c = sqlite3.connect(path, timeout=30)
    try:
        return int(c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        c.close()


def test_sqlite_snapshot_is_consistent_while_another_process_writes(tmp_path):
    db = tmp_path / "core.db"
    c = sqlite3.connect(db, isolation_level=None)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE a (v INTEGER)")
    c.execute("CREATE TABLE b (v INTEGER)")
    c.execute("CREATE TABLE pad (x BLOB)")       # a few MB, so the copy takes long enough for writes to interleave
    c.execute("BEGIN")
    c.executemany("INSERT INTO pad VALUES (?)", [(b"\0" * 1024,) for _ in range(4000)])
    c.execute("COMMIT")
    c.close()
    writer = subprocess.Popen([sys.executable, "-c", _WRITER, str(db)])
    try:
        deadline = time.monotonic() + 30
        while _count(db, "a") < 200 and time.monotonic() < deadline:
            time.sleep(0.02)
        copies = []
        for i in range(5):                          # several snapshots, each taken mid-stream
            facts = bk.snapshot_sqlite(db, tmp_path / f"copy{i}.db")
            copies.append(tmp_path / f"copy{i}.db")
            assert facts["integrity"] == "ok"
            assert facts["rows"]["a"] == facts["rows"]["b"] > 0
        assert writer.poll() is None, "the writer was not blocked or killed by the backup"
        live_after = _count(db, "a")
    finally:
        writer.kill()
        writer.wait()
    counts = [_count(p, "a") for p in copies]
    assert counts == sorted(counts) and live_after >= counts[-1] and len(set(counts)) > 1   # writes went on meanwhile
    for p in copies:                                # each copy is one self-contained file
        assert not Path(str(p) + "-wal").exists()
        assert sqlite3.connect(p).execute("PRAGMA journal_mode").fetchone()[0] == "delete"


def test_a_corrupt_live_database_fails_the_backup_before_upload(brain):
    db = brain.state_dir / "aux.db"
    raw = bytearray(db.read_bytes())
    raw[4096: 4096 + 3000] = b"\xff" * 3000      # trash the second page (the table's data)
    db.write_bytes(bytes(raw))
    fake = FakeRestic(brain.work_dir.parent / "repo")
    with pytest.raises(bk.BackupError):
        _job(brain, fake)
    assert "backup" not in fake.subcommands()
    rec = _record(brain)
    assert rec["ok"] is False and "aux.db" in rec["error"]


# ------------------------------------------------------------------------------------------------ restic calls
def test_backup_runs_restic_with_secrets_in_env_only_and_records_the_result(brain, caplog):
    fake = FakeRestic(brain.work_dir.parent / "repo")
    with caplog.at_level(logging.DEBUG):
        out = _job(brain, fake)
    # the first `snapshots`: is this a new brain on an old repository; no `unlock`: the key cannot delete locks
    assert fake.subcommands() == ["snapshots", "backup", "stats", "snapshots"]
    assert out["snapshot"] == "abc123def" and out["repo_bytes"] == 123456
    for env in fake.envs:
        assert env["RESTIC_PASSWORD"] == SECRETS["restic-password"]
        assert env["RESTIC_REPOSITORY"] == SECRETS["restic-repository"]
        assert env["AWS_ACCESS_KEY_ID"] == SECRETS["restic-s3-access-key"]
        assert env["AWS_SECRET_ACCESS_KEY"] == SECRETS["restic-s3-secret-key"]
        assert env["AWS_DEFAULT_REGION"] == "eu-frankfurt-1"
    argv = " ".join(" ".join(c) for c in fake.calls)
    record = (brain.state_dir / bk.LAST_FILE).read_text()
    for value in SECRETS.values():
        assert value not in argv and value not in caplog.text and value not in record
    assert "SECRET" not in argv + caplog.text + record
    rec = _record(brain)
    assert rec["ok"] is True and rec["last_ok_ts"] == rec["ts"] and rec["snapshot_id"] == "abc123def"
    assert rec["dbs"]["state/core.db"]["integrity"] == "ok" and rec["files"] > 5
    backup_call = fake.calls[1]
    assert backup_call[:6] == ["restic", "backup", "--json", "--host", HOST, "--tag"]
    assert fake.calls[2][:3] == ["restic", "--no-lock", "stats"]                   # reads take no lock (ADR 0002)
    assert fake.calls[3][:3] == ["restic", "--no-lock", "snapshots"]
    assert not (brain.work_dir / "snapshot").exists()             # staging removed after the upload


def test_retention_arguments():
    assert bk.retention_args(RETENTION, HOST) == [
        "forget", "--host", HOST, "--tag", "goldbot", "--keep-daily", "14", "--keep-weekly", "8",
        "--keep-monthly", "12", "--prune"]
    s = load_settings().backup
    assert (s.keep_daily, s.keep_weekly, s.keep_monthly) == (14, 8, 12)      # proposal section 7


def test_the_brain_never_forgets_or_prunes(brain, tmp_path, capsys):
    """Append only: backup, drill and restore from the brain never thin the history (retention: the owner's Mac)."""
    fake = FakeRestic(brain.work_dir.parent / "repo")
    _job(brain, fake)
    _job(brain, fake)
    bk.drill_job(brain, SECRETS.get, host=HOST, runner=fake)
    bk.restore(bk.Restic.from_secrets(SECRETS.get, host=HOST, runner=fake), tmp_path / "out")
    base = load_settings()
    settings = base.model_copy(update={
        "data_root": str(brain.data_root),
        "backup": base.backup.model_copy(update={"work_dir": str(brain.work_dir)}),
        "research": base.research.model_copy(update={"models_dir": str(brain.models_dir),
                                                     "registry": str(brain.registry)})})
    for argv in (["backup"], ["restore-drill"]):
        bk.main(argv, get_secret=SECRETS.get, settings=settings, runner=fake, state_dir=brain.state_dir)
    assert len(fake.calls) > 10
    for call in fake.calls:
        assert "forget" not in call and "--prune" not in call and "prune" not in call, call
    assert "retention_args" not in (ROOT / "goldbot" / "ops" / "jobs.py").read_text()


def test_daily_backups_run_on_top_of_the_locks_the_no_delete_key_leaves(brain):
    """The brain's key cannot delete objects, so every `restic backup` leaves its (shared) lock behind. The next
    night's backup takes another shared lock and still runs; nothing else on the brain adds a lock."""
    fake = FakeRestic(brain.work_dir.parent / "repo")
    for _ in range(3):
        assert _job(brain, fake)["snapshot"] == "abc123def"
    assert fake.locks == [False, False, False]                      # one shared lock per backup, none exclusive
    assert "unlock" not in fake.subcommands()


def test_the_retention_marker_is_recorded_and_kept_when_unreadable(brain):
    fake = FakeRestic(brain.work_dir.parent / "repo")
    _job(brain, fake)
    rec = _record(brain)
    assert rec["last_prune_ts"] is None and rec["first_ok_ts"] == rec["ts"]
    fake.markers = [{"time": "2026-09-01T03:00:00.123+02:00"}, {"time": "2026-10-01T03:00:00Z"}]
    _job(brain, fake)
    rec2 = _record(brain)
    assert pd.Timestamp(rec2["last_prune_ts"]) == pd.Timestamp("2026-10-01T03:00:00Z")
    assert rec2["first_ok_ts"] == rec["first_ok_ts"]
    assert fake.calls[-1][1:] == ["--no-lock", "snapshots", "--json", "--host", bk.RETENTION_HOST, "--tag",
                                  bk.RETENTION_TAG]
    fake.fail["snapshots"] = "network down"
    _job(brain, fake)
    assert pd.Timestamp(_record(brain)["last_prune_ts"]) == pd.Timestamp("2026-10-01T03:00:00Z")


_FAKE_RESTIC_SH = """#!/usr/bin/env bash
echo "$*" >> "$CALLS"
if [[ "$1" == backup ]]; then cat > "$CALLS.stdin"; fi
"""


CALENDAR_DONE = """findings:
  - id: CALENDAR-LAST-COPY-WINS
    source: "the earlier versions are recovered from the daily backups"
    check: {fn: manual, params: {done_on: 2027-01-02, evidence: "recovered"}}
"""


def _retention_script(tmp_path: Path, *args: str, role: bool = False, findings: str | None = CALENDAR_DONE) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    fake = tmp_path / "restic"
    fake.write_text(_FAKE_RESTIC_SH)
    fake.chmod(0o755)
    calls = tmp_path / "calls.txt"
    calls.unlink(missing_ok=True)
    role_file = tmp_path / "role"
    role_file.unlink(missing_ok=True)
    if role:
        role_file.write_text("brain\n")
    register = tmp_path / "findings.yaml"
    register.unlink(missing_ok=True)
    if findings is not None:
        register.write_text(findings)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "RESTIC": str(fake), "CALLS": str(calls),
           "GOLDBOT_ROLE_FILE": str(role_file), "GOLDBOT_FINDINGS_FILE": str(register), "RESTIC_REPOSITORY": SECRETS["restic-repository"],
           "RESTIC_PASSWORD": "pw", "AWS_ACCESS_KEY_ID": "ak", "AWS_SECRET_ACCESS_KEY": "sk"}
    p = subprocess.run(["bash", str(ROOT / "scripts" / "backup_retention.sh"), *args], env=env, capture_output=True,
                       text=True, timeout=30, check=False)
    return p, (calls.read_text().splitlines() if calls.exists() else [])


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_retention_script_prunes_with_the_settings_and_uploads_a_marker(tmp_path):
    p, calls = _retention_script(tmp_path)
    assert p.returncode == 0, p.stderr
    s = load_settings().backup
    want = " ".join(bk.retention_args(bk.Retention(keep_daily=s.keep_daily, keep_weekly=s.keep_weekly,
                                                   keep_monthly=s.keep_monthly), s.host))
    assert calls[0] == "unlock" and calls[1] == want
    assert calls[2] == BOX_FORGET
    assert calls[3] == f"backup --stdin --stdin-filename retention.json --host {bk.RETENTION_HOST} --tag {bk.RETENTION_TAG}"
    assert "pruned_utc" in (tmp_path / "calls.txt.stdin").read_text()
    assert calls[4].startswith(f"forget --host {bk.RETENTION_HOST}")


# security M1 on the MT5 box backup (2026-12-07): the boxes' snapshots (tag mt5-box, one restic host per box) are
# thinned too, per box and part, or each weekly multi-GB part would grow the repository without bound
BOX_FORGET = "forget --tag mt5-box --group-by host,tags --keep-daily 7 --keep-weekly 4 --prune"


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_retention_script_thins_the_mt5_box_snapshots_per_box_and_part(tmp_path):
    p, calls = _retention_script(tmp_path)
    assert p.returncode == 0, p.stderr
    assert BOX_FORGET in calls
    p, calls = _retention_script(tmp_path, "--dry-run")
    assert f"{BOX_FORGET} --dry-run" in calls


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_retention_script_refuses_on_a_goldbot_server_and_dry_run_uploads_no_marker(tmp_path):
    p, calls = _retention_script(tmp_path, role=True)
    assert p.returncode == 2 and "refusing" in p.stderr and calls == []
    p, calls = _retention_script(tmp_path, "--dry-run")
    assert p.returncode == 0, p.stderr
    assert all(c.endswith("--prune --dry-run") for c in calls) and not any(c.startswith("backup") for c in calls)


_OPEN_ROW = CALENDAR_DONE.replace("{done_on: 2027-01-02, evidence: \"recovered\"}", "{}")


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
@pytest.mark.parametrize("findings", [
    _OPEN_ROW, _OPEN_ROW + CALENDAR_DONE.split("\n", 1)[1].replace("CALENDAR-LAST-COPY-WINS", "ANOTHER-ROW"),
    CALENDAR_DONE.replace("CALENDAR-LAST-COPY-WINS", "ANOTHER-ROW"), None], ids=["open", "other-done", "no-row", "no-file"])
def test_retention_refuses_to_prune_until_the_calendar_recovery_is_recorded(tmp_path, findings):
    """The backups it deletes hold the only copy of the earlier calendar versions; the dry run deletes nothing."""
    p, calls = _retention_script(tmp_path, findings=findings)
    assert p.returncode == 3 and "recover_calendar_versions.py" in p.stderr and calls == []
    p, calls = _retention_script(tmp_path, "--dry-run", findings=findings)
    assert p.returncode == 0 and len(calls) == 2


def test_the_retention_guard_reads_the_register_as_it_is_written():
    """The guard matches text, so the real row must keep the shape it reads: one `check:` line."""
    row = (ROOT / "config" / "findings.yaml").read_text().split("  - id: CALENDAR-LAST-COPY-WINS\n", 1)[1].split("\n  - id: ")[0]
    assert len([ln for ln in row.splitlines() if ln.startswith("    check: {fn: manual, params: {")]) == 1


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_retention_dry_run_never_unlocks_the_repository(tmp_path):
    """Diagnostics 2026-12-02: `--dry-run` "changes nothing", but `restic unlock` deletes lock files (a brain backup's
    own lock among them, if it judged one stale). The dry run only runs the dry forget; the real run still unlocks."""
    p, calls = _retention_script(tmp_path, "--dry-run")
    assert p.returncode == 0, p.stderr
    assert not any(c.split()[0] == "unlock" for c in calls), calls
    assert len(calls) == 2 and all(c.startswith("forget ") and c.endswith("--prune --dry-run") for c in calls)
    p, calls = _retention_script(tmp_path)
    assert p.returncode == 0, p.stderr
    assert calls[0] == "unlock"


def test_restic_error_output_is_masked_and_the_last_good_backup_is_kept(brain, caplog):
    fake = FakeRestic(brain.work_dir.parent / "repo")
    _job(brain, fake)
    first_ok = _record(brain)["last_ok_ts"]
    fake.fail["backup"] = f"Fatal: unable to open repository at {SECRETS['restic-repository']}: wrong password " \
                          f"{SECRETS['restic-password']}"
    with caplog.at_level(logging.DEBUG), pytest.raises(bk.BackupError) as e:
        _job(brain, fake)
    rec = _record(brain)
    assert rec["ok"] is False and rec["last_ok_ts"] == first_ok
    assert "***" in rec["error"] and "exited 1" in rec["error"]
    for value in SECRETS.values():
        assert value not in rec["error"] and value not in str(e.value) and value not in caplog.text


def test_missing_credentials_name_the_keys_and_record_a_failure(brain):
    fake = FakeRestic(brain.work_dir.parent / "repo")
    partial = {k: v for k, v in SECRETS.items() if k != "restic-password"}
    with pytest.raises(bk.BackupError, match="restic-password"):
        _job(brain, fake, partial)
    assert fake.calls == []
    rec = _record(brain)
    assert rec["ok"] is False and "restic-password" in rec["error"] and rec["last_ok_ts"] is None
    assert SECRETS["restic-s3-secret-key"] not in rec["error"]


# ------------------------------------------------------------------------------------------------ permissions + guards
def test_staging_and_restore_directories_are_owner_only(brain, tmp_path, monkeypatch):
    brain.work_dir.mkdir()
    brain.work_dir.chmod(0o755)                     # an existing, too-open work dir is tightened
    seen: dict[str, int] = {}
    real_build = bk.build_snapshot

    def spy(paths: bk.BackupPaths, dest: Path) -> dict[str, Any]:
        m = real_build(paths, dest)
        seen["stage"] = dest.stat().st_mode & 0o777
        seen["sub"] = (dest / "state").stat().st_mode & 0o777
        seen["umask"] = os.umask(0o022)
        os.umask(seen["umask"])
        return m

    monkeypatch.setattr(bk, "build_snapshot", spy)
    old = os.umask(0o022)
    try:
        fake = FakeRestic(brain.work_dir.parent / "repo")
        _job(brain, fake)
        assert os.umask(0o022) == 0o022              # restored after the job
        assert brain.work_dir.stat().st_mode & 0o777 == 0o700
        assert seen == {"stage": 0o700, "sub": 0o700, "umask": 0o077}
        target = tmp_path / "restore-here"
        target.mkdir()
        target.chmod(0o755)
        bk.restore(bk.Restic.from_secrets(SECRETS.get, host=HOST, runner=fake), target)
        assert target.stat().st_mode & 0o777 == 0o700
        fresh = bk.restore(bk.Restic.from_secrets(SECRETS.get, host=HOST, runner=fake), tmp_path / "a" / "b")
        assert fresh.stat().st_mode & 0o777 == 0o700
    finally:
        os.umask(old)


def test_jsonl_copies_end_at_the_last_newline(brain, tmp_path):
    (brain.state_dir / "research_registry.jsonl").write_text('{"trial": 1}\n{"trial": 2}\n{"tri')
    (brain.state_dir / "closed_trades.jsonl").write_text('{"half')
    m = bk.build_snapshot(brain, tmp_path / "stage")
    assert (tmp_path / "stage" / "state" / "research_registry.jsonl").read_text() == '{"trial": 1}\n{"trial": 2}\n'
    assert (tmp_path / "stage" / "state" / "closed_trades.jsonl").read_text() == ""
    assert (tmp_path / "stage" / "state" / "orders_icm-demo.json").read_text() == '{"orders": []}'
    assert bk.verify_restore(tmp_path / "stage") == []
    assert m["files"]["state/research_registry.jsonl"]["bytes"] == 26


def _month(brain: bk.BackupPaths) -> Path:
    return brain.data_root / "ticks" / "source=icm-demo" / "symbol=XAUUSD" / "year=2026" / "month=10"


def test_a_dedupe_rewrite_mid_copy_is_retried_and_the_new_part_staged(brain, tmp_path, monkeypatch):
    monkeypatch.setattr(bk.time, "sleep", lambda s: None)
    month = _month(brain)
    (month / "part-e.parquet").unlink()
    _parquet(month / "part-f.parquet")
    real = bk._link_or_copy
    state = {"rewritten": False}

    def rewrite_once(src: Path, dst: Path) -> None:
        real(src, dst)
        if not state["rewritten"] and src.parent == month:   # the store deletes every part, then writes the merge
            state["rewritten"] = True
            for f in month.glob("*.parquet"):
                f.unlink()
            _parquet(month / "part-merged.parquet")

    monkeypatch.setattr(bk, "_link_or_copy", rewrite_once)
    m = bk.build_snapshot(brain, tmp_path / "stage")
    ticks = sorted(f for f in m["files"] if f.startswith("data/ticks/"))
    assert ticks == ["data/ticks/source=icm-demo/symbol=XAUUSD/year=2026/month=10/part-merged.parquet"]
    assert m["skipped_partitions"] == []


def test_a_month_caught_mid_dedupe_is_listed_as_skipped(brain, tmp_path, monkeypatch):
    monkeypatch.setattr(bk.time, "sleep", lambda s: None)
    month = _month(brain)
    for f in month.glob("*.parquet"):
        f.unlink()
    (month / "part-merged.parquet").write_bytes(b"PAR1 being written")   # old parts gone, merge not finished
    fake = FakeRestic(brain.work_dir.parent / "repo")
    _job(brain, fake)
    rec = _record(brain)
    assert rec["skipped_partitions"] == [{"partition": "data/ticks/source=icm-demo/symbol=XAUUSD/year=2026/month=10",
                                          "reason": "no complete part (a dedupe rewrite in progress)"}]


def test_verify_restore_refuses_symlinks_and_paths_outside_the_restore_dir(brain, tmp_path):
    root = tmp_path / "stage"
    bk.build_snapshot(brain, root)
    assert bk.verify_restore(root) == []
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    mf = json.loads((root / bk.MANIFEST).read_text())
    mf["files"]["../outside.json"] = {"sha256": bk.sha256_file(outside), "bytes": 2}
    mf["files"]["/etc/hosts"] = {"sha256": "x", "bytes": 1}
    (root / bk.MANIFEST).write_text(json.dumps(mf))
    target = root / "state" / "orders_icm-demo.json"
    target.unlink()
    target.symlink_to(outside)                       # checksum would not matter: the link itself is refused
    problems = bk.verify_restore(root)
    assert any(p.startswith("../outside.json: path escapes") for p in problems)
    assert any(p.startswith("/etc/hosts: path escapes") for p in problems)
    assert "state/orders_icm-demo.json: symlink in the restored tree (refused)" in problems
    assert any(p.startswith("state/orders_icm-demo.json: path escapes") for p in problems)


def test_restic_not_installed_is_a_clear_error(brain):
    def missing(*a: Any, **k: Any) -> Any:
        raise FileNotFoundError("restic")
    with pytest.raises(bk.BackupError, match="not installed"):
        bk.backup_job(brain, SECRETS.get, host=HOST, runner=missing)


def test_init_creates_the_repository(brain):
    fake = FakeRestic(brain.work_dir.parent / "repo")
    bk.init_repository(bk.Restic.from_secrets(SECRETS.get, host=HOST, runner=fake))
    assert fake.calls == [["restic", "init"]]


# ------------------------------------------------------------------------------------------------ a rebuilt brain
def _empty_brain(tmp_path: Path) -> bk.BackupPaths:
    """What the bootstrap leaves: the folders, and the secret store with the restic keys."""
    new = tmp_path / "new"
    for d in ("state", "models", "data"):
        (new / d).mkdir(parents=True)
    (new / "state" / ".secrets.json").write_text("{}")
    return bk.BackupPaths(state_dir=new / "state", models_dir=new / "models",
                          registry=new / "state" / "research_registry.jsonl", data_root=new / "data",
                          work_dir=new / "work")


def _settings(paths: bk.BackupPaths) -> Any:
    base = load_settings()
    return base.model_copy(update={
        "data_root": str(paths.data_root),
        "backup": base.backup.model_copy(update={"work_dir": str(paths.work_dir), "host": HOST}),
        "research": base.research.model_copy(update={"models_dir": str(paths.models_dir),
                                                     "registry": str(paths.registry)})})


def test_a_new_brain_never_backs_up_over_the_old_ones_history(brain, tmp_path, capsys):
    """Rebuild drill 2026-12-30: the RUNBOOK's key block ends with `goldbot run backup`. On a rebuilt brain that stored
    an empty snapshot as the newest, `restore --latest` fetched it and said `verified`. A host with no record of a good
    backup therefore refuses while the repository already holds this brain's snapshots; a restore brings the record."""
    fake = FakeRestic(tmp_path / "repo")
    _job(brain, fake)
    new = _empty_brain(tmp_path)
    (new.state_dir / "scheduler.json").write_text("{}")        # services ran for a minute: small, not empty
    for _ in range(2):                                          # its own failed record does not count as one
        with pytest.raises(bk.BackupError, match="restore"):
            _job(new, fake)
    assert len(fake.taken) == 1 and _record(new)["ok"] is False and "Traceback" not in _record(new)["error"]
    settings = _settings(new)
    out = tmp_path / "restored"
    assert bk.main(["restore", "--latest", "--to", str(out)], get_secret=SECRETS.get, settings=settings, runner=fake,
                   state_dir=new.state_dir) == 0
    shutil.copytree(out / "state", new.state_dir, dirs_exist_ok=True)
    (new.state_dir / bk.LAST_FILE).write_text(json.dumps(_record(brain)))     # in every snapshot but the very first
    _job(new, fake)
    assert len(fake.taken) == 2
    assert bk.main(["backup"], get_secret=SECRETS.get, settings=settings, runner=fake, state_dir=new.state_dir) == 0


def test_a_brain_that_lost_only_its_record_can_go_on_with_its_history(brain, tmp_path, capsys):
    fake = FakeRestic(tmp_path / "repo")
    _job(brain, fake)
    (brain.state_dir / bk.LAST_FILE).unlink()
    argv: dict[str, Any] = {"get_secret": SECRETS.get, "settings": _settings(brain), "runner": fake,
                            "state_dir": brain.state_dir}
    assert bk.main(["backup"], **argv) == 1
    assert "--same-brain" in capsys.readouterr().out and len(fake.taken) == 1
    assert bk.main(["backup", "--same-brain"], **argv) == 0
    assert len(fake.taken) == 2


def test_the_refusal_names_both_cases_where_health_cuts_it(brain, tmp_path):
    """`backup_age` shows 200 characters: cut after "restore first", it sent a live brain that lost only its record to a
    restore (review of 77d9e99e)."""
    fake = FakeRestic(tmp_path / "repo")
    _job(brain, fake)
    (brain.state_dir / bk.LAST_FILE).unlink()
    with pytest.raises(bk.BackupError):
        _job(brain, fake)
    shown = health.check_backup_age(_ctx(brain.state_dir)).reason
    assert "rebuilt brain -> restore" in shown and "same brain -> `goldbot run backup --same-brain`" in shown


def test_restore_counts_what_the_snapshot_left_out(tmp_path):
    root = tmp_path / "r"
    root.mkdir()
    m: dict[str, Any] = {"created_utc": "2026-12-29T22:19:08Z", "files": {"state/a.json": {"bytes": 5}}, "dbs": {},
                         "skipped_partitions": [{"partition": "p", "reason": "r"}], "skipped_incomplete": ["a", "b"],
                         "model_problems": ["x", "y", "z"]}
    (root / bk.MANIFEST).write_text(json.dumps(m))
    text = bk._contents(root)
    assert "1 partitions skipped, 2 incomplete files skipped, 3 model problems" in text


def test_an_unreadable_repository_refuses_a_first_backup(tmp_path):
    fake = FakeRestic(tmp_path / "repo")
    fake.fail["snapshots"] = "network down"
    new = _empty_brain(tmp_path)
    (new.state_dir / "scheduler.json").write_text("{}")
    with pytest.raises(bk.BackupError, match="network down"):
        _job(new, fake)
    assert "backup" not in fake.subcommands()


def test_an_empty_backup_is_neither_stored_nor_verified(tmp_path):
    fake = FakeRestic(tmp_path / "repo")
    with pytest.raises(bk.BackupError, match="nothing to back up"):
        _job(_empty_brain(tmp_path), fake)
    assert "backup" not in fake.subcommands()
    root = tmp_path / "old-empty"
    root.mkdir()
    (root / bk.MANIFEST).write_text(json.dumps({"created_utc": "2026-12-30T13:35:07Z", "files": {}, "dbs": {}}))
    assert any("empty" in p for p in bk.verify_restore(root))


def test_restore_says_what_it_restored_and_lists_the_snapshots(brain, tmp_path, capsys):
    """`verified` alone does not say how old or how big the snapshot is, and `--snapshot <id>` needs the ids."""
    fake = FakeRestic(tmp_path / "repo")
    _job(brain, fake)
    _job(brain, fake)
    argv: dict[str, Any] = {"get_secret": SECRETS.get, "settings": _settings(brain), "runner": fake,
                            "state_dir": brain.state_dir}
    capsys.readouterr()
    assert bk.main(["restore", "--list"], **argv) == 0
    rows = capsys.readouterr().out.strip().splitlines()
    assert rows[-2:] == ["abc123d1  2026-12-02 22:19 UTC", "abc123d0  2026-12-01 22:19 UTC"]      # newest first
    assert "restore" not in fake.subcommands()
    out = tmp_path / "out"
    assert bk.main(["restore", "--latest", "--to", str(out)], **argv) == 0
    text = capsys.readouterr().out
    n = len(json.loads((out / bk.MANIFEST).read_text())["files"])
    assert f"{n} files" in text and "2 databases" in text and " GB" in text and "UTC" in text and "verified" in text
    assert bk.main(["restore", "--latest"], **argv) == 1                   # --to is still required
    assert "--to" in capsys.readouterr().out


def test_init_on_an_existing_repository_says_what_to_do_instead(brain, tmp_path, capsys):
    fake = FakeRestic(tmp_path / "repo")
    fake.fail["init"] = ("Fatal: create repository at s3 failed: "
                         "repository master key and config already initialized")
    assert bk.main(["backup", "--init"], get_secret=SECRETS.get, settings=_settings(brain), runner=fake,
                   state_dir=brain.state_dir) == 1
    assert "restore" in capsys.readouterr().out


# ------------------------------------------------------------------------------------------------ restore + drill
def test_restore_drill_restores_and_verifies(brain):
    fake = FakeRestic(brain.work_dir.parent / "repo")
    _job(brain, fake)
    out = bk.drill_job(brain, SECRETS.get, host=HOST, runner=fake)
    assert out["files"] > 5
    assert fake.subcommands()[-2:] == ["restore", "check"]
    restore_call = fake.calls[-2]
    assert restore_call[1:7] == ["--no-lock", "restore", "latest", "--host", HOST, "--tag"]
    assert fake.calls[-1] == ["restic", "--no-lock", "check", "--read-data-subset=5%"]
    rec = _record(brain, bk.DRILL_FILE)
    assert rec["ok"] is True and rec["problems"] == [] and rec["last_ok_ts"] == rec["ts"]
    assert not any(brain.work_dir.glob("drill-*"))                # temp restore removed


def test_restore_drill_restores_program_db_and_its_rows(brain, monkeypatch):
    from goldbot.db import Database
    from goldbot.ledger.models import NewEntry
    from goldbot.ledger.store import Ledger
    Ledger.open(brain.state_dir).add(NewEntry(table="resume_snapshots", key="resume", body="where we are", source="t"))
    seen: list[str | None] = []
    real = bk.verify_restore

    def spy(root):
        db = root / "state" / "program.db"
        if db.is_file():                              # read a copy: opening the restored file would change its checksum
            shutil.copy(db, db.parent.parent / "copy.db")
            seen.append(Ledger(Database(db.parent.parent / "copy.db", "program", migrate=False)).latest_resume())
            (db.parent.parent / "copy.db").unlink()
        else:
            seen.append(None)
        return real(root)
    monkeypatch.setattr(bk, "verify_restore", spy)
    fake = FakeRestic(brain.work_dir.parent / "repo")
    _job(brain, fake)
    bk.drill_job(brain, SECRETS.get, host=HOST, runner=fake)
    assert seen == ["where we are"]
    assert _record(brain, bk.DRILL_FILE)["ok"] is True


def test_restore_drill_runs_after_a_backup_under_the_no_delete_key(brain):
    """Incident 2026-10-16 (docs/incidents/2026-10-16-restic-lock-no-delete-key.md): the first drill on the brain
    failed with `restic check exited 1: unable to create lock in backend: repository is already locked`, because the
    no-delete key leaves every lock behind and `check` wanted an exclusive one. The drill only reads, so every restic
    call it makes runs with `--no-lock` and the drill passes however many locks earlier runs left."""
    fake = FakeRestic(brain.work_dir.parent / "repo")
    _job(brain, fake)
    left = list(fake.locks)
    assert left                                                     # the backup's lock is still there
    for _ in range(2):                                              # weekly drills, back to back
        bk.drill_job(brain, SECRETS.get, host=HOST, runner=fake)
        assert _record(brain, bk.DRILL_FILE)["ok"] is True
    assert fake.locks == left                                       # the drill added no lock
    _job(brain, fake)                                               # and the next nightly backup still runs
    assert _record(brain)["ok"] is True


def test_the_brain_takes_a_lock_only_to_write_a_snapshot(brain, tmp_path):
    """Every restic command the brain runs, except `backup` and `init`, is read-only and runs with `--no-lock`, so
    no lock it cannot delete ever blocks a later command (ADR 0002 update 2026-10-16)."""
    fake = FakeRestic(brain.work_dir.parent / "repo")
    bk.init_repository(bk.Restic.from_secrets(SECRETS.get, host=HOST, runner=fake))
    _job(brain, fake)
    bk.drill_job(brain, SECRETS.get, host=HOST, runner=fake)
    bk.restore(bk.Restic.from_secrets(SECRETS.get, host=HOST, runner=fake), tmp_path / "manual")
    for call in fake.calls:
        sub = FakeRestic.sub_of(call)
        assert (sub in {"backup", "init"}) != ("--no-lock" in call), call
        assert sub not in EXCLUSIVE_LOCK or "--no-lock" in call, call
    assert fake.locks == [False]


def test_a_drill_never_overlaps_a_backup_on_the_same_host(brain):
    """`--no-lock` gives up restic's guard against a concurrent writer, so the brain keeps its own: backup and drill
    share a host-local lock (fcntl) in the work directory. A drill started by hand during the nightly backup waits for
    it and, when the wait runs out, fails with a clear reason instead of checking a half-written snapshot."""
    import fcntl
    fake = FakeRestic(brain.work_dir.parent / "repo")
    _job(brain, fake)
    with open(bk.private_dir(brain.work_dir) / bk.HOST_LOCK, "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        n = len(fake.calls)
        with pytest.raises(bk.BackupError, match="another backup or restore drill is running"):
            bk.drill_job(brain, SECRETS.get, host=HOST, runner=fake, wait_s=0)
        assert _record(brain, bk.DRILL_FILE)["ok"] is False
        with pytest.raises(bk.BackupError, match="another backup or restore drill is running"):
            bk.backup_job(brain, SECRETS.get, host=HOST, runner=fake, wait_s=0)
        assert len(fake.calls) == n                                 # restic never ran
    bk.drill_job(brain, SECRETS.get, host=HOST, runner=fake, wait_s=0)    # released: runs
    assert _record(brain, bk.DRILL_FILE)["ok"] is True


def _snap_root(fake: FakeRestic) -> Path:
    return next(fake.snap.rglob(bk.MANIFEST)).parent


def test_restore_drill_detects_a_corrupted_database(brain):
    fake = FakeRestic(brain.work_dir.parent / "repo")
    _job(brain, fake)
    db = _snap_root(fake) / "state" / "core.db"
    raw = bytearray(db.read_bytes())
    raw[4096: 4096 + 3000] = b"\xff" * 3000
    db.write_bytes(bytes(raw))
    with pytest.raises(bk.BackupError, match="restore drill failed"):
        bk.drill_job(brain, SECRETS.get, host=HOST, runner=fake)
    rec = _record(brain, bk.DRILL_FILE)
    assert rec["ok"] is False and rec["last_ok_ts"] is None
    assert any("state/core.db: integrity_check failed" in p for p in rec["problems"])


def test_integrity_is_checked_even_when_the_checksum_matches(brain, tmp_path):
    """A manifest written for an already corrupt file still fails on integrity_check (not only on the checksum)."""
    fake = FakeRestic(brain.work_dir.parent / "repo")
    _job(brain, fake)
    root = _snap_root(fake)
    db = root / "state" / "core.db"
    raw = bytearray(db.read_bytes())
    raw[4096: 4096 + 3000] = b"\xff" * 3000
    db.write_bytes(bytes(raw))
    mf = json.loads((root / bk.MANIFEST).read_text())
    mf["files"]["state/core.db"]["sha256"] = bk.sha256_file(db)
    (root / bk.MANIFEST).write_text(json.dumps(mf))
    problems = bk.verify_restore(root)
    assert problems and all("core.db" in p for p in problems)
    assert any("integrity_check failed" in p for p in problems)


def test_restore_drill_detects_a_model_checksum_mismatch(brain):
    fake = FakeRestic(brain.work_dir.parent / "repo")
    _job(brain, fake)
    (_snap_root(fake) / "models" / "trend" / "v1.pkl").write_bytes(b"tampered")
    with pytest.raises(bk.BackupError):
        bk.drill_job(brain, SECRETS.get, host=HOST, runner=fake)
    assert any("model v1" in p and "checksum mismatch" in p for p in _record(brain, bk.DRILL_FILE)["problems"])


def test_restore_refuses_a_non_empty_target_and_cli_restores_into_an_empty_one(brain, tmp_path, capsys):
    fake = FakeRestic(brain.work_dir.parent / "repo")
    _job(brain, fake)
    restic = bk.Restic.from_secrets(SECRETS.get, host=HOST, runner=fake)
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "keep.txt").write_text("live")
    with pytest.raises(bk.BackupError, match="not empty"):
        bk.restore(restic, busy)
    assert (busy / "keep.txt").read_text() == "live"
    settings = load_settings().model_copy(update={"research": load_settings().research.model_copy(
        update={"models_dir": str(brain.models_dir), "registry": str(brain.registry)}),
        "data_root": str(brain.data_root)})
    to = tmp_path / "restored"
    rc = bk.main(["restore", "--latest", "--to", str(to)], get_secret=SECRETS.get, settings=settings, runner=fake,
                 state_dir=brain.state_dir)
    assert rc == 0 and "verified" in capsys.readouterr().out
    assert (to / "state" / "core.db").is_file() and (to / "models" / "registry.json").is_file()
    assert not (to / ".restic-restore").exists()


def test_scheduler_jobs_are_registered_with_a_quiet_daily_slot_and_a_weekend_drill():
    from goldbot.ops.jobs import JOBS
    assert {"backup", "restore_drill"} <= set(JOBS)
    sch = load_settings().scheduler
    assert sch.backup.kind == "daily" and sch.backup.at == "22:15"
    assert type(sch).model_fields["backup"].default.at == "22:15"           # the code default matches the yaml
    assert sch.restore_drill.kind == "weekly" and sch.restore_drill.weekday == 6     # Sunday: market closed


def test_the_bounded_tick_record_ends_before_the_backup_turns_overdue():
    """Outage 2026-11-13: tick_record_winter (22:10) ran to 22:47 on copy_ticks timeouts on the single-threaded
    scheduler and job:backup (22:15) failed as overdue. Its whole-run budget, plus one page past it, now ends before
    the backup's overdue mark (slot + JOB_OVERDUE_GRACE_S), for both tick slots."""
    from goldbot.ops.checks._base import JOB_OVERDUE_GRACE_S
    s = load_settings()
    backup = pd.Timestamp(f"2026-11-13 {s.scheduler.backup.at}", tz="UTC")
    for slot in (s.scheduler.tick_record, s.scheduler.tick_record_winter):
        start = pd.Timestamp(f"2026-11-13 {slot.at}", tz="UTC")
        end = start + pd.Timedelta(seconds=s.ticks.job_budget_s + s.ticks.page_limit_s)
        assert end < backup + pd.Timedelta(seconds=JOB_OVERDUE_GRACE_S), slot.at


def test_no_workflow_uploads_database_files():
    """Backups never go to GitHub (public repo): no workflow names a SQLite file or the state directory's backups."""
    for wf in (ROOT / ".github" / "workflows").glob("*.yml"):
        text = wf.read_text()
        assert ".db" not in text.replace(".dbx", ""), f"{wf.name} mentions a .db file"
        assert "restic" not in text and "backup_last" not in text, wf.name


# ------------------------------------------------------------------------------------------------ health
NOW = pd.Timestamp("2026-10-07 14:00", tz="UTC")


def _ctx(tmp_path: Path) -> HealthContext:
    return HealthContext(state_dir=tmp_path, now=NOW, get_secret=lambda k: None)


def _write_backup(tmp_path: Path, hours_ago: float, ok: bool = True, **extra: Any) -> None:
    ts = NOW - pd.Timedelta(hours=hours_ago)
    rec = {"ts": ts.isoformat(), "ok": ok, "last_ok_ts": ts.isoformat() if ok else None, **extra}
    (tmp_path / bk.LAST_FILE).write_text(json.dumps(rec))


@pytest.mark.parametrize("hours,status", [(1, "ok"), (25.9, "ok"), (26.1, "warn"), (71.9, "warn"), (72.1, "fail"),
                                          (200, "fail")])
def test_backup_age_thresholds(tmp_path, hours, status):
    _write_backup(tmp_path, hours)
    c = health.check_backup_age(_ctx(tmp_path))
    assert c.status == status, c.reason


def test_backup_age_no_record_failed_attempt_and_repository_size(tmp_path):
    assert health.check_backup_age(_ctx(tmp_path)).status == "warn"
    good = (NOW - pd.Timedelta(hours=5)).isoformat()
    (tmp_path / bk.LAST_FILE).write_text(json.dumps({"ts": NOW.isoformat(), "ok": False, "last_ok_ts": good,
                                                     "error": "BackupError: restic backup exited 1: ***"}))
    c = health.check_backup_age(_ctx(tmp_path))
    assert c.status == "warn" and "failed" in c.reason and "***" in c.reason
    (tmp_path / bk.LAST_FILE).write_text(json.dumps({"ts": NOW.isoformat(), "ok": False, "last_ok_ts": None,
                                                     "error": "ResticNotConfigured: missing restic-password"}))
    c = health.check_backup_age(_ctx(tmp_path))
    assert c.status == "warn" and "no successful backup" in c.reason and "restic-password" in c.reason
    _write_backup(tmp_path, 2, repo_bytes=16e9)
    c = health.check_backup_age(_ctx(tmp_path))
    assert c.status == "warn" and "20 GB" in c.reason
    (tmp_path / bk.LAST_FILE).write_text("{not json")
    assert health.check_backup_age(_ctx(tmp_path)).status == "warn"
    assert health._alerting("backup_age", "warn")          # a missed night reaches Telegram, not only at 72 h


def test_a_slow_backup_warns_before_restic_cancels_it(tmp_path):
    """Under the no-delete key restic >= 0.16 cannot refresh its lock (the old lock file cannot be deleted) and
    cancels a backup that runs past its refresh deadline (measured 2026-10-16: a 30 min backup failed with
    `context canceled`; ADR 0002 update). A good backup that took 10 min or more warns, while there is still margin."""
    _write_backup(tmp_path, 2, duration_s=540.0)
    assert health.check_backup_age(_ctx(tmp_path)).status == "ok"
    _write_backup(tmp_path, 2, duration_s=660.0)
    c = health.check_backup_age(_ctx(tmp_path))
    assert c.status == "warn" and "11 min" in c.reason and "ADR 0002" in c.reason


def test_restore_drill_health(tmp_path):
    assert health.check_restore_drill(_ctx(tmp_path)).status == "warn"
    f = tmp_path / bk.DRILL_FILE
    f.write_text(json.dumps({"ts": (NOW - pd.Timedelta(days=2)).isoformat(), "ok": True, "files": 12}))
    assert health.check_restore_drill(_ctx(tmp_path)).status == "ok"
    f.write_text(json.dumps({"ts": (NOW - pd.Timedelta(days=9)).isoformat(), "ok": True, "files": 12}))
    assert health.check_restore_drill(_ctx(tmp_path)).status == "warn"
    f.write_text(json.dumps({"ts": NOW.isoformat(), "ok": False, "problems": ["state/core.db: integrity_check failed"]}))
    c = health.check_restore_drill(_ctx(tmp_path))
    assert c.status == "fail" and "integrity_check" in c.reason


def test_unconfigured_restic_health_reasons_name_the_fix_command_and_the_runbook(brain, tmp_path):
    """Found 2026-10-16: the job check cut the error at 160 characters and the owner lost "the RUNBOOK pointer". The
    real scheduler runs both jobs with no restic keys; every owner-facing reason keeps the fix and the pointer."""
    from goldbot.ops.scheduler import Schedule, Scheduler
    clock = [NOW - pd.Timedelta(days=1)]
    sch = Scheduler(brain.state_dir / "scheduler.json", clock=lambda: clock[0])
    sch.add("backup", Schedule(kind="daily", at="03:00"), lambda slot: bk.backup_job(brain, lambda k: None, host=HOST))
    sch.add("restore_drill", Schedule(kind="daily", at="03:00"),
            lambda slot: bk.drill_job(brain, lambda k: None, host=HOST))
    clock[0] = NOW
    assert sorted(sch.run_pending()) == ["backup", "restore_drill"]
    ctx = _ctx(brain.state_dir)
    reasons = {c.name: c.reason for c in health.check_scheduler(ctx)}
    reasons["backup_age"] = health.check_backup_age(ctx).reason
    reasons["restore_drill"] = health.check_restore_drill(ctx).reason
    want = ("RUNBOOK 0.6 'Backups and restore': backups not set up on the brain; run goldbot accounts set <key> for: "
            "restic-repository, restic-password, restic-s3-access-key, restic-s3-secret-key")
    rec = json.loads((brain.state_dir / bk.LAST_FILE).read_text())
    assert rec["error"] == want and len(want) <= 200                  # backup_age shows 200 characters of it
    drill = want.replace(": backups", ": restore drill failed: backups", 1)     # the scheduler's job record says which
    for name, text in (("backup_age", want), ("restore_drill", want), ("job:backup", want), ("job:restore_drill", drill)):
        assert text in reasons[name], (name, reasons[name])
        assert "ResticNotConfigured" not in reasons[name] and "`" not in reasons[name], (name, reasons[name])


def test_backup_prune_health(tmp_path):
    assert health.check_backup_prune(_ctx(tmp_path)).status == "ok"                  # no backup yet
    _write_backup(tmp_path, 1, first_ok_ts=(NOW - pd.Timedelta(days=10)).isoformat())
    c = health.check_backup_prune(_ctx(tmp_path))
    assert c.status == "ok" and "no retention run yet" in c.reason
    _write_backup(tmp_path, 1, first_ok_ts=(NOW - pd.Timedelta(days=46)).isoformat())
    c = health.check_backup_prune(_ctx(tmp_path))
    assert c.status == "warn" and "backup_retention.sh" in c.reason
    _write_backup(tmp_path, 1, last_prune_ts=(NOW - pd.Timedelta(days=44)).isoformat())
    assert health.check_backup_prune(_ctx(tmp_path)).status == "ok"
    _write_backup(tmp_path, 1, last_prune_ts=(NOW - pd.Timedelta(days=46)).isoformat())
    c = health.check_backup_prune(_ctx(tmp_path))
    assert c.status == "warn" and "> 45 d" in c.reason
    assert health._alerting("backup_prune", "warn")


def test_backup_checks_are_in_the_full_report(tmp_path):
    names = {c.name for c in health.run_checks(_ctx(tmp_path)).checks}
    assert {"backup_age", "backup_prune", "restore_drill"} <= names


# ------------------------------------------------------------------------------------------------ real restic
@pytest.mark.integration
@pytest.mark.skipif(shutil.which("restic") is None, reason="restic not installed")
def test_real_restic_round_trip_and_drill(brain, tmp_path):
    repo = tmp_path / "restic-repo"
    secrets = {"restic-repository": str(repo), "restic-password": "integration-pw",
               "restic-s3-access-key": "unused", "restic-s3-secret-key": "unused"}
    bk.init_repository(bk.Restic.from_secrets(secrets.get, host=HOST))
    bk.backup_job(brain, secrets.get, host=HOST)
    bk.drill_job(brain, secrets.get, host=HOST, check_subset="100%")
    assert _record(brain, bk.DRILL_FILE)["ok"] is True
    root = bk.restore(bk.Restic.from_secrets(secrets.get, host=HOST), tmp_path / "out")
    assert bk.verify_restore(root) == []
    assert _count(root / "state" / "core.db", "t") == 400


def test_the_geo_v1_history_rows_copy_is_staged_and_its_half_written_tmp_is_not(brain, tmp_path):
    """SRE re-verify S6 C3: the booked history rows live at state/geo/history-<sha256>.parquet (geo_jobs
    `durable_rows_path`) and are restored with state/; the atomic copy's `*.parquet.tmp` never is."""
    from goldbot.ops import geo_jobs
    sha = "a" * 64
    rows = geo_jobs.durable_rows_path(brain.state_dir, sha)
    _parquet(rows)
    (rows.parent / (rows.name + ".tmp")).write_bytes(b"PAR1 half written")
    files = set(bk.build_snapshot(brain, tmp_path / "stage")["files"])
    assert f"state/geo/history-{sha}.parquet" in files
    assert not any(f.endswith(".parquet.tmp") for f in files)
    assert (tmp_path / "stage" / "state" / "geo" / f"history-{sha}.parquet").read_bytes() == rows.read_bytes()
