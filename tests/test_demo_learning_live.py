"""Demo learning reaches decisions (owner 2026-11-25 "models serve and gate on demo as soon as fitted, ~10 % explore,
auto-rollback on harm"; brain health 2026-11-29: 41 weights fitted, 0 active, weights "computed, not applied",
model_watch watching 0). What these pin:

* the nightly allocator is Thompson, and its shares (like the model gate) can reach only demo probe_only accounts;
* a fitted sr-v2 filter (shadow or active) gates a demo entry, with the 10 % explore sample and its propensity, unless
  its own walk-forward already measured harm;
* model_watch watches every gating self-retrain filter on its served scores and demotes a harmful one (rollback to
  the pre-model rule); health requires that coverage.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.config import load_settings
from goldbot.engine import exploration, shadow_scoring
from goldbot.ops.accounts import load_accounts
from goldbot.research import self_retrain as sr
from tests.test_exploration_engine import CLOSE, _actions, _arm, _at, _engine, _sent
from tests.test_exploration_engine import (
    _rules as _rules,  # noqa: F401  (autouse: the test arms' fixed rules)
)
from tests.test_shadow_scoring import _gated_pass, _model, _obs, _scoring, _store
from tests.test_shadow_scoring import (
    _quick_worker as _quick_worker,  # noqa: F401  (autouse: the worker's courtesy waits shortened)
)

NS = 1_000_000_000


# ---------------------------------------------------------------------------------------------- config: demo only
def test_the_nightly_allocator_is_thompson():
    assert load_settings().research.exploration.allocator == "thompson"


def test_bandit_shares_and_the_model_gate_can_reach_only_demo_probe_only_accounts():
    """The allocator's shares are read only by the exploration block, and the gate only on a model_gate account:
    both are refused at load off a demo (probe_only) account, so no real-money account can carry either."""
    accounts = load_accounts()
    for a in accounts.values():
        if a.mode != "demo":
            assert not a.exploration.enabled and not a.model_gate, a.account_id
        if a.exploration.enabled:
            assert a.mode == "demo" and a.probe_only, a.account_id


def test_every_enabled_demo_exploration_account_has_the_model_gate_on():
    gated = {a.account_id for a in load_accounts().values() if a.model_gate}
    exploring = {a.account_id for a in load_accounts().values() if a.enabled and a.exploration.enabled}
    assert exploring and exploring <= gated


def test_sr_v2_filters_may_gate():
    assert shadow_scoring.GATE_SPECS == frozenset({sr.SPEC_VERSION})


# ---------------------------------------------------------------------------------------------- the demo gate
def _gate_on(monkeypatch: pytest.MonkeyPatch, eng: Any, *, u: float) -> None:
    monkeypatch.setattr(shadow_scoring, "explore_u", lambda _cid: u)
    eng.cfg.model_gate = True
    _scoring(eng)


def _set_oos(tmp_path: Path, version: str, oos: dict[str, Any]) -> None:
    with exploration.ledger_db(str(tmp_path)).write() as conn:
        conn.execute("UPDATE self_retrain_models SET oos = ? WHERE model_version = ?", (json.dumps(oos), version))


def test_a_fitted_shadow_filter_refuses_a_demo_entry_below_its_cut_and_logs_the_propensity(tmp_path, monkeypatch):
    eng, pb = _engine(tmp_path, [_arm("a")])
    tick = _at(eng, pb, CLOSE)
    _gate_on(monkeypatch, eng, u=0.5)
    v = _store(tmp_path, "a", _model(0.2, tau=0.5), status="shadow")
    _gated_pass(eng, tick)
    assert not _sent(eng) and not pb.positions()
    [obs] = _obs(tmp_path)
    assert obs["taken"] == 0 and obs["blocked_reason"] == "model_gate:" + v
    assert obs["mu"] == pytest.approx(shadow_scoring.EXPLORE_P)


def test_a_shadow_filter_still_sends_its_10_percent_explore_sample(tmp_path, monkeypatch):
    eng, pb = _engine(tmp_path, [_arm("a")])
    tick = _at(eng, pb, CLOSE)
    _gate_on(monkeypatch, eng, u=0.05)
    _store(tmp_path, "a", _model(0.2, tau=0.5), status="shadow")
    _gated_pass(eng, tick)
    assert len(_sent(eng)) == 1 and _actions(eng, "exploration_model_sample")
    [obs] = _obs(tmp_path)
    assert obs["taken"] == 1 and obs["mu"] == pytest.approx(shadow_scoring.EXPLORE_P)


def test_a_filter_whose_own_walk_forward_measured_harm_never_gates(tmp_path, monkeypatch):
    eng, pb = _engine(tmp_path, [_arm("a")])
    tick = _at(eng, pb, CLOSE)
    _gate_on(monkeypatch, eng, u=0.5)
    v = _store(tmp_path, "a", _model(0.2, tau=0.5), status="shadow")
    _set_oos(tmp_path, v, {"edge_vs_nomodel": -0.04, "n_oos": 300})
    _gated_pass(eng, tick)
    assert len(_sent(eng)) == 1 and not _actions(eng, "exploration_refused:model_gate")


def test_a_filter_with_no_out_of_sample_read_gates(tmp_path, monkeypatch):
    eng, pb = _engine(tmp_path, [_arm("a")])
    tick = _at(eng, pb, CLOSE)
    _gate_on(monkeypatch, eng, u=0.5)
    v = _store(tmp_path, "a", _model(0.2, tau=0.5), status="shadow")
    _set_oos(tmp_path, v, {"edge_vs_nomodel": None, "n_oos": 12})
    _gated_pass(eng, tick)
    assert not _sent(eng) and _actions(eng, "exploration_refused:model_gate")


# ---------------------------------------------------------------------------------------------- the harm watch
def _served(tmp_path: Path, version: str, rows: list[tuple[float, float]], *, void: int = 0) -> None:
    """`rows`: (served score, r2 net R) of one candidate each; the first `void` labels are void."""
    with exploration.ledger_db(str(tmp_path)).write() as conn:
        for i, (score, r) in enumerate(rows):
            cid = f"{version}-c{i}"
            conn.execute("INSERT INTO exploration_model_scores (candidate_id, model_version, model_sha256, "
                         "spec_version, feature_version, vector_sha256, score, is_primary, decision_ns, scored_ns) "
                         "VALUES (?, ?, 'sha', 'sr-v2', 'fv', 'vsha', ?, 1, ?, ?)", (cid, version, score, i, i))
            conn.execute("INSERT INTO exploration_replay (candidate_id, replay_version, label_exit_ns, sim_r, mid_r, "
                         "barrier, entry_price, exit_price, entry_charge_usd, exit_charge_usd, cost_model_version, "
                         "cost_effective_ns, labelled_ns) VALUES (?, 'r2', ?, ?, ?, 'time', 2600, 2601, 0.1, 0.1, "
                         "'c', 0, 0)", (cid, i, r, r))
            if i < void:
                conn.execute("INSERT INTO exploration_label_void (candidate_id, replay_version, reason, decided_ns) "
                             "VALUES (?, 'r2', 'inside spread', 0)", (cid,))


def _status(tmp_path: Path, version: str) -> tuple[str, str]:
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        row = conn.execute("SELECT status, status_reason FROM self_retrain_models WHERE model_version = ?",
                           (version,)).fetchone()
    return str(row[0]), str(row[1])


def test_a_gating_filter_whose_kept_candidates_do_worse_than_no_model_is_rolled_back(tmp_path):
    v = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    n = sr.MIN_FORWARD
    # kept (score >= tau) lose 0.5 R, the refused win 0.5 R: kept mean - all mean < 0
    _served(tmp_path, v, [(0.9, -0.5) if i % 2 else (0.1, 0.5) for i in range(n)])
    out = sr.watch_served(exploration.ledger_db(str(tmp_path)), specs=shadow_scoring.GATE_SPECS)
    assert out[v]["action"] == "demoted" and out[v]["n"] == n
    assert out[v]["edge_vs_nomodel"] == pytest.approx(-0.5)
    status, reason = _status(tmp_path, v)
    assert status == "demoted" and reason.startswith("model_watch: forward harm")


def test_a_gating_filter_that_helps_or_has_too_few_labels_keeps_serving(tmp_path):
    good = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    young = _store(tmp_path, "b", _model(0.5, tau=0.5), status="active")
    n = sr.MIN_FORWARD
    _served(tmp_path, good, [(0.9, 0.5) if i % 2 else (0.1, -0.5) for i in range(n)])
    _served(tmp_path, young, [(0.9, -0.5)] * (n - 1))
    out = sr.watch_served(exploration.ledger_db(str(tmp_path)), specs=shadow_scoring.GATE_SPECS)
    assert out[good]["action"] == "ok" and out[good]["edge_vs_nomodel"] == pytest.approx(0.5)
    assert out[young]["action"] == "watching" and out[young]["n"] == n - 1
    assert _status(tmp_path, good)[0] == "shadow" and _status(tmp_path, young)[0] == "active"


def test_void_labels_are_left_out_of_the_harm_read(tmp_path):
    v = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    n = sr.MIN_FORWARD
    _served(tmp_path, v, [(0.9, -0.5)] * 5 + [(0.9, 0.5) if i % 2 else (0.1, -0.5) for i in range(n)], void=5)
    out = sr.watch_served(exploration.ledger_db(str(tmp_path)), specs=shadow_scoring.GATE_SPECS)
    assert out[v]["n"] == n and out[v]["action"] == "ok"


def test_a_filter_that_keeps_nothing_is_rolled_back(tmp_path):
    v = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    _served(tmp_path, v, [(0.1, 0.2)] * sr.MIN_FORWARD)
    out = sr.watch_served(exploration.ledger_db(str(tmp_path)), specs=shadow_scoring.GATE_SPECS)
    assert out[v]["action"] == "demoted" and out[v]["edge_vs_nomodel"] is None


def test_a_filter_of_a_spec_that_does_not_gate_is_not_watched(tmp_path):
    _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow", spec="sr-v3")
    assert sr.watch_served(exploration.ledger_db(str(tmp_path)), specs=shadow_scoring.GATE_SPECS) == {}


def test_model_watch_records_the_self_retrain_filters_it_watches(tmp_path):
    from goldbot.ops.jobs import model_watch
    from tests.test_shadow import _watch_ctx
    v = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    ctx = _watch_ctx(tmp_path)
    out = model_watch(ctx, pd.Timestamp("2026-11-30 23:30", tz="UTC"))
    saved = json.loads((tmp_path / "model_watch.json").read_text())
    assert v in saved["self_retrain"] and saved["self_retrain"][v]["action"] == "watching"
    assert out["self_retrain"][v]["arm_id"] == "a"


def test_health_requires_model_watch_to_cover_every_gating_filter(tmp_path):
    from goldbot.ops.checks import learning
    now = pd.Timestamp("2026-11-30 08:00", tz="UTC")
    models = {"m1": now - pd.Timedelta(days=1)}
    blind = learning.WatcherReport(name="model_watch", subjects=frozenset(), ts=now)
    seen = learning.WatcherReport(name="model_watch", subjects=frozenset({"m1"}), ts=now)
    assert "model_watch" in learning.MUST_COVER_SR
    got = learning.judge_watcher(blind, must_cover=models, now=now)
    assert got.status == "warn" and "model_watch is blind" in got.reason
    assert learning.judge_watcher(seen, must_cover=models, now=now).status == "ok"


def test_the_self_retrain_health_line_counts_the_filters_serving_the_demo_gate():
    slot = pd.Timestamp("2026-11-29 15:00", tz="UTC")
    run = {"broker": "icm", "status": "ok", "slot_ns": int(slot.value), "run_ns": int(slot.value) + 60 * NS,
           "n_labels": 1000, "n_with_features": 900, "n_weights": 41, "n_arms": 1, "n_active": 0, "n_served": 1}
    status, reason = sr.health([run], slot + pd.Timedelta(hours=1), enabled=True)
    assert status == "ok" and "1 serving the demo gate" in reason and "nothing trades" not in reason
    from goldbot.ops.checks import self_retrain as sr_check
    assert not any("reaches a decision" in w for w in
                   sr_check.extra_warnings([run], max_late_h=6.0, now=slot + pd.Timedelta(hours=1)))
    none = run | {"n_served": 0}
    assert any("0 served models" in w for w in
               sr_check.extra_warnings([none], max_late_h=6.0, now=slot + pd.Timedelta(hours=1)))
    assert math.isfinite(sr.DEMOTE_EDGE_R)
