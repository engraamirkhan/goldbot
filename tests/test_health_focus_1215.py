"""Health under the owner's focus directive 2026-12-15 (box-learn-v1 only; CTO removal plan W1, health/ops part).

* The checks of retired lines are gone from the report: tv_ideas (no consumer), cost_feed_stale and sr_v4_gate /
  sr_v4_gate_rates / sr_v4_harm (sr-v4 closed), self_retrain and model_watch (sr-v2 closed, their jobs leave JOBS).
* learning: the self_retrain and exploration_weights learners and the model_watch watcher are retired with a reason;
  a self-retrain model of a CLOSED spec (learning_contract.CLOSED_SPECS) is no subject of drift_watch and has no
  `parity:` line.
"""
from __future__ import annotations

import sqlite3
from datetime import date

import pandas as pd
import pytest

from goldbot.ops import health, learning_contract
from goldbot.ops.checks import feature_parity, learning
from goldbot.ops.learning_contract import ClosedSpec

RETIRED_CHECKS = ("tv_ideas", "cost_feed_stale", "sr_v4_gate", "sr_v4_gate_rates", "sr_v4_harm", "self_retrain",
                  "model_watch")


# ------------------------------------------------------------------------------------------------ removed checks
@pytest.mark.parametrize("name", RETIRED_CHECKS)
def test_a_retired_line_has_no_health_check(name):
    from goldbot.ops.checks.registry import blocks
    assert not hasattr(health, f"check_{name}")
    assert f"check_{name}" not in health.__all__
    guards = {s.guard for _, specs in blocks() for s in specs}
    assert name not in guards


def test_the_sr_v4_gate_rates_prefix_left_the_alert_list():
    assert not any(p.startswith("sr_v4") for p in health.NOTIFY_ON_WARN)


def test_self_retrain_and_exploration_weights_learners_are_retired_with_a_reason():
    live = {x.name for x in learning.LEARNERS}
    retired = {r.name: r for r in learning.RETIRED}
    for name in ("self_retrain", "exploration_weights"):
        assert name not in live and name in retired
        assert retired[name].date == "2026-12-15" and "focus" in retired[name].reason


def test_model_watch_is_no_longer_a_watcher_drift_watch_stays():
    names = [w[0] for w in learning.WATCHERS]
    assert names == ["drift_watch"]
    assert learning.MUST_COVER_SR == frozenset({"drift_watch"}) and not learning.GATING_WATCHERS


def _models(con: sqlite3.Connection) -> None:
    con.execute("CREATE TABLE self_retrain_models (model_version TEXT, model TEXT, status TEXT, spec_version TEXT, "
                "arm_id TEXT, activation_ns INTEGER, recorded_ns INTEGER)")
    for v, spec in (("m-sr2", "sr-v2"), ("m-sr4", "sr-v4"), ("m-box", "box-learn-v1")):
        con.execute("INSERT INTO self_retrain_models VALUES (?, '{}', 'shadow', ?, 'A', 1, 1)", (v, spec))
    con.execute("CREATE TABLE exploration_model_scores (model_version TEXT, vector_sha256 TEXT, decision_ns INTEGER, "
                "candidate_id TEXT)")
    con.execute("CREATE TABLE exploration_feature_snapshots (candidate_id TEXT, vector_sha256 TEXT, status TEXT, "
                "read_rule TEXT)")
    con.execute("CREATE TABLE exploration_feature_vectors (sha256 TEXT, features TEXT)")


@pytest.fixture
def closed(monkeypatch):
    specs = dict(learning_contract.CLOSED_SPECS)
    for s in ("sr-v2", "sr-v4"):
        specs[s] = ClosedSpec(spec=s, closed=date(2026, 12, 15), decision="focus 2026-12-15 (test)")
    monkeypatch.setattr(learning_contract, "CLOSED_SPECS", specs)


def test_a_closed_spec_model_is_no_drift_watch_subject_and_has_no_parity_line(closed):
    con = sqlite3.connect(":memory:")
    _models(con)
    assert set(learning.sr_models(con)) == {"m-box"}
    assert "m-sr2" not in learning.gating_sr_models(con)
    now = pd.Timestamp("2026-12-16", tz="UTC")
    found = feature_parity.parity(con, since=now - pd.Timedelta(days=7), until=now)
    assert [p["model_version"] for p in found] == ["m-box"]


def test_an_open_spec_model_is_still_watched(monkeypatch):
    monkeypatch.setattr(learning_contract, "CLOSED_SPECS", {})
    con = sqlite3.connect(":memory:")
    _models(con)
    assert set(learning.sr_models(con)) == {"m-sr2", "m-sr4", "m-box"}
