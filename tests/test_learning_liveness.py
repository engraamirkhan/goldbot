"""Learning liveness judged by OUTPUT (S5, plan W1-C): learners that write nothing and watchers that watch nothing
warn, then fail; model influence is counted from the decisions; open positions without a broker stop fail; the
permanent noise warnings (a late broker minute that was replaced, an optional key) read OK."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.ops import health
from goldbot.ops.checks import learning
from goldbot.ops.checks import self_retrain as sr_check
from goldbot.research import drift
from tests.test_health import SETTINGS, engine, make_ctx, write

TODAY = pd.Timestamp("2026-11-25 07:45", tz="UTC")      # the brain as measured on 11-25
NS = 1_000_000_000


def _ns(ts: pd.Timestamp) -> int:
    return int(ts.value)


def _aux(tmp_path: Path) -> Database:
    return Database.open(tmp_path, "aux")


def _today_settings() -> Any:
    """settings.yaml as deployed on 11-25: H-62 and HAR off, the allocator equal, self-retrain on."""
    s = SETTINGS
    ex = s.research.exploration.model_copy(update={"allocator": "equal", "meta_labeller": False})
    har = s.research.har_abstention.model_copy(update={"enabled": False})
    srs = s.research.self_retrain.model_copy(update={"enabled": True})
    return s.model_copy(update={"research": s.research.model_copy(
        update={"exploration": ex, "har_abstention": har, "self_retrain": srs})})


def _seed_today(tmp_path: Path, now: pd.Timestamp = TODAY) -> None:
    """11-25: one self-retrain run (812 of 9,289 labels with features), 1 shadow model, nightly weights computed,
    every other learning table empty; drift.json and model_watch.json watch no model."""
    db = _aux(tmp_path)
    run_ns = _ns(pd.Timestamp("2026-11-24 07:54", tz="UTC"))
    slot_ns = _ns(pd.Timestamp("2026-11-22 15:00", tz="UTC"))
    with db.write() as c:
        for run_id, broker, labels, feats, weights, arms, shadow in (("r1", "icm", 9289, 812, 41, 1, 1),
                                                                     ("r2", "vantage", 0, 0, 0, 0, 0)):
            c.execute("INSERT INTO self_retrain_runs (run_id, broker, spec_version, slot_ns, cutoff_ns, run_ns, "
                      "status, n_labels, n_with_features, n_features, n_weights, n_arms, n_active, n_shadow, "
                      "n_demoted, detail) VALUES (?, ?, 'sr-v2', ?, ?, ?, 'ok', ?, ?, 40, ?, ?, 0, ?, 0, '{}')",
                      (run_id, broker, slot_ns, slot_ns - 10 * NS, run_ns, labels, feats, weights, arms, shadow))
        c.execute("INSERT INTO self_retrain_models (model_version, run_id, broker, arm_id, spec_version, status, "
                  "status_reason, gate_pass, cutoff_ns, activation_ns, n_train, n_features, n_weights, model, oos, "
                  "recorded_ns, status_ns) VALUES ('m1', 'r1', 'icm', 'RBR15', 'sr-v2', 'shadow', 'gate', 0, ?, ?, "
                  "132, 40, 41, '{}', '{}', ?, ?)", (slot_ns - 10 * NS, slot_ns + 10 * NS, run_ns, run_ns))
        c.execute("INSERT INTO exploration_broker_weights (run_ns, broker, arm_id, style, weight, detail) "
                  "VALUES (?, 'icm', 'A', 'scalp', 0.5, '{}')", (_ns(now - pd.Timedelta(hours=9)),))
        c.execute("INSERT INTO exploration_obs (candidate_id, account_id, arm_id, family, style, tf, side, is_control, "
                  "decision_ns, session_day, taken, recorded_ns, broker) VALUES ('seed', 'icm-demo', 'A', 'f', "
                  "'scalp', '15m', 1, 0, ?, '2026-11-20', 1, ?, 'icm')",
                  (_ns(now - pd.Timedelta(days=5)), _ns(now - pd.Timedelta(days=5))))
    stamp = (now - pd.Timedelta(hours=8)).isoformat()
    write(tmp_path / "drift.json", {"ts": stamp, "agents": {}, "halted": {}, "size_factor": {}})
    write(tmp_path / "model_watch.json", {"ts": stamp, "agents": {}})


def _liveness(tmp_path: Path, now: pd.Timestamp, settings: Any = None) -> dict[str, Any]:
    out = health.check_learning_liveness(make_ctx(tmp_path, now=now, settings=settings or _today_settings()))
    return {c.name: c for c in out}


def test_todays_brain_gives_one_check_per_learner_and_watcher_and_warns_on_each_dead_one(tmp_path):
    _seed_today(tmp_path)
    by = _liveness(tmp_path, TODAY)
    for name in ("learning:har_days", "learning:arm_lifecycle_verdicts", "learning:cost_cells", "watch:drift_watch"):
        assert by[name].status == "warn", (name, by[name].reason)
    assert "0 rows" in by["learning:cost_cells"].reason
    assert "watches 0 of 1 self-retrain model" in by["watch:drift_watch"].reason and "m1" in \
        by["watch:drift_watch"].reason
    # SRE review H1: computed-not-applied is model_influence's to report; retired learners read ok with their reason;
    # model_watch is the rollback of every filter that may gate demo entries (ADR 0111): it must cover m1 (sr-v2)
    assert by["learning:exploration_weights"].status == "ok"
    assert "computed, not applied" in by["learning:exploration_weights"].reason
    assert by["learning:meta_labeller"].status == "ok" and "retired 2026-11-13" in by["learning:meta_labeller"].reason
    assert by["learning:arm_priors"].status == "ok" and "never wired" in by["learning:arm_priors"].reason
    assert by["watch:model_watch"].status == "warn" and "model_watch is blind" in by["watch:model_watch"].reason
    assert "learning:long_tf_decisions" not in by and "learning:swap_reconcile" not in by
    assert by["learning:self_retrain"].status == "ok"


def _one_running_discovered_arm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = tmp_path / "spec_arms.yaml"
    spec.write_text("arms:\n- {id: D2611-1, rule: spec_rule, role: learning, status: run,\n"
                    "   params: {per_trade_bracket: 'spec_exit:0123456789ab'}}\n"
                    "- {id: D2611-2, rule: spec_rule, role: learning, status: run, retired_day: '2026-11-22',\n"
                    "   retired_rule: kill,\n"
                    "   params: {per_trade_bracket: 'spec_exit:ba9876543210'}}\n")
    monkeypatch.setattr(learning, "SPEC_ARMS", spec)


def test_a_dead_learner_fails_48_hours_after_the_grace_start_and_each_check_stands_alone(tmp_path, monkeypatch):
    _one_running_discovered_arm(tmp_path, monkeypatch)
    _seed_today(tmp_path)
    by = _liveness(tmp_path, learning.LIVENESS_FROM + pd.Timedelta(hours=49))
    assert by["learning:arm_lifecycle_verdicts"].status == "fail"
    assert by["learning:cost_cells"].status == "fail"
    assert by["watch:drift_watch"].status == "fail"
    assert by["learning:har_days"].status == "warn"           # switched off: never FAILs


def test_arm_lifecycle_with_no_running_discovered_arm_warns_on_its_input_and_never_fails(tmp_path, monkeypatch):
    """Incident 2026-11-29: config/spec_arms.yaml holds `arms: []` (every discovered arm replay_only since 11-22), so
    the verdicts have no input; the clock FAILed it (and paged the owner) for a learner with nothing to judge."""
    spec = tmp_path / "spec_arms.yaml"
    spec.write_text("arms: []\n")
    monkeypatch.setattr(learning, "SPEC_ARMS", spec)
    _seed_today(tmp_path)
    for now in (TODAY, learning.LIVENESS_FROM + pd.Timedelta(days=30)):
        c = _liveness(tmp_path, now)["learning:arm_lifecycle_verdicts"]
        assert c.status == "warn", c.reason
        assert "no input: 0 running discovered arms" in c.reason
    assert learning.running_discovered(None, (learning.SPEC_PATH, spec)) == 0
    _one_running_discovered_arm(tmp_path, monkeypatch)
    paths = (learning.SPEC_PATH, learning.SPEC_ARMS)
    assert learning.running_discovered(None, paths) == 1             # a retired_day row is no input
    assert learning.running_discovered(None, (learning.SPEC_PATH, tmp_path / "missing.yaml")) == 0   # optional
    assert learning.running_discovered(None, (tmp_path / "missing.yaml",)) is None   # the ARM-SPEC must read
    (tmp_path / "bad.yaml").write_text("arms: [unclosed\n")
    assert learning.running_discovered(None, (learning.SPEC_PATH, tmp_path / "bad.yaml")) is None  # clock judges


def test_a_running_discovered_arm_only_in_the_hot_loaded_registry_still_fails_a_dead_learner(tmp_path, monkeypatch):
    """Code review of 9f13e8d1: autodisc registration writes aux.db arm_registry, never spec_arms.yaml; the job reads
    all three sources, so the gate must too, or a dead learner with real input would WARN forever."""
    from goldbot.engine import arm_registry
    spec = tmp_path / "spec_arms.yaml"
    spec.write_text("arms: []\n")
    monkeypatch.setattr(learning, "SPEC_ARMS", spec)
    _seed_today(tmp_path)
    arm_registry.append(str(tmp_path), account_id="icm-probe", style="scalp", max_loss=15.0, source="test",
                        row={"id": "D2611-7", "rule": "spec_rule", "role": "learning", "status": "run",
                             "params": {"per_trade_bracket": "spec_exit:0123456789ab"}})
    by = _liveness(tmp_path, learning.LIVENESS_FROM + pd.Timedelta(hours=49))
    assert by["learning:arm_lifecycle_verdicts"].status == "fail", by["learning:arm_lifecycle_verdicts"].reason


def test_the_grace_starts_at_the_first_deploy_whose_commit_contains_this_change(tmp_path, monkeypatch):
    late = learning.LIVENESS_FROM + pd.Timedelta(days=3)
    contains = {"old": False, "new": True, "unknown": None}
    monkeypatch.setattr(learning, "_contains_change", lambda to, repo: contains[to])
    (tmp_path / "deploys.jsonl").write_text("\n".join(json.dumps(r) for r in (
        {"ts": (learning.LIVENESS_FROM + pd.Timedelta(hours=1)).isoformat(), "result": "deployed", "to": "old"},
        {"ts": (late - pd.Timedelta(hours=2)).isoformat(), "result": "deployed", "to": "unknown"},
        {"ts": late.isoformat(), "result": "rolled_back", "to": "new"},
        {"ts": (late + pd.Timedelta(hours=1)).isoformat(), "result": "deployed", "to": "new"})) + "\n")
    assert learning.grace_start(tmp_path) == late + pd.Timedelta(hours=1)
    _seed_today(tmp_path)
    by = _liveness(tmp_path, late + pd.Timedelta(hours=10))
    assert by["learning:cost_cells"].status == "warn"
    assert learning.grace_start(tmp_path / "nowhere") == learning.LIVENESS_FROM


def test_git_ancestry_says_whether_a_deploy_contains_the_change(monkeypatch):
    import subprocess
    head = subprocess.run(["git", "-C", str(learning.REPO), "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()          # present in a shallow CI checkout too
    monkeypatch.setattr(learning, "CHANGE_COMMIT", head)
    monkeypatch.setattr(learning, "_CONTAINS", {})
    assert learning._contains_change(head, learning.REPO) is True
    assert learning._contains_change("0" * 40, learning.REPO) is None


def test_a_learner_switched_off_in_settings_warns_with_its_flag_and_never_fails(tmp_path):
    _seed_today(tmp_path)
    by = _liveness(tmp_path, learning.LIVENESS_FROM + pd.Timedelta(days=30))
    assert by["learning:har_days"].status == "warn"
    assert "switched off (research.har_abstention.enabled)" in by["learning:har_days"].reason


def test_a_learner_writing_inside_its_cadence_is_ok_and_one_overdue_warns_then_fails():
    spec = learning.Learner(name="x", table="t", ts_col="ts", cadence_h=24.0, slack_h=6.0, why="test")
    now = learning.LIVENESS_FROM + pd.Timedelta(days=10)
    fresh = learning.LearnerRead(name="x", rows=5, last=now - pd.Timedelta(hours=20))
    late = learning.LearnerRead(name="x", rows=5, last=now - pd.Timedelta(hours=31))
    dead = learning.LearnerRead(name="x", rows=5, last=now - pd.Timedelta(hours=31 + 48))
    assert learning.judge_learner(spec, fresh, enabled=True, applied=True, now=now).status == "ok"
    assert learning.judge_learner(spec, late, enabled=True, applied=True, now=now).status == "warn"
    assert learning.judge_learner(spec, dead, enabled=True, applied=True, now=now).status == "fail"


def test_a_fill_driven_learner_survives_a_weekend_without_output():
    spec = next(x for x in learning.LEARNERS if x.name == "cost_cells")
    cad, slack = learning.cadence(spec, SETTINGS)
    assert cad >= learning.FILL_DRIVEN_CADENCE_H
    friday_night = pd.Timestamp("2026-12-04 23:00", tz="UTC")
    read = learning.LearnerRead(name="cost_cells", rows=9, last=friday_night)
    monday = pd.Timestamp("2026-12-07 07:00", tz="UTC")
    assert learning.judge_learner(spec, read, enabled=True, applied=True, now=monday, cadence_h=cad,
                                  slack_h=slack).status == "ok"


def test_a_watcher_is_judged_by_model_ids_not_by_its_count():
    now = TODAY
    models = {"m1": now - pd.Timedelta(days=1), "m2": now - pd.Timedelta(days=1)}
    other = learning.WatcherReport(name="drift_watch", subjects=frozenset({"agent-x"}), ts=now)
    both = learning.WatcherReport(name="drift_watch", subjects=frozenset({"m1", "m2"}), ts=now)
    stale = learning.WatcherReport(name="drift_watch", subjects=frozenset({"m1", "m2"}), ts=now - pd.Timedelta(days=3))
    blind = learning.judge_watcher(other, must_cover=models, now=now)
    assert blind.status == "warn" and "watches 0 of 2" in blind.reason and "m1, m2" in blind.reason
    assert learning.judge_watcher(both, must_cover=models, now=now).status == "ok"
    assert learning.judge_watcher(stale, must_cover=models, now=now).status == "warn"
    idle = learning.WatcherReport(name="drift_watch", subjects=frozenset(), ts=now)
    assert learning.judge_watcher(idle, must_cover={}, now=now).status == "ok"
    later = learning.LIVENESS_FROM + pd.Timedelta(hours=49)
    assert learning.judge_watcher(other, must_cover=models, now=later).status == "fail"


def test_liveness_is_absent_where_no_aux_db_lives_or_no_candidate_was_ever_recorded(tmp_path):
    assert not learning.on_brain(make_ctx(tmp_path))
    _aux(tmp_path)
    assert not learning.on_brain(make_ctx(tmp_path))
    _seed_today(tmp_path)
    assert learning.on_brain(make_ctx(tmp_path))


# ---------------------------------------------------------------------------------------------- influence
def _obs(db: Database, n: int, now: pd.Timestamp, *, scored: int = 0, changed: int = 0) -> None:
    with db.write() as c:
        for i in range(n):
            meta = 0.6 if i < scored else None
            blocked = "model_drop" if i < changed else None
            c.execute("INSERT INTO exploration_obs (candidate_id, account_id, arm_id, family, style, tf, side, "
                      "is_control, decision_ns, session_day, taken, blocked_reason, meta_p, model_version, "
                      "recorded_ns, broker) VALUES (?, 'icm-demo', 'A', 'f', 'scalp', '15m', 1, 0, ?, '2026-11-25', "
                      "?, ?, ?, ?, ?, 'icm')",
                      (f"c{i}", _ns(now - pd.Timedelta(hours=2)), int(blocked is None), blocked, meta,
                       "v1" if meta is not None else None, _ns(now)))


def test_influence_is_zero_and_warns_when_no_decision_carries_a_model(tmp_path):
    _obs(_aux(tmp_path), 40, TODAY)
    c = health.check_model_influence(make_ctx(tmp_path, now=TODAY, settings=_today_settings()))
    assert c.status == "warn"
    assert "0 of 40" in c.reason and "0.0 % scored" in c.reason


def test_influence_counts_scored_and_changed_decisions(tmp_path):
    _obs(_aux(tmp_path), 40, TODAY, scored=30, changed=4)
    con = sqlite3.connect(tmp_path / "aux.db")
    try:
        inf = learning.influence(con, since=TODAY - pd.Timedelta(hours=24), until=TODAY)
    finally:
        con.close()
    assert (inf.n, inf.scored, inf.changed) == (40, 30, 4)
    assert inf.scored_pct == pytest.approx(75.0)
    c = health.check_model_influence(make_ctx(tmp_path, now=TODAY, settings=_today_settings()))
    assert c.status == "ok"


def test_influence_names_the_models_refused_for_missing_provenance(tmp_path):
    # the 11-24 self_retrain_models rows predate migration 45: no model_sha256/feature_versions, so shadow scoring
    # refuses them (goldbot/engine/shadow_scoring.py) and "learning reaches nothing" must say why
    _seed_today(tmp_path)                   # one shadow model, m1, without provenance
    _obs(_aux(tmp_path), 40, TODAY)
    c = health.check_model_influence(make_ctx(tmp_path, now=TODAY, settings=_today_settings()))
    assert c.status == "warn"
    assert "0 served: 1 rows refused (no provenance, trained before migration 45)" in c.reason


def test_influence_counts_a_null_feature_version_as_refused_by_the_scorers_own_rule(tmp_path):
    # code review of #503: health and scorer share one rule; 'null' is no recorded feature version to the scorer
    from goldbot.research import self_retrain as sr
    _seed_today(tmp_path)
    with _aux(tmp_path).write() as c:
        c.execute("UPDATE self_retrain_models SET model_sha256 = ?, feature_versions = 'null'",
                  (sr.model_sha256("{}"),))
    _obs(_aux(tmp_path), 40, TODAY)
    chk = health.check_model_influence(make_ctx(tmp_path, now=TODAY, settings=_today_settings()))
    assert "0 served: 1 rows refused (no provenance, trained before migration 45)" in chk.reason


def test_influence_is_read_at_most_every_15_minutes(tmp_path):
    db = _aux(tmp_path)
    _obs(db, 10, TODAY)
    ctx = make_ctx(tmp_path, now=TODAY, settings=_today_settings())
    assert "0 of 10" in health.check_model_influence(ctx).reason
    with db.write() as c:
        c.execute("UPDATE exploration_obs SET meta_p = 0.7")
    assert "0 of 10" in health.check_model_influence(ctx).reason            # cached
    later = make_ctx(tmp_path, now=TODAY + pd.Timedelta(minutes=16), settings=_today_settings())
    assert "10 of 10" in health.check_model_influence(later).reason


def test_influence_is_ok_with_no_candidates_in_the_window(tmp_path):
    _seed_today(tmp_path)          # one candidate five days ago, none in the last 24 h
    c = health.check_model_influence(make_ctx(tmp_path, now=TODAY, settings=_today_settings()))
    assert c.status == "ok" and "no candidates" in c.reason


# ---------------------------------------------------------------------------------------------- self-retrain
def test_self_retrain_warns_on_a_late_run_low_label_use_a_broker_with_no_rows_and_nothing_active(tmp_path):
    _seed_today(tmp_path)
    c = health.check_self_retrain(make_ctx(tmp_path, now=TODAY, settings=_today_settings()))
    assert c is not None and c.status == "warn"
    assert c.reason.startswith("next slot 2026-11-29 15:00 UTC; run of 2026-11-24: ")
    assert "40.9 h late" in c.reason
    assert "8.7 % of labels" in c.reason
    assert "vantage: 0 labels" in c.reason
    assert "0 active" in c.reason


def test_self_retrain_extra_rules_stay_quiet_on_a_clean_run():
    slot = pd.Timestamp("2026-11-29 15:00", tz="UTC")
    run = {"broker": "icm", "status": "ok", "slot_ns": _ns(slot), "run_ns": _ns(slot + pd.Timedelta(minutes=20)),
           "n_labels": 1000, "n_with_features": 900, "n_active": 1}
    assert sr_check.extra_warnings([run], max_late_h=6.0, now=slot + pd.Timedelta(hours=1)) == []


def test_label_use_is_judged_on_the_labels_the_spec_can_admit_and_the_raw_share_is_still_reported():
    """Coverage 2026-11-29: rows decided before the spec's NOMINAL_FROM can never carry a point-in-time snapshot (signed
    prereg; the 11-25 audit failed), so they are reported, not counted as a plumbing loss. A run recorded before the
    split (no `admissible` in its detail) is judged on all its labels, as before."""
    slot = pd.Timestamp("2026-11-29 15:00", tz="UTC")
    base = {"broker": "icm", "status": "ok", "slot_ns": _ns(slot), "run_ns": _ns(slot + pd.Timedelta(minutes=20)),
            "n_labels": 9289, "n_with_features": 1800, "n_active": 1}
    now = slot + pd.Timedelta(hours=1)
    ok = base | {"detail": json.dumps({"counts": {"admissible": 2000, "pre_nominal_from": 7000}})}
    assert sr_check.extra_warnings([ok], max_late_h=6.0, now=now) == []
    use = sr_check.label_use([ok])
    assert "1800 of 2000 admissible labels (90.0 %)" in use and "7000 decided before" in use
    assert "1800 of 9289 labels (19.4 %)" in use
    low = base | {"detail": json.dumps({"counts": {"admissible": 4000, "pre_nominal_from": 5000}})}
    got = sr_check.extra_warnings([low], max_late_h=6.0, now=now)
    assert any("1800 of 4000 admissible labels (45.0 %" in w for w in got)
    old = base | {"detail": "{}"}
    assert any("1800 of 9289 labels" in w for w in sr_check.extra_warnings([old], max_late_h=6.0, now=now))


def _sr_run(broker: str, labels: int, used: int, **counts: int) -> dict[str, Any]:
    slot = pd.Timestamp("2026-11-29 15:00", tz="UTC")
    return {"broker": broker, "status": "ok", "slot_ns": _ns(slot), "run_ns": _ns(slot + pd.Timedelta(minutes=20)),
            "n_labels": labels, "n_with_features": used, "n_active": 1, "detail": json.dumps({"counts": counts})}


NOW_SR = pd.Timestamp("2026-11-29 16:00", tz="UTC")


def test_a_run_with_labels_but_none_admissible_warns():
    """Quant C1 on #533: labels > 0 and 0 admissible is never silent."""
    run = _sr_run("icm", 500, 0, admissible=0, pre_nominal_from=500)
    got = sr_check.extra_warnings([run], max_late_h=6.0, now=NOW_SR)
    assert "icm: 0 admissible labels of 500 (all decided before the spec's point-in-time floor)" in got


def test_label_use_is_judged_per_broker_so_one_broker_never_masks_another():
    """Quant C2 on #533: icm at 90 % of its admissible labels, vantage at 10 %: vantage WARNs, icm does not."""
    icm = _sr_run("icm", 8000, 1800, admissible=2000, pre_nominal_from=6000)
    van = _sr_run("vantage", 1500, 50, admissible=500, pre_nominal_from=1000)
    got = sr_check.extra_warnings([icm, van], max_late_h=6.0, now=NOW_SR)
    assert any(w.startswith("vantage: trained on 50 of 500 admissible labels (10.0 %") for w in got)
    assert not any(w.startswith("icm: trained on") for w in got)


def test_label_use_reports_strategy_rows_apart_from_controls():
    """Quant C6 on #533: strategy rows are what the per-arm filter trains on."""
    run = _sr_run("icm", 8000, 1800, admissible=2000, pre_nominal_from=6000, strategy_admissible=300,
                  strategy_with_features=274)
    assert "strategy rows 274 of 300 admissible (91.3 %)" in sr_check.label_use([run])


def test_a_broker_skipped_for_no_labels_raises_no_zero_label_or_zero_served_warning():
    """Brain 2026-11-29: a broker with no labels (dark, no fills) is a skip, not a failure: no "0 labels" or "0 served
    models" WARN for it, and the reason names the skip. Another broker's 0 labels still WARNs."""
    icm = _sr_run("icm", 8000, 1800, admissible=2000, pre_nominal_from=6000)
    van = _sr_run("vantage", 0, 0) | {"status": "skipped", "n_active": 0, "n_served": 0}
    assert sr_check.extra_warnings([icm, van], max_late_h=6.0, now=NOW_SR) == []
    assert "vantage: skipped (no labels)" in sr_check.label_use([icm, van])
    dark_ok = _sr_run("vantage", 0, 0) | {"n_active": 0, "n_served": 0}     # an `ok` row with 0 labels still WARNs
    assert "vantage: 0 labels" in sr_check.extra_warnings([icm, dark_ok], max_late_h=6.0, now=NOW_SR)


def test_a_failed_broker_row_is_never_reported_as_zero_labels():
    """Diagnostics 2026-12-02: an error row (counts unknown, `latest_runs` reads them None) already reads "run
    failed" in health's reason; it never adds "N: 0 labels" or a "trained on 0 of 0" label use. Another broker's
    real 0 labels still WARNs."""
    icm = _sr_run("icm", 8000, 1800, admissible=2000, pre_nominal_from=6000)
    for status in ("error", "labels_missing"):
        bad = _sr_run("vantage", 0, 0) | {"status": status, "n_labels": None, "n_with_features": None,
                                          "n_active": 0, "n_served": 0}
        got = sr_check.extra_warnings([icm, bad], max_late_h=6.0, now=NOW_SR)
        assert not any("0 labels" in w for w in got), got
        use = sr_check.label_use([icm, bad])
        assert f"vantage: run failed ({status})" in use and "vantage: trained" not in use
    dark_ok = _sr_run("vantage", 0, 0) | {"n_active": 0, "n_served": 0}
    assert "vantage: 0 labels" in sr_check.extra_warnings([icm, dark_ok], max_late_h=6.0, now=NOW_SR)


def test_label_use_reports_label_coverage_of_horizon_complete_candidates_without_a_threshold():
    """Quant review of df017896 (optional): labels / (labels + horizon-complete unlabelled), reported only."""
    run = _sr_run("icm", 900, 850, admissible=900, pre_nominal_from=0, unlabelled_complete=100) | {
        "detail": json.dumps({"counts": {"admissible": 900, "pre_nominal_from": 0, "label_coverage": 0.9}})}
    assert "label coverage 90.0 %" in sr_check.label_use([run])
    assert sr_check.extra_warnings([run], max_late_h=6.0, now=NOW_SR) == []


def _rbr15_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """icm-probe's sr-v4 pair as it stood while RBR15 sent (Phase B, prereg rev 7 (1)): RBR15's sr-v4 filter is what
    serves at icm. Since the 2026-12-07 ruling (RBR15-WAIVER-HARM-WATCH: STOP) RBR15 is replay_only everywhere and the
    shipped accounts serve nothing (`test_the_shipped_accounts_serve_no_filter_since_rbr15_is_replay_only`); the
    checks below are about other things, so they read the served count on the pair as it stood."""
    from goldbot.engine import shadow_scoring

    def eligible(accounts: Any, *, sr_v4_bound: bool = False) -> dict[str, frozenset[str]]:
        return {"icm": frozenset({"RBR15"}) if sr_v4_bound else frozenset(), "vantage": frozenset()}
    monkeypatch.setattr(shadow_scoring, "gate_eligible_arms", eligible)


def test_the_health_check_reads_a_skipped_broker_row_as_ok(tmp_path, monkeypatch):
    _rbr15_bound(monkeypatch)
    slot = pd.Timestamp("2026-11-29 15:00", tz="UTC")
    db = _aux(tmp_path)
    with db.write() as c:
        for run_id, broker, n, detail in (("r1", "icm", 1000, "{}"),
                                          ("r2", "vantage", 0, json.dumps({"skip": "no labels"}))):
            c.execute("INSERT INTO self_retrain_runs (run_id, broker, spec_version, slot_ns, cutoff_ns, run_ns, "
                      "status, n_labels, n_with_features, n_features, n_weights, n_arms, n_active, n_shadow, "
                      "n_demoted, detail) VALUES (?, ?, 'sr-v2', ?, ?, ?, 'ok', ?, ?, 40, 41, 1, 1, 0, 0, ?)",
                      (run_id, broker, _ns(slot), _ns(slot) - 10 * NS, _ns(slot + pd.Timedelta(minutes=20)), n,
                       int(n * 0.9), detail))
        c.execute("INSERT INTO self_retrain_models (model_version, run_id, broker, arm_id, spec_version, status, "
                  "status_reason, gate_pass, cutoff_ns, activation_ns, n_train, n_features, n_weights, model, oos, "
                  "recorded_ns, status_ns) VALUES ('m1', 'r1', 'icm', 'RBR15', 'sr-v4', 'shadow', 'gate', 1, ?, ?, "
                  "132, 40, 41, '{}', '{}', ?, ?)", (_ns(slot) - 10 * NS, _ns(slot) + 10 * NS, _ns(slot), _ns(slot)))
    chk = health.check_self_retrain(make_ctx(tmp_path, now=slot + pd.Timedelta(hours=2), settings=_today_settings()))
    assert chk is not None and chk.status == "ok", chk
    assert "failed" not in chk.reason and "vantage skipped (no labels)" in chk.reason


def test_the_warn_reason_also_carries_the_raw_share_and_the_pre_floor_count(tmp_path):
    """Quant C3 on #533 (ADR 0112 decision 2): every reason prints the raw share and the pre-floor count, WARN too."""
    _seed_today(tmp_path)
    with _aux(tmp_path).write() as conn:
        conn.execute("UPDATE self_retrain_runs SET detail = ? WHERE broker = 'icm'",
                     (json.dumps({"counts": {"admissible": 2000, "pre_nominal_from": 7000}}),))
    chk = health.check_self_retrain(make_ctx(tmp_path, now=TODAY, settings=_today_settings()))
    assert chk is not None and chk.status == "warn"
    assert "decided before" in chk.reason and "812 of 9289 labels (8.7 %)" in chk.reason


def test_a_late_first_run_stops_warning_after_a_day_and_the_reason_names_the_next_slot(tmp_path):
    # SRE 11-27: the 11-24 run (slot 11-22, run_if_never_run) read "40.9 h late" every day, and the 4 h cycle report
    # took it for "self_retrain stopped"; the next slot is Sun 11-29 15:00 UTC
    _seed_today(tmp_path)
    now = pd.Timestamp("2026-11-27 09:00", tz="UTC")
    c = health.check_self_retrain(make_ctx(tmp_path, now=now, settings=_today_settings()))
    assert c is not None
    assert c.reason.startswith("next slot 2026-11-29 15:00 UTC; ")
    assert "late" not in c.reason


def test_an_ok_self_retrain_reason_leads_with_the_next_slot(tmp_path, monkeypatch):
    _rbr15_bound(monkeypatch)
    slot = pd.Timestamp("2026-11-29 15:00", tz="UTC")
    db = _aux(tmp_path)
    with db.write() as c:
        c.execute("INSERT INTO self_retrain_runs (run_id, broker, spec_version, slot_ns, cutoff_ns, run_ns, status, "
                  "n_labels, n_with_features, n_features, n_weights, n_arms, n_active, n_shadow, n_demoted, detail) "
                  "VALUES ('r1', 'icm', 'sr-v2', ?, ?, ?, 'ok', 1000, 900, 40, 41, 1, 1, 0, 0, '{}')",
                  (_ns(slot), _ns(slot) - 10 * NS, _ns(slot + pd.Timedelta(minutes=20))))
        c.execute("INSERT INTO self_retrain_models (model_version, run_id, broker, arm_id, spec_version, status, "
                  "status_reason, gate_pass, cutoff_ns, activation_ns, n_train, n_features, n_weights, model, oos, "
                  "recorded_ns, status_ns) VALUES ('m1', 'r1', 'icm', 'RBR15', 'sr-v4', 'shadow', 'gate', 1, ?, ?, "
                  "132, 40, 41, '{}', '{}', ?, ?)", (_ns(slot) - 10 * NS, _ns(slot) + 10 * NS, _ns(slot), _ns(slot)))
    # the served filter: RBR15 entered on icm only through icm-probe, whose sr-v4 gate bound it (Phase B), so its
    # sr-v4 v0 is what served there (an sr-v2 filter of RBR15 serves nothing: tests/test_sr_v4_phase_b.py)
    chk = health.check_self_retrain(make_ctx(tmp_path, now=slot + pd.Timedelta(hours=2), settings=_today_settings()))
    assert chk is not None and chk.status == "ok"
    assert chk.reason.startswith("next slot 2026-12-06 15:00 UTC; last run 2026-11-29 15:20 UTC")


def test_the_shipped_accounts_serve_no_filter_since_rbr15_is_replay_only(tmp_path):
    """The 2026-12-07 ruling's accepted cost: with RBR15 replay_only on every account no gate-eligible arm sends, so
    the same healthy run serves nothing at icm and health says so (WARN), never a silent ok."""
    slot = pd.Timestamp("2026-11-29 15:00", tz="UTC")
    with _aux(tmp_path).write() as c:
        c.execute("INSERT INTO self_retrain_runs (run_id, broker, spec_version, slot_ns, cutoff_ns, run_ns, status, "
                  "n_labels, n_with_features, n_features, n_weights, n_arms, n_active, n_shadow, n_demoted, detail) "
                  "VALUES ('r1', 'icm', 'sr-v2', ?, ?, ?, 'ok', 1000, 900, 40, 41, 1, 1, 0, 0, '{}')",
                  (_ns(slot), _ns(slot) - 10 * NS, _ns(slot + pd.Timedelta(minutes=20))))
        c.execute("INSERT INTO self_retrain_models (model_version, run_id, broker, arm_id, spec_version, status, "
                  "status_reason, gate_pass, cutoff_ns, activation_ns, n_train, n_features, n_weights, model, oos, "
                  "recorded_ns, status_ns) VALUES ('m1', 'r1', 'icm', 'RBR15', 'sr-v4', 'shadow', 'gate', 1, ?, ?, "
                  "132, 40, 41, '{}', '{}', ?, ?)", (_ns(slot) - 10 * NS, _ns(slot) + 10 * NS, _ns(slot), _ns(slot)))
    chk = health.check_self_retrain(make_ctx(tmp_path, now=slot + pd.Timedelta(hours=2), settings=_today_settings()))
    assert chk is not None and chk.status == "warn"
    assert "icm: 0 served models" in chk.reason


def test_a_broker_with_fresh_rows_missing_from_the_run_warns_unless_it_is_retired(tmp_path, monkeypatch):
    """Quant C1 on 023727d2 (failure isolation): a broker with exploration_obs rows in the newest run's week but no
    row in that run, and not in research.self_retrain.retired_brokers, was dropped silently: WARN. A listed broker
    ("oldco" here; settings.yaml ships the list empty) is quiet."""
    _rbr15_bound(monkeypatch)
    slot = pd.Timestamp("2026-11-29 15:00", tz="UTC")
    s = _today_settings()
    s = s.model_copy(update={"research": s.research.model_copy(update={
        "self_retrain": s.research.self_retrain.model_copy(update={"retired_brokers": ["oldco"]})})})
    db = _aux(tmp_path)
    with db.write() as c:
        c.execute("INSERT INTO self_retrain_runs (run_id, broker, spec_version, slot_ns, cutoff_ns, run_ns, status, "
                  "n_labels, n_with_features, n_features, n_weights, n_arms, n_active, n_shadow, n_demoted, detail) "
                  "VALUES ('r1', 'icm', 'sr-v2', ?, ?, ?, 'ok', 1000, 900, 40, 41, 1, 1, 0, 0, '{}')",
                  (_ns(slot), _ns(slot) - 10 * NS, _ns(slot + pd.Timedelta(minutes=20))))
        c.execute("INSERT INTO self_retrain_models (model_version, run_id, broker, arm_id, spec_version, status, "
                  "status_reason, gate_pass, cutoff_ns, activation_ns, n_train, n_features, n_weights, model, oos, "
                  "recorded_ns, status_ns) VALUES ('m1', 'r1', 'icm', 'RBR15', 'sr-v4', 'shadow', 'gate', 1, ?, ?, "
                  "132, 40, 41, '{}', '{}', ?, ?)", (_ns(slot) - 10 * NS, _ns(slot) + 10 * NS, _ns(slot), _ns(slot)))
        for cid, account, broker in (("o1", "oldco-demo", "oldco"), ("p1", "pepper-demo", "pepper")):
            c.execute("INSERT INTO exploration_obs (candidate_id, account_id, arm_id, family, style, tf, side, "
                      "is_control, decision_ns, session_day, taken, recorded_ns, broker) VALUES (?, ?, 'A', 'f', "
                      "'scalp', '15m', 1, 0, ?, '2026-11-26', 0, ?, ?)",
                      (cid, account, _ns(slot - pd.Timedelta(days=3)), _ns(slot - pd.Timedelta(days=3)), broker))
    chk = health.check_self_retrain(make_ctx(tmp_path, now=slot + pd.Timedelta(hours=2), settings=s))
    assert chk is not None and chk.status == "warn"
    assert "pepper: rows in exploration_obs this week but no run row" in chk.reason
    assert "oldco" not in chk.reason
    with db.write() as c:
        c.execute("DELETE FROM exploration_obs WHERE broker = 'pepper'")
    chk = health.check_self_retrain(make_ctx(tmp_path, now=slot + pd.Timedelta(hours=2), settings=s))
    assert chk is not None and chk.status == "ok"


# ---------------------------------------------------------------------------------------------- stop coverage
def test_every_open_position_with_a_broker_stop_is_ok_and_one_without_fails(tmp_path):
    rows = [{"position_id": 1, "side": 1, "lots": 0.01, "sl": 2600.0, "risk": 3.0},
            {"position_id": 2, "side": -1, "lots": 0.01, "sl": 2700.0, "risk": 3.0}]
    engine(tmp_path, 60, open_risk_positions=rows)
    ok = health.check_stop_coverage(make_ctx(tmp_path), "icm-demo")
    assert ok is not None and ok.status == "ok" and "2 of 2" in ok.reason
    engine(tmp_path, 60, open_risk_positions=[*rows, {"position_id": 3, "side": 1, "lots": 0.01, "sl": None}])
    bad = health.check_stop_coverage(make_ctx(tmp_path), "icm-demo")
    assert bad is not None and bad.status == "fail" and "2 of 3" in bad.reason and "3" in bad.reason
    engine(tmp_path, 60, open_risk_positions=[{"position_id": 4, "side": 1, "lots": 0.01, "sl": 0.0}])
    assert _coverage(tmp_path) == "fail"


def _coverage(tmp_path: Path) -> str | None:
    c = health.check_stop_coverage(make_ctx(tmp_path), "icm-demo")
    return None if c is None else c.status


def test_stop_coverage_is_absent_before_the_engine_publishes_its_positions(tmp_path):
    engine(tmp_path, 60)
    assert _coverage(tmp_path) is None


def test_stop_coverage_is_unknown_not_ok_while_positions_are_unreadable_short_listed_or_stale(tmp_path):
    engine(tmp_path, 60, open_risk_positions=[], positions_unreadable=2)
    c = health.check_stop_coverage(make_ctx(tmp_path), "icm-demo")
    assert c is not None and c.status == "warn" and "unknown" in c.reason and "unreadable" in c.reason
    engine(tmp_path, 60, open_risk_positions=[], open_positions=2)
    c = health.check_stop_coverage(make_ctx(tmp_path), "icm-demo")
    assert c is not None and c.status == "warn" and "counts 2" in c.reason
    engine(tmp_path, 30 * 60, open_risk_positions=[])          # market open (Wednesday afternoon), 30 min old
    c = health.check_stop_coverage(make_ctx(tmp_path), "icm-demo")
    assert c is not None and c.status == "warn" and "old" in c.reason


def test_a_foreign_position_without_a_stop_fails_and_says_to_set_it_in_mt5(tmp_path):
    engine(tmp_path, 60, foreign_positions=[7], open_risk_positions=[
        {"position_id": 6, "side": 1, "lots": 0.01, "sl": None}, {"position_id": 7, "side": 1, "lots": 0.01, "sl": None}])
    c = health.check_stop_coverage(make_ctx(tmp_path), "icm-demo")
    assert c is not None and c.status == "fail"
    assert "own 6" in c.reason and "re-sends" in c.reason
    assert "foreign (other magic or manual) 7" in c.reason and "never touches" in c.reason


def test_stop_coverage_is_ok_with_no_open_position(tmp_path):
    engine(tmp_path, 60, open_risk_positions=[])
    assert _coverage(tmp_path) == "ok"


# ---------------------------------------------------------------------------------------------- noise
def test_one_late_broker_minute_then_replaced_reads_ok(tmp_path):
    engine(tmp_path, 60, dq_warnings=[
        "broker_bar_late: 1 minute(s) 2026-10-07 13:50..2026-10-07 13:50 from sampled ticks: the broker's 1m bar was "
        "late or missing; replaced when it arrives",
        "broker_bar_replaced: 1 minute(s) from sampled ticks replaced by the broker's bars (largest close change 0.04); "
        "decisions already taken on them stand"])
    c = health.check_engine(make_ctx(tmp_path), "icm-demo")
    assert c.status == "ok", c.reason
    assert "1 late broker minute(s): 1 replaced by the broker's bar, 0 still sampled" in c.reason


def test_a_burst_of_late_broker_minutes_still_warns(tmp_path):
    engine(tmp_path, 60, dq_warnings=[
        "broker_bar_late: 6 minute(s) 2026-10-07 13:40..2026-10-07 13:45 from sampled ticks: the broker's 1m bar was "
        "late or missing; replaced when it arrives"])
    assert health.check_engine(make_ctx(tmp_path), "icm-demo").status == "warn"


def test_another_data_quality_warning_still_warns(tmp_path):
    engine(tmp_path, 60, dq_warnings=["closed_trades_unreadable: line 3"])
    assert health.check_engine(make_ctx(tmp_path), "icm-demo").status == "warn"


def test_a_missing_optional_key_reads_ok_with_the_feature_named(tmp_path):
    c = health.check_secrets(make_ctx(tmp_path, secrets={"telegram-bot-token", "mt5-icm-demo"}))
    assert c.status == "ok"
    assert "optional missing: anthropic-api-key" in c.reason


# ---------------------------------------------------------------------------------------------- drift
def test_scored_model_drift_flags_shifted_inputs_and_scores_and_passes_a_stable_model():
    rng = np.random.default_rng(1)
    ref = pd.DataFrame({"a": rng.normal(size=2000), "b": rng.normal(size=2000)})
    same = pd.DataFrame({"a": rng.normal(size=500), "b": rng.normal(size=500)})
    moved = same.assign(a=same["a"] + 2.0)

    def score(X: pd.DataFrame) -> np.ndarray:
        return np.asarray(1 / (1 + np.exp(-X["a"].to_numpy())), dtype=float)
    s = SETTINGS.drift
    stable = drift.scored_model_drift("m", ref, same, score, s)
    shifted = drift.scored_model_drift("m", ref, moved, score, s)
    assert stable.psi_warn == [] and stable.psi_size_down == [] and not stable.score_shift
    assert "a" in shifted.psi_size_down and shifted.score_shift
    assert shifted.psi_score is not None and shifted.psi_score > s.psi_size_down


def test_scored_model_drift_says_why_it_computed_nothing_on_too_few_live_rows():
    ref = pd.DataFrame({"a": np.arange(100.0)})
    d = drift.scored_model_drift("m", ref, ref.head(3), lambda X: X["a"].to_numpy(dtype=float), SETTINGS.drift)
    assert d.psi == {} and d.psi_score is None and "PSI not computed" in d.notes[0]


def test_the_decision_time_index_is_additive_so_a_rollback_still_opens_aux_db(tmp_path):
    from goldbot.db.migrations import AUX, compat_back_to
    mig = next(m for m in AUX if m.name == "exploration_obs_decision")
    assert mig.additive and compat_back_to(AUX, mig.version) < mig.version
    _aux(tmp_path)
    con = sqlite3.connect(tmp_path / "aux.db")
    try:
        plan = " ".join(str(r) for r in con.execute(
            "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM exploration_obs WHERE decision_ns >= 0 AND decision_ns < 1"))
    finally:
        con.close()
    assert "exploration_obs_decision" in plan


def test_an_open_position_whose_agent_has_no_served_model_warns(tmp_path):
    """PR #494 safety MEDIUM-3: the engine publishes open positions whose agent has no served model (no blackout
    re-score possible); health warns while any is open. Exits are untouched: broker stop and target and the policy."""
    engine(tmp_path, 60, open_without_model=[4711])
    c = health.check_engine(make_ctx(tmp_path), "icm-demo")
    assert c.status == "warn" and "4711" in c.reason and "no served model" in c.reason
    engine(tmp_path, 60, open_without_model=[])
    assert "no served model" not in health.check_engine(make_ctx(tmp_path), "icm-demo").reason


# ---------------------------------------------------------------------------------------------- fill-gated cost cells
FIT = pd.Timestamp("2026-11-27 22:00", tz="UTC")                  # the icm london cell's last fit (its through)
FILL_DAY = "2026-12-02"                                           # a Wednesday opportunity day
FILL_HOSTS = {"icm-demo": "icm", "vantage-demo": "vantage"}


def _seed_fills(tmp_path: Path, n: int, *, start: pd.Timestamp = pd.Timestamp("2026-12-02 09:00", tz="UTC")) -> None:
    """Today's brain, the icm london cell fitted at FIT and `n` icm london entry fills after it (none on vantage)."""
    from goldbot.research import daily_review as dr
    from tests.test_daily_review import _trade
    _seed_today(tmp_path)
    db = _aux(tmp_path)
    dr.write_cell(db, broker="icm", session="london", day="2026-11-27", slippage_usd=0.3, fills=200, through=FIT,
                  now=FIT + pd.Timedelta(hours=8))
    for i in range(n):
        _trade(db, f"f{i}", host="icm-demo", sent=start + pd.Timedelta(seconds=30 * i))


def _gated(tmp_path: Path, now: pd.Timestamp) -> Any:
    learning._FILL_CACHE.clear()
    ctx = make_ctx(tmp_path, now=now, settings=_today_settings(), learning_hosts=FILL_HOSTS)
    return {c.name: c for c in health.check_learning_liveness(ctx)}["learning:cost_cells"]


def _review_ran(tmp_path: Path, day: str, at: pd.Timestamp) -> None:
    from goldbot.research import daily_review as dr
    write(dr.review_path(tmp_path, day), {"day": day, "generated_utc": at.isoformat(), "dry_run": False})


def test_a_cost_cell_starved_of_fills_reads_ok_with_its_count_however_long_since_its_last_row(tmp_path):
    _seed_fills(tmp_path, 40)
    now = pd.Timestamp("2026-12-06 12:00", tz="UTC")              # 8.2 days without a row: FAIL by the wall clock
    c = _gated(tmp_path, now)
    assert c.status == "ok", c.reason
    assert "waiting on fills: most-filled cell icm london 40/200 since its fit 8.2 d ago" in c.reason
    assert "at 0: vantage" in c.reason


def test_a_cost_cell_at_200_fills_warns_once_a_daily_review_ran_without_a_row_then_fails_48_hours_later(tmp_path):
    _seed_fills(tmp_path, 200)
    ran = pd.Timestamp("2026-12-03 06:16", tz="UTC")              # the review of FILL_DAY, whose fills crossed 200
    before = _gated(tmp_path, ran - pd.Timedelta(hours=2))
    assert before.status == "ok" and "icm london 200/200" in before.reason and "next daily_review" in before.reason
    _review_ran(tmp_path, FILL_DAY, ran)
    warn = _gated(tmp_path, ran + pd.Timedelta(hours=1))
    assert warn.status == "warn", warn.reason
    assert "icm london 200/200" in warn.reason and f"daily_review of {FILL_DAY}" in warn.reason
    assert _gated(tmp_path, ran + pd.Timedelta(hours=47)).status == "warn"
    assert _gated(tmp_path, ran + pd.Timedelta(hours=49)).status == "fail"


def test_a_cost_cell_refit_after_its_200_fills_reads_ok_again(tmp_path):
    from goldbot.research import daily_review as dr
    _seed_fills(tmp_path, 200)
    ran = pd.Timestamp("2026-12-03 06:16", tz="UTC")
    _review_ran(tmp_path, FILL_DAY, ran)
    _, hi = dr.day_bounds(FILL_DAY)
    dr.write_cell(_aux(tmp_path), broker="icm", session="london", day=FILL_DAY, slippage_usd=0.3, fills=200,
                  through=hi, now=ran)
    c = _gated(tmp_path, ran + pd.Timedelta(hours=60))
    assert c.status == "ok" and "waiting on fills" in c.reason, c.reason


def test_a_ledger_row_the_fill_gate_cannot_parse_leaves_cost_cells_to_the_clock_rule(tmp_path):
    from tests.test_daily_review import _bad_row
    _seed_fills(tmp_path, 40)
    _bad_row(_aux(tmp_path), "torn", host="icm-demo", sent=pd.Timestamp("2026-12-02 10:00", tz="UTC"))
    c = _gated(tmp_path, pd.Timestamp("2026-12-06 12:00", tz="UTC"))
    assert c.status == "fail" and "no output for 8.2 d" in c.reason, c.reason    # the clock: 8.2 d is past 84 h + 48 h


def test_arm_lifecycle_verdicts_are_candidate_driven_not_fill_gated():
    by = {x.name: x for x in learning.LEARNERS}
    assert by["cost_cells"].fill_gate is True
    assert by["arm_lifecycle_verdicts"].fill_gate is False


def test_arm_lifecycle_switched_off_warns_with_its_flag_and_never_fails(tmp_path, monkeypatch):
    _one_running_discovered_arm(tmp_path, monkeypatch)
    _seed_today(tmp_path)
    s = _today_settings()
    off = s.model_copy(update={"research": s.research.model_copy(update={
        "arm_lifecycle": s.research.arm_lifecycle.model_copy(update={"enabled": False})})})
    c = _liveness(tmp_path, learning.LIVENESS_FROM + pd.Timedelta(days=30), settings=off)[
        "learning:arm_lifecycle_verdicts"]
    assert c.status == "warn" and "switched off (research.arm_lifecycle.enabled)" in c.reason


# ------------------------------------------------------------------- CTO red-team 2026-11-30 item 2: honest learner checks
def _judged(name: str, read: learning.LearnerRead, now: pd.Timestamp, settings: Any = SETTINGS) -> Any:
    out = learning.judge_all({read.name: read}, settings=settings, now=now, watchers=(), models={})
    return next(c for c in out if c.name == f"learning:{name}")


def test_the_nightly_weights_written_friday_23_10_read_ok_on_monday_morning():
    """The weights are nightly_costs' output (Mon-Fri 23:10): Monday 06:00 is before its next slot, not "2.1 d"."""
    spec = next(x for x in learning.LEARNERS if x.name == "exploration_weights")
    assert spec.job == "nightly_costs"
    friday = pd.Timestamp("2026-12-04 23:10", tz="UTC")
    read = learning.LearnerRead(name="exploration_weights", rows=40, last=friday)
    for now in ("2026-12-07 01:45", "2026-12-07 06:00", "2026-12-07 23:30", "2026-12-08 07:05"):
        got = _judged("exploration_weights", read, pd.Timestamp(now, tz="UTC"))
        assert got.status == "ok", (now, got.reason)
    late = _judged("exploration_weights", read, pd.Timestamp("2026-12-08 07:20", tz="UTC"))   # Monday 23:10 + 8 h
    assert late.status == "warn" and "Mon 23:10" in late.reason


def test_a_weekday_learner_that_missed_friday_never_fails_over_the_weekend_only_after_its_next_slot_is_missed():
    thursday = pd.Timestamp("2026-12-03 23:10", tz="UTC")       # Friday's run wrote nothing: due Sat 07:10
    read = learning.LearnerRead(name="exploration_weights", rows=40, last=thursday)
    assert _judged("exploration_weights", read, pd.Timestamp("2026-12-05 08:00", tz="UTC")).status == "warn"
    assert _judged("exploration_weights", read, pd.Timestamp("2026-12-07 08:00", tz="UTC")).status == "warn"
    assert _judged("exploration_weights", read, pd.Timestamp("2026-12-08 07:20", tz="UTC")).status == "fail"


def test_a_weekly_learner_with_no_output_fails_48_hours_after_it_was_due_not_a_week_later():
    """SRE 5 (review of b7fa1c8a): the "next slot missed too" rule is for weekday-limited jobs only; a weekly job
    FAILs FAIL_AFTER_H after its owed slot + slack, as before."""
    on = SETTINGS.model_copy(update={"research": SETTINGS.research.model_copy(update={
        "self_retrain": SETTINGS.research.self_retrain.model_copy(update={"enabled": True})})})
    read = learning.LearnerRead(name="self_retrain", rows=3, last=pd.Timestamp("2026-12-06 15:40", tz="UTC"))
    due = pd.Timestamp("2026-12-13 21:00", tz="UTC")                # Sunday 15:00 + 6 h
    assert _judged("self_retrain", read, due + pd.Timedelta(hours=1), on).status == "warn"
    assert _judged("self_retrain", read, due + pd.Timedelta(hours=47), on).status == "warn"
    assert _judged("self_retrain", read, due + pd.Timedelta(hours=48, minutes=1), on).status == "fail"


def test_an_every_day_learner_keeps_its_24_hour_cadence():
    read = learning.LearnerRead(name="har_days", rows=9, last=pd.Timestamp("2026-12-04 22:05", tz="UTC"))
    on = SETTINGS.model_copy(update={"research": SETTINGS.research.model_copy(update={
        "har_abstention": SETTINGS.research.har_abstention.model_copy(update={"enabled": True})})})
    assert _judged("har_days", read, pd.Timestamp("2026-12-05 23:00", tz="UTC"), on).status == "ok"
    got = _judged("har_days", read, pd.Timestamp("2026-12-06 19:00", tz="UTC"), on)
    assert got.status == "warn", got.reason                     # Saturday 22:05 + 20 h passed without a row


def test_a_drift_report_that_computed_no_psi_for_a_covered_model_reads_warn_blind_and_never_fails():
    models = {"m1": TODAY - pd.Timedelta(days=1)}
    rep = learning.WatcherReport(name="drift_watch", subjects=frozenset({"m1"}), ts=TODAY - pd.Timedelta(hours=8),
                                 blind={"m1": "0 live / 102 training rows (< 50): PSI not computed"})
    got = learning.judge_watcher(rep, must_cover=models, now=TODAY)
    assert got.status == "warn" and "blind: PSI not computed for m1" in got.reason and "0 live" in got.reason
    later = learning.LIVENESS_FROM + pd.Timedelta(days=30)
    rep_later = rep.model_copy(update={"ts": later - pd.Timedelta(hours=8)})
    assert learning.judge_watcher(rep_later, must_cover=models, now=later).status == "warn"


def test_drift_json_with_an_empty_psi_for_a_shadow_model_makes_watch_drift_watch_warn_blind(tmp_path):
    _seed_today(tmp_path)
    stamp = (TODAY - pd.Timedelta(hours=8)).isoformat()
    write(tmp_path / "drift.json", {"ts": stamp, "agents": {}, "self_retrain": {"m1": {
        "model_id": "m1", "psi": {}, "psi_score": None, "n_live": 0, "n_ref": 102,
        "notes": ["0 live / 102 training rows (< 50): PSI not computed"]}}})
    got = _liveness(tmp_path, TODAY)["watch:drift_watch"]
    assert got.status == "warn" and "blind: PSI not computed for m1" in got.reason
    write(tmp_path / "drift.json", {"ts": stamp, "agents": {}, "self_retrain": {"m1": {
        "model_id": "m1", "psi": {"atr": 0.01}, "psi_score": 0.02, "notes": []}}})
    assert _liveness(tmp_path, TODAY)["watch:drift_watch"].status == "ok"
