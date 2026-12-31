"""Owner focus directive 2026-12-15, wave 1 (code side; CTO removal plan, research-director ruling
docs/research/ruling-2026-12-15-focus.md): "remove anything else from the system to make it light weight and focused"
on box-learn-v1.

1. The scheduler stops running the dead-model and dead-research jobs: they leave goldbot.ops.jobs.JOBS. Their
   `scheduler.<name>` slots left config/settings.yaml on 2026-12-31 (no MT5 box was up for the change to restart), a
   saved row is pruned, so health drops its job:<name> line, and a server file that names one still loads.
2. The sr-v2, sr-v4, exploration-learner, recalibration-p9 and monthly-walkforward specs close (CLOSED_SPECS); their
   jobs leave JOBS (pinned here, so re-scheduling one fails the unit suite) and the learners leave LEARNING_JOBS:
   nightly_costs stays (costs of record) but its exploration learner would otherwise FAIL after three zero-label days.
3. Ten running arms retire on 2026-12-15 (rows, ids, hashes and K kept: a retirement is not hashed); none is a cohort
   member, so none is pulled back into sending by a learning cohort.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
import yaml

from goldbot.config import DEFAULT_SETTINGS, SchedulerSettings, load_settings, load_yaml
from goldbot.ops import accounts as acc_mod
from goldbot.ops import health
from goldbot.ops import learning_contract as lc
from goldbot.ops.jobs import JOBS, build_scheduler
from goldbot.ops.scheduler import Schedule, Scheduler
from goldbot.research import arms
from tests.test_health import make_ctx
from tests.test_jobs_integration import _ctx

SPEC = Path(__file__).resolve().parents[1] / "config" / "exploration_arms.yaml"
DAY = "2026-12-15"
RULING = "docs/research/ruling-2026-12-15-focus.md"
RULE = f"focus ruling 2026-12-15 ({RULING}): box-learn-v1 only"
DECISION = f"{RULING} §3"

# CTO removal plan 2026-12-15 section 1 "REMOVE W1 (14 jobs)"; tva_scores with the TradingView ideas service
FOCUS_W1_JOBS = frozenset({
    "tournament", "research_director", "weekly_review", "discovery_nightly", "twin_report", "attribution",
    "recalibrate", "model_watch", "self_retrain", "sr_v4_cost_inputs", "sr_v4_cost_inputs_summer", "sr_v4_harm",
    "monthly_walkforward", "tva_scores",
})
# quant F4 (review 2026-12-16): each closed spec states its K as the rl-v1 / geo-v1 entries do
FOCUS_CLOSED_SPECS = {"sr-v2": "K stands as booked: sr-v2 per-run rows", "sr-v4": "K stands as booked: K 9",
                      "exploration-learner": "K stands as booked: K 0", "recalibration-p9": "K stands as booked: K 0",
                      "monthly-walkforward": "K stands as booked: K 0"}
# the frozen hashes before the retirement: a retirement is not hashed, so they never change
FOCUS_ARMS = {
    "Z3V": "0603dbfa44d3f6dc", "Z5V": "76294b5cefe4dd08", "GD1D": "6a483a247bc99d08", "GD1P": "f54e3e01f27e2655",
    "GD1CD": "6a869e4d922ea86e", "GD1CP": "0a94ed9870950a79", "S0": "9c6a7f3d4e90d8af", "S0R": "0919febfbefef8d5",
    "WKS0": "643477cb6642a804", "WKI0": "e0f7bd18d11d3947",
}

# the box-learn-v1 demo take-all rows (prereg-2026-12-15-box-learn-v1.md A4): the learning arms on icm-probe only and
# their replay-only random-ladder twins; the arm pins of other tests add exactly these
BXL_TWINS = {"BXL15": "BXLC15", "BXL1H": "BXLC1H", "BXL4H": "BXLC4H"}
BXL_ARMS = frozenset(BXL_TWINS)
BXL_ROWS = BXL_ARMS | frozenset(BXL_TWINS.values())


# ------------------------------------------------------------------------------------------------ 1. jobs
def test_the_fourteen_focus_jobs_are_no_longer_scheduled():
    assert len(FOCUS_W1_JOBS) == 14
    assert not FOCUS_W1_JOBS & set(JOBS)


def test_the_kept_jobs_stay_scheduled():
    kept = {"nightly_costs", "cost_refresh_check", "saturday_retrain", "calendar_archive", "calendar_archive_sunday",
            "drift_watch", "feed_reconcile", "broker_m1_copy", "broker_ledger", "backup", "restore_drill",
            "tick_record", "tick_record_winter", "limits_job", "daily_review", "loop_check", "findings_check",
            "registry_outbox", "har_days", "har_days_retry", "journal_compact", "arm_lifecycle", "monthly_review",
            "swap_reconcile", "news_coverage"}
    assert set(JOBS) == kept


def test_a_focus_job_has_no_slot_and_its_saved_row_loads_and_is_pruned(tmp_path):
    configured = set(load_yaml(DEFAULT_SETTINGS)["scheduler"])
    assert not FOCUS_W1_JOBS & configured and not FOCUS_W1_JOBS & set(SchedulerSettings.model_fields)
    ctx = _ctx(tmp_path / "data", tmp_path)

    def clock() -> pd.Timestamp:
        return pd.Timestamp("2026-12-15 12:00", tz="UTC")
    old = Scheduler(ctx.state_dir / "scheduler.json", clock=clock)
    for name in sorted(FOCUS_W1_JOBS):
        old.add(name, Schedule(kind="daily", at="06:00"), lambda slot: None)
    # health on the older release's rows, before the scheduler restarts: read as any job, nothing raises
    before = {c.name: c.status for c in health.check_scheduler(make_ctx(ctx.state_dir, now=clock()))}
    assert {before[f"job:{n}"] for n in FOCUS_W1_JOBS} == {"ok"}
    sch = build_scheduler(ctx, clock=clock)
    assert set(sch.state) == set(JOBS)
    after = {c.name for c in health.check_scheduler(make_ctx(ctx.state_dir, now=clock()))}
    assert after == {"scheduler"} | {f"job:{n}" for n in JOBS}


@pytest.mark.parametrize("where", ["settings.yaml", "settings.local.yaml"])
def test_settings_that_still_name_a_focus_slot_load_with_a_warning(tmp_path, caplog, where):
    """An older release's settings.yaml under this code (the moments of a rollback), or a server's own file."""
    base = load_yaml(DEFAULT_SETTINGS)
    slots = {n: {"kind": "daily", "at": "06:00"} for n in FOCUS_W1_JOBS | {"long_history_refresh"}}
    if where == "settings.yaml":
        base["scheduler"] |= slots
    else:
        (tmp_path / where).write_text(yaml.safe_dump({"scheduler": slots}), encoding="utf-8")
    (tmp_path / "settings.yaml").write_text(yaml.safe_dump(base), encoding="utf-8")
    with caplog.at_level("WARNING", logger="goldbot.config"):
        s = load_settings(tmp_path / "settings.yaml")
    assert set(type(s.scheduler).model_fields) == set(JOBS) and all(f"scheduler.{n}" in caplog.text for n in slots)


# ------------------------------------------------------------------------------------------------ 2. specs
def test_the_focus_specs_are_closed_by_the_ruling_and_none_of_their_jobs_is_scheduled():
    for spec, k in FOCUS_CLOSED_SPECS.items():
        c = lc.CLOSED_SPECS[spec]
        assert c.closed.isoformat() == DAY and c.decision == f"{DECISION} ({k})", spec
    assert lc.closed_but_scheduled(JOBS) == []


def test_the_closed_focus_learners_leave_the_learning_contract_and_are_never_judged():
    """Ruling section 3: nightly_costs' learner, recalibrate and self_retrain are out of LEARNING_JOBS; nightly_costs
    stays scheduled (costs of record), so its zero-label nights must not WARN and three must not FAIL."""
    assert not {"nightly_costs", "recalibrate", "self_retrain"} & set(lc.LEARNING_JOBS)
    now = pd.Timestamp("2026-12-16 23:00", tz="UTC")
    assert lc.judge("nightly_costs", {"exploration": {"labelled": {}}}, None, now) is None
    assert lc.review({"nightly_costs": {"last_result": {"exploration": {}}},
                      "self_retrain": {"last_result": {}}, "recalibrate": {"last_result": {}}}) == []


# ------------------------------------------------------------------------------------------------ 3. arms
def test_the_ten_focus_arms_retire_on_the_day_under_the_ruling_with_their_hashes_unchanged():
    spec = {a.id: a for a in arms.load_arms(SPEC)}            # hash-checked: a retirement never edits the frozen body
    for arm_id, h in FOCUS_ARMS.items():
        a = spec[arm_id]
        assert a.retired and a.retired_day == DAY and a.retired_rule == RULE, arm_id
        assert a.config_hash == h == arms.arm_hash(a), arm_id
        assert a.status == "run", arm_id                       # the row stays; the engine keeps its exits


def test_no_learning_cohort_names_a_focus_arm():
    """A retired arm a cohort names joins it and sends again (engine/exploration_cohort.py)."""
    for name, acc in acc_mod.load_accounts(logins=False).items():
        cohort = acc.exploration.cohort if acc.exploration is not None else None
        if cohort is not None:
            assert not set(FOCUS_ARMS) & set(cohort.arms), name


# ------------------------------------------------------------------------------------------------ 4. feedback loop
def test_unread_weekly_proposals_read_ok_while_no_reader_is_scheduled(tmp_path):
    """daily_review still writes Monday roll-ups with proposals, but their reader (weekly_review) left JOBS: the
    feedback loop must not FAIL "unread past 8 d" for a consumer the focus ruling switched off."""
    from goldbot.ops.checks import loop
    from goldbot.research.daily_review import VariantProposal, WeeklyRollup, weekly_path
    now = pd.Timestamp("2026-12-23 14:00", tz="UTC")
    week = WeeklyRollup(week_ending="2026-12-13", generated_utc=now - pd.Timedelta("9D"),
                        proposals=[VariantProposal(title="t", rationale="r")])
    path = weekly_path(tmp_path, "2026-12-13")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(week.model_dump_json(), encoding="utf-8")
    assert "weekly_review" not in JOBS
    item = {i.writer: i for i in loop.loop_items(tmp_path, now, None)}["proposals"]
    assert item.verdict == "ok" and item.reason == "no reader scheduled (focus 2026-12-15)", item


# ------------------------------------------------------------------------------------------------ 5. promotion
def _challenger_passing_gates(tmp_path: Path, monkeypatch, *, promote: bool, age_weeks: int = 0):
    from types import SimpleNamespace

    from goldbot.ops import jobs
    from goldbot.research.model_registry import ModelRegistry
    from goldbot.research.promotion import GateCheck, PromotionDecision
    reg = ModelRegistry(tmp_path / "models")
    now = pd.Timestamp("2026-12-19 06:00", tz="UTC")
    e = reg.ensure_rule_challenger(family="box_break", agent_id="bb", now=now)
    assert e is not None
    monkeypatch.setattr(jobs, "_backtest_stats", lambda entry: object())
    monkeypatch.setattr(jobs, "shadow_stats", lambda ctx, entry: SimpleNamespace(n_trades=60, n_clusters=60))
    monkeypatch.setattr(jobs, "evaluate_promotion", lambda bt, sh, champ: PromotionDecision(
        promote=promote, ready=True, checks=[GateCheck(name="sharpe", passed=promote, detail="")]))
    at = now + pd.Timedelta(weeks=age_weeks)
    out = jobs._decide_challengers(SimpleNamespace(models=reg, state_dir=tmp_path), "bb", at)  # type: ignore[arg-type]
    return reg, e, out


def test_saturday_retrain_never_promotes_while_model_watch_is_unscheduled(tmp_path, monkeypatch):
    """Trading-safety LOW-4 (review 2026-12-16): model_watch (the CUSUM rollback of a new champion) left JOBS, so a
    challenger passing every gate is recorded, not promoted; it stays a challenger and no champion appears."""
    assert "model_watch" not in JOBS
    reg, e, out = _challenger_passing_gates(tmp_path, monkeypatch, promote=True)
    assert out == [{"version": e.version, "action": "promotion_skipped",
                    "reason": "no model_watch scheduled (focus 2026-12-15)"}]
    assert reg.get(e.version).status == "challenger" and reg.champion("bb") is None


def test_a_skipped_challenger_still_expires_after_its_shadow_weeks(tmp_path, monkeypatch):
    """Code review LOW (2026-12-16): a promotion_skipped challenger is not shadowed for ever."""
    from goldbot.ops.jobs import CHALLENGER_MAX_WEEKS
    reg, e, out = _challenger_passing_gates(tmp_path, monkeypatch, promote=True, age_weeks=CHALLENGER_MAX_WEEKS + 1)
    assert out == [{"version": e.version, "action": "expired"}] and reg.get(e.version).status == "retired"


def test_saturday_retrain_still_retires_a_challenger_that_fails_its_gates(tmp_path, monkeypatch):
    reg, e, out = _challenger_passing_gates(tmp_path, monkeypatch, promote=False)
    assert out[0]["action"] == "retired" and reg.get(e.version).status == "retired"


def test_saturday_retrain_promotes_again_once_model_watch_is_scheduled(tmp_path, monkeypatch):
    from goldbot.ops import jobs
    monkeypatch.setitem(jobs.JOBS, "model_watch", lambda ctx, slot: {})
    reg, e, out = _challenger_passing_gates(tmp_path, monkeypatch, promote=True)
    assert out[0]["action"] == "promoted" and reg.champion("bb").version == e.version
