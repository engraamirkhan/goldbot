"""RETIRED_JOBS (focus ruling 2026-12-15): a scheduler slot whose job left JOBS reads ok until W4 removes the slot."""
from __future__ import annotations

import pandas as pd
import pytest

from goldbot.ops import health
from goldbot.ops.retired_jobs import REMOVE_BY, RETIRED_JOBS
from goldbot.ops.scheduler import Schedule, Scheduler
from tests.test_health import NOW, SETTINGS, ago, make_ctx, write


def _jobs(tmp_path, now: pd.Timestamp, skip: set[str]) -> dict[str, health.Check]:
    write(tmp_path / "supervisor.json", {"ts": ago(2, now), "halt": False, "reasons": []})
    sch = Scheduler(tmp_path / "scheduler.json", clock=lambda: now)
    for name in type(SETTINGS.scheduler).model_fields:
        if name not in skip:
            sch.add(name, Schedule(kind="daily", at="23:00"), lambda slot: None)
    sch.run_job("nightly_costs")
    return {c.name: c for c in health.check_scheduler(make_ctx(tmp_path, now=now))}


def test_every_retired_slot_is_a_scheduler_setting():
    assert set(RETIRED_JOBS) <= set(type(SETTINGS.scheduler).model_fields)
    assert len(RETIRED_JOBS) == 14


def test_a_retired_unregistered_slot_reads_ok_any_other_still_warns(tmp_path):
    got = _jobs(tmp_path, NOW, set(RETIRED_JOBS) | {"backup"})
    for name in RETIRED_JOBS:
        c = got[f"job:{name}"]
        assert c.status == "ok" and "retired" in c.reason and "W4" in c.reason, (name, c.reason)
    assert got["job:backup"].status == "warn" and "not registered" in got["job:backup"].reason


def test_after_the_w4_date_a_left_over_slot_warns_again(tmp_path):
    late = pd.Timestamp(REMOVE_BY, tz="UTC") + pd.Timedelta(days=1, hours=12)
    got = _jobs(tmp_path, late, set(RETIRED_JOBS))
    c = got["job:tournament"]
    assert c.status == "warn" and "W4" in c.reason


def test_no_retired_job_is_in_jobs_once_the_code_lane_merged():
    """Pins the list to goldbot/ops/jobs.py JOBS: skipped until the W1 code lane removes them, then exact."""
    from goldbot.ops.jobs import JOBS
    still = set(RETIRED_JOBS) & set(JOBS)
    if len(still) >= 12:
        pytest.skip("W1 code lane (focus/w1-code-1215) not merged yet: the jobs are still in JOBS")
    assert not still
