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


def test_recalibrate_returning_nothing_means_no_champion_or_challenger_and_is_a_warn_not_a_fail():
    """SRE review HIGH 2: recalibrate returns {} only when no model is champion or challenger (jobs.recalibrate), the
    same root cause as self_retrain serving 0."""
    empties: tuple[dict[str, Any] | None, ...] = ({}, None)
    for result in empties:
        m = judge("recalibrate", result)
        assert m.status == "warn" and m.zero == ["not_started no champion/challenger"] and m.streak == 1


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


def test_a_non_finite_count_reads_as_zero():
    assert LC._int(float("nan")) == 0 and LC._int(float("inf")) == 0 and LC._int(float("-inf")) == 0
    m = judge("rl_shadow", {"shadow": float("nan")})
    assert m.status == "warn" and m.zero == ["rows 0"]


def test_a_failing_annotation_never_turns_a_successful_run_into_a_failed_one(tmp_path, monkeypatch):
    """Trading-safety review LOW 3: the job ran and returned; the contract's mark is bookkeeping, so an error in it
    keeps the plain result and last_ok true."""
    def boom(*a: Any, **k: Any) -> Any:
        raise ValueError("cannot convert float NaN to integer")
    monkeypatch.setattr(LC, "annotate", boom)
    sch = _weekly_scheduler(tmp_path, lambda slot: {"brokers": {}})
    assert sch.run_pending() == ["self_retrain"]
    st = sch.state["self_retrain"]
    assert st.last_ok is True and st.last_error is None and st.last_result == {"brokers": {}}


def _weekly_scheduler(tmp: Path, fn: Any) -> Scheduler:
    """self_retrain added before its Sunday 15:00 slot, the clock then moved past it."""
    clock_now = [pd.Timestamp("2026-12-06 14:00", tz="UTC")]
    sch = Scheduler(tmp / "s.json", clock=lambda: clock_now[0])
    sch.add("self_retrain", Schedule(kind="weekly", at="15:00", weekday=6), fn)
    clock_now[0] = pd.Timestamp("2026-12-06 15:01", tz="UTC")
    return sch


def test_a_job_that_raises_is_still_recorded_as_failed(tmp_path):
    def fails(slot: pd.Timestamp) -> dict[str, Any]:
        raise RuntimeError("no aux.db")
    sch = _weekly_scheduler(tmp_path, fails)
    assert sch.run_pending() == ["self_retrain"]
    assert sch.state["self_retrain"].last_ok is False and "no aux.db" in (sch.state["self_retrain"].last_error or "")


# --------------------------------------------------------------------------------------------- market-closed days
NIGHTLY_ZERO: dict[str, Any] = {"ticks": 1, "exploration": {"labelled": {"icm-demo": 0},
                                                            "brokers": {"icm": {"weights": None}}}}


def _nightly_run(previous: dict[str, Any] | None, day: str) -> dict[str, Any]:
    slot = pd.Timestamp(f"{day} 23:10", tz="UTC")
    out = LC.annotate("nightly_costs", dict(NIGHTLY_ZERO), previous, slot + pd.Timedelta(minutes=4), slot=slot)
    assert out is not None
    return out


def _mark(r: dict[str, Any]) -> LC.Mark:
    return LC.Mark.model_validate(r[LC.CONTRACT_KEY])


def test_a_quiet_christmas_does_not_push_the_nightly_learner_to_fail():
    """SRE review LOW 5: nightly_costs labels 0 on a day the market was closed (24-25 Dec 2026: CME metals early halt
    and full closure); such a run is not counted in the streak, so the third WARN is the third trading day."""
    r = _nightly_run(None, "2026-12-23")                       # Wednesday: a trading day with nothing labelled
    r = _nightly_run(r, "2026-12-24")                          # Christmas Eve, early halt
    assert _mark(r).status == "warn" and _mark(r).streak == 1
    assert "market closed 2026-12-24 (not counted)" in _mark(r).zero
    r = _nightly_run(r, "2026-12-25")                          # Christmas Day, closed
    assert _mark(r).status == "warn" and _mark(r).streak == 1
    r = _nightly_run(r, "2026-12-28")                          # Monday
    assert _mark(r).status == "warn" and _mark(r).streak == 2
    assert _mark(r).since == pd.Timestamp("2026-12-23 23:14", tz="UTC")
    r = _nightly_run(r, "2026-12-29")
    assert _mark(r).status == "fail" and _mark(r).streak == 3


def test_three_quiet_trading_days_still_fail_the_nightly_learner():
    r = _nightly_run(None, "2026-12-14")
    r = _nightly_run(r, "2026-12-15")
    r = _nightly_run(r, "2026-12-16")
    assert _mark(r).status == "fail" and _mark(r).streak == 3


def test_a_closed_day_run_after_a_producing_run_stays_ok_and_says_why():
    produced = {"exploration": {"labelled": {"icm-demo": 4}, "brokers": {"icm": {"weights": {"A": 1}}}}}
    ok = LC.annotate("nightly_costs", produced, None, pd.Timestamp("2026-12-24 01:00", tz="UTC"))
    r = _nightly_run(ok, "2026-12-25")
    assert _mark(r).status == "ok" and _mark(r).streak == 0
    assert LC.review({"nightly_costs": _ran(r)})[0].reason.startswith("nightly_costs: rows 0, weights 0, market closed")


def test_the_market_closed_rule_counts_only_jobs_whose_output_is_the_days_trades():
    m = judge("self_retrain", SELF_RETRAIN_0_SERVED, now=pd.Timestamp("2026-12-25 15:01", tz="UTC"))
    assert m.status == "warn" and not any("market closed" in z for z in m.zero)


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


def test_geo_v1_is_closed_on_its_history_read_abstain_with_the_read_and_k_row_named():
    """prereg-2026-12-11-geo-v1.md section 5 "Continue / stop": ABSTAIN -> no serving, the spec closes with K booked.
    The read of 2026-12-12 (read_key 8ef570a0ee5e, K row 3472) returned ABSTAIN (keep share 0.0)."""
    spec = LC.CLOSED_SPECS["geo-v1"]
    assert str(spec.closed) == "2026-12-12"
    assert (Path(__file__).resolve().parents[1] / spec.decision.split()[0]).exists()
    assert all(s in spec.decision for s in ("prereg-2026-12-11-geo-v1.md", "ABSTAIN", "8ef570a0ee5e", "3472"))
    assert {j for j, s in LC.LEARNING_JOBS.items() if s.spec == "geo-v1"} == {"geo_label", "geo_finetune", "geo_refit"}


def test_no_scheduled_job_belongs_to_a_closed_spec():
    """The schedule-time guard: re-adding a job of rl-v1 or geo-v1 to JOBS fails here before it ships."""
    from goldbot.ops.jobs import JOBS
    assert LC.closed_but_scheduled(JOBS) == []
    assert not {"rl_shadow", "rl_targets", "rl_update", "geo_label", "geo_finetune", "geo_refit"} & set(JOBS)


def test_a_job_of_a_closed_spec_still_in_the_scheduler_is_a_fail_naming_the_decision():
    found = LC.review({"rl_update": {"last_result": RL_UPDATE_1210}})
    assert [(f.job, f.status) for f in found] == [("rl_update", "fail")]
    assert "rl-v1 closed 2026-12-05" in found[0].reason and "prereg-2026-11-30-rl-v1.md" in found[0].reason


# --------------------------------------------------------------------------------------------- health and findings
def _doc(tmp: Path, **jobs: dict[str, Any]) -> None:
    (tmp / "scheduler.json").write_text(json.dumps({"ts": NOW.isoformat(), "jobs": jobs}, default=str))


def _ran(result: dict[str, Any] | None) -> dict[str, Any]:
    return {"last_started": T.isoformat(), "last_finished": T.isoformat(), "last_ok": True, "last_result": result}


def _marked(job: str, result: dict[str, Any] | None) -> dict[str, Any]:
    """`_ran` of a result recorded by a release that carries the contract (its Mark stored)."""
    return _ran(LC.annotate(job, None if result is None else dict(result), None, T))


def _learning(tmp: Path) -> Any:
    return loop.learning_jobs_check(tmp)


def test_learning_jobs_warns_naming_the_job_what_was_zero_and_since_when(tmp_path):
    _doc(tmp_path, self_retrain=_marked("self_retrain", SELF_RETRAIN_0_SERVED))
    check = _learning(tmp_path)
    assert check.name == "learning_jobs" and check.status == "warn"
    assert "self_retrain" in check.reason and "published 0" in check.reason
    assert "since 2026-12-10 21:20" in check.reason


def test_learning_jobs_fails_on_the_third_warn_in_a_row(tmp_path):
    r = None
    for d in range(3):
        r = LC.annotate("self_retrain", dict(SELF_RETRAIN_0_SERVED), r, T + pd.Timedelta(weeks=d))
    assert r is not None
    _doc(tmp_path, self_retrain=_ran(r))
    check = _learning(tmp_path)
    assert check.status == "fail" and "3 runs in a row" in check.reason


def test_learning_jobs_reads_ok_when_every_learning_job_produced(tmp_path):
    _doc(tmp_path, recalibrate=_marked("recalibrate", {"v1": {"action": "recalibrated", "n": 40}}))
    check = _learning(tmp_path)
    assert check.status == "ok" and "recalibrate" in check.reason


def test_learning_jobs_is_ok_without_a_scheduler_on_the_host_and_warns_when_its_status_is_unreadable(tmp_path):
    assert _learning(tmp_path).status == "ok"
    (tmp_path / "scheduler.json").write_text("{")
    check = _learning(tmp_path)
    assert check.status == "warn" and "can't check" in check.reason


def test_learning_jobs_is_its_own_health_check_and_feedback_loop_keeps_its_old_meaning(tmp_path):
    """SRE review HIGH 1: folded into feedback_loop, a standing learning_jobs FAIL hid any later weights, parity,
    registry or proposals FAIL for weeks (health alerts only on a status change)."""
    from goldbot.ops import health
    _doc(tmp_path, self_retrain=_marked("self_retrain", SELF_RETRAIN_0_SERVED))
    writers = [i.writer for i in loop.loop_items(tmp_path, NOW, None)]
    assert "learning_jobs" not in writers
    assert "learning_jobs" not in loop.summarise(loop.loop_items(tmp_path, NOW, None)).reason
    assert health.check_learning_jobs is loop.check_learning_jobs


def test_a_standing_learning_jobs_fail_does_not_mask_a_later_feedback_loop_fail():
    from goldbot.ops import health
    from goldbot.ops.checks._base import Check
    before = health.HealthReport(ts=NOW, status="fail", checks=[
        Check(name="feedback_loop", status="ok", reason="fine"),
        Check(name="learning_jobs", status="fail", reason="self_retrain: published 0 (3 runs in a row)")])
    after = health.HealthReport(ts=NOW, status="fail", checks=[
        Check(name="feedback_loop", status="fail", reason="weights: bandit weights older than 36 weekday h"),
        Check(name="learning_jobs", status="fail", reason="self_retrain: published 0 (4 runs in a row)")])
    new, _ = health._changes({c.name: c.status for c in before.checks}, after)
    assert [c.name for c in new] == ["feedback_loop"]


def test_a_learning_jobs_warning_is_told_to_the_owner():
    from goldbot.ops import health
    assert health._alerting("learning_jobs", "warn")


def test_the_daily_loop_check_issue_names_a_learning_job_that_produced_nothing(tmp_path):
    _doc(tmp_path, self_retrain=_marked("self_retrain", SELF_RETRAIN_0_SERVED))
    out = loop.run_loop_check(tmp_path, NOW, None, None)
    assert out["status"] in ("warn", "fail") and "self_retrain" in out["reason"]


def test_a_result_recorded_before_the_contract_is_not_judged_but_a_closed_spec_still_fails(tmp_path):
    """SRE review HIGH 2: the stored pre-contract last_result would fire on the first health pass after deploy. Only
    results that carry the contract's mark are judged; a job of a closed spec in the scheduler fails regardless."""
    assert LC.review({"recalibrate": _ran({}), "self_retrain": _ran(SELF_RETRAIN_0_SERVED)}) == []
    _doc(tmp_path, rl_shadow=_ran(RL_SHADOW_1210), recalibrate=_ran({}))
    check = _learning(tmp_path)
    assert check.status == "fail" and "rl-v1 closed 2026-12-05" in check.reason
    assert "recalibrate" not in check.reason


def test_findings_check_fails_naming_the_job_and_passes_when_every_learning_job_produced(tmp_path):
    from goldbot.ops import finding_checks as fc
    from tests.test_findings import ctx, run
    _doc(tmp_path, rl_update=_ran(RL_UPDATE_1210))
    res = run("learning_jobs_produce", ctx(tmp_path))
    assert res.verdict == "fail" and "rl_update" in (res.value or "") and "rl-v1" in (res.value or "")
    _doc(tmp_path, recalibrate=_marked("recalibrate", {"v1": {"action": "recalibrated", "n": 40}}))
    assert run("learning_jobs_produce", ctx(tmp_path)).verdict == "pass"
    (tmp_path / "scheduler.json").unlink()
    assert run("learning_jobs_produce", ctx(tmp_path)).verdict == "cant_check"
    assert "learning_jobs_produce" in fc.CHECKS


def test_the_findings_register_tracks_learning_jobs_that_produce_nothing():
    from goldbot.config import ROOT, load_settings
    from goldbot.ops import findings as fm
    rows = {f.id: f for f in fm.load_register(ROOT / load_settings().findings.path).findings}
    assert rows["LEARNING-JOBS-PRODUCE"].check.fn == "learning_jobs_produce"


# --------------------------------------------------------------------------------------------- gated states (SRE HIGH 1)
def _nights(job: str, result: dict[str, Any], days: list[str]) -> list[LC.Mark]:
    """`job` run at 23:50 UTC on each day with `result`, each run's Mark carried to the next (as the scheduler does)."""
    marks: list[LC.Mark] = []
    previous: dict[str, Any] | None = None
    for d in days:
        at = pd.Timestamp(f"{d} 23:50", tz="UTC")
        mark = LC.judge(job, result, previous, at, at)
        assert mark is not None
        marks.append(mark)
        previous = {LC.CONTRACT_KEY: mark.model_dump(mode="json")}
    return marks


GEO_UNBOOKED: dict[str, Any] = {"rows_in": 0, "weights_changed": 0, "published": 0, "not_started": ["k_not_booked"]}


def test_geo_jobs_before_k_is_booked_read_ok_with_the_gate_shown_until_its_deadline_then_warn_warn_fail():
    """SRE review 2026-12-11 HIGH 1: before the card's K is booked the geo-v1 fine-tune and refit cannot start; that
    is the pre-registered state, not a stalled learner, so five pre-booking market nights read ok with the gate named.
    After the card's booking deadline (k_not_booked: 2026-12-21) the same result counts as normal: WARN, WARN, FAIL
    (24 and 25 Dec are market-closed for the fine-tune and not counted)."""
    before = _nights("geo_finetune", GEO_UNBOOKED, ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17",
                                                    "2026-12-18"])
    assert [m.status for m in before] == ["ok"] * 5
    assert all(m.streak == 0 and "not_started k_not_booked" in m.zero
               and "gated until 2026-12-21" in m.zero for m in before)
    after = _nights("geo_finetune", GEO_UNBOOKED, ["2026-12-14", "2026-12-22", "2026-12-23", "2026-12-28"])
    assert [m.status for m in after] == ["ok", "warn", "warn", "fail"]
    assert after[-1].streak == 3 and after[-1].since == pd.Timestamp("2026-12-22 23:50", tz="UTC")


@pytest.mark.parametrize(("job", "reason", "until"), [
    ("geo_finetune", "no_champion", "2027-01-15"),
    ("geo_refit", "k_not_booked", "2026-12-21"),
    ("geo_refit", "history_not_passed:no_completion_row", "2027-01-15"),
    ("geo_refit", "history_not_passed:not_booked_in_ledger", "2027-01-15"),
    ("geo_finetune", "shadow_pointer", "2027-02-15"),             # quant ruling 2026-12-11: the amended G3
    ("geo_refit", "shadow_pointer", "2027-02-15"),
])
def test_each_geo_gate_is_ok_up_to_its_card_deadline_and_warns_the_next_market_day(job, reason, until):
    result = {**GEO_UNBOOKED, "not_started": [reason]}
    last = pd.Timestamp(f"{until} 15:30", tz="UTC")
    nxt = last + pd.Timedelta(days=1)
    while LC.market_closed(nxt.date()):
        nxt += pd.Timedelta(days=1)
    on = LC.judge(job, result, None, last, last)
    after = LC.judge(job, result, None, nxt, nxt)
    assert on is not None and on.status == "ok" and f"gated until {until}" in on.zero
    assert after is not None and after.status == "warn"


def test_a_gated_reason_beside_an_ungated_one_is_judged_as_normal():
    m = judge("geo_finetune", {**GEO_UNBOOKED, "not_started": ["no_champion", "history_rows:missing"]})
    assert m.status == "warn" and not any(z.startswith("gated") for z in m.zero)


def test_a_gate_is_registered_only_for_the_geo_fine_tune_and_refit_each_with_its_card_deadline():
    assert {j for j, spec in LC.LEARNING_JOBS.items() if spec.gated} == {"geo_finetune", "geo_refit"}
    for spec in LC.LEARNING_JOBS.values():
        assert set(spec.gated_until) == set(spec.gated)


@pytest.mark.parametrize("reason", [
    "history_not_passed:history read: ledger unreadable (OSError)",
    "history_not_passed:history read: completion row unreadable (ValidationError)",
    "history_not_passed:history read: spec_sha differs from the booked K row",
    "history_not_passed:history read: verdict FAIL",
    "history_not_passed:history read: registry verdict is not continue",
])
def test_a_history_read_fault_or_a_failed_verdict_is_judged_as_normal_before_g3(reason):
    """SRE re-verify S6 C1: only the waits (no completion row, not booked in the read-once ledger) are gated; a fault
    or a FAIL is not a wait, so it warns on 2027-01-10 though G3 is days away. Reasons are matched by exact name."""
    m = judge("geo_refit", {**GEO_UNBOOKED, "not_started": [reason]}, now=pd.Timestamp("2027-01-10 15:30", tz="UTC"))
    assert m.status == "warn" and not any(z.startswith("gated") for z in m.zero)


def test_no_completion_row_reads_ok_while_gated():
    m = judge("geo_refit", {**GEO_UNBOOKED, "not_started": ["history_not_passed:no_completion_row"]},
              now=pd.Timestamp("2027-01-10 15:30", tz="UTC"))
    assert m.status == "ok" and "gated until 2027-01-15" in m.zero


def test_a_gate_name_with_a_detail_appended_is_not_the_gate():
    m = judge("geo_finetune", {**GEO_UNBOOKED, "not_started": ["no_champion:anything"]},
              now=pd.Timestamp("2027-01-04 23:50", tz="UTC"))
    assert m.status == "warn"


# --------------------------------------------------------------------------------------------- geo-v1 kill latch (S7 N3)
GEO_KILLED: dict[str, Any] = {"rows_in": 0, "weights_changed": 0, "published": 0, "not_started": ["killed:2027-03-01"]}


@pytest.mark.parametrize("job", ["geo_finetune", "geo_refit"])
def test_killed_warns_for_7_days_from_the_latch_then_fails_until_the_closure_is_recorded(job):
    """SRE re-verify S7 N3: the kill latch is terminal for the spec, but a WARN for ever would let the closure go
    unrecorded. `killed:<latch day>` reads WARN up to the latch day + 7 (the RD records the closure in CLOSED_SPECS),
    then FAIL; no three-WARN streak in between."""
    marks = _nights(job, GEO_KILLED, ["2027-03-01", "2027-03-02", "2027-03-03", "2027-03-04", "2027-03-08",
                                      "2027-03-09"])
    assert [m.status for m in marks] == ["warn"] * 5 + ["fail"]
    assert all(m.streak == 1 for m in marks[:5])
    assert any("record the closure in CLOSED_SPECS by 2027-03-08" in z for z in marks[0].zero)
    assert any("not recorded in CLOSED_SPECS by 2027-03-08" in z for z in marks[-1].zero)


def test_a_killed_reason_without_its_latch_day_fails_at_once():
    """An undatable latch cannot be given a deadline: FAIL, never a WARN for ever."""
    for reason in ("killed", "killed:not-a-day"):
        m = judge("geo_finetune", {**GEO_KILLED, "not_started": [reason]},
                  now=pd.Timestamp("2027-03-01 23:50", tz="UTC"))
        assert m.status == "fail" and any("terminal" in z for z in m.zero)


def test_killed_beside_another_reason_is_judged_as_normal():
    m = judge("geo_finetune", {**GEO_KILLED, "not_started": ["killed:2027-03-01", "no_demo_rows"]},
              now=pd.Timestamp("2027-03-01 23:50", tz="UTC"))
    assert m.status == "warn" and not any("terminal" in z for z in m.zero)


def test_once_the_kill_closure_is_recorded_the_geo_jobs_still_scheduled_fail_naming_the_decision(monkeypatch):
    """After the RD records geo-v1 in CLOSED_SPECS, the existing closed-spec FAIL holds until the jobs leave JOBS."""
    closed = LC.ClosedSpec(spec="geo-v1", closed=pd.Timestamp("2027-03-05").date(), decision="docs/x.md (killed)")
    monkeypatch.setitem(LC.CLOSED_SPECS, "geo-v1", closed)
    found = LC.review({"geo_finetune": {"last_result": GEO_KILLED}, "geo_refit": {"last_result": GEO_KILLED}})
    assert [(f.job, f.status) for f in found] == [("geo_finetune", "fail"), ("geo_refit", "fail")]
    assert all("geo-v1 closed 2027-03-05" in f.reason and "remove it" in f.reason for f in found)
    assert set(LC.closed_but_scheduled(["geo_finetune", "geo_refit", "geo_label"])) == {
        "geo_finetune", "geo_refit", "geo_label"}
