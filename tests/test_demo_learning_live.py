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
    """sr-v2 gates through the generic gate; sr-v4 only its SR_V4_GATED pairs (Phase B, prereg rev 7 (1))."""
    assert shadow_scoring.GATE_SPECS == frozenset({sr.SPEC_VERSION, "sr-v4"})
    assert shadow_scoring.SR_V4_GATED == frozenset({("icm-probe", "RBR15")})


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


# ---------------------------------------------------------------------------------------------- evidence (quant C1)
def test_a_gate_kept_fill_is_not_arm_edge_evidence(tmp_path, monkeypatch):
    """A fill the filter KEPT is the arm plus the filter, selected by a watch it survived: never the arm's edge, n or
    ranking (arm_stops, strategy_ranking, labs and learning_ledger all read NOT_EDGE_EVIDENCE). Its money counts
    toward the arm's stops, like an explore sample. The decision record names the model that kept it."""
    from goldbot.research.evidence_exclusions import NOT_EDGE_EVIDENCE, NOT_STOP_EVIDENCE
    from goldbot.telegram import labs
    from tests.test_shadow_scoring import _trades
    eng, pb = _engine(tmp_path, [_arm("a")])
    tick = _at(eng, pb, CLOSE)
    _gate_on(monkeypatch, eng, u=0.5)
    v = _store(tmp_path, "a", _model(0.7, tau=0.5), status="shadow")
    _gated_pass(eng, tick)
    [sent] = _sent(eng)
    assert sent["model_version"] == v and sent["meta_p"] == pytest.approx(0.7)
    [trade] = _trades(tmp_path)
    assert trade["evidence_class"] == shadow_scoring.KEPT_EVIDENCE == "model_kept"
    assert "model_kept" in NOT_EDGE_EVIDENCE and "model_kept" not in NOT_STOP_EVIDENCE
    rec = exploration.ExplorationRecord.model_validate(trade).model_copy(update={    # closed, as a read sees it
        "exit_utc": CLOSE + pd.Timedelta(hours=1), "exit_price": 2001.0, "pnl": 1.0, "censored": False})
    assert not labs.counts_toward_reads(rec) and labs.counts_toward_stops(rec)


def test_an_arm_under_an_open_prereg_read_is_not_gated(tmp_path, monkeypatch):
    """GD1D / GD1P: their pre-registered arm-vs-twin read (prereg-amendment-2026-11-20-gd1-asia-learning.md) is open,
    and their replay-only twins are never gated, so a filter would change the read's population after registration."""
    from tests.test_exploration_engine import CLOSE as C
    eng, pb = _engine(tmp_path, [_arm("GD1D", tf="1h"), _arm("GD1P", tf="1h")])
    _gate_on(monkeypatch, eng, u=0.5)
    ex = eng.exploration
    assert ex is not None
    assert {"GD1D", "GD1P"} <= set(shadow_scoring.GATE_EXEMPT)
    for arm_id in ("GD1D", "GD1P"):
        s = exploration.Pending(arm_id=arm_id, side=1, bar_ts=C, stop_usd=5.0, target_usd=10.0, hold_bars=4)
        assert not shadow_scoring.gate_applies(eng, ex.arms[arm_id], s)


def test_an_unparsable_walk_forward_edge_never_gates(tmp_path, monkeypatch):
    """Trading-safety LOW 1: a corrupt `oos` is not "too few rows"; an unverified filter never cuts demo sends."""
    eng, pb = _engine(tmp_path, [_arm("a")])
    tick = _at(eng, pb, CLOSE)
    _gate_on(monkeypatch, eng, u=0.5)
    v = _store(tmp_path, "a", _model(0.2, tau=0.5), status="shadow")
    _set_oos(tmp_path, v, {"edge_vs_nomodel": "not a number"})
    _gated_pass(eng, tick)
    assert len(_sent(eng)) == 1 and not _actions(eng, "exploration_refused:model_gate")
    assert sr.oos_edge('{"edge_vs_nomodel": "x"}') != sr.oos_edge(None)


# ---------------------------------------------------------------------------------------------- the harm watch
DAY0 = pd.Timestamp("2026-12-01 08:00", tz="UTC")


def _served(tmp_path: Path, version: str, rows: list[tuple[float, float]], *, void: int = 0,
            every: pd.Timedelta = pd.Timedelta(hours=6), tag: str = "") -> None:
    """`rows`: (served score, r2 net R) of one candidate each, decided `every` apart from DAY0; the first `void`
    labels are void. `tag` makes other candidate ids for the same bars (another account)."""
    with exploration.ledger_db(str(tmp_path)).write() as conn:
        for i, (score, r) in enumerate(rows):
            cid = f"{version}-{tag}c{i}"
            at = int((DAY0 + i * every).value)
            conn.execute("INSERT INTO exploration_model_scores (candidate_id, model_version, model_sha256, "
                         "spec_version, feature_version, vector_sha256, score, is_primary, decision_ns, scored_ns) "
                         "VALUES (?, ?, 'sha', 'sr-v2', 'fv', 'vsha', ?, 1, ?, ?)", (cid, version, score, at, at))
            conn.execute("INSERT INTO exploration_replay (candidate_id, replay_version, label_exit_ns, sim_r, mid_r, "
                         "barrier, entry_price, exit_price, entry_charge_usd, exit_charge_usd, cost_model_version, "
                         "cost_effective_ns, labelled_ns) VALUES (?, 'r2', ?, ?, ?, 'time', 2600, 2601, 0.1, 0.1, "
                         "'c', 0, 0)", (cid, at, r, r))
            if i < void:
                conn.execute("INSERT INTO exploration_label_void (candidate_id, replay_version, reason, decided_ns) "
                             "VALUES (?, 'r2', 'inside spread', 0)", (cid,))


def _status(tmp_path: Path, version: str) -> tuple[str, str]:
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        row = conn.execute("SELECT status, status_reason FROM self_retrain_models WHERE model_version = ?",
                           (version,)).fetchone()
    return str(row[0]), str(row[1])


def _watch(tmp_path: Path) -> dict[str, Any]:
    return sr.watch_served(exploration.ledger_db(str(tmp_path)), specs=shadow_scoring.GATE_SPECS)


def _harm(n: int) -> list[tuple[float, float]]:
    """Kept (score >= tau) lose 0.5 R, dropped win 0.5 R, alternating: kept mean - all mean = -0.5."""
    return [(0.9, -0.5) if i % 2 else (0.1, 0.5) for i in range(n)]


def test_a_gating_filter_whose_kept_candidates_do_worse_than_no_model_is_rolled_back(tmp_path):
    v = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    n = sr.MIN_FORWARD
    _served(tmp_path, v, _harm(n))
    out = _watch(tmp_path)
    assert out[v]["action"] == "demoted" and out[v]["n"] == n
    assert out[v]["edge_vs_nomodel"] == pytest.approx(-0.5)
    status, reason = _status(tmp_path, v)
    assert status == "demoted" and reason.startswith("model_watch: forward harm")


def test_a_gating_filter_that_helps_keeps_serving(tmp_path):
    good = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    _served(tmp_path, good, [(0.9, 0.5) if i % 2 else (0.1, -0.5) for i in range(sr.MIN_FORWARD)])
    out = _watch(tmp_path)
    assert out[good]["action"] == "ok" and out[good]["edge_vs_nomodel"] == pytest.approx(0.5)
    assert _status(tmp_path, good)[0] == "shadow"


def test_watch_served_waits_for_kept_dropped_and_day_floors(tmp_path):
    """Quant C2: 60 rows are not 60 observations. Kept-minus-all is undefined when nearly all are kept, noise when
    nearly none are, and rows cluster by day: at least MIN_FORWARD_KEPT kept, MIN_FORWARD_DROPPED dropped and
    MIN_FORWARD_DAYS days before any edge verdict. Too few KEPT past the bar and day floors is its own verdict (keeps
    too little to judge: code review LOW 3)."""
    assert (sr.MIN_FORWARD, sr.MIN_FORWARD_KEPT, sr.MIN_FORWARD_DROPPED, sr.MIN_FORWARD_DAYS) == (60, 20, 20, 5)
    n = sr.MIN_FORWARD
    few_kept = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    _served(tmp_path, few_kept, [(0.9, 0.5)] * 19 + [(0.1, -0.5)] * (n - 19))      # helps, but 19 kept
    few_dropped = _store(tmp_path, "b", _model(0.5, tau=0.5), status="shadow")
    _served(tmp_path, few_dropped, [(0.1, 0.5)] * 19 + [(0.9, -0.5)] * (n - 19))
    one_day = _store(tmp_path, "c", _model(0.5, tau=0.5), status="shadow")
    _served(tmp_path, one_day, _harm(n), every=pd.Timedelta(minutes=15))        # 60 bars inside 4 days
    young = _store(tmp_path, "d", _model(0.5, tau=0.5), status="shadow")
    _served(tmp_path, young, _harm(n - 1))
    out = _watch(tmp_path)
    for v in (few_dropped, one_day, young):
        assert out[v]["action"] == "watching", (v, out[v])
        assert _status(tmp_path, v)[0] == "shadow"
    assert out[one_day]["days"] < sr.MIN_FORWARD_DAYS
    assert out[few_kept]["action"] == "demoted" and "keeps too little to judge" in out[few_kept]["reason"]


def test_a_filter_that_keeps_none_of_60_bars_over_5_days_is_rolled_back(tmp_path):
    """Quant N3 on #536: refusing every one of 60 bars over 5 days is harm by itself (it stops the arm), whatever the
    labels; under the bar or day floors it still waits."""
    v = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    _served(tmp_path, v, [(0.1, 0.2)] * sr.MIN_FORWARD)                    # 60 bars, 6 h apart: 15 days
    out = _watch(tmp_path)
    assert out[v]["action"] == "demoted" and out[v]["n_kept"] == 0
    status, reason = _status(tmp_path, v)
    assert status == "demoted" and "keeps none" in reason
    young = _store(tmp_path, "b", _model(0.5, tau=0.5), status="shadow")
    _served(tmp_path, young, [(0.1, 0.2)] * sr.MIN_FORWARD, every=pd.Timedelta(minutes=15))   # under 5 days
    assert _watch(tmp_path)[young]["action"] == "watching"


def test_watch_served_reads_score_and_label_from_one_candidate_of_a_bar(tmp_path):
    """Quant N4 on #536: a bar decided on two accounts gives ONE candidate's (score, label) pair, never the score of
    one and the label of the other (MIN() across accounts mixed them)."""
    v = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    n = sr.MIN_FORWARD
    _served(tmp_path, v, [(0.9, -0.5)] * n, tag="a-")       # kept, loses
    _served(tmp_path, v, [(0.1, 0.5)] * n, tag="b-")        # dropped, wins: mixing gives (0.1, -0.5)
    out = _watch(tmp_path)
    assert out[v]["n"] == n
    # one account's pairs: all kept at -0.5 R, or all dropped at +0.5 R; mixed would be all dropped at -0.5 R
    assert (out[v]["n_kept"], out[v]["mean_r"]) in ((n, pytest.approx(-0.5)), (0, pytest.approx(0.5)))


def test_watch_served_counts_a_bar_once_across_accounts(tmp_path):
    """One arm bar decided on two accounts of the broker is one observation, not two."""
    v = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    half = sr.MIN_FORWARD // 2
    _served(tmp_path, v, _harm(half), tag="icm-demo-")
    _served(tmp_path, v, _harm(half), tag="icm-probe-")
    out = _watch(tmp_path)
    assert out[v]["n"] == half and out[v]["action"] == "watching"


def test_void_labels_are_left_out_of_the_harm_read(tmp_path):
    v = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    n = sr.MIN_FORWARD
    _served(tmp_path, v, [(0.9, -0.5)] * 5 + [(0.9, 0.5) if i % 2 else (0.1, -0.5) for i in range(n)], void=5)
    out = _watch(tmp_path)
    assert out[v]["n"] == n and out[v]["action"] == "ok"


def test_watch_served_leaves_active_models_to_the_weekly_rule(tmp_path):
    """Quant C2: ACTIVE is an edge claim with a pre-registered weekly demotion (step 4); the daily watch judges shadow
    filters only; an active one is listed (`weekly_rule`) so model_watch still covers it (code review M1)."""
    v = _store(tmp_path, "a", _model(0.5, tau=0.5), status="active")
    _served(tmp_path, v, _harm(sr.MIN_FORWARD))
    assert _watch(tmp_path)[v]["action"] == "weekly_rule"
    assert _status(tmp_path, v)[0] == "active"


def test_a_filter_of_a_spec_that_does_not_gate_is_not_watched(tmp_path):
    _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow", spec="sr-v3")
    assert _watch(tmp_path) == {}


def test_a_rolled_back_filter_stops_gating_after_the_reload(tmp_path, monkeypatch):
    """Trading-safety LOW 2, end to end: it gates, model_watch demotes it, the scorer reloads, the next candidate of
    the arm is not gated (the pre-model rule)."""
    eng, pb = _engine(tmp_path, [_arm("a")])
    tick = _at(eng, pb, CLOSE)
    _gate_on(monkeypatch, eng, u=0.5)
    v = _store(tmp_path, "a", _model(0.2, tau=0.5), status="shadow")
    _gated_pass(eng, tick)
    assert _actions(eng, "exploration_refused:model_gate")
    _served(tmp_path, v, _harm(sr.MIN_FORWARD))
    assert _watch(tmp_path)[v]["action"] == "demoted"
    ex = eng.exploration
    assert ex is not None and ex.shadow_scorer is not None
    monkeypatch.setattr(shadow_scoring, "RELOAD_S", 0.0)
    ex.shadow_scorer._models()
    s = exploration.Pending(arm_id="a", side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=4)
    assert shadow_scoring.gate(eng, ex, ex.arms["a"], s, "next-candidate") is None


def test_model_watch_records_the_self_retrain_filters_it_watches(tmp_path):
    from goldbot.ops.jobs import model_watch
    from tests.test_shadow import _watch_ctx
    v = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    ctx = _watch_ctx(tmp_path)
    out = model_watch(ctx, pd.Timestamp("2026-11-30 23:30", tz="UTC"))
    saved = json.loads((tmp_path / "model_watch.json").read_text())
    assert v in saved["self_retrain"] and saved["self_retrain"][v]["action"] == "watching"
    assert out["self_retrain"][v]["arm_id"] == "a"


# ---------------------------------------------------------------------------------------------- health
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


def test_model_watch_coverage_grace_starts_at_the_gate_change_not_at_the_learning_checks(tmp_path, monkeypatch):
    """Code review MEDIUM: filters activated before the gate went on must not FAIL watch:model_watch between deploy
    and the first 23:30 model_watch run: its 48 h run from max(activation, the deploy of the gate change)."""
    from goldbot.ops.checks import learning
    monkeypatch.setattr(learning, "_contains_change", lambda to, repo, commit=None: commit is not None and to == "new")
    deployed = learning.GATE_FROM + pd.Timedelta(hours=3)
    (tmp_path / "deploys.jsonl").write_text(
        json.dumps({"ts": (learning.GATE_FROM - pd.Timedelta(days=2)).isoformat(), "result": "deployed", "to": "old"})
        + "\n" + json.dumps({"ts": deployed.isoformat(), "result": "deployed", "to": "new"}) + "\n")
    assert learning.gate_grace_start(tmp_path) == deployed
    assert learning.gate_grace_start(tmp_path / "nowhere") == learning.GATE_FROM
    old = {"m1": pd.Timestamp("2026-11-22 22:00", tz="UTC")}
    blind = learning.WatcherReport(name="model_watch", subjects=frozenset(), ts=deployed)

    def judged(now: pd.Timestamp) -> str:
        from tests.test_health import SETTINGS
        got = learning.judge_all({}, settings=SETTINGS, now=now, watchers=[blind], models=old, gating=old,
                                 gate_grace=deployed)
        return next(c.status for c in got if c.name == "watch:model_watch")
    assert judged(deployed + pd.Timedelta(hours=1)) == "warn"
    assert judged(deployed + pd.Timedelta(hours=47)) == "warn"
    assert judged(deployed + pd.Timedelta(hours=49)) == "fail"


def test_n_served_excludes_oos_harmful_and_ineligible_arm_filters(tmp_path):
    """Quant C3: a served filter is one `gating_models` accepts on a gate-eligible arm of a model_gate account, per
    broker; an OOS-harmful, unparsable, non-gating-spec or ineligible-arm filter serves nothing."""
    ok = _store(tmp_path, "RBR15", _model(0.5), status="shadow")
    harmful = _store(tmp_path, "RBR15", _model(0.5), status="shadow", version="harm")
    _set_oos(tmp_path, harmful, {"edge_vs_nomodel": -0.1})
    garbled = _store(tmp_path, "RBR15", _model(0.5), status="shadow", version="garbled")
    _set_oos(tmp_path, garbled, {"edge_vs_nomodel": "x"})
    _store(tmp_path, "Z3D", _model(0.5), status="shadow")                  # 5m: never gated
    _store(tmp_path, "GD1P", _model(0.5), status="shadow")                 # open prereg read: exempt
    _store(tmp_path, "RBR15", _model(0.5), status="shadow", spec="sr-v3")
    _store(tmp_path, "RBR15", _model(0.5), status="shadow", broker="vantage")
    eligible = shadow_scoring.gate_eligible_arms(load_accounts().values())
    bound = shadow_scoring.gate_eligible_arms(load_accounts().values(), sr_v4_bound=True)
    # Phase B (prereg rev 7 (1)): RBR15 entered on icm-probe only, whose sr-v4 gate binds it, so no sr-v2 filter of
    # RBR15 serves at icm; since the 2026-12-07 ruling (RBR15-WAIVER-HARM-WATCH: STOP) it is replay_only everywhere, so
    # the bound pair is not eligible either. The C3 rules are read on it as if it were a generic gate's arm
    assert "RBR15" not in bound.get("icm", frozenset()) and "RBR15" not in eligible["icm"]
    assert not {"Z3D", "GD1D", "GD1P", "F1A"} & (eligible["icm"] | bound["icm"])
    # vantage-demo's cohort sends RBR15, but its vantage pair is count-only (self_retrain.count_only_arms): never gated,
    # so never eligible (prereg-amendment-2026-12-01-vantage-learning-cohort.md section 5)
    assert not eligible.get("vantage") and not bound.get("vantage")
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        got = sr.served_counts(conn, eligible={b: a | {"RBR15"} if b == "icm" else a for b, a in eligible.items()},
                               specs=shadow_scoring.GATE_SPECS)
        real = sr.served_counts(conn, eligible=eligible, specs=shadow_scoring.GATE_SPECS, bound=bound)
    assert got == {"icm": 1, "vantage": 0} and ok
    assert real == {"icm": 0, "vantage": 0}


def test_the_self_retrain_health_warns_per_broker_with_no_served_filter():
    from goldbot.ops.checks import self_retrain as sr_check
    slot = pd.Timestamp("2026-11-29 15:00", tz="UTC")
    run = {"broker": "icm", "status": "ok", "slot_ns": int(slot.value), "run_ns": int(slot.value) + 60 * NS,
           "n_labels": 1000, "n_with_features": 900, "n_weights": 41, "n_arms": 1, "n_active": 0, "n_served": 1}
    status, reason = sr.health([run], slot + pd.Timedelta(hours=1), enabled=True)
    assert status == "ok" and "1 serving the demo gate" in reason and "nothing trades" not in reason
    van = run | {"broker": "vantage", "n_served": 0}
    got = sr_check.extra_warnings([run, van], max_late_h=6.0, now=slot + pd.Timedelta(hours=1))
    assert [w for w in got if "served" in w] == ["vantage: 0 served models: nothing it learnt reaches a decision"]
    assert math.isfinite(sr.DEMOTE_EDGE_R)


def test_the_engine_service_masks_model_gate_off_demo():
    """Trading-safety LOW 3: the second of the three layers, tested directly on an account that bypassed the
    validator."""
    from goldbot.ops.accounts import Account
    from goldbot.ops.services import engine as svc

    def unvalidated(**kw: Any) -> Account:      # model_construct: the load validator never ran
        return Account.model_construct(**kw)
    assert svc.engine_model_gate(unvalidated(mode="live", model_gate=True)) is False
    assert svc.engine_model_gate(unvalidated(mode="demo", model_gate=True)) is True
    assert svc.engine_model_gate(unvalidated(mode="demo", model_gate=False)) is False


# ---------------------------------------------------------------------------------------------- code review re-check
def test_an_active_gating_filter_keeps_watch_model_watch_ok_past_48_hours(tmp_path):
    """M1: model_watch LISTS an active filter (weekly step 4 judges it, never the daily watch), so the coverage health
    needs holds 48 h and more after its promotion."""
    import sqlite3

    from goldbot.ops.checks import learning
    v = _store(tmp_path, "a", _model(0.5, tau=0.5), status="active")
    _served(tmp_path, v, _harm(sr.MIN_FORWARD))
    out = _watch(tmp_path)
    assert out[v]["action"] == "weekly_rule" and _status(tmp_path, v)[0] == "active"
    con = sqlite3.connect(tmp_path / "aux.db")
    try:
        cover = learning.gating_sr_models(con)
    finally:
        con.close()
    assert v in cover
    now = max(cover[v], learning.GATE_FROM) + pd.Timedelta(hours=72)
    rep = learning.WatcherReport(name="model_watch", subjects=frozenset(out), ts=now - pd.Timedelta(hours=8))
    assert learning.judge_watcher(rep, must_cover=cover, now=now, grace=learning.GATE_FROM).status == "ok"


def test_a_filter_that_keeps_too_little_to_judge_is_rolled_back_and_health_says_so(tmp_path):
    """LOW 3: fewer than MIN_FORWARD_KEPT kept of >= 60 bars over >= 5 days: it drops most of its arm's entries and
    can never be judged, so it goes (`keeps too little to judge`), and model_watch's health line names why."""
    from goldbot.ops.checks.feeds import check_model_watch
    from goldbot.ops.jobs import model_watch
    from tests.test_health import make_ctx
    from tests.test_shadow import _watch_ctx
    v = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    _served(tmp_path, v, [(0.9, 0.5)] * 10 + [(0.1, 0.0)] * (sr.MIN_FORWARD - 10))
    model_watch(_watch_ctx(tmp_path), pd.Timestamp("2026-12-20 23:30", tz="UTC"))
    status, reason = _status(tmp_path, v)
    assert status == "demoted" and "keeps too little to judge" in reason
    got = check_model_watch(make_ctx(tmp_path))
    assert got.status == "warn" and "keeps too little to judge" in got.reason


# ---------------------------------------------------------------------------------------------- stops can only stop (M2)
def test_a_gated_arms_post_gate_losses_fire_its_futility_stop(tmp_path):
    """M2: model_kept fills are not edge evidence (n stays 0) but they feed every kill read: futility at 300 fills."""
    from goldbot.research.evidence_exclusions import NOT_EDGE_EVIDENCE, NOT_KILL_EVIDENCE, NOT_STOP_EVIDENCE
    from tests.test_arm_stops import FLAT, _db, _fills
    from tests.test_arm_stops import _status as arm_status
    assert "model_kept" in NOT_EDGE_EVIDENCE
    assert "model_kept" not in NOT_KILL_EVIDENCE and "model_kept" not in NOT_STOP_EVIDENCE
    _fills(_db(tmp_path), "OBR15", 300, pnls=FLAT, days=20, evidence_class="model_kept")
    st = arm_status(tmp_path, ["icm-demo"])["OBR15"]
    assert (st.band, st.stop_at) == ("at_stop", 300)
    assert st.n == 0                                                     # never the arm's read


def test_a_gated_arms_post_gate_losses_fire_its_edge_cap(tmp_path):
    """M2: the 200-fill edge cap reads model_kept fills (a cohort fill still never trips it)."""
    from goldbot.research.arm_stops import edge_cap_states, load_stop_rules
    from tests.test_true_costs import _ledger_rows, _one_cell_record
    rec = _one_cell_record(0.30, account="icm-probe", session="newyork")
    db = exploration.ledger_db(str(tmp_path))
    with db.write() as conn:
        for r in _ledger_rows("GATED", 210, exit_reason="stop"):
            exploration.LEDGER.upsert(conn, r.model_copy(update={"evidence_class": "model_kept"}))
    with db.connection() as conn:
        assert edge_cap_states(conn, {"GATED"}, record=rec, rules=load_stop_rules()) == {"GATED"}
