"""work_cycle: the brain says when the unattended work cycle stopped, or is about to (CYCLE-SIGNIN-EXPIRY)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pandas as pd
import pytest

from goldbot.ops import health
from goldbot.ops.checks import work_cycle as WC

NOW = pd.Timestamp("2026-12-26T12:00:00Z")
SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "cycle_heartbeat.sh"
WARNING = "Warning: this sign-in ends between 2026-12-31 and 2027-01-03 (in 5 days at the earliest). Renewing it ...\n"


def _check(tmp_path: Path, rec: dict[str, Any] | str | None) -> health.Check:
    if rec is not None:
        (tmp_path / WC.FILE).write_text(rec if isinstance(rec, str) else json.dumps(rec))
    return WC.check_work_cycle(cast(health.HealthContext, SimpleNamespace(state_dir=tmp_path, now=NOW)))


def _ended(hours: float) -> str:
    return (NOW - pd.Timedelta(hours=hours)).isoformat()


@pytest.mark.parametrize(("hours", "status"), [(1, "ok"), (30, "ok"), (47.9, "ok"), (48.1, "warn"), (500, "warn")])
def test_age_of_the_last_good_run(tmp_path, hours, status):
    c = _check(tmp_path, {"ended_at": _ended(hours), "signin_ends": None})
    assert c.status == status and "last good work cycle ended" in c.reason


@pytest.mark.parametrize(("ends", "status"), [("2027-01-03", "ok"), ("2027-01-02", "warn"), ("2026-12-31", "warn")])
def test_a_sign_in_near_its_end_is_told_before_it_ends(tmp_path, ends, status):
    c = _check(tmp_path, {"ended_at": _ended(1), "signin_ends": ends})
    assert c.status == status
    assert (f"sign-in ends from {ends}" in c.reason and "claude auth login" in c.reason) == (status == "warn")


def test_a_stopped_cycle_past_its_sign_in_end_says_what_to_do(tmp_path):
    c = _check(tmp_path, {"ended_at": _ended(60), "signin_ends": "2026-12-25"})
    assert c.status == "warn" and "due to end from 2026-12-25" in c.reason and "claude auth login" in c.reason


@pytest.mark.parametrize("rec", ["{", "[]", {}, {"ended_at": None}, {"ended_at": "2026-12-26T11:00:00"},
                                 {"ended_at": _ended(-1)}, {"ended_at": _ended(1), "signin_ends": "soon"}])
def test_unreadable_is_never_a_pass(tmp_path, rec):
    assert _check(tmp_path, rec).status == "warn"


def test_the_owner_is_told_on_warn():
    assert health._alerting(WC.NAME, "warn") and health._alerting(WC.NAME, "fail")
    assert health.check_work_cycle is WC.check_work_cycle


def _record(log: Path, rc: str = "0") -> str:
    return subprocess.run([str(SCRIPT), "--print", str(log), rc], capture_output=True, text=True, check=True).stdout


def test_script_record_is_what_the_check_reads(tmp_path):
    log = tmp_path / "cycle.log"
    log.write_text("cycle start Sat Dec 26\n" + WARNING + "work\n")
    rec = json.loads(_record(log))
    assert rec["signin_ends"] == "2026-12-31" and pd.Timestamp(rec["ended_at"]).tzinfo is not None
    log.write_text("cycle start Sat Dec 26\n" + "work\n" * 10 + WARNING)          # a run writing about the warning
    assert json.loads(_record(log))["signin_ends"] is None


def test_script_sends_nothing_for_a_failed_run(tmp_path):
    log = tmp_path / "cycle.log"
    log.write_text(WARNING)
    assert "nothing sent" in _record(log, "1") and "ended_at" not in _record(log, "1")


def test_the_check_starts_with_the_first_record(tmp_path, monkeypatch):
    ctx = cast(health.HealthContext, SimpleNamespace(state_dir=tmp_path, now=NOW))
    monkeypatch.setattr(WC, "on_brain", lambda _ctx: True)
    assert not WC.reported(ctx)
    (tmp_path / WC.FILE).write_text("{")
    assert WC.reported(ctx)
    monkeypatch.setattr(WC, "on_brain", lambda _ctx: False)
    assert not WC.reported(ctx)


@pytest.mark.parametrize("line", ["Warning: this sign-in can end at any time from now until 2027-01-03. Run ...\n",
                                  "Warning: this sign-in has some wording nobody has seen\n"])
def test_the_most_urgent_or_an_unknown_warning_reads_as_today_never_as_none(tmp_path, line):
    log = tmp_path / "cycle.log"
    log.write_text("cycle start\n" + line)
    rec = json.loads(_record(log))
    assert rec["signin_ends"] == rec["ended_at"][:10]


def test_an_unreadable_log_sends_nothing(tmp_path):
    out = subprocess.run([str(SCRIPT), "--print", str(tmp_path / "gone.log"), "0"], capture_output=True, text=True)
    assert out.returncode == 2 and out.stdout == ""
