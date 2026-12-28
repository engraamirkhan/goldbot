"""An operator rebuilds one stored monthly review (goldbot/ops/monthly_rebuild.py, finding NOV-REVIEW-REBUILD): the job
leaves a built month alone, so a month reviewed before a fix kept its wrong verdict. The rebuild runs the job's build,
keeps the version it replaces, never touches another month, and answers the month's issue instead of opening another."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.config import load_settings
from goldbot.db import Database
from goldbot.ops import monthly_rebuild as rb
from goldbot.ops import monthly_review as mr
from goldbot.ops.github_issues import GitHubError, GitHubIssues
from goldbot.ops.scheduler import job_lock, job_lock_path
from tests.test_monthly_review import ACC, UTC, FakeTrials, RecordingSink, _snap, _trade

SETTINGS = load_settings()
NOW = pd.Timestamp("2026-12-28 12:00", tz=UTC)
ISSUE = 583


class IssueTracker(RecordingSink):
    """The month's issue `number` (None: closed or never opened) and everything done to it."""

    def __init__(self, number: int | None = ISSUE) -> None:
        super().__init__()
        self.number = number
        self.asked: list[tuple[str, str]] = []
        self.comments: list[tuple[int, str]] = []
        self.closed: list[int] = []

    def find_open(self, label: str, title_prefix: str) -> int | None:
        self.asked.append((label, title_prefix))
        return self.number

    def comment(self, number: int, body: str) -> str:
        self.comments.append((number, body))
        return ""

    def close_issue(self, number: int) -> None:
        self.closed.append(number)


def _run_job(state: Path, slot: str = "2026-12-01 06:30", sink: Any = None) -> mr.MonthlyReview:
    r = mr.run_monthly_review(settings=SETTINGS, state_dir=state, slot=pd.Timestamp(slot, tz=UTC), account_ids=[ACC],
                              trials=FakeTrials(12), sink=sink or RecordingSink(), now=pd.Timestamp(slot, tz=UTC))
    assert r is not None
    return r


def _flagged_november(state: Path) -> mr.MonthlyReview:
    """November as the job built it: 40 of the month's 100 is explained by no record it could read."""
    _snap(state, ACC, "2026-10-31 23:25", 1000.0)
    _snap(state, ACC, "2026-11-30 23:25", 1100.0)
    _trade(state, ACC, "2026-11-10 14:00", 60.0, 1)
    r = _run_job(state)
    assert r.status == "flagged" and r.accounts[0].tie_out.status == "unreconciled"
    return r


def _rebuild(state: Path, sink: Any, month: str = "2026-11", **kw: Any) -> rb.Rebuild:
    return rb.rebuild_month(**{"settings": SETTINGS, "state_dir": state, "month": month, "account_ids": [ACC],
                               "trials": FakeTrials(99), "sink": sink, "now": NOW, **kw})


def _stored(state: Path, month: str = "2026-11") -> mr.MonthlyReview:
    r = mr.load_review(state, month)
    assert r is not None
    return r


def _bodies(state: Path) -> dict[str, str]:
    with Database.open(state, "aux").read() as conn:
        return dict(conn.execute("SELECT month, body FROM monthly_reviews").fetchall())


def _notices(state: Path) -> int:
    return len((state / "agent_runs.jsonl").read_text().splitlines())


def test_the_job_keeps_a_built_month_and_a_rebuild_replaces_it_keeping_the_earlier_version(tmp_path):
    first = _flagged_november(tmp_path)
    _trade(tmp_path, ACC, "2026-11-20 14:00", 40.0, 2)                 # the record the first build could not read
    assert _run_job(tmp_path, "2026-12-02 06:30") == first             # the cause: a built month is a no-op
    sink = IssueTracker()
    out = _rebuild(tmp_path, sink)
    r = _stored(tmp_path)
    assert out.stored and r == out.review
    assert r.status == "ok" and r.accounts[0].tie_out.status == "reconciled" and r.as_of_utc == NOW
    [old] = r.earlier
    assert old.replaced_utc == NOW and old.model_copy(update={"replaced_utc": None}) == first
    assert "Rebuilt 2026-12-28" in mr.format_message(r) and "2026-12-01" in mr.format_message(r)
    # the scheduled job still leaves the month alone, and the health check has nothing to say
    assert _run_job(tmp_path, "2026-12-28 13:00") == r
    assert mr.review_problems(tmp_path, NOW + pd.Timedelta("3D")) == []


def test_a_rebuild_that_clears_every_flag_answers_and_closes_the_month_s_issue_and_sends_no_telegram(tmp_path):
    _flagged_november(tmp_path)
    _trade(tmp_path, ACC, "2026-11-20 14:00", 40.0, 2)
    sent = _notices(tmp_path)
    sink = IssueTracker()
    out = _rebuild(tmp_path, sink)
    assert sink.asked == [(SETTINGS.monthly_review.issue_label, "Monthly review 2026-11:")]
    [(number, body)] = sink.comments
    assert number == ISSUE and sink.closed == [ISSUE] and sink.opened == []
    assert "Rebuilt" in body and "2026-12-01 06:30" in body and "reconciled" in body and "1100" not in body
    assert _notices(tmp_path) == sent and out.problem is None
    # again, with nothing new: no second version, no second comment
    sink.number = None
    again = _rebuild(tmp_path, sink, now=NOW + pd.Timedelta("1h"))
    assert not again.stored and len(sink.comments) == 1 and _stored(tmp_path) == out.review


def test_a_rebuild_that_is_still_flagged_comments_and_leaves_the_issue_open(tmp_path):
    _flagged_november(tmp_path)
    _trade(tmp_path, ACC, "2026-11-20 14:00", 10.0, 2)
    sink = IssueTracker()
    _rebuild(tmp_path, sink)
    assert len(sink.comments) == 1 and sink.closed == [] and sink.opened == []
    assert _stored(tmp_path).status == "flagged"


def test_with_the_issue_closed_the_old_flags_are_not_raised_again_but_a_new_one_opens_an_issue(tmp_path):
    _flagged_november(tmp_path)
    _trade(tmp_path, ACC, "2026-11-20 14:00", 10.0, 2)                 # another difference, the same flag
    sink = IssueTracker(None)
    assert _rebuild(tmp_path, sink).stored and sink.opened == [] and sink.comments == []
    _snap(tmp_path, ACC, "2026-11-30 23:26", 1100.0, currency="USD")   # a flag nobody has seen
    out = _rebuild(tmp_path, sink, now=NOW + pd.Timedelta("1h"))
    assert len(sink.opened) == 1 and out.review.posted["issue"] == "posted"
    assert [e.as_of_utc for e in out.review.earlier] == [pd.Timestamp("2026-12-01 06:30", tz=UTC), NOW]


def test_an_unreachable_github_or_no_token_refuses_before_anything_changes(tmp_path):
    _flagged_november(tmp_path)
    before = _bodies(tmp_path)

    class Down(IssueTracker):
        def find_open(self, label: str, title_prefix: str) -> int | None:
            raise GitHubError("GitHub GET /issues: HTTP 503")

    for sink in (Down(), None):
        with pytest.raises(rb.RebuildRefused, match="GitHub|github-token"):
            _rebuild(tmp_path, sink)
    assert _bodies(tmp_path) == before


def test_a_failed_comment_is_reported_and_a_second_run_posts_it_without_another_version(tmp_path):
    _flagged_november(tmp_path)
    _trade(tmp_path, ACC, "2026-11-20 14:00", 40.0, 2)

    class NoComment(IssueTracker):
        def comment(self, number: int, body: str) -> str:
            raise GitHubError("GitHub POST: HTTP 502")

    out = _rebuild(tmp_path, NoComment())
    assert out.stored and out.problem and _stored(tmp_path).status == "ok"
    _run_job(tmp_path, "2026-12-28 13:00", quiet := RecordingSink())
    assert quiet.opened == []                                          # the daily tick opens no second issue
    sink = IssueTracker()
    again = _rebuild(tmp_path, sink, now=NOW + pd.Timedelta("1h"))
    assert again.problem is None and sink.closed == [ISSUE] and len(sink.comments) == 1
    assert len(_stored(tmp_path).earlier) == 1


def test_a_review_whose_issue_never_went_out_is_sent_as_rebuilt(tmp_path):
    _snap(tmp_path, ACC, "2026-10-31 23:25", 1000.0)
    _snap(tmp_path, ACC, "2026-11-30 23:25", 1100.0)
    mr.run_monthly_review(settings=SETTINGS, state_dir=tmp_path, slot=pd.Timestamp("2026-12-01 06:30", tz=UTC),
                          account_ids=[ACC], trials=FakeTrials(0), sink=None)
    _trade(tmp_path, ACC, "2026-11-20 14:00", 100.0, 1)
    sink = IssueTracker(None)
    out = _rebuild(tmp_path, sink)
    assert [t for _, t, _ in sink.opened] == ["Monthly review 2026-11: ok"] and sink.comments == []
    assert out.review.sent() and _notices(tmp_path) == 1


# ------------------------------------------------------------------------------------------------ refusals
def test_a_month_that_is_not_over_or_was_never_reviewed_is_refused_and_no_other_month_changes(tmp_path):
    _flagged_november(tmp_path)
    _snap(tmp_path, ACC, "2026-09-30 23:25", 1000.0)
    _run_job(tmp_path, "2026-11-01 06:30")                             # October, stored beside November
    before = _bodies(tmp_path)
    assert set(before) == {"2026-10", "2026-11"}
    sink = IssueTracker()
    for month, why in (("2026-12", "not over"), ("2027-03", "not over"), ("2026-09", "no stored review")):
        with pytest.raises(rb.RebuildRefused, match=why):
            _rebuild(tmp_path, sink, month)
    assert _bodies(tmp_path) == before and sink.asked == []
    _trade(tmp_path, ACC, "2026-11-20 14:00", 40.0, 2)
    _rebuild(tmp_path, sink)
    assert _bodies(tmp_path)["2026-10"] == before["2026-10"]


def test_a_rebuild_waits_for_nobody_it_is_refused_while_the_job_runs(tmp_path):
    _flagged_november(tmp_path)
    before = _bodies(tmp_path)
    with job_lock(job_lock_path(tmp_path, "monthly_review")), pytest.raises(rb.RebuildRefused, match="running"):
        _rebuild(tmp_path, IssueTracker())
    assert _bodies(tmp_path) == before


def test_a_build_that_fails_keeps_the_stored_review(tmp_path, monkeypatch):
    _flagged_november(tmp_path)
    before = _bodies(tmp_path)

    def broken(**kw: Any) -> mr.MonthlyReview:
        raise OSError("disk")

    monkeypatch.setattr(rb, "build_monthly_review", broken)
    sink = IssueTracker()
    with pytest.raises(OSError):
        _rebuild(tmp_path, sink)
    assert _bodies(tmp_path) == before and sink.comments == []


def test_a_dry_run_stores_and_sends_nothing(tmp_path):
    _flagged_november(tmp_path)
    before = _bodies(tmp_path)
    _trade(tmp_path, ACC, "2026-11-20 14:00", 40.0, 2)
    out = _rebuild(tmp_path, None, dry_run=True)
    assert out.review.status == "ok" and not out.stored and _bodies(tmp_path) == before and _notices(tmp_path) == 1


# ------------------------------------------------------------------------------------------------ missing data
@pytest.mark.parametrize("opening, closing, word", [
    ("2026-10-31 23:25", "2026-11-20 23:25", "end"),                   # the broker host was gone from the 21st
    ("2026-11-05 23:25", "2026-11-30 23:25", "start"),
])
def test_snapshots_that_do_not_span_the_month_never_rebuild_to_reconciled(tmp_path, opening, closing, word):
    _snap(tmp_path, ACC, opening, 1000.0)
    _snap(tmp_path, ACC, closing, 1000.0)                              # nothing moved between the two reads
    assert _run_job(tmp_path).accounts[0].tie_out.status == "reconciled"       # the scheduled build is unchanged
    t = _rebuild(tmp_path, IssueTracker()).review.accounts[0].tie_out
    assert t.status == "unreconciled" and any(word in x for x in t.reasons)


def test_an_account_configured_since_the_month_is_not_added_to_its_review(tmp_path):
    _flagged_november(tmp_path)
    r = _rebuild(tmp_path, IssueTracker(), account_ids=[ACC, "opened-in-december"]).review
    assert [a.account_id for a in r.accounts] == [ACC]


def test_an_account_no_longer_configured_or_without_snapshots_stays_in_the_review_unreconciled(tmp_path):
    _flagged_november(tmp_path)
    with Database.open(tmp_path, "aux").write() as conn:
        conn.execute("DELETE FROM balance_snapshots")
    r = _rebuild(tmp_path, IssueTracker(), account_ids=[]).review
    assert [(a.account_id, a.tie_out.status) for a in r.accounts] == [(ACC, "no_data")] and r.status == "flagged"


def test_figures_only_known_at_the_first_review_are_kept_not_replaced_by_today_s(tmp_path):
    first = _flagged_november(tmp_path)
    later = SETTINGS.model_copy(update={"monthly_review": SETTINGS.monthly_review.model_copy(
        update={"hosting_gbp_month": {"a_new_host": 99.0}})})
    with Database.open(tmp_path, "aux").write() as conn:               # a job failing in late December
        conn.execute("INSERT INTO scheduler_jobs (name, body) VALUES ('backup', ?)",
                     (json.dumps({"last_ok": False, "failures": 3}),))
    r = _rebuild(tmp_path, IssueTracker(), settings=later).review
    assert (r.spend, r.trials, r.reliability) == (first.spend, first.trials, first.reliability)
    assert not any("backup" in f for f in r.flags)


# ------------------------------------------------------------------------------------------------ the command, GitHub
def test_the_command_refuses_a_malformed_month_root_and_a_state_dir_without_a_database(tmp_path, monkeypatch, capsys):
    assert rb.main(["--month", "2026-13", "--state", str(tmp_path)]) == 2
    assert rb.main(["--month", "2026-11", "--state", str(tmp_path / "nowhere")]) == 2
    assert not (tmp_path / "nowhere").exists()
    _flagged_november(tmp_path)
    monkeypatch.setattr(rb.os, "geteuid", lambda: 0)
    assert rb.main(["--month", "2026-11", "--state", str(tmp_path)]) == 2
    assert "root" in capsys.readouterr().err


def test_the_command_prints_the_rebuilt_review(tmp_path, monkeypatch, capsys):
    _flagged_november(tmp_path)
    _trade(tmp_path, ACC, "2026-11-20 14:00", 40.0, 2)
    sink = IssueTracker()
    monkeypatch.setattr(rb, "issue_sink", lambda settings: sink)
    assert rb.main(["--month", "2026-11", "--state", str(tmp_path), "--dry-run"]) == 0
    assert "nothing stored" in capsys.readouterr().out and _stored(tmp_path).status == "flagged"
    assert rb.main(["--month", "2026-11", "--state", str(tmp_path)]) == 0
    assert "icm-demo: reconciled (was unreconciled)" in capsys.readouterr().out
    assert _stored(tmp_path).accounts[0].tie_out.status == "reconciled" and sink.closed == [ISSUE]


def test_the_month_s_open_issue_is_found_by_label_and_title_and_closed(monkeypatch):
    calls: list[tuple[str, str, Any]] = []

    def call(self: GitHubIssues, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        calls.append((method, path, payload))
        return [{"number": 9, "title": "Monthly review 2026-11: FLAGGED", "pull_request": {}},
                {"number": 8, "title": "Monthly review 2026-12: FLAGGED"},
                {"number": 7, "title": "Monthly review 2026-11: FLAGGED"}] if method == "GET" else {}

    monkeypatch.setattr(GitHubIssues, "_call", call)
    gh = GitHubIssues("t", "o/r")
    assert gh.find_open("review-monthly", "Monthly review 2026-11:") == 7
    assert gh.find_open("review-monthly", "Monthly review 2026-10:") is None
    assert "labels=review-monthly" in calls[0][1] and "state=open" in calls[0][1]
    gh.close_issue(7)
    assert calls[-1] == ("PATCH", "/issues/7", {"state": "closed", "state_reason": "completed"})
