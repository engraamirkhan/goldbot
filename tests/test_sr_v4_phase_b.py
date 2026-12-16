"""sr-v4 Phase B: the bound gate of (icm-probe, RBR15) (goldbot/engine/shadow_scoring.py `v4_gate`, its inputs in
goldbot/engine/sr_v4_inputs.py). Signed design 2026-11-30 (quant + trading-safety) and prereg rev 7: "keep iff
ĝ − cost(x) > 0 with the live cost(x)"; "a missing or stale input fails closed: no entry, model_gate:stale, never the
pre-model rule"; "sr-v4 gates only (icm-probe, RBR15) via SR_V4_GATED". Synthetic engine of
tests/test_exploration_engine.py, models written the way the trainers write them (tests/test_shadow_scoring.py)."""
from __future__ import annotations

import ast
import json
import math
import sqlite3
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.data.resample import ticks_to_1m
from goldbot.engine import exploration, shadow_scoring
from goldbot.engine import sr_v4_inputs as V
from goldbot.engine.exploration import Pending
from goldbot.research import feature_snapshots as fs
from goldbot.research import objective as O
from goldbot.research import self_retrain as sr
from goldbot.research import sr_v4
from tests.test_exploration_engine import CLOSE, TICKS, _actions, _arm, _at, _engine, _sent
from tests.test_exploration_engine import (
    _rules as _rules,  # noqa: F401  (autouse: the test arms' fixed rules)
)
from tests.test_shadow_scoring import (
    _drain,
    _gated_pass,
    _model,
    _obs,
    _scores,
    _store,
    _strip,
)
from tests.test_shadow_scoring import (
    _quick_worker as _quick_worker,  # noqa: F401  (autouse: the worker's courtesy shortened)
)

ROOT = Path(__file__).parents[1]
BOUND = "RBR15"
SHA = "a" * 64
DAY, SESSION = V.session_of(CLOSE)
BEFORE = int((CLOSE - pd.Timedelta(hours=3)).value)   # inputs computed before the decision
PRIORS = sr_v4.cost_priors_sha256(sr_v4.DecisionCost())        # the fit's priors = the gate's (quant N1)
SLIP_SHA = f"{V.SLIP_SPEC}:{'5' * 64}"
KEEP, REJECT = 0.9, 0.1          # σ(ĝ) of a zero-weight model: ĝ = logit(p) = +2.2 (keeps) / −2.2 (rejects)


# ---------------------------------------------------------------------------------------------- inputs
def _db(tmp_path: Path) -> Any:
    db = exploration.ledger_db(str(tmp_path))
    V.ensure_schema(db)
    return db


def _params(tmp_path: Path, version: str, *, night: float = 0.5, keep17: float = 0.0, sha: str = SHA,
            written: int = BEFORE, priors: str = PRIORS) -> None:
    db = _db(tmp_path)
    with db.write() as conn:
        conn.execute("INSERT OR IGNORE INTO sr_v4_serving_params VALUES (?, ?, ?, ?, ?, ?)",
                     (version, night, sha, sha, priors, written))
        conn.execute("INSERT OR IGNORE INTO sr_v4_ceiling_baseline VALUES (?, ?, ?, ?)", (version, keep17, sha, written))


def _slip(tmp_path: Path, *, day: str = DAY, per_leg: float = 0.2, computed: int = BEFORE, broker: str = "icm") -> None:
    """The cost lane's rows: the audit "<session>:<leg>" cells and the "<session>:per_leg" row the gate reads."""
    rows = [(broker, day, f"{SESSION}:{leg}", 0.9, 60, computed, SLIP_SHA) for leg in ("entry", "stop", "target")]
    rows.append((broker, day, f"{SESSION}:{V.PER_LEG}", per_leg, 60, computed, SLIP_SHA))
    with _db(tmp_path).write() as conn:
        conn.executemany("INSERT OR IGNORE INTO sr_v4_live_slip VALUES (?, ?, ?, ?, ?, ?, ?)", rows)


def _dtb3(tmp_path: Path, *, rate: float = 4.3, value_date: str = "2025-03-03",
          available: pd.Timestamp = CLOSE - pd.Timedelta(hours=20), fetched: pd.Timestamp | None = None) -> None:
    fetched = fetched if fetched is not None else available
    with _db(tmp_path).write() as conn:
        conn.execute("INSERT OR IGNORE INTO sr_v4_dtb3 VALUES (?, ?, ?, ?)",
                     (rate, value_date, int(available.value), int(fetched.value)))


def _inputs(tmp_path: Path, version: str, **params: Any) -> None:
    _params(tmp_path, version, **params)
    _slip(tmp_path)
    _dtb3(tmp_path)


def _v4(tmp_path: Path, p: float = KEEP, arm: str = BOUND, **kw: Any) -> str:
    v = _store(tmp_path, arm, _model(p, tau=sr_v4.SERVE_TAU), spec="sr-v4", **kw)
    _inputs(tmp_path, v)
    return v


def _phase_b(monkeypatch: pytest.MonkeyPatch, eng: Any, *, u: float = 0.5, account: str = "icm-probe") -> Any:
    monkeypatch.setattr(shadow_scoring, "explore_u", lambda _cid: u)
    eng.cfg.account_id = account
    eng.cfg.model_gate = True
    eng.cfg.shadow_score = True
    return eng


def _decisions(tmp_path: Path) -> list[dict[str, Any]]:
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM sr_v4_gate_decisions ORDER BY candidate_id")]


def _ex(eng: Any) -> exploration.Exploration:
    ex = eng.exploration
    assert ex is not None
    return ex


def _scorer(eng: Any) -> Any:
    ex = _ex(eng)
    assert ex is not None and ex.shadow_scorer is not None
    return ex.shadow_scorer


def _counting_riskgate(eng: Any) -> list[Any]:
    calls: list[Any] = []
    check = eng.gate.check

    def spy(*a: Any, **k: Any) -> Any:
        calls.append(a)
        return check(*a, **k)

    eng.gate.check = spy
    return calls


def _bound_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, u: float = 0.5, arms: list[Any] | None = None
               ) -> tuple[Any, Any, list[Any]]:
    eng, pb = _engine(tmp_path, arms or [_arm(BOUND)])
    tick = _at(eng, pb, CLOSE)
    _phase_b(monkeypatch, eng, u=u)
    calls = _counting_riskgate(eng)
    _gated_pass(eng, tick)
    return eng, pb, calls


# ---------------------------------------------------------------------------------------------- contract
def test_sr_v4_gates_only_the_bound_pair_and_the_generic_path_never_lets_it_gate():
    assert shadow_scoring.SR_V4_GATED == frozenset({("icm-probe", "RBR15")})
    assert shadow_scoring.GATE_SPECS == frozenset({sr.SPEC_VERSION, "sr-v4"})
    assert "sr-v4" in shadow_scoring.GATE_HOOK_PENDING              # the generic `may_gate` keeps refusing it
    assert not shadow_scoring.may_gate("sr-v4", None) and not shadow_scoring.may_gate("sr-v4", 0.5)
    assert shadow_scoring.bound("icm-probe", "RBR15")
    assert not shadow_scoring.bound("icm-demo", "RBR15") and not shadow_scoring.bound("vantage-demo", "RBR15")
    assert not shadow_scoring.bound("icm-probe", "Z3D")


def test_a_kept_candidate_is_sent_with_its_cost_inputs_recorded_once(tmp_path, monkeypatch):
    v = _v4(tmp_path, KEEP)
    eng, pb, calls = _bound_run(tmp_path, monkeypatch)
    assert len(_sent(eng)) == 1 and calls
    [d] = _decisions(tmp_path)
    assert d["outcome"] == "kept" and d["keep"] == 1 and d["propensity"] == 1.0 and d["model_version"] == v
    assert d["ghat"] == pytest.approx(math.log(KEEP / (1 - KEEP)))
    assert 0 < d["cost_x"] < d["ghat"] and d["explore_u"] is None
    assert d["spread_dec"] >= 0 and 0 <= d["quote_age_s"] <= 300 and d["price_dec"] > 0
    assert d["slip_per_leg"] == pytest.approx(0.2) and len(d["slip_row_ids"].split(",")) == 1   # the per_leg row only
    assert d["dtb3_value_date"] == "2025-03-03" and d["dtb3_pct"] == pytest.approx(4.3)
    assert d["night_share"] == pytest.approx(0.5) and d["cap_refused"] is None
    assert (d["side"], d["stop_dist"], d["max_hold_s"]) == (1, 5.0, 4 * 900.0)   # its own cost inputs (quant N4)
    [obs] = _obs(tmp_path)
    assert obs["taken"] == 1 and obs["model_version"] == v               # the sr-v4 score is the bound arm's primary


def test_the_recorded_cost_is_sr_v4_live_cost_x_on_the_recorded_inputs(tmp_path, monkeypatch):
    _v4(tmp_path, KEEP)
    _bound_run(tmp_path, monkeypatch)
    [d] = _decisions(tmp_path)
    row = pd.DataFrame({"side": [1.0], "stop_dist": [5.0], "spread_dec_usd": [d["spread_dec"]],
                        "price_dec": [d["price_dec"]], "dtb3_pct": [d["dtb3_pct"]], "max_hold_s": [4 * 900.0],
                        "decision_utc": [CLOSE]})
    want = sr_v4.live_cost_x(row, night_share=d["night_share"], slip_ub95_usd=d["slip_per_leg"])[0]
    assert d["cost_x"] == want


def test_a_rejected_candidate_is_refused_with_the_explore_propensity_and_its_draw(tmp_path, monkeypatch):
    v = _v4(tmp_path, REJECT)
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch, u=0.5)
    assert not _sent(eng) and not calls
    [row] = _actions(eng, "exploration_refused:")
    assert row["action"] == "exploration_refused:model_gate:" + v and row["admission_p"] == pytest.approx(0.10)
    [d] = _decisions(tmp_path)
    assert d["outcome"] == "rejected" and d["propensity"] == pytest.approx(0.10) and d["explore_u"] == 0.5
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:" + v
    assert obs["mu"] == pytest.approx(exploration.PI_RANDOM * 0.10)


def test_a_rejected_candidate_under_the_draw_is_sent_as_an_explore_sample(tmp_path, monkeypatch):
    _v4(tmp_path, REJECT)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch, u=0.05)
    assert len(_sent(eng)) == 1 and _actions(eng, "exploration_model_sample")
    [d] = _decisions(tmp_path)
    assert d["outcome"] == "explore" and d["propensity"] == pytest.approx(0.10) and d["explore_u"] == 0.05
    [obs] = _obs(tmp_path)
    assert obs["taken"] == 1 and obs["mu"] == pytest.approx(exploration.PI_RANDOM * 0.10)


# ---------------------------------------------------------------------------------------------- isolation
def _world(tmp_path: Path) -> None:
    """sr-v2 filters and sr-v4 v0 rows for RBR15 and a Phase A arm, every input present."""
    _store(tmp_path, "a", _model(0.2, tau=0.5), status="active")
    _store(tmp_path, BOUND, _model(0.2, tau=0.5), status="active")
    _v4(tmp_path, REJECT, arm="a")
    _v4(tmp_path, KEEP, arm=BOUND)


def _outcome(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, account: str, *, on: bool, u: float
             ) -> tuple[list[dict[str, Any]], list[Any], list[tuple[Any, ...]]]:
    with monkeypatch.context() as m:
        if not on:
            m.setattr(shadow_scoring, "SR_V4_GATED", frozenset())
            m.setattr(shadow_scoring, "GATE_SPECS", frozenset({sr.SPEC_VERSION}))
        eng, pb = _engine(tmp_path, [_arm("a"), _arm(BOUND)])
        tick = _at(eng, pb, CLOSE)
        _phase_b(m, eng, u=u, account=account)
        _gated_pass(eng, tick)
        obs = [(o["arm_id"], o["taken"], o["blocked_reason"], o["mu"], o["meta_p"], o["model_version"])
               for o in _obs(tmp_path)]
        return [_strip(d) for d in eng.decisions], sorted(p.lots for p in pb.positions()), obs


@pytest.mark.parametrize("u", [0.05, 0.5])
@pytest.mark.parametrize("account", ["icm-demo", "vantage-demo"])
def test_accounts_off_the_bound_pair_are_identical_with_phase_b_on_and_off(tmp_path, monkeypatch, account, u):
    """Isolation golden: with sr-v2 and sr-v4 rows for RBR15 and a Phase A arm present, an account other than
    icm-probe decides, sends and records exactly the same with Phase B on (SR_V4_GATED, GATE_SPECS with sr-v4) and off."""
    _world(tmp_path / "on")
    _world(tmp_path / "off")
    on = _outcome(tmp_path / "on", monkeypatch, account, on=True, u=u)
    off = _outcome(tmp_path / "off", monkeypatch, account, on=False, u=u)
    assert on == off
    assert not _decisions(tmp_path / "on")                              # the bound gate never ran


@pytest.mark.parametrize("u", [0.05, 0.5])
def test_icm_probes_other_arms_are_identical_with_phase_b_on_and_off(tmp_path, monkeypatch, u):
    _world(tmp_path / "on")
    _world(tmp_path / "off")
    on = _outcome(tmp_path / "on", monkeypatch, "icm-probe", on=True, u=u)
    off = _outcome(tmp_path / "off", monkeypatch, "icm-probe", on=False, u=u)

    def other(out: tuple[list[dict[str, Any]], list[Any], list[tuple[Any, ...]]]) -> Any:
        return ([d for d in out[0] if d.get("arm") != BOUND and d.get("agent") != "explore:" + BOUND],
                [o for o in out[2] if o[0] != BOUND])
    assert other(on) == other(off)
    assert {d["arm"] for d in _decisions(tmp_path / "on")} == {BOUND}


# ---------------------------------------------------------------------------------------------- spec separation
def test_an_sr_v2_filter_never_gates_the_bound_arm_and_is_never_its_primary(tmp_path, monkeypatch):
    """The bound arm reads only sr-v4: an sr-v2 filter that would keep it does not (no sr-v4: refused stale), and one
    that would reject it does not stop an sr-v4 keep."""
    _store(tmp_path, BOUND, _model(0.9, tau=0.5), status="active")
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch)
    assert not _sent(eng) and not calls
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:stale:no_model" and obs["mu"] == 0.0
    assert obs["meta_p"] is None and obs["model_version"] is None       # sr-v2 scored but never primary
    assert [s["is_primary"] for s in _scores(tmp_path)] == [0]


def test_an_sr_v2_reject_does_not_override_an_sr_v4_keep_on_the_bound_arm(tmp_path, monkeypatch):
    _store(tmp_path, BOUND, _model(0.01, tau=0.5), status="active")
    v = _v4(tmp_path, KEEP)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch)
    assert len(_sent(eng)) == 1
    [obs] = _obs(tmp_path)
    assert obs["model_version"] == v and obs["meta_p"] == pytest.approx(KEEP)


def test_an_sr_v4_filter_never_gates_an_unbound_arm_even_on_icm_probe(tmp_path, monkeypatch):
    _v4(tmp_path, REJECT, arm="a")
    eng, pb = _engine(tmp_path, [_arm("a")])
    tick = _at(eng, pb, CLOSE)
    _phase_b(monkeypatch, eng)
    _gated_pass(eng, tick)
    assert len(_sent(eng)) == 1 and not _actions(eng, "exploration_refused:model_gate")
    assert not _decisions(tmp_path)


def test_the_bound_arm_on_another_account_is_gated_by_sr_v2_only(tmp_path, monkeypatch):
    """Account scope: RBR15 on icm-demo is the generic gate's (sr-v2 gates it, sr-v4 does not)."""
    _v4(tmp_path, KEEP)
    v2 = _store(tmp_path, BOUND, _model(0.2, tau=0.5), status="active")
    eng, pb = _engine(tmp_path, [_arm(BOUND)])
    tick = _at(eng, pb, CLOSE)
    _phase_b(monkeypatch, eng, account="icm-demo")
    _gated_pass(eng, tick)
    assert not _sent(eng)
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:" + v2 and not _decisions(tmp_path)


# ---------------------------------------------------------------------------------------------- fail closed
def _sql(stmt: str) -> Any:
    """A test-only change of an append-only table: its UPDATE/DELETE triggers dropped first (the engine's start
    creates them again)."""
    def run(tmp_path: Path) -> None:
        with exploration.ledger_db(str(tmp_path)).write() as conn:
            for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'sr_v4_%'"
                                        ).fetchall():
                conn.execute(f"DROP TRIGGER {name}")
            conn.execute(stmt)
    return run


FAIL_CLOSED: dict[str, tuple[str, Any]] = {
    "suspension": ("suspended", lambda t: V.suspend(_db(t), account="icm-probe", arm=BOUND, model_version="any",
                                                    reason="h_v0", trigger="M_t >= 20")),
    "serving params missing": ("no_serving_params", _sql("DELETE FROM sr_v4_serving_params")),
    "night share out of range": ("serving_params_range", _sql("UPDATE sr_v4_serving_params SET night_share_v0 = 1.5")),
    "night share not finite": ("serving_params_night_share",
                               _sql("UPDATE sr_v4_serving_params SET night_share_v0 = 'nan'")),
    "fit record sha malformed": ("serving_params_sha", _sql("UPDATE sr_v4_serving_params SET fit_record_sha256 = 'x'")),
    "serving params written after the decision": (
        "serving_params_after_decision", _sql(f"UPDATE sr_v4_serving_params SET written_ns = {int(CLOSE.value) + 1}")),
    "ceiling baseline missing": ("no_ceiling_baseline", _sql("DELETE FROM sr_v4_ceiling_baseline")),
    "ceiling baseline from another fit record": (
        "ceiling_baseline_fit_record", _sql(f"UPDATE sr_v4_ceiling_baseline SET fit_record_sha256 = '{'b' * 64}'")),
    "ceiling baseline out of range": ("serving_params_range", _sql("UPDATE sr_v4_ceiling_baseline SET keep_share_2017_v0 = 2")),
    "per_leg row missing, audit legs present": (
        "no_slip", _sql("DELETE FROM sr_v4_live_slip WHERE session_leg LIKE '%:per_leg'")),
    "slip only for the previous day": ("no_slip", _sql("UPDATE sr_v4_live_slip SET session_day = '2025-03-03'")),
    "slip computed after the decision": (
        "slip_after_decision", _sql(f"UPDATE sr_v4_live_slip SET computed_utc = {int(CLOSE.value) + 1}")),
    "slip above the ceiling": ("slip_range", _sql(f"UPDATE sr_v4_live_slip SET charge_usd = {V.SLIP_CEILING_USD + 1}")),
    "slip negative": ("slip_range", _sql("UPDATE sr_v4_live_slip SET charge_usd = -0.01")),
    "slip below the history-fit prior": ("slip_range", _sql("UPDATE sr_v4_live_slip SET charge_usd = 0.14")),
    "slip without input sha": ("slip_no_input_sha", _sql("UPDATE sr_v4_live_slip SET input_sha = ''")),
    "slip input sha of another cost spec": ("slip_spec", _sql(f"UPDATE sr_v4_live_slip SET input_sha = '{'5' * 64}'")),
    "slip input sha with the spec id but no sha256": (
        "slip_spec", _sql(f"UPDATE sr_v4_live_slip SET input_sha = '{V.SLIP_SPEC}:x'")),
    "serving params priced on other cost priors": (
        "cost_model", _sql(f"UPDATE sr_v4_serving_params SET cost_priors_sha = '{'c' * 64}'")),
    "cost priors sha malformed": ("serving_params_sha", _sql("UPDATE sr_v4_serving_params SET cost_priors_sha = 'c'")),
    "slip not finite": ("slip_value", _sql("UPDATE sr_v4_live_slip SET charge_usd = 'inf'")),
    "dtb3 missing": ("no_dtb3", _sql("DELETE FROM sr_v4_dtb3")),
    "dtb3 published after the decision": (
        "no_dtb3", _sql(f"UPDATE sr_v4_dtb3 SET available_utc = {int(CLOSE.value) + 1}")),
    "dtb3 fetched after the decision": ("no_dtb3", _sql(f"UPDATE sr_v4_dtb3 SET fetched_utc = {int(CLOSE.value) + 1}")),
    "dtb3 value older than 7 days": ("dtb3_stale", _sql("UPDATE sr_v4_dtb3 SET value_date = '2025-02-20'")),
    "dtb3 out of range": ("dtb3_range", _sql("UPDATE sr_v4_dtb3 SET rate_pct = 21.0")),
    "dtb3 not finite": ("dtb3_value", _sql("UPDATE sr_v4_dtb3 SET rate_pct = 'nan'")),
    "model missing": ("no_model", _sql("UPDATE self_retrain_models SET status = 'demoted'")),
    "model refused at load": ("no_model", _sql("UPDATE self_retrain_models SET model_sha256 = 'bad'")),
    "model never trained on the vector's feature version": (
        "model_refused", _sql("UPDATE self_retrain_models SET feature_versions = '[\"other\"]'")),
    "model in sample": ("model_refused", _sql(f"UPDATE self_retrain_models SET cutoff_ns = {int(CLOSE.value)}, "
                                              f"activation_ns = {int(CLOSE.value) + 1}")),
}


@pytest.mark.parametrize("case", sorted(FAIL_CLOSED))
def test_every_fail_closed_cause_refuses_stale_with_propensity_0_no_draw_and_no_riskgate_call(tmp_path, monkeypatch,
                                                                                               case):
    why, breaks = FAIL_CLOSED[case]
    _v4(tmp_path, KEEP)
    breaks(tmp_path)
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch, u=0.0)        # u 0: any draw would sample
    assert not _sent(eng) and not calls, case
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == f"model_gate:stale:{why}" and obs["taken"] == 0 and obs["mu"] == 0.0, case
    assert not _actions(eng, "exploration_model_sample")
    sc = _scorer(eng)
    assert sc.counts["gate_fail_open"] == 0 and sc.counts["gate_stale"] >= 1
    for d in _decisions(tmp_path):
        assert d["outcome"] == "stale" and d["propensity"] == 0.0 and d["explore_u"] is None


def test_no_vector_in_time_refuses_stale_and_never_fails_open(tmp_path, monkeypatch):
    _v4(tmp_path, KEEP)
    monkeypatch.setattr(fs, "decision_features", lambda *a, **k: None)
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch, u=0.0)
    assert not _sent(eng) and not calls
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:stale:no_vector" and _scorer(eng).counts["gate_fail_open"] == 0


def test_a_15m_signal_first_seen_seconds_after_its_close_is_decided_on_its_vector_not_refused_stale(tmp_path,
                                                                                                   monkeypatch):
    """Live fault 2026-11-30 (icm-probe RBR15, 11/11 decisions `stale:no_vector`): the 15m signal reaches the send after
    the close step, here 8 s after its close (the brain's refusals came 6-14 s after it), still inside GATE_WAIT_S of the
    close: the gate waits for the vector and decides on it. The vector reads only minutes visible at the decision
    (visible_at <= the close): the one the nightly snapshot builds."""
    v = _v4(tmp_path, KEEP)
    eng, pb = _engine(tmp_path, [_arm(BOUND)])
    tick = _at(eng, pb, CLOSE, lag_s=8.0)
    visible = eng.bars_1m
    eng.bars_1m = pd.concat([visible, ticks_to_1m(TICKS[(TICKS["ts_utc"] >= CLOSE)
                                                        & (TICKS["ts_utc"] < CLOSE + pd.Timedelta(minutes=30))])],
                            ignore_index=True)                     # minutes after the close are in the frame: unread
    _phase_b(monkeypatch, eng)
    shadow_scoring.scorer(eng, _ex(eng))              # running, as live (the account's other candidates started it)
    _gated_pass(eng, tick)
    [d] = _decisions(tmp_path)
    assert d["outcome"] == "kept" and d["reason"] is None and d["model_version"] == v
    assert d["ghat"] == pytest.approx(math.log(KEEP / (1 - KEEP)))
    assert len(_sent(eng)) == 1
    _built, snap = _scorer(eng).cached("15m", int(CLOSE.value))
    want = fs.decision_features(visible, "15m", CLOSE)
    assert snap is not None and want is not None
    assert fs.vector_sha256(snap) == fs.vector_sha256(want)


def test_a_refused_gate_build_keeps_waiting_and_is_retried_on_a_later_pass_counted_once(tmp_path, caplog):
    """Trading-safety C1 on d6ebf2cf: a build refused at GATE_FRAMES no longer ends the wait in the same pass (the
    candidate went stale:no_vector at once); `prewarm` keeps waiting without marking the key, so a later pass queues it
    once a frame is free, still bounded by gate_waits' deadline. Counted `gate_build_dropped` and logged once per key."""
    db = exploration.ledger_db(str(tmp_path))
    sc = shadow_scoring.ShadowScorer(db, "icm", account_id="icm-probe", start=False)
    for k in range(shadow_scoring.GATE_FRAMES):
        assert sc.prewarm(BOUND, "15m", CLOSE + pd.Timedelta(minutes=15 * k), pd.DataFrame()) is True
    late = CLOSE + pd.Timedelta(days=1)
    with caplog.at_level("WARNING", logger="goldbot.shadow_scoring"):
        assert sc.prewarm(BOUND, "15m", late, pd.DataFrame()) is True          # refused, still waiting
        assert sc.prewarm(BOUND, "15m", late, pd.DataFrame()) is True          # the next pass: refused again
    key = ("15m", int(late.value))
    assert key not in sc.warming and key not in sc.build_frames
    assert sc.counts["gate_build_dropped"] == 1 and caplog.text.count(f"{BOUND} 15m at {late.isoformat()}") == 1
    sc.build_frames.clear()                                                    # the pinned builds finished
    assert sc.prewarm(BOUND, "15m", late, pd.DataFrame()) is True              # retried: queued now
    assert key in sc.warming and key in sc.build_frames


def test_generic_builds_never_take_the_last_gate_frame_so_the_bound_pairs_build_is_admitted_and_decided(
        tmp_path, monkeypatch):
    """Trading-safety C1 on d6ebf2cf: after a restart more than GATE_FRAMES gated keys can close at once (an hour
    close); one frame is reserved for SR_V4_GATED pairs, so RBR15's build is admitted and decided on its vector."""
    v = _v4(tmp_path, KEEP)
    eng, pb = _engine(tmp_path, [_arm(BOUND)])
    tick = _at(eng, pb, CLOSE)
    _phase_b(monkeypatch, eng)
    sc = shadow_scoring.scorer(eng, _ex(eng))
    sc.mark_pass(True)                                   # the generic builds stay pinned while the lane fills
    pinned = [sc.prewarm(f"G{k}", "1h", CLOSE - pd.Timedelta(hours=k + 1), eng.bars_1m)
              for k in range(shadow_scoring.GATE_FRAMES)]
    assert all(pinned) and len(sc.build_frames) == shadow_scoring.GATE_FRAMES - 1     # the last one waits
    exploration.on_pass(eng, tick)                       # RBR15's signal: its build takes the reserved frame
    assert sc.counts["gate_build_dropped"] == 1          # only the fourth generic build
    assert sc.drain(60.0)
    exploration.on_pass(eng, tick)
    [d] = _decisions(tmp_path)
    assert d["outcome"] == "kept" and d["model_version"] == v


def test_a_bound_arms_vector_is_built_and_decided_inside_the_wait_when_scoring_jobs_were_queued_first(
        tmp_path, monkeypatch):
    """Incident 2026-11-30/12-01 on icm-probe: every RBR15 decision refused `stale:no_vector` "not built in time",
    because the gate's build waited behind the 1m/5m arms' scoring jobs and their 10 s deferral. With the production
    deferral, a scoring job queued before the close, and the engine passing on, the vector is built between passes and
    the candidate is decided (kept) inside GATE_WAIT_S of its close."""
    from tests.test_shadow_scoring import _real_courtesy, _until
    _real_courtesy(monkeypatch)
    v = _v4(tmp_path, KEEP)
    eng, pb = _engine(tmp_path, [_arm(BOUND)])
    tick = _at(eng, pb, CLOSE)
    _phase_b(monkeypatch, eng)
    ex = _ex(eng)
    sc = shadow_scoring.scorer(eng, ex)
    assert sc.submit(shadow_scoring.Job(candidate_id="scalp", arm_id="other", tf="1m", side=1,
                                        decision=CLOSE - pd.Timedelta(minutes=1)), eng.bars_1m)
    time.sleep(0.05)                                     # the worker holds the scalp's job in its deferral
    exploration.on_pass(eng, tick)                       # the close: RBR15's signal waits, its build is queued
    assert not _sent(eng) and not _decisions(tmp_path)
    tf = ex.arms[BOUND].tf
    assert _until(lambda: any(k[0] == tf and snap is not None for k, snap in list(sc.vectors.items())), 5.0), \
        "the vector was not built between passes"
    exploration.on_pass(eng, tick)                       # a later pass, still inside GATE_WAIT_S: decided
    [d] = _decisions(tmp_path)
    assert d["outcome"] == "kept" and d["model_version"] == v and len(_sent(eng)) == 1
    assert sc.counts["gate_stale"] == 0


def test_a_stale_quote_refuses(tmp_path, monkeypatch):
    _v4(tmp_path, KEEP)
    eng, pb = _engine(tmp_path, [_arm(BOUND)])
    tick = _at(eng, pb, CLOSE)
    _phase_b(monkeypatch, eng, u=0.0)
    bars = eng.bars_1m
    _gated_pass_with(eng, tick, lambda: setattr(eng, "bars_1m", bars[bars["visible_at"] <= CLOSE - pd.Timedelta(
        minutes=6)]))
    assert not _sent(eng)
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:stale:stale_quote"


def _gated_pass_with(eng: Any, tick: Any, before_decision: Any) -> None:
    """`_gated_pass` with `before_decision` run between the vector's build and the deciding pass."""
    exploration.on_pass(eng, tick)
    _drain(eng)
    before_decision()
    exploration.on_pass(eng, tick)
    _drain(eng)


def test_an_unreadable_suspension_table_refuses(tmp_path, monkeypatch):
    """The engine creates the tables at start, so a dropped one comes back empty: unreadable is a read that raises."""
    _v4(tmp_path, KEEP)
    real = V._q

    def broken(conn: Any, sql: str, args: Any) -> Any:
        if "sr_v4_gate_suspended" in sql:
            return real(conn, sql.replace("sr_v4_gate_suspended", "no_such_table"), args)
        return real(conn, sql, args)
    monkeypatch.setattr(V, "_q", broken)
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch, u=0.0)
    assert not _sent(eng) and not calls
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:stale:unreadable" and obs["mu"] == 0.0


def test_a_decision_that_cannot_be_recorded_refuses(tmp_path, monkeypatch):
    _v4(tmp_path, KEEP)

    def unwritable(*a: Any, **k: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(V, "record", unwritable)
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch, u=0.0)
    assert not _sent(eng) and not calls
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:stale:error" and _scorer(eng).counts["gate_fail_open"] == 0


@pytest.mark.parametrize("ghat", [math.nan, math.inf, -math.inf])
def test_a_non_finite_margin_refuses(tmp_path, monkeypatch, ghat):
    _v4(tmp_path, KEEP)
    monkeypatch.setattr(sr.LogitModel, "margin_row", lambda self, x: ghat)
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch, u=0.0)
    assert not _sent(eng) and not calls
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:stale:non_finite"


@pytest.mark.parametrize("cost", [math.nan, math.inf])
def test_a_non_finite_cost_refuses(tmp_path, monkeypatch, cost):
    _v4(tmp_path, KEEP)
    monkeypatch.setattr(sr_v4, "live_cost_x", lambda *a, **k: np.array([cost]))
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch, u=0.0)
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:stale:non_finite" and not _sent(eng)


def test_a_negative_cost_is_never_a_credit(tmp_path, monkeypatch):
    _v4(tmp_path, REJECT)
    monkeypatch.setattr(sr_v4, "live_cost_x", lambda *a, **k: np.array([-5.0]))
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch, u=0.0)
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:stale:cost_negative" and not _sent(eng)


def test_any_error_in_the_gate_refuses_and_never_fails_open(tmp_path, monkeypatch):
    _v4(tmp_path, KEEP)

    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("boom")
    monkeypatch.setattr(V, "decision_quote", boom)
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch, u=0.0)
    assert not _sent(eng) and not calls
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:stale:error" and _scorer(eng).counts["gate_fail_open"] == 0


@pytest.mark.parametrize("delta,kept", [(0.0, False), (1e-9, True), (-1e-9, False)])
def test_a_zero_margin_refuses_and_a_positive_one_keeps(tmp_path, monkeypatch, delta, kept):
    _v4(tmp_path, KEEP)
    monkeypatch.setattr(sr_v4, "live_cost_x", lambda *a, **k: np.array([0.3]))
    monkeypatch.setattr(sr.LogitModel, "margin_row", lambda self, x: 0.3 + delta)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch, u=0.5)
    [d] = _decisions(tmp_path)
    assert bool(d["keep"]) is kept and bool(_sent(eng)) is kept


def test_the_cost_tables_are_created_exactly_as_the_cost_lane_creates_them():
    """One DDL on both sides (goldbot/ops/sr_v4_cost_inputs.py writes, this module reads): either may create first."""
    from goldbot.ops import sr_v4_cost_inputs as cost
    assert cost.DDL is V.COST_DDL and set(cost.DDL) <= set(V.SCHEMA)


def test_the_cost_tables_refuse_updates_and_deletes(tmp_path):
    _inputs(tmp_path, "m")
    for stmt in ("UPDATE sr_v4_live_slip SET charge_usd = 0.3", "DELETE FROM sr_v4_dtb3",
                 "UPDATE sr_v4_serving_params SET night_share_v0 = 0.1"):
        with pytest.raises(sqlite3.IntegrityError), exploration.ledger_db(str(tmp_path)).write() as conn:
            conn.execute(stmt)


def test_a_ceiling_baseline_is_insert_only_and_refuses_a_conflicting_row(tmp_path):
    db = _db(tmp_path)
    V.write_baseline(db, model_version="m", keep_share_2017_v0=0.01, fit_record_sha256=SHA)
    V.write_baseline(db, model_version="m", keep_share_2017_v0=0.01, fit_record_sha256=SHA)      # a re-run: no-op
    with pytest.raises(ValueError):
        V.write_baseline(db, model_version="m", keep_share_2017_v0=0.02, fit_record_sha256=SHA)
    with pytest.raises(ValueError):
        V.write_baseline(db, model_version="n", keep_share_2017_v0=math.nan, fit_record_sha256=SHA)


# ---------------------------------------------------------------------------------------------- the model's ĝ
def test_the_served_margin_equals_the_trainers_offset_prediction_on_stored_vectors():
    """ĝ = LogitModel.margin_row of the export equals the trainer's OffsetModel.predict_gross (the OOF margin) to 1e-12,
    on the engine's own snapshot vectors and on random ones with missing values."""
    from tests.test_shadow_scoring import TICKS, ticks_to_1m
    rng = np.random.default_rng(20261130)
    order = list(sr.INPUTS[:7])
    n = len(order)
    om = O.OffsetModel(objective_id="obj-v1", features=tuple(order), impute=tuple(rng.normal(size=n)),
                       center=tuple(rng.normal(size=n)), scale=tuple(rng.uniform(0.5, 2.0, size=n)),
                       coef=tuple(rng.normal(size=n)), intercept=float(rng.normal()), lam0=540.0, design_effect=1.0,
                       n_rows=100, n_eff=90.0)
    served = sr_v4.export(om)
    snaps = [fs.decision_features(ticks_to_1m(TICKS[TICKS["ts_utc"] < t]), "15m", t)
             for t in (CLOSE, CLOSE + pd.Timedelta(hours=1), CLOSE + pd.Timedelta(hours=5))]
    feats: list[dict[str, Any]] = [dict(s.features) for s in snaps if s is not None]
    for _ in range(40):
        f = {c: (np.nan if rng.uniform() < 0.2 else float(rng.normal())) for c in sr.FEATURES}
        feats.append(f)
    sides = [1 if i % 2 else -1 for i in range(len(feats))]
    rows = pd.DataFrame([{**f, "side": s} for f, s in zip(feats, sides, strict=True)])
    want = om.predict_gross(sr_v4.design(rows, order))
    got = np.array([served.margin_row(sr.design_row(f, s)) for f, s in zip(feats, sides, strict=True)])
    assert len(snaps) == 3 and np.max(np.abs(got - want)) <= 1e-12
    assert all(served.score_row(sr.design_row(f, s)) == pytest.approx(1 / (1 + math.exp(-g)), abs=1e-15)
               for f, s, g in zip(feats, sides, got, strict=True))


# ---------------------------------------------------------------------------------------------- exits, adds, restarts
def test_exits_run_with_the_model_missing_erroring_or_the_costs_stale(tmp_path, monkeypatch):
    _v4(tmp_path, KEEP)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch)
    [pid] = list(eng.open)
    _sql("UPDATE self_retrain_models SET status = 'demoted'")(tmp_path)
    _sql("DELETE FROM sr_v4_live_slip")(tmp_path)

    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("gate down")
    monkeypatch.setattr(shadow_scoring, "v4_gate", boom)
    monkeypatch.setattr(shadow_scoring, "gate", boom)
    eng._try_close(pid, "time_exit", CLOSE + pd.Timedelta(hours=1))
    assert pid not in eng.open
    ex = ast.parse((ROOT / "goldbot" / "engine" / "exploration.py").read_text())
    for fn in ast.walk(ex):
        if isinstance(fn, ast.FunctionDef) and fn.name in ("exits", "trail", "sweep", "record_close", "_trail_runners"):
            names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
            assert "shadow_scoring" not in names, fn.name


def test_no_pyramid_add_is_sent_on_the_bound_arm_while_gated(tmp_path, monkeypatch):
    _v4(tmp_path, KEEP)
    eng, pb = _engine(tmp_path, [_arm(BOUND)])
    tick = _at(eng, pb, CLOSE)
    _phase_b(monkeypatch, eng)
    _gated_pass(eng, tick)
    ex = _ex(eng)
    s = Pending(arm_id=BOUND, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=4, group_id="g", add_no=1)
    got = shadow_scoring.gate(eng, ex, ex.arms[BOUND], s, "add-1")
    assert got is not None and got.stale == "pyramid_add" and got.propensity == 0.0


def test_a_restart_with_no_models_refuses(tmp_path, monkeypatch):
    _inputs(tmp_path, "sr-v4-v0-icm-RBR15-x")
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch, u=0.0)
    assert not _sent(eng) and not calls
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:stale:no_model"


def test_a_scorer_that_has_not_loaded_its_models_refuses(tmp_path, monkeypatch):
    _v4(tmp_path, KEEP)
    eng, pb = _engine(tmp_path, [_arm(BOUND)])
    _at(eng, pb, CLOSE)
    _phase_b(monkeypatch, eng)
    ex = _ex(eng)
    ex.shadow_scorer = shadow_scoring.ShadowScorer(ex.db, ex.broker, account_id="icm-probe", start=False)
    s = Pending(arm_id=BOUND, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=4)
    got = shadow_scoring.gate(eng, ex, ex.arms[BOUND], s, "c-1")
    assert got is not None and got.stale == "models_not_loaded" and not got.keep and not got.sample


def test_a_candidate_is_decided_once_across_a_restart(tmp_path, monkeypatch):
    v = _v4(tmp_path, KEEP)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch)
    [d] = _decisions(tmp_path)
    cid = d["candidate_id"]
    # restart: a new engine whose model would now reject; the candidate keeps its recorded decision
    monkeypatch.setattr(sr.LogitModel, "margin_row", lambda self, x: -9.0)
    eng2, pb2 = _engine(tmp_path, [_arm(BOUND)])
    _at(eng2, pb2, CLOSE)
    _phase_b(monkeypatch, eng2)
    ex2 = _ex(eng2)
    s = Pending(arm_id=BOUND, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=4)
    shadow_scoring.scorer(eng2, ex2)
    got = shadow_scoring.gate(eng2, ex2, ex2.arms[BOUND], s, cid)
    assert got is not None and got.keep and got.model_version == v and got.stale is None
    assert _decisions(tmp_path) == [d]


# ---------------------------------------------------------------------------------------------- suspension and stale records
def test_a_kept_decision_recorded_before_a_suspension_is_refused_on_a_later_pass_and_never_rerecorded(tmp_path,
                                                                                                    monkeypatch):
    """Trading-safety L1 / quant R2: the suspension is read before the recorded verdict is replayed."""
    _v4(tmp_path, KEEP)
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch)
    [d] = _decisions(tmp_path)
    assert d["outcome"] == "kept" and len(_sent(eng)) == 1
    n_calls = len(calls)
    V.suspend(_db(tmp_path), account="icm-probe", arm=BOUND, model_version=d["model_version"], reason="h_v0",
              trigger="M >= 25")
    ex = _ex(eng)
    s = Pending(arm_id=BOUND, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=4)
    got = shadow_scoring.gate(eng, ex, ex.arms[BOUND], s, d["candidate_id"])
    assert got is not None and got.stale == "suspended" and not got.keep and not got.sample
    assert got.propensity == 0.0 and got.model_version == d["model_version"]
    assert len(calls) == n_calls and len(_sent(eng)) == 1                 # nothing sent, the RiskGate never asked
    assert _decisions(tmp_path) == [d]                                     # the kept row stands, nothing re-recorded


def test_a_stale_refusal_records_the_margin_and_every_cost_input_read_before_it(tmp_path, monkeypatch):
    """Quant R1: ĝ is computed before the cost reads; a refusal on a missing slip row keeps ĝ, the night share and the
    candidate's side, stop and hold, and leaves what was never read empty."""
    _v4(tmp_path, KEEP)
    _sql("DELETE FROM sr_v4_live_slip WHERE session_leg LIKE '%:per_leg'")(tmp_path)
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch, u=0.0)
    assert not _sent(eng) and not calls
    [d] = _decisions(tmp_path)
    assert d["outcome"] == "stale" and d["reason"] == "no_slip" and d["keep"] == 0 and d["propensity"] == 0.0
    assert d["ghat"] == pytest.approx(math.log(KEEP / (1 - KEEP))) and d["night_share"] == pytest.approx(0.5)
    assert (d["side"], d["stop_dist"], d["max_hold_s"]) == (1, 5.0, 4 * 900.0)
    assert d["slip_per_leg"] is None and d["dtb3_pct"] is None and d["spread_dec"] is None and d["cost_x"] is None


def test_a_negative_cost_stale_row_carries_ghat_and_cost_so_the_harm_watch_reads_v0s_decision(tmp_path, monkeypatch):
    from goldbot.research import sr_v4_harm as H
    _v4(tmp_path, REJECT)
    monkeypatch.setattr(sr_v4, "live_cost_x", lambda *a, **k: np.array([-5.0]))
    _bound_run(tmp_path, monkeypatch, u=0.0)
    [d] = _decisions(tmp_path)
    assert d["reason"] == "cost_negative" and d["cost_x"] == -5.0 and d["slip_per_leg"] == pytest.approx(0.2)
    assert d["spread_dec"] is not None and d["dtb3_pct"] == pytest.approx(4.3)
    assert H.recorded_keep(d) == (d["ghat"] - d["cost_x"] > 0, False)


@pytest.mark.parametrize("cost", [math.nan, math.inf])
def test_a_non_finite_cost_stale_row_still_carries_the_finite_margin(tmp_path, monkeypatch, cost):
    from goldbot.research import sr_v4_harm as H
    _v4(tmp_path, KEEP)
    monkeypatch.setattr(sr_v4, "live_cost_x", lambda *a, **k: np.array([cost]))
    _bound_run(tmp_path, monkeypatch, u=0.0)
    [d] = _decisions(tmp_path)
    assert d["reason"] == "non_finite" and d["ghat"] == pytest.approx(math.log(KEEP / (1 - KEEP)))
    assert d["cost_x"] is None and H.recorded_keep(d) == (None, False)    # no finite cost: never imputed


def test_a_suspended_pair_refuses_with_v0s_margin_and_cost_recorded(tmp_path, monkeypatch):
    """K2: "v0 keeps scoring for the record" while the gate is suspended."""
    v = _v4(tmp_path, KEEP)
    V.suspend(_db(tmp_path), account="icm-probe", arm=BOUND, model_version=v, reason="h_v0", trigger="M >= 25")
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch, u=0.0)
    assert not _sent(eng) and not calls
    [d] = _decisions(tmp_path)
    assert d["reason"] == "suspended" and d["propensity"] == 0.0 and d["explore_u"] is None
    assert d["ghat"] > d["cost_x"] > 0                                     # v0 would have kept it: recorded, not sent


def test_every_refusal_of_a_suspended_pair_says_suspended(tmp_path, monkeypatch):
    v = _v4(tmp_path, KEEP)
    V.suspend(_db(tmp_path), account="icm-probe", arm=BOUND, model_version=v, reason="h_v0", trigger="M >= 25")
    _sql("DELETE FROM sr_v4_dtb3")(tmp_path)
    _bound_run(tmp_path, monkeypatch, u=0.0)
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:stale:suspended"


def test_the_gates_hold_is_sr_v4_live_engine_hold_s(tmp_path, monkeypatch):
    """Quant N3: max_hold_s through the rows build's own rule (`sr_v4_live.engine_hold_s`), not a second formula."""
    from goldbot.research import sr_v4_live
    seen: list[Any] = []

    def hold(max_bars: Any, tf: str) -> Any:
        seen.append((list(max_bars), tf))
        return np.array([1234.0])
    monkeypatch.setattr(sr_v4_live, "engine_hold_s", hold)
    _v4(tmp_path, KEEP)
    _bound_run(tmp_path, monkeypatch)
    [d] = _decisions(tmp_path)
    assert seen == [([3], "15m")] and d["max_hold_s"] == 1234.0


def test_the_suspension_table_refuses_updates_and_deletes(tmp_path):
    """Trading-safety L3: a suspension is cleared only by config (the pair out of SR_V4_GATED) and a restart."""
    db = _db(tmp_path)
    V.suspend(db, account="icm-probe", arm=BOUND, model_version="m", reason="h_v0", trigger="t")
    for stmt in ("UPDATE sr_v4_gate_suspended SET arm = 'x'", "DELETE FROM sr_v4_gate_suspended"):
        with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
            conn.execute(stmt)
    with db.connection() as conn:
        assert V.suspended(conn, "icm-probe", BOUND)


def test_a_decision_row_a_newer_release_wrote_with_an_extra_field_still_reads(tmp_path, monkeypatch):
    """ADR 0010: a candidate decided by a newer release (an extra column, an extra field) keeps its decision."""
    from goldbot.base import load_record
    _v4(tmp_path, KEEP)
    _bound_run(tmp_path, monkeypatch)
    [d] = _decisions(tmp_path)
    with _db(tmp_path).write() as conn:
        conn.execute("ALTER TABLE sr_v4_gate_decisions ADD COLUMN future_field TEXT")
    with _db(tmp_path).connection() as conn:
        got = V.recorded(conn, d["candidate_id"])
    assert got is not None and got.outcome == "kept" and got.keep
    newer = load_record(V.Decision, got.model_dump() | {"future_field": "x"}, source="test")
    assert newer == got


# ---------------------------------------------------------------------------------------------- cap_refused
def test_a_kept_candidate_a_later_cap_refuses_is_logged_cap_refused_with_its_propensity(tmp_path, monkeypatch):
    _v4(tmp_path, KEEP)
    monkeypatch.setattr(exploration, "crosses_friday", lambda *a, **k: True)
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch)
    assert not _sent(eng) and not calls
    [row] = _actions(eng, "exploration_refused:")
    assert row["action"] == "exploration_refused:weekend_hold" and row["cap_refused"] is True
    [d] = _decisions(tmp_path)
    assert d["outcome"] == "kept" and d["cap_refused"] == "weekend_hold" and d["propensity"] == 1.0


def test_a_rejected_candidate_is_never_marked_cap_refused(tmp_path, monkeypatch):
    _v4(tmp_path, REJECT)
    _bound_run(tmp_path, monkeypatch, u=0.5)
    [d] = _decisions(tmp_path)
    assert d["outcome"] == "rejected" and d["cap_refused"] is None


# ---------------------------------------------------------------------------------------------- keep-rate ceiling
def _past(tmp_path: Path, v: str, keeps: list[bool]) -> None:
    db = _db(tmp_path)
    for i, k in enumerate(keeps):
        V.record(db, V.Decision(candidate_id=f"past-{i:03d}", account="icm-probe", arm=BOUND, model_version=v,
                                decision_ns=int((CLOSE - pd.Timedelta(days=30) + pd.Timedelta(hours=i)).value),
                                outcome="kept" if k else "rejected", keep=k, propensity=1.0 if k else 0.1))


def test_the_ceiling_breaker_never_trips_before_50_decisions(tmp_path):
    v = "m"
    _past(tmp_path, v, [True] * 49)
    assert not V.keep_rate_breaker(_db(tmp_path), account="icm-probe", arm=BOUND, model_version=v,
                                   keep_share_2017_v0=0.0)
    with _db(tmp_path).connection() as conn:
        assert not V.suspended(conn, "icm-probe", BOUND)


@pytest.mark.parametrize("kept,keep17,trips", [(5, 0.0, False), (6, 0.0, True), (10, 0.02, False), (11, 0.02, True)])
def test_the_ceiling_breaker_trips_above_max_of_ten_times_the_2017_keep_share_and_ten_percent(tmp_path, kept, keep17,
                                                                                              trips):
    v = "m"
    _past(tmp_path, v, [True] * kept + [False] * (50 - kept))
    assert V.keep_rate_breaker(_db(tmp_path), account="icm-probe", arm=BOUND, model_version=v,
                               keep_share_2017_v0=keep17) is trips
    with _db(tmp_path).connection() as conn:
        assert V.suspended(conn, "icm-probe", BOUND) is trips


def test_a_tripped_ceiling_suspends_the_gate_from_the_next_decision(tmp_path, monkeypatch):
    v = _v4(tmp_path, KEEP)
    _past(tmp_path, v, [True] * 49)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch)
    assert len(_sent(eng)) == 1                                            # the 50th decision stands, then trips
    with _db(tmp_path).connection() as conn:
        assert V.suspended(conn, "icm-probe", BOUND)
        [(reason, trigger)] = conn.execute("SELECT reason, trigger FROM sr_v4_gate_suspended").fetchall()
    assert reason == "keep_rate_ceiling" and trigger.startswith("K5")
    s = Pending(arm_id=BOUND, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=4)
    ex = _ex(eng)
    got = shadow_scoring.gate(eng, ex, ex.arms[BOUND], s, "next")
    assert got is not None and got.stale == "suspended"


def test_the_bound_accounts_are_the_cost_lanes_gated_accounts():
    """The cost lane writes slip rows and judges cost_feed_stale for settings research.self_retrain_v4.gated_accounts;
    the gate binds SR_V4_GATED in code. They name the same accounts (skips until both are on one branch)."""
    from goldbot.config import load_settings
    got = load_settings().research.self_retrain_v4.gated_accounts
    assert got and {a for a, _ in shadow_scoring.SR_V4_GATED} == set(got)


@pytest.mark.parametrize("accounts", [("icm-probe", "icm-demo"), (), ("icm-demo",)])
def test_settings_refuse_gated_accounts_other_than_the_bound_pairs_accounts_at_load(accounts):
    """Code review L3: research.self_retrain_v4.gated_accounts == {account for account, _ in SR_V4_GATED}, checked at
    load (the cost writer and cost_feed_stale would otherwise cover other brokers than the gate binds)."""
    from goldbot.config import SelfRetrainV4Settings
    assert SelfRetrainV4Settings().gated_accounts == ("icm-probe",)
    with pytest.raises(ValueError, match="SR_V4_GATED"):
        SelfRetrainV4Settings(gated_accounts=accounts)


def test_served_counts_count_the_bound_arms_sr_v4_filter_and_never_its_sr_v2_one(tmp_path):
    """Health's served count (ops/checks/self_retrain.served_by_broker): on the bound arm only sr-v4 reaches a
    decision; an sr-v2 filter of an arm only a bound pair can enter serves nothing.

    Since the 2026-12-07 research-director ruling (RBR15-WAIVER-HARM-WATCH: STOP) RBR15 is replay_only on every
    account, so the shipped config binds no sending arm and serves nothing at icm (the cost the ruling accepted); the
    counting rule is read on the pair as it stood while RBR15 sent."""
    from goldbot.ops.accounts import load_accounts
    accounts = list(load_accounts().values())
    eligible = shadow_scoring.gate_eligible_arms(accounts)
    shipped = shadow_scoring.gate_eligible_arms(accounts, sr_v4_bound=True)
    assert not shipped.get("icm") and BOUND not in eligible["icm"]
    bound = {**shipped, "icm": frozenset({BOUND})}
    _store(tmp_path, BOUND, _model(0.5, tau=0.5), status="shadow")
    _store(tmp_path, "Z3D", _model(0.5, tau=sr_v4.SERVE_TAU), spec="sr-v4")     # a Phase A arm: scored, never served
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        assert sr.served_counts(conn, eligible=eligible, specs=shadow_scoring.GATE_SPECS, bound=bound)["icm"] == 0
    _store(tmp_path, BOUND, _model(0.5, tau=sr_v4.SERVE_TAU), spec="sr-v4")
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        assert sr.served_counts(conn, eligible=eligible, specs=shadow_scoring.GATE_SPECS, bound=bound)["icm"] == 1


def test_a_replay_only_bound_arm_records_and_never_reaches_the_sr_v4_gate_or_the_riskgate(tmp_path, monkeypatch):
    """RBR15 replay_only (2026-12-07 ruling): the bound pair's candidates are recorded blocked `replay_only` and
    refused before the gate, so sr-v4 writes no decision and the RiskGate is never asked; nothing crashes."""
    arm = _arm(BOUND)
    arm = arm.model_copy(update={"spec": arm.spec.model_copy(update={"control_mode": "replay_only"})})
    _v4(tmp_path, KEEP)
    eng, _pb, calls = _bound_run(tmp_path, monkeypatch, arms=[arm])
    assert _sent(eng) == [] and calls == [] and _decisions(tmp_path) == []
    assert _actions(eng, "exploration_refused:replay_only")


# ---------------------------------------------------------------------------------------------- watch and health
def test_watch_served_never_reads_sr_v4(tmp_path):
    v = _store(tmp_path, BOUND, _model(0.5, tau=sr_v4.SERVE_TAU), spec="sr-v4")
    out = sr.watch_served(exploration.ledger_db(str(tmp_path)), specs=shadow_scoring.GATE_SPECS)
    assert v not in out
    src = (ROOT / "goldbot" / "research" / "self_retrain.py").read_text()
    assert 'if spec == "sr-v4":\n            # rev 7 (9)' in src


def _gating(tmp_path: Path) -> dict[str, pd.Timestamp]:
    from goldbot.ops.checks import learning
    con = sqlite3.connect(tmp_path / "aux.db")
    try:
        return learning.gating_sr_models(con)
    finally:
        con.close()


def test_the_bound_sr_v4_filter_is_covered_by_its_guard_and_uncovered_without_it(tmp_path, monkeypatch):
    from goldbot.ops import learning_contract
    from goldbot.ops.checks import learning
    # the focus ruling 2026-12-15 closed sr-v2 and sr-v4 (nothing gates); this pins the guard machinery with them open
    monkeypatch.setattr(learning_contract, "CLOSED_SPECS", {k: v for k, v in learning_contract.CLOSED_SPECS.items()
                                                            if k not in ("sr-v2", "sr-v4")})
    v2 = _store(tmp_path, "a", _model(0.5, tau=0.5), status="shadow")
    v4 = _store(tmp_path, BOUND, _model(0.5, tau=sr_v4.SERVE_TAU), spec="sr-v4")
    other = _store(tmp_path, "Z3D", _model(0.5, tau=sr_v4.SERVE_TAU), spec="sr-v4")
    without = _gating(tmp_path)
    assert set(without) == {v2, v4}                                       # a Phase A arm's v0 never gates
    now = max(without[v4], learning.GATE_FROM) + pd.Timedelta(hours=72)
    rep = learning.WatcherReport(name="model_watch", subjects=frozenset({v2}), ts=now - pd.Timedelta(hours=8))
    assert learning.judge_watcher(rep, must_cover=without, now=now, grace=learning.GATE_FROM).status == "fail"
    V.ensure_schema(exploration.ledger_db(str(tmp_path)))
    with_guard = _gating(tmp_path)
    assert set(with_guard) == {v2} and other not in with_guard
    assert learning.judge_watcher(rep, must_cover=with_guard, now=now, grace=learning.GATE_FROM).status == "ok"


# ---------------------------------------------------------------------------------------------- the offline scorer
def _weighted_v4(tmp_path: Path) -> str:
    """An sr-v4 v0 with non-zero weights (ĝ depends on the vector), every input present."""
    rng = np.random.default_rng(20261201)
    coef = tuple(float(x) for x in rng.normal(scale=0.05, size=len(sr.INPUTS)))
    v = _store(tmp_path, BOUND, _model(0.5, tau=sr_v4.SERVE_TAU, coef=coef), spec="sr-v4")
    _inputs(tmp_path, v)
    return v


def _stored_vector(snap: Any) -> str:
    """The vector as exploration storage keeps it (non-finite -> null, exploration_data.record_candidate)."""
    return json.dumps({k: (None if v is None or not math.isfinite(float(v)) else float(v))
                       for k, v in snap.features.items()})


def _offline_rec(tmp_path: Path, eng: Any) -> tuple[dict[str, Any], Any]:
    [obs] = _obs(tmp_path)
    built, snap = _scorer(eng).cached("15m", int(obs["decision_ns"]))
    assert built and snap is not None
    return ({"candidate_id": obs["candidate_id"], "decision_ns": obs["decision_ns"], "features": _stored_vector(snap),
             "feature_version": snap.feature_version, "side": obs["side"], "stop_dist": obs["stop_dist"],
             "max_hold_s": obs["max_hold_s"], "ghat": None, "cost_x": None, "outcome": None, "keep": None}, snap)


def _offline(tmp_path: Path, v: str, minutes: Any) -> Any:
    from goldbot.research import sr_v4_harm as H
    return H.OfflineScorer.for_v0(_db(tmp_path), model_version=v, broker="icm", minutes=lambda: minutes)


def test_the_offline_scorer_reproduces_the_gates_margin_and_cost_from_the_stored_vector(tmp_path, monkeypatch):
    """Code review M2: ĝ from the decision-time vector equals the gate's to 1e-12 (the trainer parity is
    test_the_served_margin_equals_the_trainers_offset_prediction_on_stored_vectors), and the recomputed cost from the
    inputs available at the decision equals the gate's recorded cost(x)."""
    v = _weighted_v4(tmp_path)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch)
    [d] = _decisions(tmp_path)
    rec, _snap = _offline_rec(tmp_path, eng)
    scorer = _offline(tmp_path, v, eng.bars_1m)
    assert abs(scorer.ghat(rec) - d["ghat"]) <= 1e-12
    assert scorer.cost(rec) == d["cost_x"]
    assert scorer(rec) == (bool(d["keep"]), True, None)


def test_the_offline_cost_reads_only_inputs_available_at_the_decision(tmp_path, monkeypatch):
    """No lookahead: a slip row computed, a DTB3 value published or fetched, serving params written or a minute
    visible after the decision is never read (no cost: counted, not imputed); a later minute changes nothing."""
    from goldbot.research import sr_v4_harm as H
    v = _weighted_v4(tmp_path)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch)
    rec, _snap = _offline_rec(tmp_path, eng)
    bars = eng.bars_1m
    base = _offline(tmp_path, v, bars).cost(rec)
    assert base is not None and base > 0
    after = int(CLOSE.value) + 1
    spike = bars.tail(1).assign(visible_at=CLOSE + pd.Timedelta(minutes=1), ask_close=bars["ask_close"].iloc[-1] + 9)
    assert _offline(tmp_path, v, pd.concat([bars[bars["visible_at"] <= CLOSE], spike])).cost(rec) == base
    assert _offline(tmp_path, v, bars[bars["visible_at"] > CLOSE]).cost(rec) is None
    for stmt in (f"UPDATE sr_v4_live_slip SET computed_utc = {after}", f"UPDATE sr_v4_dtb3 SET available_utc = {after}",
                 f"UPDATE sr_v4_dtb3 SET fetched_utc = {after}", f"UPDATE sr_v4_serving_params SET written_ns = {after}"):
        sub = tmp_path / str(abs(hash(stmt)))
        _weighted_v4(sub)
        _sql(stmt)(sub)
        scorer = _offline(sub, v, bars)
        assert scorer.cost(rec) is None, stmt
        assert scorer(rec) == (None, False, "cost") and scorer.counts["no_cost"] == 1
    assert H.OfflineScorer.cost(_offline(tmp_path, v, bars), rec | {"cost_x": 0.25}) == 0.25    # recorded wins


def test_the_offline_scorer_counts_no_vector_for_a_missing_or_foreign_vector(tmp_path, monkeypatch):
    v = _weighted_v4(tmp_path)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch)
    rec, _snap = _offline_rec(tmp_path, eng)
    scorer = _offline(tmp_path, v, eng.bars_1m)
    assert scorer(rec | {"features": None}) == (None, False, "vector")
    assert scorer(rec | {"feature_version": "other"}) == (None, False, "vector")
    assert scorer.counts == {"scored": 0, "no_vector": 2, "no_cost": 0}


@pytest.mark.parametrize(("pit", "engine_score", "stepped"),
                         [("written", True, True), ("nominal", True, True), ("nominal", False, False)],
                         ids=["written-snapshot", "nominal-snapshot-engine-score", "nominal-snapshot-no-score"])
def test_the_harm_watch_scores_a_candidate_dropped_before_the_gate_from_its_snapshot(tmp_path, monkeypatch, pit,
                                                                                     engine_score, stepped):
    """A bound candidate with no decision row (dropped before the gate) is scored offline from its point-in-time
    nightly snapshot (pit 'written'), flagged recomputed, and enters the watch; a 'nominal' snapshot (minutes whose
    write time is unknown) is never read. Without a written snapshot the engine's own decision-time v0 score is the
    third source (prereg rev 9 implementation note 2, quant F2 12-01): v0's decision on it equals the gate's. With
    none of the three: no vector, counted."""
    from goldbot.research import sr_v4_harm as H
    v = _weighted_v4(tmp_path)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch)
    rec, snap = _offline_rec(tmp_path, eng)
    [gate] = _decisions(tmp_path)
    db = _db(tmp_path)
    cid = rec["candidate_id"]
    with db.write() as conn:
        [(score,)] = conn.execute("SELECT score FROM exploration_model_scores WHERE candidate_id = ? AND "
                                  "model_version = ?", (cid, v)).fetchall()
        assert abs(sr_v4.gross_from_score(score) - gate["ghat"]) <= 1e-9     # the engine's score is the gate's ĝ
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND (name LIKE 'sr_v4_%' "
                                    "OR name LIKE 'exploration_model_scores_%')").fetchall():
            conn.execute(f"DROP TRIGGER {name}")
        if not engine_score:
            conn.execute("DELETE FROM exploration_model_scores")
        conn.execute("DELETE FROM sr_v4_gate_decisions")                         # as if dropped before the gate
        conn.execute("UPDATE self_retrain_models SET activation_ns = ? WHERE model_version = ?",
                     (int(CLOSE.value) - 1, v))
        conn.execute("INSERT INTO exploration_replay (candidate_id, replay_version, label_exit_ns, sim_r, mid_r, "
                     "barrier, entry_price, exit_price, entry_charge_usd, exit_charge_usd, cost_model_version, "
                     "cost_effective_ns, labelled_ns) VALUES (?, 'r2', ?, 1.5, 1.5, 'time', 1, 1, 0, 0, 'c', 0, 0)",
                     (cid, int(CLOSE.value)))
        conn.execute("INSERT INTO exploration_feature_vectors VALUES (?, ?, ?, ?, 0)",
                     ("f" * 64, snap.feature_version, len(snap.features), rec["features"]))
        conn.execute("INSERT INTO exploration_feature_snapshots (candidate_id, status, vector_sha256, decision_ns, "
                     "bars_as_of_ns, pit, recorded_ns) VALUES (?, 'ok', ?, ?, ?, ?, 0)",
                     (cid, "f" * 64, rec["decision_ns"], rec["decision_ns"], pit))
    out = H.run(db, today="2027-12-31", offline=_offline(tmp_path, v, eng.bars_1m))
    if stepped:
        assert out["t"] == 1 and out["n_recomputed"] == 1 and out["n_no_vector"] == 0
        assert out["offline"] == {"scored": 1, "no_vector": 0, "no_cost": 0}
        with db.connection() as conn:
            assert conn.execute("SELECT d_sum FROM sr_v4_harm_days").fetchone()[0] == H.d_value(bool(gate["keep"]), 1.5)
    else:
        assert out["t"] == 0 and out["n_no_vector"] == 1 and out["offline"]["no_vector"] == 1


# ---------------------------------------------------------------------------------------------- round 2 review
def _q(ts: list[str], visible: list[str], ask: list[float], bid: list[float], **cols: Any) -> pd.DataFrame:
    t = lambda xs: pd.to_datetime(xs, utc=True, format="ISO8601")  # noqa: E731
    return pd.DataFrame({"ts_utc": t(ts), "visible_at": t(visible), "ask_close": ask, "bid_close": bid, **cols})


def test_the_decision_quote_is_the_latest_minute_not_an_older_minute_back_filled_just_before_the_decision():
    """Code review round 2 M2 (~/tmp/srv4rr/exp_quote.py): an 08:00 minute back-filled at 10:01:30 was the quote of a
    10:01:45 decision at age 15 s. The quote is the latest minute visible by the decision; its age runs from the
    minute's close."""
    bars = _q(["2026-12-01 10:00", "2026-12-01 08:00"], ["2026-12-01 10:01", "2026-12-01 10:01:30"],
              [2650.40, 2600.10], [2650.00, 2600.00])
    q = V.decision_quote(bars, pd.Timestamp("2026-12-01 10:01:45", tz="UTC"))
    assert q.spread_usd == pytest.approx(0.40) and q.mid == pytest.approx(2650.20) and q.age_s == 45.0


def test_the_decision_quote_takes_the_first_feeds_version_of_a_minute_over_a_later_reference_version():
    """One version per minute, the lowest feed rank visible by the decision (account_bars.as_of_minutes)."""
    bars = _q(["2026-12-01 10:00", "2026-12-01 10:00"], ["2026-12-01 10:01", "2026-12-01 10:01:20"],
              [2650.40, 2650.10], [2650.00, 2650.00], rank=[0, 3])
    q = V.decision_quote(bars, pd.Timestamp("2026-12-01 10:01:45", tz="UTC"))
    assert q.spread_usd == pytest.approx(0.40) and q.age_s == 45.0


@pytest.mark.parametrize("ts, visible", [
    ("2026-12-01 12:00", "2026-12-01 10:01:30"),        # unconverted broker-time stamp, 2 h in the future
    ("2026-12-01 10:01", "2026-12-01 10:01:15"),        # the forming minute, visible before its close
])
def test_a_quote_whose_minute_closes_after_the_decision_is_refused_never_priced(ts, visible):
    """Trading-safety r2 F1 / code review r2 L2: a negative age always means a broken row; it refuses quote_time."""
    bars = _q(["2026-12-01 10:00", ts], ["2026-12-01 10:01", visible], [2650.40, 2700.40], [2650.00, 2700.00])
    with pytest.raises(V.InputStale) as e:
        V.decision_quote(bars, pd.Timestamp("2026-12-01 10:01:45", tz="UTC"))
    assert e.value.why == "quote_time"


def test_a_minute_with_no_timestamp_is_never_the_quote():
    """Trading-safety r2 F2: a NaT minute stamp is dropped from the cut, so it can never give a NaN age that passes."""
    bars = _q(["2026-12-01 10:00", "2026-12-01 10:00"], ["2026-12-01 10:01", "2026-12-01 10:01:30"],
              [2650.40, 2700.40], [2650.00, 2700.00])
    bars.loc[1, "ts_utc"] = pd.NaT
    q = V.decision_quote(bars, pd.Timestamp("2026-12-01 10:01:45", tz="UTC"))
    assert q.mid == pytest.approx(2650.20) and q.age_s == 45.0


def test_a_future_stamped_minute_refuses_the_gate_with_no_draw_and_no_riskgate_call(tmp_path, monkeypatch):
    """Through v4_gate: a minute stamped 3 h ahead but visible before the decision refuses stale:quote_time."""
    _v4(tmp_path, KEEP)
    eng, pb = _engine(tmp_path, [_arm(BOUND)])
    tick = _at(eng, pb, CLOSE)
    _phase_b(monkeypatch, eng, u=0.0)
    bars = eng.bars_1m

    def _future() -> None:
        bad = bars.tail(1).copy()
        bad["ts_utc"] = bad["ts_utc"] + pd.Timedelta(hours=3)
        bad["visible_at"] = CLOSE - pd.Timedelta(seconds=30)
        setattr(eng, "bars_1m", pd.concat([bars, bad], ignore_index=True))
    _gated_pass_with(eng, tick, _future)
    assert not _sent(eng)
    [obs] = _obs(tmp_path)
    assert obs["blocked_reason"] == "model_gate:stale:quote_time" and obs["taken"] == 0 and obs["mu"] == 0.0
    assert not _actions(eng, "exploration_model_sample")


def _ranked(bars: pd.DataFrame, *, rank: int, written: bool, extra_spread: float) -> pd.DataFrame:
    """bars as minute_versions returns them (rank 0, written), plus another feed's version of the last minute."""
    own = bars.assign(rank=0, written=True)
    other = bars.tail(1).assign(rank=rank, written=written, ask_close=bars["ask_close"].iloc[-1] + extra_spread)
    return pd.concat([own, other], ignore_index=True)


def test_the_offline_cost_reads_the_engines_feed_version_of_a_minute_and_equals_the_gates(tmp_path, monkeypatch):
    """Quant r2 F4: rank 0 and rank 3 versions of the same minute with different spreads: the offline cost prices
    rank 0 (the engine's precedence) and equals the gate's recorded cost(x)."""
    v = _weighted_v4(tmp_path)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch)
    [d] = _decisions(tmp_path)
    rec, _snap = _offline_rec(tmp_path, eng)
    assert _offline(tmp_path, v, _ranked(eng.bars_1m, rank=3, written=True, extra_spread=5.0)).cost(rec) == d["cost_x"]


def test_the_offline_cost_is_refused_when_the_minute_it_would_price_is_an_unwritten_other_feeds_version(tmp_path,
                                                                                                    monkeypatch):
    """Quant r2 F4: a minute only another feed has and with no write time cannot be shown visible by the decision:
    no cost (counted, never imputed). Written, it prices."""
    v = _weighted_v4(tmp_path)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch)
    rec, _snap = _offline_rec(tmp_path, eng)
    bars = eng.bars_1m
    only_ref = _ranked(bars, rank=3, written=False, extra_spread=0.0)
    only_ref = only_ref.drop(index=len(bars) - 1).reset_index(drop=True)     # the last minute: rank 3 only
    assert _offline(tmp_path, v, only_ref).cost(rec) is None
    assert _offline(tmp_path, v, only_ref.assign(written=True)).cost(rec) is not None


def test_the_offline_cost_ignores_an_older_minute_back_filled_at_the_decision(tmp_path, monkeypatch):
    """Code review round 2 M2: a back-filled older minute visible at the decision itself changes nothing."""
    v = _weighted_v4(tmp_path)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch)
    [d] = _decisions(tmp_path)
    rec, _snap = _offline_rec(tmp_path, eng)
    bars = eng.bars_1m.assign(rank=0, written=True)
    dec = pd.Timestamp(int(rec["decision_ns"]), unit="ns", tz="UTC")
    old = bars.iloc[[-30]].assign(visible_at=dec, ask_close=bars["ask_close"].iloc[-30] + 7)
    assert _offline(tmp_path, v, pd.concat([bars, old], ignore_index=True)).cost(rec) == d["cost_x"]


def test_a_stale_refusal_recorded_before_a_model_was_chosen_counts_stale_and_is_scored_from_its_snapshot(
        tmp_path, monkeypatch):
    """Quant r2 F2: a stale row written before the gate chose a model (no_vector, models_not_loaded, ...) carries a
    NULL model_version; the harm watch's join on v0's version missed it, so n_stale under-counted. It counts stale and
    is scored offline from its pit-'written' snapshot."""
    from goldbot.research import sr_v4_harm as H
    v = _weighted_v4(tmp_path)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch)
    rec, snap = _offline_rec(tmp_path, eng)
    db = _db(tmp_path)
    cid = rec["candidate_id"]
    with db.write() as conn:
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'sr_v4_%'"
                                    ).fetchall():
            conn.execute(f"DROP TRIGGER {name}")
        conn.execute("UPDATE sr_v4_gate_decisions SET outcome = 'stale', reason = 'no_vector', model_version = NULL, "
                     "ghat = NULL, cost_x = NULL, keep = 0")
        conn.execute("UPDATE self_retrain_models SET activation_ns = ? WHERE model_version = ?",
                     (int(CLOSE.value) - 1, v))
        conn.execute("INSERT INTO exploration_replay (candidate_id, replay_version, label_exit_ns, sim_r, mid_r, "
                     "barrier, entry_price, exit_price, entry_charge_usd, exit_charge_usd, cost_model_version, "
                     "cost_effective_ns, labelled_ns) VALUES (?, 'r2', ?, 1.5, 1.5, 'time', 1, 1, 0, 0, 'c', 0, 0)",
                     (cid, int(CLOSE.value)))
        conn.execute("INSERT INTO exploration_feature_vectors VALUES (?, ?, ?, ?, 0)",
                     ("f" * 64, snap.feature_version, len(snap.features), rec["features"]))
        conn.execute("INSERT INTO exploration_feature_snapshots (candidate_id, status, vector_sha256, decision_ns, "
                     "bars_as_of_ns, pit, recorded_ns) VALUES (?, 'ok', ?, ?, ?, 'written', 0)",
                     (cid, "f" * 64, rec["decision_ns"], rec["decision_ns"]))
    out = H.run(db, today="2027-12-31", offline=_offline(tmp_path, v, eng.bars_1m))
    assert (out["t"], out["n_stale"], out["n_recomputed"], out["n_no_vector"]) == (1, 1, 1, 0)


def test_the_offline_scorer_recomputes_a_cost_model_refusals_cost_and_never_reuses_the_recorded_one(tmp_path,
                                                                                                   monkeypatch):
    """Quant r2 F3: a stale:cost_model row's recorded cost(x) is on the gate's priors, not v0's: the scorer recomputes
    it through the priors check (here the priors match: the recomputed cost; a mismatch is no cost)."""
    v = _weighted_v4(tmp_path)
    eng, _pb, _calls = _bound_run(tmp_path, monkeypatch)
    rec, _snap = _offline_rec(tmp_path, eng)
    scorer = _offline(tmp_path, v, eng.bars_1m)
    base = scorer.cost(rec)
    assert base is not None and base != 0.25
    assert scorer.cost(rec | {"cost_x": 0.25, "outcome": "stale", "reason": "cost_model"}) == base
    assert scorer.cost(rec | {"cost_x": 0.25, "outcome": "stale", "reason": "no_slip"}) == 0.25
    monkeypatch.setattr(sr_v4, "cost_priors_sha256", lambda dc: "0" * 64)
    assert scorer.cost(rec | {"cost_x": 0.25, "outcome": "stale", "reason": "cost_model"}) is None
