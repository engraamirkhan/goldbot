"""DEPLOY-SLOT-MISSED: the record of a deploy planned for a time, so one that does not run is told.

A deploy planned for later used to exist only in a note (the box deploy of 2026-12-10 21:00 UTC never ran and nothing said
so). Whoever plans one records it on the brain (state/health_outages.db `deploy_plan`); health's `deploy_slot:<host>`
(goldbot/ops/checks/deploy_slot.py) compares it with what the host runs GRACE_MIN after the time. The record starts
nothing: the deploy itself is still run by hand, by a timer or by goldbot-deploy-all.

Three kinds, at most one open plan of each per host (a new one supersedes it):
  plan      somebody recorded it with the CLI below
  approved  a version approved on Telegram: DeployWatch.approve (goldbot/ops/deploy.py) records it, due at once
  drill     a test of this alert (`--drill`): it says so wherever it is told, and ends by itself DRILL_FOR after it was due
A plan ends as `met`, `superseded`, `cancelled`, `reclaimed` or, a drill, `drilled`.

Restart holds: goldbot-deploy refuses a forward deploy in the windows below, on purpose, so the grace period does not run
inside them (`deadline`).

CLI, as the service user on the brain (in /opt/goldbot):
  python -m goldbot.ops.deploy_slot plan <40-hex sha> --at 2026-12-10T21:00Z --host brain [--host icm-demo ...] [--drill]
  python -m goldbot.ops.deploy_slot show
  python -m goldbot.ops.deploy_slot cancel <host>
"""
from __future__ import annotations

import argparse
import logging
import re
import sqlite3
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Mapping

import pandas as pd

from goldbot.base import FrozenRecord, Record, UtcTimestamp
from goldbot.ops import health_store

if TYPE_CHECKING:
    from goldbot.ops.github_issues import IssueSink

log = logging.getLogger("goldbot.deploy_slot")
NAME = "deploy_slot"
ON_ISSUE = (NAME, "deploy_approval")     # the alerts IssueNotes posts: a plan or a Telegram approval that did not run
BRAIN = "brain"
TABLE = "deploy_plan"
GRACE_MIN = 30                       # goldbot-deploy-all allows a host 10 min; a box's commit is read every 10 min
DRILL_FOR = pd.Timedelta(hours=1)
MAX_AHEAD = pd.Timedelta(days=14)    # a later time is taken for a typing error
SHA = re.compile(r"^[0-9a-f]{40}$")
# goldbot-deploy.sh ENGINE_HOLD, ENGINE_HOLD_FRI and MARKET_FROM_H..MARKET_TO_H (tested): UTC minutes of a weekday
ENGINE_HOLD = ((420, 600), (750, 930))
ENGINE_HOLD_FRI = ((1200, 1320),)
BRIDGE_HOLD = ((420, 1260),)
_DDL = (f"CREATE TABLE IF NOT EXISTS {TABLE} (id INTEGER PRIMARY KEY, host TEXT NOT NULL, sha TEXT NOT NULL, "
        "at_ns INTEGER NOT NULL, planned_ns INTEGER NOT NULL, closed TEXT, closed_ns INTEGER, "
        "kind TEXT NOT NULL DEFAULT 'plan')")
_HAS_KIND = f"SELECT 1 FROM pragma_table_info('{TABLE}') WHERE name = 'kind'"

Closed = Literal["met", "superseded", "cancelled", "reclaimed", "drilled"]
Kind = Literal["plan", "approved", "drill"]


class Plan(FrozenRecord):
    id: int
    host: str                        # "brain", or an MT5 box's name in the brain's drift list (goldbot-drift-<name>)
    sha: str
    at: UtcTimestamp
    planned: UtcTimestamp
    closed: Closed | None = None
    kind: Kind = "plan"

    @property
    def line(self) -> str:
        """Its health line, after "deploy_slot:"."""
        return self.host if self.kind == "plan" else f"{self.kind}:{self.host}"


@contextmanager
def _writing(state_dir: str | Path) -> Iterator[sqlite3.Connection]:
    """The table of 2026-12-30 had no `kind` and one open plan per host. The index keeps its name, so a version from
    before still opens the file after a rollback."""
    with health_store.writing(state_dir, _DDL) as con:
        if con.execute(_HAS_KIND).fetchone() is None:
            con.execute(f"ALTER TABLE {TABLE} ADD COLUMN kind TEXT NOT NULL DEFAULT 'plan'")
            con.execute(f"DROP INDEX IF EXISTS {TABLE}_open")
        con.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {TABLE}_open ON {TABLE} (host, kind) WHERE closed IS NULL")
        yield con


def _utc(ns: int) -> pd.Timestamp:
    return pd.Timestamp(ns, unit="ns", tz="UTC")


def _plans(state_dir: str | Path, where: str, *params: int) -> list[Plan]:
    kind = "kind" if health_store.rows(state_dir, TABLE, _HAS_KIND) else "'plan'"
    got = health_store.rows(state_dir, TABLE, f"SELECT id, host, sha, at_ns, planned_ns, closed, {kind} FROM {TABLE} "
                                              f"WHERE {where} ORDER BY host, id", params)
    return [Plan(id=i, host=h, sha=s, at=_utc(at), planned=_utc(p), closed=c, kind=k) for i, h, s, at, p, c, k in got]


def open_plans(state_dir: str | Path) -> list[Plan]:
    """The plans not ended yet, at most one of each kind per host. Raises sqlite3.Error or ValueError when unreadable."""
    return _plans(state_dir, "closed IS NULL")


def met_since(state_dir: str | Path, since: pd.Timestamp) -> list[Plan]:
    return _plans(state_dir, "closed = 'met' AND closed_ns >= ?", int(since.value))


def plan(state_dir: str | Path, host: str, sha: str, at: pd.Timestamp, *, now: pd.Timestamp, kind: Kind = "plan"
         ) -> Plan | None:
    """Record the plan; returns the host's open plan of the same kind it supersedes, if any."""
    old = next((p for p in open_plans(state_dir) if p.host == host and p.kind == kind), None)
    with _writing(state_dir) as con:
        con.execute(f"UPDATE {TABLE} SET closed = 'superseded', closed_ns = ? WHERE host = ? AND kind = ? AND closed IS NULL",
                    (int(now.value), host, kind))
        con.execute(f"INSERT INTO {TABLE} (host, sha, at_ns, planned_ns, kind) VALUES (?, ?, ?, ?, ?)",
                    (host, sha, int(at.value), int(now.value), kind))
    return old


def close(state_dir: str | Path, plan_id: int, how: Closed, *, now: pd.Timestamp) -> None:
    with _writing(state_dir) as con:
        con.execute(f"UPDATE {TABLE} SET closed = ?, closed_ns = ? WHERE id = ? AND closed IS NULL",
                    (how, int(now.value), plan_id))


def cancel(state_dir: str | Path, host: str, *, now: pd.Timestamp) -> bool:
    """End the host's open plans, of every kind; False when it has none."""
    got = [p for p in open_plans(state_dir) if p.host == host]
    for p in got:
        close(state_dir, p.id, "cancelled", now=now)
    return bool(got)


def _held(minute: int, host: str, engines: bool) -> bool:
    """goldbot-deploy.sh `engine_session` (brain, while an engine is enabled) or `market_hours` (MT5 box)."""
    dow, m = (minute // 1440 + 4) % 7, minute % 1440           # 1970-01-01 was a Thursday
    if not 1 <= dow <= 5 or (host == BRAIN and not engines):
        return False
    spans = BRIDGE_HOLD if host != BRAIN else ENGINE_HOLD + (ENGINE_HOLD_FRI if dow == 5 else ())
    return any(a <= m < b for a, b in spans)


def deadline(at: pd.Timestamp, host: str, *, engines: bool) -> pd.Timestamp:
    """When a deploy due at `at` is late: GRACE_MIN minutes after it, not counting minutes inside a restart hold. A box
    counts as held whether or not the version changes a bridge file (the brain cannot always tell): the later time."""
    t, left = int(at.timestamp()) // 60, GRACE_MIN
    while left:
        left -= not _held(t, host, engines)
        t += 1
    return pd.Timestamp(t * 60, unit="s", tz="UTC")


class _Note(Record):
    reason: str
    at: UtcTimestamp
    tries: int = 0


class IssueNotes:
    """New ON_ISSUE alerts on the program's status issue, beside the Telegram message and whether or not that was
    delivered. The issue is public, so a comment that may have landed is never sent again: only an answer that refuses it
    (an HTTP error status) is retried, every RETRY and at most TRIES posts in all. Without a github-token a note waits
    for KEEP. In memory: a restart drops an unposted note. `sink` returns the poster and the issue number, or None."""

    RETRY, KEEP, TRIES = pd.Timedelta(minutes=10), pd.Timedelta(days=1), 3
    SAME = pd.Timedelta(minutes=15)      # an undelivered Telegram alert is offered again every pass: still the same one

    def __init__(self, sink: Callable[[], tuple[IssueSink, int] | None]) -> None:
        self._sink = sink
        self._waiting: dict[str, _Note] = {}
        self._seen: dict[str, pd.Timestamp] = {}
        self._next: pd.Timestamp | None = None

    def add(self, reasons: Mapping[str, str], now: pd.Timestamp) -> None:
        for n, r in reasons.items():
            if not n.startswith(ON_ISSUE):
                continue
            if n not in self._seen or now - self._seen[n] >= self.SAME:
                self._waiting[n] = _Note(reason=r, at=now)
                self._next = None
            self._seen[n] = now

    def flush(self, now: pd.Timestamp) -> None:
        """Never raises: a note is never worth a health pass."""
        self._waiting = {n: w for n, w in self._waiting.items() if now - w.at < self.KEEP and w.tries < self.TRIES}
        if not self._waiting or (self._next is not None and now < self._next):
            return
        self._next = now + self.RETRY
        try:
            to = self._sink()
        except Exception as exc:                 # noqa: BLE001 - nothing was sent
            log.warning("deploy slot note not posted: %s", type(exc).__name__)
            return
        if to is None:
            log.warning("deploy slot note not posted: no github-token")
            return
        for w in self._waiting.values():
            w.tries += 1
        drill, parts = f"{NAME}:drill:", []
        for head, test in (("A planned or approved deploy did not run", False),
                           ("Drill: a test of the missed-deploy alert, not a fault", True)):
            lines = [f"- {n}: {w.reason}" for n, w in sorted(self._waiting.items()) if n.startswith(drill) is test]
            parts += [f"**{head}**\n\n" + "\n".join(lines)] if lines else []
        try:
            to[0].comment(to[1], "\n\n".join(parts))
        except Exception as exc:                 # noqa: BLE001
            if getattr(exc, "status", None) is not None:
                log.warning("deploy slot note refused by GitHub (%s)", exc)
                return
            log.warning("deploy slot note: no answer (%s), it may have been posted: not sent again", type(exc).__name__)
        self._waiting = {}


def status_issue() -> tuple[IssueSink, int] | None:
    """The status issue as the findings job posts to it (settings findings.status_issue, the keyring's github-token)."""
    from goldbot.config import load_settings
    from goldbot.ops.accounts import get_secret
    from goldbot.ops.github_issues import GitHubIssues
    settings, token = load_settings(), get_secret("github-token")
    return (GitHubIssues(token, settings.daily_review.repo), settings.findings.status_issue) if token else None


# --------------------------------------------------------------------------------------------- CLI
def _refusal(state_dir: str, sha: str, at: pd.Timestamp | None, hosts: list[str], now: pd.Timestamp) -> str | None:
    from goldbot.ops import reclaim
    from goldbot.ops.checks import checkout_drift as drift
    from goldbot.ops.checks import deploy_slot as check
    if not SHA.match(sha):
        return "the version must be the full 40-hex commit id"
    if at is None:
        return "--at must be a time with its zone, e.g. 2026-12-10T21:00Z"
    if at < now - pd.Timedelta(minutes=1) or at > now + MAX_AHEAD:
        return f"--at is in the past or more than {MAX_AHEAD.days} days ahead"
    boxes = [m.group(1) for a in drift.drift_aliases(drift.DRIFT_SSH_CONFIG) if (m := drift.DRIFT_ALIAS.match(a))] \
        if drift.DRIFT_SSH_CONFIG.is_file() else []
    gone = {n for k, r in reclaim.marked(state_dir).items() for n in (k, r.box)}
    for h in hosts:
        if h in gone:
            return f"{h} is recorded as reclaimed (python -m goldbot.ops.reclaim show)"
        if h != BRAIN and h not in boxes:
            return f"unknown host {h!r}: one of {', '.join([BRAIN, *boxes])}"
        runs = check.running(h)
        if runs is not None and check.contains(runs, sha):
            return f"{h} already runs {sha[:8]} or a newer version ({runs[:8]}); a planned rollback cannot be watched"
    return None


def _when(text: str) -> pd.Timestamp | None:
    try:
        t = pd.Timestamp(text)
    except ValueError:
        return None
    return None if pd.isna(t) or t.tzinfo is None else t.tz_convert("UTC")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m goldbot.ops.deploy_slot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="record that a version is to run on a host by a time")
    p.add_argument("sha")
    p.add_argument("--at", required=True, help="UTC time with its zone, e.g. 2026-12-10T21:00Z")
    p.add_argument("--host", action="append", required=True, help="brain, or an MT5 box's drift name; repeatable")
    p.add_argument("--drill", action="store_true", help="a test of the alert: told as one, ends by itself")
    c = sub.add_parser("cancel", help="end the host's open plans, an approved version's and a drill's too")
    c.add_argument("host")
    s = sub.add_parser("show")
    for x in (p, c, s):
        x.add_argument("--state-dir", default="state")
    a = ap.parse_args(argv)
    now = pd.Timestamp.now("UTC")
    if a.cmd == "plan":
        at = _when(a.at)
        why = _refusal(a.state_dir, a.sha, at, a.host, now)
        if why is not None or at is None:
            print(f"refused: {why}", file=sys.stderr)
            return 2
        for h in a.host:
            old = plan(a.state_dir, h, a.sha, at, now=now, kind="drill" if a.drill else "plan")
            print(f"{'DRILL, ' if a.drill else ''}{h}: {a.sha[:8]} planned for {at:%Y-%m-%d %H:%M} UTC; told if it does not run it {GRACE_MIN} min "
                  "later (restart holds not counted)" +
                  (f"; replaces {old.sha[:8]} planned for {old.at:%Y-%m-%d %H:%M} UTC" if old else ""))
        return 0
    if a.cmd == "cancel":
        print(f"cancelled {a.host}" if cancel(a.state_dir, a.host, now=now) else f"no open plan for {a.host}")
        return 0
    for o in (got := open_plans(a.state_dir)):
        print(f"{o.line}: {o.sha[:8]} planned for {o.at:%Y-%m-%d %H:%M} UTC")
    if not got:
        print("no deploy planned")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
