"""Research scheduler: the VPS service that runs the nightly cost and quality jobs, the Saturday retrain and the
monthly bounded research loop in the daily break, overnight and at weekends (design: Deployment).

Rules that make it safe to restart at any time:
* every time is UTC; a schedule names the slot, the state file records the last slot each job ran for;
* a job runs at most once per slot, and a job with no history waits for its next slot instead of firing at start;
* after downtime a missed slot is caught up once if it is no older than `max_late`, otherwise it is skipped and
  the skip is recorded (a Saturday retrain should not start on a Wednesday afternoon);
* one job failing never stops the others; the error is recorded and the next slot runs normally;
* job state lives in aux.db (tables scheduler_jobs, scheduler_heartbeat; state store step 3), written under
  BEGIN IMMEDIATE; the heartbeat row carries the whole status document, which health and the VPS updater read
  (`python -m goldbot.db scheduler-status`). state/scheduler.json is imported once, then regenerated after every
  save for the agents' read_state tool and a rolled-back release; a failed export is logged and never stops a job.
  What a rolled-back release wrote there is merged back on the next start (the newer slot per job wins). The
  supervisor does not read any of it;
* a job the code no longer registers loses its state row at start (`prune`), so health does not list a retired job
  (ADR 0066: agents_daily, tv_reconcile) forever;
* a learning job's result carries its output-contract mark (goldbot/ops/learning_contract.py, plan 2026-12-11): a
  run that produced nothing is recorded ok (it did not error) and its mark says WARN, or FAIL on the third in a row.
  The mark is bookkeeping: an error while judging keeps the plain result and the run ok (trading-safety review LOW 3);
* every run also leaves a mark beside its result (JobState.output, goldbot/ops/job_output.py): produced, idle with the
  reason, or nothing. Health WARNs on `job:<name>` after the job's stated days without output; a run is never failed
  by its mark;
* `run-job` (CTO red-team 2026-11-30 item 2, goldbot/ops/run_job.py) runs one job by name for one slot from another
  process, through the same run record (`_execute`): "a failed retrain is recovered the same day", not 7 days later.
  The two never run one job at once: each run takes the job's flock (state/.job-<lock>.lock; jobs sharing one
  function share one lock) without waiting. The service leaves a job whose lock is held to a later poll (no record),
  and a job in CONFLICTS of a job another process is running too; run-job refuses. Neither loses the other's record: a save writes only the jobs
  it changed and reloads the rest from aux.db, and a job's state is reloaded under its lock before it runs. run-job
  refuses an unknown job, a time that is not one of the job's slots, a future slot, a slot older than the job's
  recorded one (the state keeps one slot per job) and a slot that already succeeded unless forced. It ignores
  `max_late` (that is its purpose) and never any guard inside a job (RiskGate, holdout, gates, the market-quiet
  windows).
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import sqlite3
import stat
import time
import traceback
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Literal

import pandas as pd
from pydantic import Field, model_validator

from goldbot.base import FrozenRecord, Record, UtcTimestamp, load_record, load_record_json
from goldbot.config import ScheduleSettings
from goldbot.data.timeutil import epoch_ns
from goldbot.db import Database
from goldbot.db.bookkeeping import (
    SCHEDULER_FILE,
    delete_jobs,
    dual_read,
    export_latest,
    load_jobs,
    save_jobs,
    scheduler_document,
    table_empty,
)
from goldbot.db.import_state import ImportSpec
from goldbot.ops import job_output, learning_contract

log = logging.getLogger("goldbot.scheduler")

HAVE_FLOCK = importlib.util.find_spec("fcntl") is not None    # the brain; not the Windows VPS
LOOK_DAYS = 370                # slot search horizon: a schedule limited to one month a year still finds its slot
JobFn = Callable[[pd.Timestamp], dict[str, Any] | None]


class Schedule(FrozenRecord):
    """daily: every listed weekday at `at`; weekly: `weekday` at `at`; monthly: the first `weekday` of the month
    (or calendar `day` when weekday is None) at `at`. Weekdays are 0=Monday .. 6=Sunday. `months` (1..12) limits any
    kind to those calendar months: a monthly schedule on months 1, 4, 7, 10 runs quarterly."""

    kind: Literal["daily", "weekly", "monthly"]
    at: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    weekdays: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6)
    weekday: int | None = Field(None, ge=0, le=6)
    day: int | None = Field(None, ge=1, le=28)
    months: tuple[int, ...] = tuple(range(1, 13))
    max_late_hours: float = 12.0
    # A job never run (not started, not skipped) runs once for its most recent slot however late: for a quarterly job
    # first seen after its slot, anchoring to that slot would mean no run for a whole quarter (brain 2026-10-31: the
    # since-retired cpcv_quarterly, seen after 2026-10-04, next due 2027-01-03). Only for work idempotent in its period.
    run_if_never_run: bool = False

    @model_validator(mode="after")
    def _check(self) -> "Schedule":
        if self.kind == "weekly" and self.weekday is None:
            raise ValueError("weekly schedule needs weekday")
        if self.kind == "monthly" and (self.weekday is None) == (self.day is None):
            raise ValueError("monthly schedule needs exactly one of weekday (first <weekday> of month) or day")
        if not self.months or any(m < 1 or m > 12 for m in self.months):
            raise ValueError("months must be calendar months 1..12")
        return self

    def _slot_on(self, d: pd.Timestamp) -> pd.Timestamp | None:
        """The slot on calendar day `d` (UTC midnight), if this schedule has one that day."""
        if d.month not in self.months:
            return None
        hh, mm = (int(x) for x in self.at.split(":"))
        slot = d + pd.Timedelta(hours=hh, minutes=mm)
        if self.kind == "daily":
            return slot if d.dayofweek in self.weekdays else None
        if self.kind == "weekly":
            return slot if d.dayofweek == self.weekday else None
        if self.day is not None:
            return slot if d.day == self.day else None
        return slot if d.dayofweek == self.weekday and d.day <= 7 else None

    def last_slot(self, now: pd.Timestamp) -> pd.Timestamp | None:
        """Most recent slot at or before `now` (looks back far enough for monthly and quarterly schedules)."""
        today = now.tz_convert("UTC").normalize()
        for back in range(0, LOOK_DAYS):
            s = self._slot_on(today - pd.Timedelta(days=back))
            if s is not None and s <= now:
                return s
        return None

    def is_slot(self, t: pd.Timestamp) -> bool:
        """True when `t` is one of this schedule's slots."""
        t = t.tz_convert("UTC")
        return self._slot_on(t.normalize()) == t

    def next_slot(self, now: pd.Timestamp) -> pd.Timestamp:
        today = now.tz_convert("UTC").normalize()
        for ahead in range(0, LOOK_DAYS):
            s = self._slot_on(today + pd.Timedelta(days=ahead))
            if s is not None and s > now:
                return s
        raise ValueError(f"no slot within {LOOK_DAYS} days")  # unreachable for valid schedules


def schedule_of(s: ScheduleSettings) -> Schedule:
    """The Schedule of one `scheduler.<job>` setting (goldbot.config.ScheduleSettings)."""
    return Schedule(kind=s.kind, at=s.at, weekdays=tuple(s.weekdays), weekday=s.weekday, day=s.day,
                    months=tuple(s.months), max_late_hours=s.max_late_hours, run_if_never_run=s.run_if_never_run)


class JobState(Record):
    last_slot: UtcTimestamp | None = None      # the slot the job last ran (or was skipped) for
    last_started: UtcTimestamp | None = None
    last_finished: UtcTimestamp | None = None
    last_ok: bool | None = None
    last_error: str | None = None
    last_result: dict[str, Any] | None = None
    output: job_output.OutputMark | None = None   # what the last successful run produced; None: before the marks
    last_skipped: UtcTimestamp | None = None
    runs: int = 0
    failures: int = 0


class Job(Record):
    name: str
    schedule: Schedule
    fn: JobFn
    lock: str                                 # the flock key: jobs running one function share it (`build_scheduler`)


class RunJobRefused(RuntimeError):
    """Why `Scheduler.run_job` would not run: an unknown job, a slot it may not run, the job running elsewhere."""


# Which due jobs wait while another process (a run-job) runs the key job, by job name. Admission rule: only a job that
# reads an artifact the held job rewrites mid-run (it would judge a half-written state), and only with max_late_hours
# >= 12 so a retrain of hours never costs it its slot (tests/test_run_job.py). Never a data-capture, limits or backup
# job: those must run on time whatever else runs (SRE round 2 on 8b52a5a5; a blanket "wait for any lock" was refused).
CONFLICTS: dict[str, frozenset[str]] = {
    "self_retrain": frozenset({"model_watch", "drift_watch"}),   # read the models and filters it replaces
}


class JobBusy(RuntimeError):
    """The job's lock is held: the service or a run-job is running it now."""


def job_lock_path(state_dir: str | Path, lock: str) -> Path:
    return Path(state_dir) / f".job-{lock}.lock"


@contextmanager
def job_lock(path: Path) -> Iterator[bool]:
    """The job's flock, taken without waiting and opened as engine_lock opens its locks (O_NOFOLLOW | O_CLOEXEC, a
    regular file this user owns, mode 0600). Yields True while held; False where it cannot be taken for any reason
    but another holder (no flock on this system, an unwritable state dir): the caller decides. JobBusy when another
    holds it. The kernel releases it when its holder dies, kill -9 included."""
    try:
        import fcntl
    except ImportError:                       # the Windows VPS: no flock
        yield False
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        yield False
        return
    try:
        st = os.fstat(fd)
        held = stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid()
        if held:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise JobBusy(path.name) from None
            except OSError:
                held = False
        yield held
    finally:
        os.close(fd)


def _job_state(raw: dict[str, Any]) -> JobState:
    # next_slot: a field of the pre-database file this release recomputes, not skew from a newer release
    return load_record(JobState, {f: x for f, x in raw.items() if f != "next_slot"}, source="scheduler.json")


def _file_jobs(path: Path) -> tuple[dict[str, JobState], str]:
    text = path.read_text()
    return {k: _job_state(v) for k, v in json.loads(text).get("jobs", {}).items()}, text


def import_scheduler_json(path: Path, conn: sqlite3.Connection) -> int:
    """state/scheduler.json -> scheduler_jobs (each job validated as a JobState), only into an empty table."""
    if not table_empty(conn, "scheduler_jobs"):
        return 0
    jobs, text = _file_jobs(path)
    save_jobs(conn, {k: v.model_dump_json() for k, v in jobs.items()}, status=text)
    return len(jobs)


def merge_scheduler_json(path: Path, conn: sqlite3.Connection) -> int:
    """A file a rolled-back release kept writing: per job, the state with the newer last_slot wins, so a slot that
    release already ran (or skipped) is not run again."""
    jobs, _ = _file_jobs(path)
    have = {k: load_record_json(JobState, b, source="aux.db:scheduler_jobs") for k, b in load_jobs(conn).items()}
    def is_newer(k: str, v: JobState) -> bool:
        if k not in have:
            return True
        mine = have[k].last_slot
        return v.last_slot is not None and (mine is None or v.last_slot > mine)
    newer = {k: v for k, v in jobs.items() if is_newer(k, v)}
    for k, v in newer.items():
        conn.execute("INSERT INTO scheduler_jobs (name, body) VALUES (?, ?) "
                     "ON CONFLICT(name) DO UPDATE SET body = excluded.body", (k, v.model_dump_json()))
    return len(newer)


SCHEDULER_IMPORT = ImportSpec(source="scheduler.json", kind="aux", loader=import_scheduler_json, once=True,
                              backup=True)


class Scheduler:
    """`state_path` is the heartbeat export (state/scheduler.json); the state itself is in aux.db next to it."""

    def __init__(self, state_path: str | Path, clock: Callable[[], pd.Timestamp] | None = None, *,
                 heartbeat: bool = True):
        """`heartbeat` False (run-job): a save writes job rows only, never the service's heartbeat or its export."""
        self.path = Path(state_path)
        self.heartbeat = heartbeat
        self.busy: set[str] = set()          # jobs whose lock another process holds (logged once per hold)
        self.unlocked: set[str] = set()      # jobs that ran without their lock where flock exists (`_note_lock`)
        self.clock = clock or (lambda: pd.Timestamp.now("UTC"))
        self.jobs: dict[str, Job] = {}
        self.db = Database.open(self.path.parent, "aux")
        if self.path.name == SCHEDULER_IMPORT.source:
            dual_read(self.db, SCHEDULER_IMPORT, self.path.parent, merge_scheduler_json,
                      lambda conn: scheduler_document(conn) or "")
        with self.db.connection() as conn:
            self.state: dict[str, JobState] = {k: load_record_json(JobState, b, source="aux.db:scheduler_jobs")
                                               for k, b in load_jobs(conn).items()}

    def add(self, name: str, schedule: Schedule, fn: JobFn, lock: str | None = None) -> None:
        """`lock`: the job's flock key (default its name); jobs running one function pass one key."""
        if name in self.jobs:
            raise ValueError(f"job {name!r} already registered")
        self.jobs[name] = Job(name=name, schedule=schedule, fn=fn, lock=lock or name)
        new = name not in self.state
        if new:
            # first sight of a job: anchor it to the current slot so it waits for the next one (unless it asks to run
            # once for that slot: `run_if_never_run`)
            self.state[name] = JobState(last_slot=None if schedule.run_if_never_run else schedule.last_slot(self.clock()))
        self._save([name] if new else ())

    def prune(self) -> list[str]:
        """Drop the state of every job not registered now (call after the last `add`); returns the names dropped.
        A rolled-back release that still has such a job anchors it to its current slot again, as for a new job."""
        gone = sorted(set(self.state) - set(self.jobs))
        if gone:
            for name in gone:
                del self.state[name]
            with self.db.write() as conn:
                delete_jobs(conn, gone)
            self._save()
            log.info("dropped the state of retired jobs: %s", ", ".join(gone))
        return gone

    def due(self, now: pd.Timestamp) -> list[tuple[Job, pd.Timestamp]]:
        out = []
        for name, job in self.jobs.items():
            slot = job.schedule.last_slot(now)
            st = self.state[name]
            if slot is not None and (st.last_slot is None or slot > st.last_slot or self._first_run(job, st)):
                out.append((job, slot))
        return out

    @staticmethod
    def _first_run(job: Job, st: JobState) -> bool:
        """`run_if_never_run`: the job has neither started nor been skipped for any slot."""
        return job.schedule.run_if_never_run and st.last_started is None and st.last_skipped is None

    def run_pending(self) -> list[str]:
        """Run every job whose slot has arrived; returns the names run (skips are recorded, not returned). A job whose
        lock another process holds (a run-job), or that is in CONFLICTS of a job another process runs, is left to a
        later poll, with no record; logged once per hold."""
        due = self.due(self.clock())
        waits = self._conflicts(due)
        ran = []
        for job, slot in due:
            if job.name in waits:
                if job.name not in self.busy:
                    self.busy.add(job.name)
                    log.info("%s waits for %s (running in another process): looked at again each poll", job.name,
                             waits[job.name])
                continue
            try:
                with job_lock(self._lock_path(job)) as held:
                    self.busy.discard(job.name)
                    self._note_lock(job.name, held)
                    if self._pending(job, slot):
                        ran.append(job.name)
            except JobBusy:
                if job.name not in self.busy:      # once per hold (SRE 6), not every 30 s poll
                    self.busy.add(job.name)
                    log.info("%s is running in another process (its lock is held): looked at again each poll",
                             job.name)
        return ran

    def _note_lock(self, name: str, held: bool) -> None:
        """A lock that cannot be taken where flock exists (an unwritable state dir, a lock path that is not this
        user's file) runs the job unlocked, as before locks existed: a job is never lost to its lock. Never silent: a
        WARNING once per job and the status document's `unlocked` list, which health reports as scheduler:lock."""
        if held or not HAVE_FLOCK:
            self.unlocked.discard(name)
            return
        if name not in self.unlocked:
            self.unlocked.add(name)
            log.warning("%s runs unlocked: it cannot take its lock %s (run-job may run it at the same time)", name,
                        job_lock_path(self.path.parent, self.jobs[name].lock).name)

    def _pending(self, job: Job, slot: pd.Timestamp) -> bool:
        """Under the job's lock: run `slot` (True) or record its skip, unless aux.db (a run-job may have written it)
        shows it no longer due."""
        self._reload(job.name)
        st = self.state[job.name]
        if not (st.last_slot is None or slot > st.last_slot or self._first_run(job, st)):
            return False
        now = self.clock()
        if now - slot > pd.Timedelta(hours=job.schedule.max_late_hours) and not self._first_run(job, st):
            log.warning("skipping %s: slot %s missed by %s", job.name, slot, now - slot)
            st.last_slot, st.last_skipped = slot, now
            self._save([job.name])
            return False
        self._execute(job, slot, st)
        return True

    def _execute(self, job: Job, slot: pd.Timestamp, st: JobState) -> None:
        """One run of `job` for `slot` and its record: the service's and run-job's one path."""
        previous = st.last_result
        st.last_slot, st.last_started = slot, self.clock()
        self._save([job.name])
        log.info("running %s for slot %s", job.name, slot)
        try:
            result = job.fn(slot)
            st.last_ok, st.last_error, st.last_result = True, None, result
        except Exception as exc:   # one job's failure must not take the scheduler down
            st.last_ok, st.failures = False, st.failures + 1
            st.last_error = f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=5)}"[-4000:]
            log.exception("job %s failed", job.name)
        else:
            try:
                st.output = job_output.judge(job.name, result, st.output, self.clock(), slot)
            except Exception:   # noqa: BLE001 - bookkeeping: the run is recorded as finished, with its earlier mark
                log.exception("job %s: output mark not recorded", job.name)
            # a learning job's result carries its output-contract mark (goldbot/ops/learning_contract.py): "a result
            # that publishes 0 / writes 0 rows / changes 0 weights, or has any not_started, is WARN"; judged apart
            # from the run, so a mark that cannot be made never records a successful run as failed
            try:
                st.last_result = learning_contract.annotate(job.name, result, previous, self.clock(), slot)
            except Exception:   # noqa: BLE001 - the plain result stands; health reads the job without a mark
                log.exception("job %s: output-contract mark not recorded", job.name)
        st.runs += 1
        st.last_finished = self.clock()
        self._save([job.name])

    def run_job(self, name: str, slot: pd.Timestamp | None = None, *, force_rerun: bool = False) -> JobState:
        """Run job `name` for `slot` (default: its most recent slot) now through the run record and return its state
        (a failure is recorded there, as in the service); RunJobRefused for what the module docstring lists."""
        job = self.jobs.get(name)
        if job is None:
            raise RunJobRefused(f"unknown job {name!r}; jobs: {', '.join(sorted(self.jobs))}")
        now = self.clock()
        slot = job.schedule.last_slot(now) if slot is None else slot.tz_convert("UTC")
        if slot is None:
            raise RunJobRefused(f"{name} has no slot at or before {now.isoformat()}")
        if slot > now:
            raise RunJobRefused(f"slot {slot.isoformat()} is in the future")
        if not job.schedule.is_slot(slot):
            last = job.schedule.last_slot(now)
            raise RunJobRefused(f"{slot.isoformat()} is not a slot of {name} (its last: "
                                f"{last.isoformat() if last is not None else 'none'})")
        path = self._lock_path(job)
        try:
            with job_lock(path) as held:
                if not held:
                    raise RunJobRefused(f"cannot take {path} (no flock here, or not a file this user owns): run-job "
                                        "runs only where it can prove the scheduler is not running the job")
                self._reload(name)
                st = self.state[name]
                if st.last_slot is not None and slot < st.last_slot:
                    raise RunJobRefused(f"slot {slot.isoformat()} is older than its last recorded slot "
                                        f"{st.last_slot.isoformat()} (the state keeps one slot per job)")
                if self.succeeded(st, slot) and not force_rerun:
                    raise RunJobRefused(f"{name} already succeeded for slot {slot.isoformat()} (finished "
                                        f"{st.last_finished}); --force-rerun runs it again")
                log.warning("run-job %s for slot %s%s", name, slot.isoformat(), " (forced re-run)" if force_rerun else "")
                self._execute(job, slot, st)
                return st
        except JobBusy:
            raise RunJobRefused(f"{name} is running now ({path.name} is held by the scheduler or another run-job); "
                                "try again when it has finished") from None

    @staticmethod
    def succeeded(st: JobState, slot: pd.Timestamp) -> bool:
        """The recorded run of `slot` finished ok (a skip of `slot` after an ok run of an earlier one is no success)."""
        ran = st.last_started is not None and st.last_started >= slot and \
            (st.last_skipped is None or st.last_skipped < st.last_started)
        return st.last_slot == slot and st.last_ok is True and ran

    def _conflicts(self, due: list[tuple[Job, pd.Timestamp]]) -> dict[str, str]:
        """Due job -> the CONFLICTS job another process runs now (its lock held; a lock file that does not exist is
        free and never created here). Probes only when a due job is in a conflict set."""
        names = {job.name for job, _ in due}
        out: dict[str, str] = {}
        for holder, waiting in sorted(CONFLICTS.items()):
            hit = names & waiting
            job = self.jobs.get(holder)
            if not hit or job is None:
                continue
            path = self._lock_path(job)
            if not path.exists():
                continue
            try:
                with job_lock(path):
                    pass
            except JobBusy:
                out.update(dict.fromkeys(hit, holder))
        return out

    def _lock_path(self, job: Job) -> Path:
        return job_lock_path(self.path.parent, job.lock)

    def _reload(self, name: str) -> None:
        """Job `name`'s state as aux.db holds it (another process may have run it since this one read it)."""
        with self.db.connection() as conn:
            row = conn.execute("SELECT body FROM scheduler_jobs WHERE name = ?", (name,)).fetchone()
        if row is not None:
            self.state[name] = load_record_json(JobState, row[0], source="aux.db:scheduler_jobs")

    def status(self) -> dict[str, Any]:
        now = self.clock()
        return {"ts": now.isoformat(), "jobs": {
            n: {**self.state[n].model_dump(mode="json"), "next_slot": self.jobs[n].schedule.next_slot(now).isoformat()}
            for n in self.jobs}}

    def _save(self, changed: Iterable[str] = ()) -> None:
        """Write the `changed` jobs' rows and reload every other job from aux.db in one transaction (so this process's
        older copy never overwrites a run-job's record), then the heartbeat with the status document."""
        now = self.clock()
        mine = set(changed)
        with self.db.write() as conn:
            for n, body in load_jobs(conn).items():
                if n not in mine and n in self.state:
                    self.state[n] = load_record_json(JobState, body, source="aux.db:scheduler_jobs")
            rows = {n: self.state[n].model_dump_json() for n in mine if n in self.state}
            if not self.heartbeat:
                save_jobs(conn, rows, beat=False)
                return
            payload = {"ts": now.isoformat(), "jobs": {
                n: {**s.model_dump(mode="json"), "next_slot": self.jobs[n].schedule.next_slot(now).isoformat() if n in self.jobs else None}
                for n, s in self.state.items()}, **({"unlocked": sorted(self.unlocked)} if self.unlocked else {}),
                # job -> its lock key: goldbot-deploy judges a "running" record by its lock (a stale one is free)
                "locks": {n: j.lock for n, j in self.jobs.items()}}
            doc = json.dumps(payload, indent=1, default=str)
            save_jobs(conn, rows, int(epoch_ns(pd.DatetimeIndex([now]))[0]), status=doc)
        # the compatibility export, after the commit (atomic; never raises: a job must run even if the file is locked)
        export_latest(self.db, SCHEDULER_FILE, self.path, lambda conn: scheduler_document(conn) or doc)

    def run_forever(self, poll_s: float = 30.0) -> None:  # pragma: no cover - service loop
        while True:
            self.run_pending()
            self._save()          # heartbeat
            time.sleep(poll_s)
