"""The start log of a spec-retired arm (SRE 2026-12-02): a demo learning cohort member (ADR 0095) is not "no new
entries" (the cohort reopens its order path), so its line says the cohort decides next. Log only: no behaviour."""
from __future__ import annotations

import logging

import pytest

from tests import test_demo_learning_cohort as tc
from tests.test_demo_learning_cohort import (
    _rules,  # noqa: F401 - autouse: the fixed rule, stop loss and start day
)


def _retired_lines(caplog: pytest.LogCaptureFixture, arm: str) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.getMessage().startswith(f"exploration arm {arm} retired in the spec")]


def test_a_spec_retired_cohort_member_logs_that_the_cohort_decides_and_a_non_member_logs_no_new_entries(
        tmp_path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        tc._engine(tmp_path, [tc._arm("Z1P"), tc._arm("Q")], tc._cohort_cfg(("Z1P",)))
    [member] = _retired_lines(caplog, "Z1P")
    [other] = _retired_lines(caplog, "Q")
    assert member.endswith("the learning cohort decides next") and "no new entries" not in member
    assert other.endswith("no new entries, exits managed")


def test_without_a_cohort_every_spec_retired_arm_logs_no_new_entries(tmp_path, caplog) -> None:
    with caplog.at_level(logging.WARNING):
        tc._engine(tmp_path, [tc._arm("Z1P")], None)
    [line] = _retired_lines(caplog, "Z1P")
    assert line.endswith("no new entries, exits managed")
