"""deploy_slot: a deploy planned for a time, and not run by then, is told (DEPLOY-SLOT-MISSED; the box deploy
planned for 2026-12-10 21:00 UTC never ran and nothing said so)."""
from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pandas as pd
import pytest

from goldbot.ops import deploy_slot as DS
from goldbot.ops import health, reclaim
from goldbot.ops.checks import checkout_drift as CD
from goldbot.ops.checks import deploy_slot as C
from goldbot.ops.github_issues import GitHubError, GitHubIssues
from goldbot.ops.health import AccountRef, AlertPolicy, HealthReport
from goldbot.telegram import bot as botmod
from tests.test_health import make_ctx

A, B, OLD = "a" * 40, "b" * 40, "c" * 40
SLOT = pd.Timestamp("2026-12-10T21:00:00Z")             # a Thursday
MIN = pd.Timedelta(minutes=1)
SCRIPT = Path(__file__).resolve().parents[1] / "goldbot" / "ops" / "linux" / "goldbot-deploy.sh"


@pytest.fixture(autouse=True)
def _history(monkeypatch: pytest.MonkeyPatch) -> None:
    """main is OLD, A, B: a host on B has A too."""
    order = [OLD, A, B]
    monkeypatch.setattr(C, "contains", lambda head, sha: order.index(head) >= order.index(sha) if head in order else None)


def _plan(tmp_path: Path, host: str = "brain", sha: str = A, at: pd.Timestamp = SLOT) -> None:
    DS.plan(tmp_path, host, sha, at, now=at - pd.Timedelta(hours=3))


def _record(tmp_path: Path, result: str, frm: str, to: str, at: pd.Timestamp) -> None:
    f = tmp_path / "deploys.jsonl"
    with f.open("a") as fh:
        fh.write(json.dumps({"ts": f"{at:%Y-%m-%dT%H:%M:%SZ}", "result": result, "from": frm, "to": to}) + "\n")
    os.utime(f, (at.timestamp(), at.timestamp()))


def _window(tmp_path: Path, start: pd.Timestamp) -> None:
    (tmp_path / "deploy_window.json").write_text(json.dumps(
        {"from": int(start.timestamp()), "until": int(start.timestamp()) + 1800, "source": "goldbot-deploy"}))


def _lines(tmp_path: Path, now: pd.Timestamp, commit: str | None = OLD, **kw: Any) -> dict[str, health.Check]:
    kw.setdefault("accounts", [])
    return {c.name: c for c in C.check_deploy_slot(make_ctx(tmp_path, now=now, commit=commit, **kw)) or []}


def _status(tmp_path: Path, now: pd.Timestamp, commit: str | None = OLD, name: str = "deploy_slot:brain", **kw: Any
            ) -> str | None:
    c = _lines(tmp_path, now, commit, **kw).get(name)
    return c.status if c else None


# ------------------------------------------------------------------------------------------------ planned
def test_without_a_plan_there_is_no_line_and_no_file(tmp_path):
    assert C.check_deploy_slot(make_ctx(tmp_path)) is None
    assert not (tmp_path / "health_outages.db").exists()


def test_a_slot_that_did_not_run_warns_after_the_grace_period_and_not_before(tmp_path):
    _plan(tmp_path)
    assert _status(tmp_path, SLOT - MIN) == "ok"
    assert _status(tmp_path, SLOT + 29 * MIN) == "ok"
    c = _lines(tmp_path, SLOT + 30 * MIN)["deploy_slot:brain"]
    assert c.status == "warn" and "aaaaaaaa" in c.reason and "2026-12-10 21:00 UTC" in c.reason
    assert "runs cccccccc" in c.reason and "no attempt" in c.reason and "RUNBOOK" in c.reason


@pytest.mark.parametrize("head", [A, B])
def test_a_host_on_the_version_or_a_newer_one_ran_it_and_a_later_rollback_does_not_reopen_it(tmp_path, head):
    _plan(tmp_path)
    _record(tmp_path, "deployed", OLD, head, SLOT + 5 * MIN)
    assert _status(tmp_path, SLOT + 30 * MIN, head) == "ok"
    assert _status(tmp_path, SLOT + 60 * MIN, OLD) == "ok"
    assert _status(tmp_path, SLOT + pd.Timedelta(days=2), OLD) is None       # told for a day, then gone


def test_a_late_run_ends_the_warning(tmp_path):
    _plan(tmp_path)
    assert _status(tmp_path, SLOT + 40 * MIN) == "warn"
    _record(tmp_path, "deployed", OLD, A, SLOT + 45 * MIN)
    assert _status(tmp_path, SLOT + 50 * MIN, A) == "ok"


def _told(tmp_path: Path, status: str, now: pd.Timestamp) -> None:
    (tmp_path / "health_last.json").write_text(json.dumps(
        {"ts": now.isoformat(), "statuses": {"deploy_slot:brain": status}}))


def test_a_late_deploy_that_rolls_back_is_never_told_as_recovered(tmp_path):
    _plan(tmp_path)
    assert _status(tmp_path, SLOT + 40 * MIN) == "warn"
    _told(tmp_path, "warn", SLOT + 40 * MIN)
    _window(tmp_path, SLOT + 41 * MIN)
    c = _lines(tmp_path, SLOT + 42 * MIN, A)["deploy_slot:brain"]           # HEAD moved, nothing recorded
    assert c.status == "warn" and "in progress" in c.reason
    _record(tmp_path, "deployed", OLD, A, SLOT + 42 * MIN)
    assert _status(tmp_path, SLOT + 43 * MIN, A) == "warn"                  # its restart watcher may still roll back
    _record(tmp_path, "rolled_back", OLD, A, SLOT + 43 * MIN)
    c = _lines(tmp_path, SLOT + 44 * MIN, OLD)["deploy_slot:brain"]
    assert c.status == "warn" and "last attempt: rolled_back" in c.reason
    assert [p.sha for p in DS.open_plans(tmp_path)] == [A]


def test_a_first_attempt_still_running_at_the_deadline_is_not_missed_until_it_ends(tmp_path):
    _plan(tmp_path)
    _told(tmp_path, "ok", SLOT + 29 * MIN)
    _window(tmp_path, SLOT + 28 * MIN)
    assert _status(tmp_path, SLOT + 30 * MIN, A) == "ok" and DS.open_plans(tmp_path)
    _record(tmp_path, "deployed", OLD, A, SLOT + 31 * MIN)
    assert _status(tmp_path, SLOT + 35 * MIN, A) == "ok" and not DS.open_plans(tmp_path)


def test_a_moved_checkout_without_a_record_and_without_a_deploy_did_not_run(tmp_path):
    _plan(tmp_path)
    c = _lines(tmp_path, SLOT + 30 * MIN, A)["deploy_slot:brain"]
    assert c.status == "warn" and "no finished deploy" in c.reason and DS.open_plans(tmp_path)


def test_a_commit_git_cannot_place_is_cant_check_with_what_is_known(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "contains", lambda head, sha: None)
    _plan(tmp_path)
    c = _lines(tmp_path, SLOT + 30 * MIN)["deploy_slot:brain"]
    assert c.status == "warn" and c.reason.startswith("can't check")
    assert "runs cccccccc" in c.reason and "no attempt recorded" in c.reason


def test_the_reason_names_the_last_attempt_of_this_version(tmp_path):
    _plan(tmp_path)
    rows = [{"ts": "2026-12-10T21:02:00Z", "result": "deployed", "to": B},
            {"ts": "2026-12-10T21:03:00Z", "result": "rolled_back", "to": A}, "junk"]
    (tmp_path / "deploys.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n{")
    assert "last attempt: rolled_back" in _lines(tmp_path, SLOT + 30 * MIN)["deploy_slot:brain"].reason


def test_an_unknown_running_version_or_an_unreadable_record_is_cant_check(tmp_path):
    _plan(tmp_path)
    c = _lines(tmp_path, SLOT + 30 * MIN, commit=None)["deploy_slot:brain"]
    assert c.status == "warn" and "can't check" in c.reason
    (tmp_path / "health_outages.db").write_text("not a database, but long enough to be read as one" * 20)
    c = _lines(tmp_path, SLOT)["deploy_slot"]
    assert c.status == "warn" and "can't check" in c.reason


def test_a_newer_plan_supersedes_and_a_cancelled_one_is_gone(tmp_path):
    _plan(tmp_path)
    old = DS.plan(tmp_path, "brain", B, SLOT + pd.Timedelta(days=1), now=SLOT)
    assert old is not None and old.sha == A
    assert _status(tmp_path, SLOT + 60 * MIN) == "ok"                       # only B's slot, tomorrow
    assert DS.cancel(tmp_path, "brain", now=SLOT) and not DS.cancel(tmp_path, "brain", now=SLOT)
    assert _lines(tmp_path, SLOT + pd.Timedelta(days=3)) == {}
    con = sqlite3.connect(tmp_path / "health_outages.db")
    assert con.execute("SELECT closed FROM deploy_plan ORDER BY id").fetchall() == [("superseded",), ("cancelled",)]


# ------------------------------------------------------------------------------------------------ holds
def test_the_grace_period_does_not_run_inside_a_restart_hold():
    def at(s: str, host: str = "brain", engines: bool = True) -> str:
        return f"{DS.deadline(pd.Timestamp(s), host, engines=engines):%a %H:%M}"
    assert at("2026-12-10T08:00Z") == "Thu 10:30"
    assert at("2026-12-10T06:50Z") == "Thu 10:20"                           # ten minutes before the hold, 20 after
    assert at("2026-12-10T08:00Z", engines=False) == "Thu 08:30"            # no engine: nothing is held
    assert at("2026-12-11T20:00Z") == "Fri 22:30"
    assert at("2026-12-10T08:00Z", "icm-demo") == "Thu 21:30"
    assert at("2026-12-12T08:00Z", "icm-demo") == "Sat 08:30"


def test_the_holds_are_the_deploy_scripts():
    sh = SCRIPT.read_text(encoding="utf-8")

    def spans(name: str) -> tuple[tuple[int, int], ...]:
        m = re.search(rf'^{name}="([0-9 -]+)"', sh, re.M)
        assert m
        return tuple((int(a), int(b)) for a, b in (w.split("-") for w in m.group(1).split()))
    hours = [int(m) * 60 for m in re.findall(r"^MARKET_(?:FROM|TO)_H=(\d+)", sh, re.M)]
    assert (spans("ENGINE_HOLD"), spans("ENGINE_HOLD_FRI")) == (DS.ENGINE_HOLD, DS.ENGINE_HOLD_FRI)
    assert (tuple(hours),) == DS.BRIDGE_HOLD


def test_the_brain_is_held_only_while_an_account_has_its_box(tmp_path):
    eight = SLOT.normalize() + pd.Timedelta(hours=8)
    _plan(tmp_path, at=eight)
    acc = [AccountRef(account_id="icm-demo")]
    assert _status(tmp_path, eight + 40 * MIN, accounts=acc) == "ok"
    reclaim.mark(tmp_path, "icm-demo", "provider-stopped", box="mt5-icm2", now=eight)
    assert _status(tmp_path, eight + 40 * MIN, accounts=acc) == "warn"


# ------------------------------------------------------------------------------------------------ MT5 boxes
def _box(monkeypatch: pytest.MonkeyPatch, head: str | None, expected: str | None = None, age: int = 3600) -> None:
    raw = None if head is None else json.dumps(
        {"v": 1, "head": head, "expected": head if expected is None else expected, "head_age_s": age}).encode()
    monkeypatch.setattr(C, "box_report", lambda alias: raw if alias == "goldbot-drift-icm-demo" else None)


@pytest.mark.parametrize("head, want", [(OLD, "warn"), (A, "ok"), (B, "ok"), (None, "warn")])
def test_a_box_is_judged_by_the_commit_it_reports(tmp_path, monkeypatch, head, want):
    _box(monkeypatch, head)
    _plan(tmp_path, "icm-demo")
    c = _lines(tmp_path, SLOT + 30 * MIN, accounts=[AccountRef(account_id="icm-demo")])["deploy_slot:icm-demo"]
    assert c.status == want and ("can't check" in c.reason) == (head is None)


@pytest.mark.parametrize("expected, age, want", [(OLD, 60, "ok"), (A, 60, "ok"), (OLD, 3600, "warn"), ("", 3600, "warn"),
                                                 (A, 3600, "ok")])
def test_a_box_ran_it_only_once_its_own_record_says_so(tmp_path, monkeypatch, expected, age, want):
    _box(monkeypatch, A, expected, age)
    _plan(tmp_path, "icm-demo")
    acc = [AccountRef(account_id="icm-demo")]
    assert _status(tmp_path, SLOT + 30 * MIN, name="deploy_slot:icm-demo", accounts=acc) == want
    assert (DS.open_plans(tmp_path) == []) == (expected == A and age == 3600)


def test_a_reclaimed_box_is_quiet_and_stays_quiet_once_rebuilt_until_the_next_plan(tmp_path, monkeypatch):
    _box(monkeypatch, OLD)
    acc = [AccountRef(account_id="icm-demo")]
    _plan(tmp_path, "icm-demo")
    reclaim.mark(tmp_path, "icm-demo", "provider-stopped", box="mt5-icm2", now=SLOT)
    assert _lines(tmp_path, SLOT - MIN, accounts=acc) == {}
    assert _lines(tmp_path, SLOT + 30 * MIN, accounts=acc) == {}
    reclaim.clear(tmp_path, "icm-demo")                                     # rebuilt: the old slot is not raised
    assert _lines(tmp_path, SLOT + 60 * MIN, accounts=acc) == {}
    later = SLOT + pd.Timedelta(days=5)
    _plan(tmp_path, "icm-demo", B, later)
    assert _status(tmp_path, later + 30 * MIN, name="deploy_slot:icm-demo", accounts=acc) == "warn"


# ------------------------------------------------------------------------------------------------ the CLI
@pytest.fixture
def drift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conf = tmp_path / "drift.conf"
    conf.write_text("Host goldbot-drift-icm-demo\n  HostName x\nHost goldbot-drift-icm-probe\n  HostName y\n")
    monkeypatch.setattr(CD, "DRIFT_SSH_CONFIG", conf)
    monkeypatch.setattr(C, "box_report", lambda alias: None)
    monkeypatch.setattr(C, "repo_commit", lambda: OLD)


def _cli(tmp_path: Path, *args: str) -> int:
    return DS.main([*args, "--state-dir", str(tmp_path)])


def test_the_cli_plans_shows_and_cancels(tmp_path, drift, capsys):
    at = (pd.Timestamp.now("UTC") + pd.Timedelta(hours=5)).floor("min")
    assert _cli(tmp_path, "plan", A, "--at", at.isoformat(), "--host", "brain", "--host", "icm-demo") == 0
    assert {p.host: (p.sha, p.at) for p in DS.open_plans(tmp_path)} == {"brain": (A, at), "icm-demo": (A, at)}
    assert _cli(tmp_path, "plan", B, "--at", at.isoformat(), "--host", "brain") == 0
    assert "replaces aaaaaaaa" in capsys.readouterr().out
    assert _cli(tmp_path, "cancel", "icm-demo") == 0 and _cli(tmp_path, "show") == 0
    assert "brain: bbbbbbbb" in capsys.readouterr().out


@pytest.mark.parametrize("sha, at, host, why", [
    ("aaaaaaaa", "+5h", "brain", "40"), (A, "2026-12-30T21:00", "brain", "zone"), (A, "soon", "brain", "zone"),
    (A, "-5h", "brain", "past"), (A, "+999h", "brain", "14 days"), (A, "+5h", "icm-dmo", "icm-demo, icm-probe"),
    (A, "+5h", "icm-probe", "reclaimed"), (A, "+5h", "mt5-probe2", "reclaimed"),
    (OLD, "+5h", "brain", "already runs")])
def test_the_cli_refuses_what_could_never_be_judged(tmp_path, drift, capsys, sha, at, host, why):
    reclaim.mark(tmp_path, "icm-probe", "provider-stopped", box="mt5-probe2")
    if at[0] in "+-":
        at = (pd.Timestamp.now("UTC") + pd.Timedelta(at)).isoformat()
    assert _cli(tmp_path, "plan", sha, "--at", at, "--host", host) == 2
    assert why in capsys.readouterr().err and DS.open_plans(tmp_path) == []


# ------------------------------------------------------------------------------------------------ told
class _Sink:
    def __init__(self, fail: int = 0, error: Exception | None = None) -> None:
        self.fail, self.calls = fail, 0
        self.error = error or GitHubError("GitHub POST: HTTP 503", status=503)
        self.sent: list[tuple[int, str]] = []

    def comment(self, number: int, body: str) -> str:
        self.calls += 1
        if self.fail:
            self.fail -= 1
            raise self.error
        self.sent.append((number, body))
        return ""

    def open_or_comment(self, label: str, title: str, body: str) -> str:
        raise AssertionError("only the status issue")


def test_the_owner_is_told_on_warn():
    assert health._alerting("deploy_slot:brain", "warn") and health.check_deploy_slot is C.check_deploy_slot


def test_the_issue_note_is_posted_once_and_a_refused_post_is_tried_again():
    sink, notes = _Sink(fail=1), DS.IssueNotes(lambda: (sink, 34))
    notes.add({"deploy_slot:brain": "planned", "deploy_approval": "waits", "bridge:icm-demo": "down"}, SLOT)
    notes.flush(SLOT)
    notes.flush(SLOT + MIN)                                                 # too soon to ask again
    assert sink.sent == []
    notes.flush(SLOT + 10 * MIN)
    notes.flush(SLOT + 30 * MIN)
    [(number, body)] = sink.sent
    assert number == 34 and "deploy_slot:brain: planned" in body and "deploy_approval: waits" in body and "bridge" not in body


@pytest.mark.parametrize("error, calls", [(GitHubError("HTTP 503", status=503), 3), (GitHubError("TimeoutError"), 1),
                                          (RuntimeError("?"), 1)])
def test_a_post_that_may_have_landed_is_never_repeated_and_a_refused_one_at_most_twice(error, calls):
    sink = _Sink(fail=10**6, error=error)
    notes = DS.IssueNotes(lambda: (sink, 34))
    notes.add({"deploy_slot:brain": "planned"}, SLOT)
    for i in range(200):
        notes.flush(SLOT + i * 10 * MIN)
    assert sink.calls == calls


def test_only_an_http_status_marks_a_github_error_as_refused(monkeypatch):
    import urllib.error
    import urllib.request
    raised: list[Exception] = [urllib.error.HTTPError("u", 403, "no", cast(Any, {}), None), TimeoutError(),
                               urllib.error.URLError("reset")]
    for exc, status in zip(raised, (403, None, None)):
        def boom(*a: Any, exc: Exception = exc, **k: Any) -> None:
            raise exc
        monkeypatch.setattr(urllib.request, "urlopen", boom)
        with pytest.raises(GitHubError) as got:
            GitHubIssues("t", "o/r").comment(1, "x")
        assert got.value.status == status


def test_without_a_token_the_note_waits():
    sink: list[tuple[_Sink, int] | None] = [None]
    notes = DS.IssueNotes(lambda: sink[0])
    notes.add({"deploy_slot:brain": "planned"}, SLOT)
    notes.flush(SLOT)
    s = _Sink()
    sink[0] = (s, 34)
    notes.flush(SLOT + 10 * MIN)
    assert len(s.sent) == 1


@pytest.mark.parametrize("broken", [None, "send", "record"])
def test_a_missed_slot_reaches_the_issue_once_whatever_happens_to_telegram(tmp_path, monkeypatch, broken):
    _plan(tmp_path)
    clock = [SLOT + 30 * MIN]

    def checks(ctx: object) -> HealthReport:
        got = C.check_deploy_slot(make_ctx(tmp_path, now=clock[0], commit=OLD, accounts=[])) or []
        return HealthReport(ts=clock[0], status="warn", checks=got)

    class _Bot:
        async def send_message(self, uid: int, text: str) -> None:
            if broken == "send":
                raise RuntimeError("Telegram is down")
            told.append(text)
    told: list[str] = []
    sink = _Sink()
    b = object.__new__(botmod.TelegramBot)
    b.owner_ids, b.state_dir = {1}, str(tmp_path)
    b.health = health.HealthWatch(tmp_path, policy=AlertPolicy(confirm_polls=3, confirm_s=300))
    b.deadman = cast(Any, SimpleNamespace(observe=lambda *a, **k: None))
    b.app = cast(Any, SimpleNamespace(bot=_Bot()))
    b.slot_notes = DS.IssueNotes(lambda: (sink, 34))
    if broken == "record":
        monkeypatch.setattr(b.health, "record", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
        b.health.policy = AlertPolicy()                                     # nothing persists: told at once
    if broken == "send":
        b.health.policy = AlertPolicy()                                     # ... and nothing delivered is recorded
    monkeypatch.setattr(botmod, "run_checks", checks)
    monkeypatch.setattr(botmod.HealthContext, "from_runtime", classmethod(lambda cls, sd: None))
    for _ in range(12):                                                     # one pass a minute
        asyncio.run(b._health_pass())
        clock[0] += MIN
    if broken is None:
        assert len(told) == 1 and "deploy_slot:brain" in told[0]
    assert len(sink.sent) == 1 and "deploy_slot:brain" in sink.sent[0][1]


def test_a_newer_commit_contains_an_older_one_and_an_unknown_one_is_not_judged(tmp_path, monkeypatch):
    import importlib
    import subprocess

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                              check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    shas = []
    for i in range(2):
        git("commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", str(i))
        shas.append(git("rev-parse", "HEAD"))
    monkeypatch.undo()                                                      # the real `contains`, not the fixture's
    mod = importlib.import_module("goldbot.ops.checks.deploy_slot")
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    assert mod.contains(shas[1], shas[0]) is True and mod.contains(shas[0], shas[0]) is True
    assert mod.contains(shas[0], shas[1]) is False
    assert mod.contains(shas[1], A) is None                                 # never fetched: git cannot say
    monkeypatch.setattr(CD, "GIT_TIMEOUT_S", 0.0)
    assert mod.contains(shas[1], shas[0]) is None


# ------------------------------------------------------------------------------------------------ approvals, drills
def _approve(tmp_path: Path, at: pd.Timestamp = SLOT, sha: str = A) -> bool:
    from goldbot.ops.deploy import DeployWatch
    (tmp_path / "deploy").mkdir(exist_ok=True)
    (tmp_path / "deploy" / "pending.json").write_text(json.dumps({"sha": sha}))
    w = DeployWatch(tmp_path, tmp_path, clock=lambda: at.timestamp())
    ok = w.approve(sha)
    f = tmp_path / "deploy" / "approved.json"
    os.utime(f, (at.timestamp(), at.timestamp()))
    return ok


APPROVED, DRILL = "deploy_slot:approved:brain", "deploy_slot:drill:brain"


def test_an_approval_records_its_own_plan_and_one_the_script_refused_is_told(tmp_path):
    assert _approve(tmp_path)
    [p] = DS.open_plans(tmp_path)
    assert (p.host, p.sha, p.kind, p.at) == ("brain", A, "approved", SLOT)
    (tmp_path / "deploy" / "approved.json").unlink()                        # goldbot-deploy refused it
    _record(tmp_path, "refused", OLD, A, SLOT + MIN)
    assert _status(tmp_path, SLOT + 29 * MIN, name=APPROVED) == "ok"
    c = _lines(tmp_path, SLOT + 30 * MIN)[APPROVED]
    assert c.status == "warn" and "last attempt: refused" in c.reason and health._alerting(c.name, c.status)


def test_an_approval_that_ran_is_met_and_one_not_on_offer_records_nothing(tmp_path):
    from goldbot.ops.deploy import DeployWatch
    assert not DeployWatch(tmp_path, tmp_path).approve(A) and DS.open_plans(tmp_path) == []
    _approve(tmp_path)
    (tmp_path / "deploy" / "approved.json").unlink()
    _record(tmp_path, "deployed", OLD, A, SLOT + 2 * MIN)
    assert _status(tmp_path, SLOT + 30 * MIN, A, name=APPROVED) == "ok" and DS.open_plans(tmp_path) == []


def test_an_approval_still_waiting_is_told_once_by_deploy_approval(tmp_path):
    _approve(tmp_path)
    now = SLOT + 40 * MIN
    approval = health.check_deploy_approval(make_ctx(tmp_path, now=now))
    assert approval is not None and approval.status == "fail"
    assert _status(tmp_path, now, name=APPROVED) == "ok"
    (tmp_path / "deploys.jsonl").write_text(json.dumps(                     # kept on purpose: CI could not be read
        {"ts": "x", "result": "refused", "from": OLD, "to": A, "detail": "CI unreadable; the approval is kept"}) + "\n")
    approval = health.check_deploy_approval(make_ctx(tmp_path, now=now))
    assert approval is not None and approval.status == "warn"
    c = _lines(tmp_path, now)[APPROVED]
    assert c.status == "ok" and "deploy_approval" in c.reason
    (tmp_path / "deploy" / "approved.json").unlink()                        # the file is gone, the version not there
    assert _status(tmp_path, now, name=APPROVED) == "warn"


def test_a_rollback_by_hand_ends_an_approval_but_not_a_later_plan(tmp_path):
    _approve(tmp_path)
    (tmp_path / "deploy" / "approved.json").unlink()
    _plan(tmp_path, sha=B, at=SLOT + pd.Timedelta(hours=1))
    _record(tmp_path, "rolled_back_manual", A, OLD, SLOT + 5 * MIN)
    assert _status(tmp_path, SLOT + 30 * MIN, name=APPROVED) is None
    assert [(p.sha, p.kind) for p in DS.open_plans(tmp_path)] == [(B, "plan")]


def test_neither_an_approval_nor_a_drill_replaces_somebodys_plan(tmp_path):
    _plan(tmp_path, sha=B)
    _approve(tmp_path)
    DS.plan(tmp_path, "brain", A, SLOT, now=SLOT, kind="drill")
    assert {(p.sha, p.kind) for p in DS.open_plans(tmp_path)} == {(B, "plan"), (A, "approved"), (A, "drill")}


def test_an_approval_is_never_held_up_by_its_record(tmp_path):
    (tmp_path / "health_outages.db").write_text("not a database, but long enough to be read as one" * 20)
    assert _approve(tmp_path)
    assert json.loads((tmp_path / "deploy" / "approved.json").read_text()) == {"sha": A}


def test_a_drill_is_told_as_a_drill_and_ends_by_itself(tmp_path):
    DS.plan(tmp_path, "brain", A, SLOT, now=SLOT, kind="drill")
    c = _lines(tmp_path, SLOT + 30 * MIN)[DRILL]
    assert c.status == "warn" and c.reason.startswith("DRILL") and "not a fault" in c.reason
    assert health._alerting(c.name, c.status)                               # the whole path is tested
    sink = _Sink()
    notes = DS.IssueNotes(lambda: (sink, 34))
    notes.add({DRILL: c.reason}, SLOT)
    notes.flush(SLOT)
    notes.add({DRILL: c.reason, "deploy_slot:brain": "planned"}, SLOT + 20 * MIN)
    notes.flush(SLOT + 20 * MIN)
    alone, both = (body for _, body in sink.sent)
    assert alone.startswith("**Drill") and "did not run**" not in alone
    fault, _, drill = both.partition("**Drill")
    assert "deploy_slot:brain: planned" in fault and "drill" not in fault and DRILL in drill
    assert _lines(tmp_path, SLOT + 90 * MIN) == {} and DS.open_plans(tmp_path) == []


def test_the_table_of_2026_12_30_is_read_and_upgraded_in_place(tmp_path):
    con = sqlite3.connect(tmp_path / "health_outages.db")
    con.execute("CREATE TABLE deploy_plan (id INTEGER PRIMARY KEY, host TEXT NOT NULL, sha TEXT NOT NULL, at_ns INTEGER NOT "
                "NULL, planned_ns INTEGER NOT NULL, closed TEXT, closed_ns INTEGER)")
    index = "CREATE UNIQUE INDEX IF NOT EXISTS deploy_plan_open ON deploy_plan (host) WHERE closed IS NULL"
    con.execute(index)
    con.execute("INSERT INTO deploy_plan (host, sha, at_ns, planned_ns) VALUES ('brain', ?, ?, ?)", (B, SLOT.value, SLOT.value))
    con.commit()
    assert [(p.sha, p.kind) for p in DS.open_plans(tmp_path)] == [(B, "plan")]
    _approve(tmp_path)
    assert {(p.sha, p.kind) for p in DS.open_plans(tmp_path)} == {(B, "plan"), (A, "approved")}
    con.execute(index)                                                      # the older version after a rollback
    con.execute("INSERT INTO deploy_plan (host, sha, at_ns, planned_ns) VALUES ('icm-demo', ?, 1, 1)", (A,))
    con.close()


def test_the_cli_records_a_drill(tmp_path, drift, capsys):
    at = (pd.Timestamp.now("UTC") + pd.Timedelta(hours=5)).isoformat()
    assert _cli(tmp_path, "plan", A, "--at", at, "--host", "brain", "--drill") == 0
    assert _cli(tmp_path, "show") == 0 and "drill:brain: aaaaaaaa" in capsys.readouterr().out
    assert [p.kind for p in DS.open_plans(tmp_path)] == ["drill"]
