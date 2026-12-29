"""Rebuild one stored monthly review on an operator's request (finding NOV-REVIEW-REBUILD).

    python -m goldbot.ops.run rebuild-monthly-review --month YYYY-MM [--dry-run] [--state DIR]

The `monthly_review` job builds a month once: a later tick rebuilds only a build that raised, so a month reviewed before
a fix keeps its wrong verdict (November 2026: the tie-out left out orders that timed out on send but filled). This
command runs the job's own build (`build_monthly_review`) again for the one month named:

* Refused, with nothing changed: a month that is not over, a month with no stored review, while the job itself runs (its
  lock), as root or another user than the owner of state/aux.db, and when the month's issue cannot be looked up (no
  github-token, GitHub down). A build that raises keeps the stored review.
* The replaced version stays whole in the new row (`earlier`, each with `replaced_utc`), written in one transaction; a
  rebuild that finds nothing new stores nothing. No other month is read or written.
* No broker or bridge is asked: the tie-out reads the balance snapshots, records and deals already in state/. Missing
  ones never read as reconciled: no snapshot is `no_data`, and trading days the snapshots do not span are a reason, as in the
  job. What is only known on the day of the first review (hosting, trial budget, job
  states, equity) is kept from it, and so is its list of accounts.
* The month's open issue gets one comment with the rebuilt verdicts (no amounts), and is closed when no flag is left. With
  no open issue one is opened only for a flag the replaced version did not have. No Telegram message: the owner had
  this month's. What never went out in the first place goes out as rebuilt, through the job's own retry. A comment
  that fails exits 1; running the command again posts it.

Exit 0: done (or nothing new); 1: the build or the issue update failed; 2: refused.
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Protocol

import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.config import Settings
from goldbot.db.connection import Database, db_path
from goldbot.ops.github_issues import GitHubError
from goldbot.ops.monthly_review import (
    IssueOpener,
    MonthlyReview,
    build_monthly_review,
    format_issue,
    format_message,
    issue_sink,
    issue_title,
    load_review,
    month_window,
    post_issue,
    send_review,
    store_review,
)
from goldbot.ops.scheduler import JobBusy, job_lock, job_lock_path
from goldbot.research.daily_review import scrub
from goldbot.telegram.entry_text import account_name

log = logging.getLogger("goldbot.monthly_rebuild")


class RebuildRefused(RuntimeError):
    """The month must not be rebuilt here and now; nothing was changed."""


class IssueTracker(IssueOpener, Protocol):
    """`GitHubIssues` on the brain, a recorder in tests."""

    def find_open(self, label: str, title_prefix: str) -> int | None: ...

    def comment(self, number: int, body: str) -> str: ...

    def close_issue(self, number: int) -> None: ...


class Rebuild(FrozenRecord):
    before: MonthlyReview
    review: MonthlyReview
    stored: bool                                   # False: a dry run, or the build found nothing new
    problem: str | None = None                     # the review is stored, its issue is not up to date


def _content(r: MonthlyReview) -> MonthlyReview:
    """What the review says, without when it was built, sent or replaced."""
    return r.model_copy(update={"as_of_utc": pd.Timestamp(0, tz="UTC"), "posted": {}, "earlier": [],
                                "replaced_utc": None})


def rebuild_month(*, settings: Settings, state_dir: str | Path, month: str, account_ids: list[str], trials: Any,
                  sink: IssueTracker | None, now: pd.Timestamp | None = None, dry_run: bool = False) -> Rebuild:
    """Rebuild `month` (module docstring). Raises RebuildRefused, or whatever the build raises, with nothing changed."""
    sd = Path(state_dir)
    now = pd.Timestamp.now("UTC") if now is None else now
    if now < month_window(month)[1]:
        raise RebuildRefused(f"{month} is not over (UTC): the job reviews it on the 1st of the next month")
    try:
        path = job_lock_path(sd, "monthly_review")
        with job_lock(path) as held:
            if not held:
                raise RebuildRefused(f"cannot take {path}: it runs only where it can prove the job is not running")
            return _rebuild(settings, sd, month, account_ids, trials, sink, now, dry_run)
    except JobBusy:
        raise RebuildRefused("the monthly_review job is running (its lock is held); wait for it to finish") from None


def _rebuild(settings: Settings, sd: Path, month: str, account_ids: list[str], trials: Any,
             sink: IssueTracker | None, now: pd.Timestamp, dry_run: bool) -> Rebuild:
    before = load_review(sd, month)
    if before is None:
        raise RebuildRefused(f"no stored review of {month}: only a month the job has reviewed can be rebuilt")
    label = settings.monthly_review.issue_label
    had_issue = before.posted.get("issue") == "posted"
    number = None
    if had_issue and not dry_run:                  # looked up first: a rebuild that cannot tell the issue changes nothing
        if sink is None:
            raise RebuildRefused("no github-token in the keyring: the month's issue would keep the old verdict")
        try:
            number = sink.find_open(label, issue_title(month))
        except GitHubError as exc:
            raise RebuildRefused(f"the month's issue could not be looked up ({exc})") from None
    r = build_monthly_review(settings=settings, state_dir=sd, month=month, now=now, account_ids=account_ids,
                             trials=trials, rebuild_of=before)
    modes = {a.account_id: a.mode for a in r.accounts}
    known = [a if a.mode else a.model_copy(update={"mode": modes.get(a.account_id)}) for a in before.accounts]
    # a mode the earlier release did not record is nothing new
    changed = _content(r) != _content(before.model_copy(update={"accounts": known}))
    if changed:
        replaced = before.model_copy(update={"earlier": [], "replaced_utc": now})
        r = r.model_copy(update={"earlier": [*before.earlier, replaced],
                                 "posted": {**before.posted, **({"rebuild": "pending"} if had_issue else {})}})
    else:
        r = before
    if dry_run:
        return Rebuild(before=before, review=r, stored=False)
    db = Database.open(sd, "aux")
    if changed:
        store_review(db, r)                        # stored before anything goes out, as the job does
    try:
        if not r.sent():
            r = send_review(db, sd, r, sink, label)
        if r.posted.get("rebuild") in ("pending", "commented"):
            r = _answer_issue(db, sd, r, sink, label, number)
    except Exception as exc:                       # noqa: BLE001 - the row is replaced already: never "the old one stands"
        log.warning("monthly rebuild: %s is stored, its issue is not up to date (%s)", month, type(exc).__name__)
        why = str(exc) if isinstance(exc, GitHubError) else type(exc).__name__
        return Rebuild(before=before, review=r, stored=changed, problem=f"the review is stored, but the state of its "
                       f"issue is not up to date or not recorded ({why}); run the command again")
    return Rebuild(before=before, review=r, stored=changed)


def _told_flags(r: MonthlyReview) -> set[str]:
    """The flags of the last replaced version the issue was told (one whose answer never went out does not count)."""
    return next((set(e.flags) for e in reversed(r.earlier) if e.posted.get("rebuild") != "pending"), set())


def _answer_issue(db: Database, sd: Path, r: MonthlyReview, sink: IssueTracker | None, label: str,
                  number: int | None) -> MonthlyReview:
    """Tell the month's issue once (module docstring). The row records each step as it is done, so a second run after a
    failure takes up where the first stopped."""
    def record(**posted: str) -> MonthlyReview:
        new = r.model_copy(update={"posted": {**r.posted, **posted}})
        store_review(db, new)
        return new

    if number is not None and sink is not None:
        if r.posted.get("rebuild") == "pending":
            head = (f"Rebuilt {r.as_of_utc:%Y-%m-%d %H:%M} UTC on an operator's request. This replaces the review of "
                    f"{r.earlier[-1].as_of_utc:%Y-%m-%d %H:%M} UTC, which stays in the record. "
                    + ("Flags remain: this issue stays open." if r.flags else "No flag is left: closing this issue."))
            sink.comment(number, scrub(head) + "\n\n" + format_issue(r, label)[1])
            r = record(rebuild="commented")
        if not r.flags:
            sink.close_issue(number)
    elif r.posted.get("rebuild") == "pending" and set(r.flags) - _told_flags(r):
        # not out: the text waits in the outbox and the job's next tick retries it
        return record(rebuild="posted", issue=post_issue(sd, r, sink, label))
    return record(rebuild="posted")


def _refused_user(state_dir: Path) -> str | None:
    """Why this process must not write state/aux.db (the service's files stay the service user's, as run-job), or None."""
    aux = db_path(state_dir, "aux")
    if not aux.is_file():
        return f"no aux.db in {state_dir.resolve()}: run it from the scheduler's directory (/opt/goldbot)"
    if os.geteuid() == 0:
        return "never as root: run it as the service user (RUNBOOK \"Rebuilding a monthly review\")"
    if aux.stat().st_uid != os.geteuid():
        return f"this user is not the owner of {aux}: run it as the scheduler's user"
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m goldbot.ops.run rebuild-monthly-review",
                                 description="Build one stored monthly review again; the version it replaces is kept.")
    ap.add_argument("--month", required=True, help="YYYY-MM (UTC): a month that is over and has a stored review")
    ap.add_argument("--state", default="state")
    ap.add_argument("--dry-run", action="store_true", help="build and print it; store and send nothing")
    a = ap.parse_args(argv)
    sd = Path(a.state)
    why = (None if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", a.month) else f"--month must be YYYY-MM, got {a.month!r}")
    why = why or _refused_user(sd)
    if why is not None:
        print(f"rebuild refused: {why}", file=sys.stderr)
        return 2
    from goldbot.config import load_settings
    from goldbot.ops.accounts import enabled_accounts
    from goldbot.research.registry import TrialRegistry
    settings = load_settings()
    sink: Any = None if a.dry_run else issue_sink(settings)
    try:
        out = rebuild_month(settings=settings, state_dir=sd, month=a.month, sink=sink, dry_run=a.dry_run,
                            account_ids=[x.account_id for x in enabled_accounts()],
                            trials=TrialRegistry(settings.research.registry))
    except RebuildRefused as exc:
        print(f"rebuild refused: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:                       # noqa: BLE001 - the stored review stands; the operator reads why
        log.error("monthly rebuild: %s failed (%s)", a.month, type(exc).__name__)
        print(f"rebuild failed, the stored review stands: {type(exc).__name__}", file=sys.stderr)
        return 1
    print(format_message(out.review))
    was = {x.account_id: x.tie_out.status for x in out.before.accounts}
    for x in out.review.accounts:
        print(f"{account_name(x.account_id)}: {x.tie_out.status} (was {was.get(x.account_id, 'not reviewed')})")
    print("dry run: nothing stored or sent" if a.dry_run else "stored" if out.stored else "nothing new: not replaced")
    if out.problem:
        print(out.problem, file=sys.stderr)
        return 1
    return 0


__all__ = ["IssueTracker", "Rebuild", "RebuildRefused", "main", "rebuild_month"]
