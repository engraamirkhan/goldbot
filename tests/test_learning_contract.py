"""The learning-job output contract (plan 2026-12-11 lane 2, ml-proposal section 5; goldbot/ops/learning_contract.py):
"a result that publishes 0 / writes 0 rows / changes 0 weights, or has any not_started, is WARN; 3 consecutive WARNs
or an empty result is FAIL; a job still scheduled after its spec is closed is FAIL". The fixtures are the brain's job
results of 2026-12-10, which the scheduler recorded as last_ok true while they produced nothing."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.ops import learning_contract as LC
from goldbot.ops.checks import loop
from goldbot.ops.scheduler import Schedule, Scheduler

NOW = pd.Timestamp("2026-12-11 07:05", tz="UTC")
T = pd.Timestamp("2026-12-10 21:20", tz="UTC")

# the brain's results of 2026-12-10 (journal), as the scheduler stored them
RL_UPDATE_1210: dict[str, Any] = {"cutoff": "2026-12-10T21:00:00+00:00", "published": 0, "shadow": 0,
                                  "not_started": ["icm:dp_v1_unserved", "vantage:dp_v1_unserved"], "refused": [],
                                  "rows": 0}
RL_TARGETS_1210: dict[str, Any] = {"cutoff": "2026-12-10T21:00:00+00:00", "written": {}, "pending": [],
                                   "not_activated": ["icm:A", "icm:B", "icm:C", "vantage:A", "vantage:B", "vantage:C"],
                                   "geometry_unlogged": {}}
RL_SHADOW_1210: dict[str, Any] = {"cutoff": "2026-12-10T21:00:00+00:00", "shadow": 0, "marked": ["icm", "vantage"]}
SELF_RETRAIN_0_SERVED: dict[str, Any] = {
    "brokers": {"icm": {"run_id": "r1", "broker": "icm", "labels": 9289, "with_features": 4100, "features": 12,
                        "weights": 156, "arms_trained": 12, "active": 0, "demoted": 0, "shadow": 12},
                "vantage": {"run_id": "r2", "broker": "vantage", "labels": 0, "with_features": 0, "features": 12,
                            "weights": 0, "arms_trained": 0, "active": 0, "demoted": 0, "shadow": 0,
                            "skipped": "no labels"}},
    "cutoff": "2026-12-04T21:00:00+00:00", "n_judged": 12, "health": "WARN: 0 served"}


def judge(job: str, result: dict[str, Any] | None, previous: dict[str, Any] | None = None,
          now: pd.Timestamp = T) -> LC.Mark:
    mark = LC.judge(job, result, previous, now)
    assert mark is not None
    return mark


# --------------------------------------------------------------------------------------------- one run's verdict
def test_rl_update_of_12_10_that_published_nothing_and_did_not_start_is_a_warn_naming_what_was_zero():
    m = judge("rl_update", RL_UPDATE_1210)
    assert m.status == "warn" and m.streak == 1 and m.since == T
    assert "published 0" in m.zero and "rows 0" in m.zero
    assert "not_started icm:dp_v1_unserved" in m.zero and "not_started vantage:dp_v1_unserved" in m.zero


def test_rl_targets_of_12_10_with_every_variant_not_activated_is_a_warn():
    m = judge("rl_targets", RL_TARGETS_1210)
    assert m.status == "warn" and "rows 0" in m.zero
    assert {f"not_started {b}:{v}" for b in ("icm", "vantage") for v in "ABC"} <= set(m.zero)


def test_rl_shadow_of_12_10_with_no_shadow_row_is_a_warn():
    m = judge("rl_shadow", RL_SHADOW_1210)
    assert m.status == "warn" and m.zero == ["rows 0"]


def test_self_retrain_serving_no_model_is_a_warn_even_though_it_trained_weights():
    m = judge("self_retrain", SELF_RETRAIN_0_SERVED)
    assert m.status == "warn" and "published 0" in m.zero and "weights 0" not in m.zero
    assert "not_started vantage:no labels" in m.zero


def test_self_retrain_with_a_served_model_and_weights_is_ok():
    result = json.loads(json.dumps(SELF_RETRAIN_0_SERVED))
    result["brokers"]["icm"]["active"] = 2
    del result["brokers"]["vantage"]
    m = judge("self_retrain", result)
    assert m.status == "ok" and m.zero == [] and m.streak == 0 and m.since is None


def test_the_nightly_bandit_learner_is_judged_by_its_labels_and_weights():
    ok = {"ticks": 1, "exploration": {"labelled": {"icm-demo": 40}, "brokers": {"icm": {"weights": {"Z1P": 0.5}}}}}
    assert judge("nightly_costs", ok).status == "ok"
    none = {"ticks": 1, "exploration": {"labelled": {"icm-demo": 0}, "brokers": {"icm": {"weights": None}}}}
    m = judge("nightly_costs", none)
    assert m.status == "warn" and m.zero == ["rows 0", "weights 0"]


def test_recalibrate_that_recalibrated_no_model_is_a_warn():
    m = judge("recalibrate", {"v1": {"action": "skipped", "n": 3, "reason": "fewer than 30"}})
    assert m.status == "warn" and "published 0" in m.zero
    assert judge("recalibrate", {"v1": {"action": "recalibrated", "n": 40}}).status == "ok"


@pytest.mark.parametrize("result", [{}, None])
def test_an_empty_result_is_a_fail_at_once(result):
    m = judge("rl_update", result)
    assert m.status == "fail" and m.zero == ["empty result"] and m.streak == 1


def test_the_standard_contract_keys_judge_a_new_learning_job_such_as_the_geo_v1_fine_tune():
    """A learning job added later (geo-v1, plan lane 3) returns rows_in, weights_changed, published, not_started."""
    zero = LC.standard_output({"rows_in": 0, "weights_changed": 0, "published": 0, "not_started": ["icm:psi"]})
    assert zero is not None and zero.zero() == ["rows 0", "weights 0", "published 0", "not_started icm:psi"]
    good = LC.standard_output({"rows_in": 31, "weights_changed": 12, "published": 1, "not_started": []})
    assert good is not None and good.zero() == []


def test_a_job_outside_the_contract_is_not_judged():
    assert LC.judge("backup", {}, None, T) is None


# --------------------------------------------------------------------------------------------- the streak
def test_three_warns_in_a_row_fail_and_keep_the_first_warns_time_as_since():
    first = LC.annotate("rl_update", dict(RL_UPDATE_1210), None, T)
    second = LC.annotate("rl_update", dict(RL_UPDATE_1210), first, T + pd.Timedelta(days=1))
    third = LC.annotate("rl_update", dict(RL_UPDATE_1210), second, T + pd.Timedelta(days=2))
    marks = [LC.Mark.model_validate((r or {})[LC.CONTRACT_KEY]) for r in (first, second, third)]
    assert [m.status for m in marks] == ["warn", "warn", "fail"]
    assert [m.streak for m in marks] == [1, 2, 3] and {m.since for m in marks} == {T}


def test_a_run_that_produced_output_ends_the_streak():
    first = LC.annotate("rl_update", dict(RL_UPDATE_1210), None, T)
    good = LC.annotate("rl_update", {"published": 3, "rows": 9, "not_started": []}, first, T + pd.Timedelta(days=1))
    again = LC.annotate("rl_update", dict(RL_UPDATE_1210), good, T + pd.Timedelta(days=2))
    assert LC.Mark.model_validate((good or {})[LC.CONTRACT_KEY]).status == "ok"
    m = LC.Mark.model_validate((again or {})[LC.CONTRACT_KEY])
    assert m.status == "warn" and m.streak == 1 and m.since == T + pd.Timedelta(days=2)


def test_the_scheduler_records_the_contract_mark_in_a_learning_jobs_result(tmp_path):
    clock_now = [pd.Timestamp("2026-12-06 14:00", tz="UTC")]
    sch = Scheduler(tmp_path / "s.json", clock=lambda: clock_now[0])
    sch.add("self_retrain", Schedule(kind="weekly", at="15:00", weekday=6), lambda slot: dict(SELF_RETRAIN_0_SERVED))
    sch.add("backup", Schedule(kind="weekly", at="15:00", weekday=6), lambda slot: {"ok": 1})
    for week in range(3):
        clock_now[0] = pd.Timestamp("2026-12-06 15:01", tz="UTC") + pd.Timedelta(weeks=week)
        assert sorted(sch.run_pending()) == ["backup", "self_retrain"]
    mark = LC.Mark.model_validate((sch.state["self_retrain"].last_result or {})[LC.CONTRACT_KEY])
    assert mark.status == "fail" and mark.streak == 3
    assert mark.since == pd.Timestamp("2026-12-06 15:01", tz="UTC")
    assert sch.state["self_retrain"].last_ok is True               # the run itself did not error
    assert sch.state["backup"].last_result == {"ok": 1}            # not a learning job: untouched


def test_a_mark_a_newer_release_wrote_with_an_extra_field_still_carries_the_streak():
    """ADR 0010: the stored mark is read tolerantly, so a rolled-back release keeps counting the streak."""
    first = LC.annotate("rl_update", dict(RL_UPDATE_1210), None, T) or {}
    first[LC.CONTRACT_KEY] = {**first[LC.CONTRACT_KEY], "oos": {"vs_twin": 0.0}}
    second = LC.Mark.model_validate((LC.annotate("rl_update", dict(RL_UPDATE_1210), first,
                                                 T + pd.Timedelta(days=1)) or {})[LC.CONTRACT_KEY])
    assert second.streak == 2 and second.since == T


# --------------------------------------------------------------------------------------------- closed specs
def test_rl_v1_is_closed_with_its_recorded_decision_and_its_jobs_belong_to_it():
    spec = LC.CLOSED_SPECS["rl-v1"]
    assert str(spec.closed) == "2026-12-05" and "prereg-2026-11-30-rl-v1.md" in spec.decision
    assert (Path(__file__).resolve().parents[1] / spec.decision.split()[0]).exists()
    assert {j for j, s in LC.LEARNING_JOBS.items() if s.spec == "rl-v1"} == {"rl_shadow", "rl_targets", "rl_update"}


def test_no_scheduled_job_belongs_to_a_closed_spec():
    """The schedule-time guard: re-adding rl_shadow, rl_targets or rl_update to JOBS fails here before it ships."""
    from goldbot.ops.jobs import JOBS
    assert LC.closed_but_scheduled(JOBS) == []
    assert not {"rl_shadow", "rl_targets", "rl_update"} & set(JOBS)


def test_a_job_of_a_closed_spec_still_in_the_scheduler_is_a_fail_naming_the_decision():
    found = LC.review({"rl_update": {"last_result": RL_UPDATE_1210}})
    assert [(f.job, f.status) for f in found] == [("rl_update", "fail")]
    assert "rl-v1 closed 2026-12-05" in found[0].reason and "prereg-2026-11-30-rl-v1.md" in found[0].reason


# --------------------------------------------------------------------------------------------- health and findings
def _doc(tmp: Path, **jobs: dict[str, Any]) -> None:
    (tmp / "scheduler.json").write_text(json.dumps({"ts": NOW.isoformat(), "jobs": jobs}, default=str))


def _ran(result: dict[str, Any] | None) -> dict[str, Any]:
    return {"last_started": T.isoformat(), "last_finished": T.isoformat(), "last_ok": True, "last_result": result}


def _learning_item(tmp: Path) -> loop.LoopItem:
    return {i.writer: i for i in loop.loop_items(tmp, NOW, None)}["learning_jobs"]


def test_feedback_loop_warns_naming_the_job_what_was_zero_and_since_when(tmp_path):
    _doc(tmp_path, self_retrain=_ran(LC.annotate("self_retrain", dict(SELF_RETRAIN_0_SERVED), None, T)))
    item = _learning_item(tmp_path)
    assert item.verdict == "warn"
    assert "self_retrain" in item.reason and "published 0" in item.reason and "since 2026-12-10 21:20" in item.reason
    assert loop.summarise(loop.loop_items(tmp_path, NOW, None)).status in ("warn", "fail")


def test_feedback_loop_fails_on_the_third_warn_in_a_row(tmp_path):
    r = None
    for d in range(3):
        r = LC.annotate("self_retrain", dict(SELF_RETRAIN_0_SERVED), r, T + pd.Timedelta(weeks=d))
    assert r is not None
    _doc(tmp_path, self_retrain=_ran(r))
    item = _learning_item(tmp_path)
    assert item.verdict == "fail" and "3 runs in a row" in item.reason
    assert loop.summarise(loop.loop_items(tmp_path, NOW, None)).status == "fail"


def test_feedback_loop_judges_a_result_recorded_before_the_contract_existed(tmp_path):
    _doc(tmp_path, rl_shadow=_ran(RL_SHADOW_1210), recalibrate=_ran({}))
    item = _learning_item(tmp_path)
    assert item.verdict == "fail"
    assert "rl_shadow" in item.reason and "rl-v1 closed 2026-12-05" in item.reason
    assert "recalibrate: empty result" in item.reason


def test_feedback_loop_reads_ok_when_every_learning_job_produced(tmp_path):
    _doc(tmp_path, recalibrate=_ran({"v1": {"action": "recalibrated", "n": 40}}))
    item = _learning_item(tmp_path)
    assert item.verdict == "ok" and "recalibrate" in item.reason


def test_findings_check_fails_naming_the_job_and_passes_when_every_learning_job_produced(tmp_path):
    from goldbot.ops import finding_checks as fc
    from tests.test_findings import ctx, run
    _doc(tmp_path, rl_update=_ran(RL_UPDATE_1210))
    res = run("learning_jobs_produce", ctx(tmp_path))
    assert res.verdict == "fail" and "rl_update" in (res.value or "") and "rl-v1" in (res.value or "")
    _doc(tmp_path, recalibrate=_ran({"v1": {"action": "recalibrated", "n": 40}}))
    assert run("learning_jobs_produce", ctx(tmp_path)).verdict == "pass"
    (tmp_path / "scheduler.json").unlink()
    assert run("learning_jobs_produce", ctx(tmp_path)).verdict == "cant_check"
    assert "learning_jobs_produce" in fc.CHECKS


def test_the_findings_register_tracks_learning_jobs_that_produce_nothing():
    from goldbot.config import ROOT, load_settings
    from goldbot.ops import findings as fm
    rows = {f.id: f for f in fm.load_register(ROOT / load_settings().findings.path).findings}
    assert rows["LEARNING-JOBS-PRODUCE"].check.fn == "learning_jobs_produce"
