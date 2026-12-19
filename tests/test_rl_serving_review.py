"""rl-v1 slice A review fixes (R201; trading-safety review of 7833827e: M1, M3, L1-L7; quant review: HIGH 1-3, MEDIUM
4-6, LOW 8-12). Each test names the finding it closes. The engine fixtures are tests/test_rl_serving.py's.
"""
from __future__ import annotations

import ast
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from goldbot.engine import exit_policy, exploration, rl_serve, shadow_scoring
from goldbot.engine.exploration import Arm, ExplorationConfig, Pot
from goldbot.ops import accounts as acc_mod
from goldbot.research import arms
from goldbot.research import rl_posterior as P
from goldbot.research import rl_update as U
from goldbot.research.rl_log import RlDecision, event_key, record_decision
from tests import test_exploration_demo_limits as tl

# config/accounts.yaml before the 2026-12-19 focus de-registration (tests/pre_focus.py): the arms these tests
# read left the live file; the record keeps their mechanisms covered until removal waves W2/W3 delete them
from tests.pre_focus import PRE_FOCUS_ACCOUNTS
from tests.test_candidate_claim import REJECTED, _gate_for
from tests.test_dp_serving_guarantees import _learn, _obs_mu, _refused
from tests.test_exploration_demo_limits import (
    _rules as _rules,  # noqa: F401  (autouse: the test rules, £1 at a stop)
)
from tests.test_exploration_engine import CLOSE, _at
from tests.test_rl_serving import (
    BASE,
    OTHER,
    RL,
    _decisions,
    _engine,
    _post,
    _rl,
    _rl_sent,
    _spy_gate,
)


def _cost() -> Any:
    """The cost(x) read every engine test serves (its own tests replace it); None before CostRead exists."""
    cls = getattr(rl_serve, "CostRead", None)
    return None if cls is None else cls(cost_r=0.05, model_version="sr-v4-test", base_columns=("c1", "c2", "c3"))


@pytest.fixture(autouse=True)
def _registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(arms, "_now", lambda: tl.LOAD_DAY)
    reg = tmp_path / "research_registry.jsonl"
    reg.write_text("".join(json.dumps({"config_hash": arms.learning_k_id(i, arms.arm_hash(tl._spec(i)), tl.PREREG),
                                       "family": arms.LEARNING_FAMILY}) + "\n" for i in (BASE, RL, OTHER, "XRL")))
    monkeypatch.setattr(arms, "REGISTRY_PATH", reg)


@pytest.fixture(autouse=True)
def _no_explore_and_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(P, "explore_u", lambda cid, variant: 0.99)
    cost = _cost()
    monkeypatch.setattr(rl_serve, "live_cost", lambda *a, **k: cost, raising=False)


def _rl_tag(eng: Any) -> list[int]:
    return [p for p, t in eng.open.items() if t.agent_id == exploration.PREFIX + RL]


# ================================================================================ trading-safety M1: R12 rewritten
def _break_rl(eng: Any, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """Every rl-v1 input broken (the breaker tripped, a kill latched, the ledger unread) and every rl_serve entry point
    spied: the record of calls is returned (an exit path must leave it empty)."""
    ex = eng.exploration
    assert ex is not None
    P.latch_kill(ex.db, "icm-probe", "A", "KR2", "test", now=CLOSE)
    with ex.db.write() as conn:
        conn.execute("INSERT INTO rl_breaker_trips (account_id, variant_id, tripped_ns, posterior_sha) VALUES "
                     "('icm-probe', 'A', ?, 'x')", (int(CLOSE.value) + 10**15,))

    def unread(*a: Any, **k: Any) -> Any:
        raise OSError("ledger unread")

    monkeypatch.setattr(rl_serve, "_ledger_rows", unread)
    calls: list[tuple[str, Any]] = []
    for name in ("decide", "_decide", "permitted", "feasibility", "live_cost"):
        real = getattr(rl_serve, name)

        def spy(*a: Any, _n: str = name, _r: Any = real, **k: Any) -> Any:
            calls.append((_n, a))
            return _r(*a, **k)

        monkeypatch.setattr(rl_serve, name, spy)
    return calls


@pytest.mark.parametrize("kind", ["time_barrier", "friday_cut", "kill_switch", "reconcile_stop", "target"])
def test_rl_failure_never_blocks_exits(tmp_path, monkeypatch, kind):
    """R12 (trading-safety M1): with the breaker tripped, the kill latched and the ledger unread, an open RL position
    closes at its time barrier, the Friday cut, the kill-switch flatten and the reconciliation stop, and no exit path
    calls rl_serve (the spy's record stays empty)."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post(), weekend_flat=True)
    tick = _at(eng, pb, CLOSE)
    exploration.on_pass(eng, tick)
    [pid] = _rl_tag(eng)
    calls = _break_rl(eng, monkeypatch)
    tr = eng.open[pid]
    if kind == "time_barrier":
        tr.bars_held = tr.max_bars
        eng._manage_open(pd.DataFrame())
        eng._retry_closes(CLOSE + pd.Timedelta(seconds=5))
    elif kind == "friday_cut":
        entry = tr.open_price
        assert entry is not None
        cut = tick.model_copy(update={"ts_utc": pd.Timestamp("2025-03-07 19:31", tz="UTC"), "bid": entry - 1.0,
                                      "ask": entry - 0.8})
        pb.on_tick(cut)
        assert eng._weekend_rule(cut)
        eng._flush_closed()
    elif kind == "kill_switch":
        eng._kill_switch(everything=False)
        eng._retry_closes(CLOSE + pd.Timedelta(seconds=5))
        eng._flush_closed()
    elif kind == "target":
        tp = tr.tp
        assert tp is not None
        eng._last_reconcile = CLOSE
        eng.on_tick(tick.model_copy(update={"ts_utc": CLOSE + pd.Timedelta(seconds=40), "bid": tp + 1.0,
                                            "ask": tp + 1.2}))
    else:
        sl = tr.sl
        assert sl is not None
        eng._last_reconcile = CLOSE
        eng.on_tick(tick.model_copy(update={"ts_utc": CLOSE + pd.Timedelta(seconds=40), "bid": sl - 1.0,
                                            "ask": sl - 0.8}))
    assert pid not in eng.open, kind
    exploration.exits(eng, CLOSE + pd.Timedelta(minutes=1))
    assert calls == [], calls


# ================================================================================ trading-safety M1: untested branches
def _terms_with(eng: Any, monkeypatch: pytest.MonkeyPatch, **over: float) -> None:
    real = eng._sizing_terms

    def terms(*a: Any, **k: Any) -> dict[str, Any]:
        return {**real(*a, **k), **over}

    monkeypatch.setattr(eng, "_sizing_terms", terms)


def test_rl_min_lot_above_0_01_is_refused_lot_cap_7c_and_logged(tmp_path, monkeypatch):
    """§7c lot (TS M1, exploration.py lot check; L6 on every account): a minimum lot of 0.1 is refused lot_cap_7c,
    and the decision row logs min_lot 0.1 and lot_cap 0.01 (quant HIGH 2)."""
    for broker in ("vantage", "icm"):
        eng, pb = _engine(tmp_path / broker, [_rl()], post=_post(broker=broker))
        assert eng.exploration is not None
        eng.exploration.broker = broker
        _terms_with(eng, monkeypatch, volume_min=0.1, volume_max=0.1)
        exploration.on_pass(eng, _at(eng, pb, CLOSE))
        assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.LOT_CAP], broker
        [row] = _decisions(tmp_path / broker)
        assert row["min_lot"] == pytest.approx(0.1) and row["lot_cap"] == pytest.approx(0.01), broker


def test_rl_decision_row_unwritable_refuses_log_unwritable(tmp_path, monkeypatch):
    eng, pb = _engine(tmp_path, [_rl()], post=_post())

    def broken(*a: Any, **k: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(rl_serve, "record_decision", broken)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.LOG_UNWRITABLE]


def test_rl_kill_latch_write_failure_is_kill_unread(tmp_path, monkeypatch):
    for k in range(33):
        tl._fill(tmp_path, f"old-{k}", RL, pnl=None, sent=CLOSE - pd.Timedelta(days=1, minutes=k))
    eng, pb = _engine(tmp_path, [_rl()], post=_post())

    def broken(*a: Any, **k: Any) -> Any:
        raise OSError("locked")

    monkeypatch.setattr(P, "latch_kill", broken)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.KILL_UNREAD]


def test_rl_breaker_read_failure_fails_closed(tmp_path, monkeypatch):
    eng, pb = _engine(tmp_path, [_rl()], post=_post())

    def broken(*a: Any, **k: Any) -> Any:
        raise OSError("locked")

    monkeypatch.setattr(rl_serve, "breaker_counts", broken)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.BREAKER]


def test_rl_send_writes_its_own_claim_row(tmp_path):
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert len(_rl_sent(eng)) == 1
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        rows = conn.execute("SELECT account_id, base_arm, arm_id FROM candidate_claims").fetchall()
    assert [tuple(r) for r in rows] == [("icm-probe", BASE, RL)]


def test_rl_sends_after_the_base_refuses_with_mu_times_one_minus_the_base_propensity(tmp_path, monkeypatch):
    """Card 7: the base row (its sr-v4 gate rejects, propensity 0.1, no sample) does not send; the RL row then sends
    and its candidate row logs mu_RL x (1 - 0.1) = 0.9 (mu_RL = 1: a deterministic take, no explore)."""
    monkeypatch.setattr(shadow_scoring, "gate", _gate_for(BASE, REJECTED))
    eng, pb = _engine(tmp_path, [_learn(BASE), _rl()], post=_post())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert len(_rl_sent(eng)) == 1, eng.decisions
    assert [m for t, m in _obs_mu(tmp_path, RL) if t == 1] == [pytest.approx(0.9)]


# ================================================================================ trading-safety M1: replaced tests
def test_size_scale_clamps_and_demo_only_rl(tmp_path, monkeypatch):
    """R3 through the RL path: an explore draw at f 0.25 sends an Intent with size_scale 0.25 (never the multiplier),
    its realised f logged; with the demo facts read true by rl-v1 but the terminal real at the gate's check, the RL
    Intent is refused deep_policy_not_demo and nothing is sent."""
    monkeypatch.setattr(P, "explore_u", lambda cid, variant: 0.01)            # explore, f = REPLAY_SIZES[0] = 0.25
    eng, pb = _engine(tmp_path, [_rl()], post=_post(take=False))
    gated = _spy_gate(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [intent] = [i for i in gated if i.arm_id == RL]
    assert intent.size_scale == 0.25 and intent.deep_policy and intent.multiplier == 1.0
    [size] = [d for d in eng.decisions if d.get("action") == "exploration_rl_size"]
    assert size["size_scale"] == 0.25 and size["lots"] == pytest.approx(0.01)
    eng2, pb2 = _engine(tmp_path / "real", [_rl()], post=_post(take=False))
    from goldbot.engine import arm_registry
    monkeypatch.setattr(arm_registry, "demo_now", lambda e: True)
    monkeypatch.setattr(exploration.cost_probe, "_terminal_trade_mode", lambda e: "real")
    gated2 = _spy_gate(eng2)
    exploration.on_pass(eng2, _at(eng2, pb2, CLOSE))
    assert [i.size_scale for i in gated2 if i.arm_id == RL] == [0.25]
    assert not _rl_sent(eng2) and not _rl_tag(eng2)
    assert any("deep_policy_not_demo" in r for r in _refused(eng2, RL)), _refused(eng2, RL)


def test_rl_targets_job_runs_the_target_writer_on_the_aux_db(tmp_path, monkeypatch):
    """The scheduler job calls ops.rl_targets.run on the account aux.db with the job clock; no aux.db, nothing."""
    from goldbot.ops import jobs, rl_targets
    seen: list[Any] = []

    def run(db: Any, now: pd.Timestamp, *, accounts: Any) -> dict[str, int]:
        seen.append((now, accounts))
        return {"ok": 1}

    monkeypatch.setattr(rl_targets, "run", run)
    ctx: Any = type("Ctx", (), {"state_dir": tmp_path, "clock": staticmethod(lambda: CLOSE), "accounts": ["a"]})()
    assert jobs.rl_targets(ctx, CLOSE) == {}
    exploration.ledger_db(str(tmp_path))                     # the aux.db exists now
    assert jobs.rl_targets(ctx, CLOSE) == {"ok": 1} and seen == [(CLOSE, ["a"])]


def test_kr1_power_on_constant_loss():
    """Quant C1 (9(c) reverted): the predictable mean is clipped to [-1, 0], so a constant -1 R trips KR1 at trade 63,
    not 62 (the centring that keeps the bet a supermartingale under H0)."""
    assert rl_serve.kr1_trips([-1.0] * 63)
    assert not rl_serve.kr1_trips([-1.0] * 62)


def test_kr1_centre_never_positive():
    """Quant C1: xi_t - mu_{t-1} >= -1 at every step (the condition of the Fan et al. bound the test rests on), and
    mu never above 0, on random sequences with big wins and losses."""
    rng = np.random.default_rng(1201)
    for _ in range(200):
        seq = list(rng.choice([-12.0, -3.0, -1.0, 1.0, 4.0, 15.0], 120))
        for xi, mu_prev, _log_m in rl_serve.kr1_steps(seq):
            assert -1.0 <= mu_prev <= 0.0 and xi - mu_prev >= -1.0 - 1e-12


def test_kr1_false_trip_rate_under_h0_is_at_most_alpha():
    """Seeded Monte Carlo (TS M1): mean-zero trade sequences of 300 trades (+-1 R, a skewed -1/+9 R and a normal
    sd 2 R) trip KR1 at most alpha (0.05) of the time."""
    rng = np.random.default_rng(20261201)
    gens = (lambda: rng.choice([-1.0, 1.0], 300), lambda: rng.choice([-1.0, 9.0], 300, p=[0.9, 0.1]),
            lambda: rng.normal(0.0, 2.0, 300))
    for gen in gens:
        rate = sum(rl_serve.kr1_trips(list(gen())) for _ in range(400)) / 400
        assert rate <= rl_serve.ALPHA, rate


# ================================================================================ trading-safety L1, L2, L5, L6, L7
def test_rl_variant_account_pairing_is_frozen():
    """L1: A serves on icm-probe, B on icm-demo, C on vantage-demo; any other pairing is refused at load."""
    assert acc_mod.RL_VARIANT_ACCOUNT == {"A": "icm-probe", "B": "icm-demo", "C": "vantage-demo"}
    base: dict[str, Any] = dict(broker="icm", server="s", login=None, terminal_path="t", server_tz="UTC",
                                symbol="XAUUSD", magic_base=1, enabled=True, mode="demo", probe_only=True,
                                exploration=acc_mod.Exploration(enabled=True), daily_loss_limit_abs=50.0)
    acc_mod.Account(account_id="icm-probe", **base, rl_policy=acc_mod.RlPolicy(variant="A"))
    with pytest.raises(ValidationError, match="icm-probe"):
        acc_mod.Account(account_id="icm-demo", **base, rl_policy=acc_mod.RlPolicy(variant="A"))


def test_exploration_config_asserts_one_stop_mover(monkeypatch):
    """L2: the exploration block asserts one stop-mover per ticket over its arms, next to `check_families` (pydantic
    re-validates each arm first, so a row with adds never reaches it; the wiring itself is what is pinned)."""
    seen: list[tuple[str, ...]] = []
    real = exit_policy.assert_single_mover

    def spy(arms_: Any) -> None:
        seen.append(tuple(a.arm_id for a in arms_))
        real(arms_)

    monkeypatch.setattr(exit_policy, "assert_single_mover", spy)
    ExplorationConfig(enabled=True, pots={"intraday": Pot(gbp=48, max_open=8)}, arms=(_learn(BASE), _rl()))
    assert seen == [(BASE, RL)]
    with pytest.raises(exit_policy.StopOwnerConflict):
        real([_rl().model_construct(**{**dict(_rl()), "adds": 1})])


def test_rl_any_latched_kill_on_the_account_refuses(tmp_path):
    """L5: a kill latched for another variant on the account refuses RL until an amendment clears it."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    assert eng.exploration is not None
    P.latch_kill(eng.exploration.db, "icm-probe", "B", "KR1", "an earlier variant", now=CLOSE - pd.Timedelta(days=3))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.KILLED]


def test_kr2_counts_removed_rl_arm(tmp_path):
    """L5 / quant LOW 9(b): KR reads every arm with a served rl_decisions row on the account, a removed one too."""
    db = exploration.ledger_db(str(tmp_path))
    at = CLOSE - pd.Timedelta(days=2)
    record_decision(db, RlDecision(
        candidate_id="old-cand", variant_id="A", account_id="icm-probe", broker="icm", arm_id="GONERL",
        base_arm_id="GONE", side=1, decision_close_utc=at, action="take", f_a=1.0, served=True, explore=False,
        p_ts_skip=0.0, p_ts_f025=0.0, p_ts_f050=0.0, p_ts_f100=1.0, epsilon=0.1, explore_u=0.99, posterior_sha="s",
        mu=0.9 + 0.1 / 3, decided_utc=at))
    for k in range(33):
        tl._fill(tmp_path, f"gone-{k}", "GONERL", pnl=None, sent=CLOSE - pd.Timedelta(days=1, minutes=k))
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.KILLED]


def test_kr_swap_spec_passed(tmp_path, monkeypatch):
    """Quant LOW 9(a): the fill label reads the engine's swap spec, never None."""
    tl._fill(tmp_path, "f0", RL, pnl=-1.0, sent=CLOSE - pd.Timedelta(days=1))
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    from goldbot.research import fill_label
    seen: list[Any] = []
    real = fill_label.label_fill_r_v2

    def spy(rec: Any, **k: Any) -> Any:
        seen.append(k.get("swap_spec"))
        return real(rec, **k)

    monkeypatch.setattr(fill_label, "label_fill_r_v2", spy)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert seen and all(s is not None for s in seen)


def test_unrecorded_rl_close_is_charged_at_a_stop_plus_round_trip(tmp_path, monkeypatch):
    """L4: an RL close whose record has not landed counts at -(1 + round trip) in KR, never as nothing."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    ex = eng.exploration
    assert ex is not None
    from goldbot.engine.exploration import LEDGER, ExplorationRecord
    rec = ExplorationRecord(client_order_id="open-1", account_id="icm-probe", arm_id=RL, family="x", tf="15m", side=1,
                            lots=0.01, signal_utc=CLOSE, sent_utc=CLOSE, atr_usd=5.0, stop_usd=5.0, target_usd=10.0,
                            hold_s=3600, position_id=777, fill_price=2400.0, stop_loss=2.0, cost=0.5)
    with ex.db.write() as conn:
        LEDGER.upsert(conn, rec)
    monkeypatch.setattr(exploration, "unrecorded", lambda e: {777: (RL, CLOSE, False)})
    assert rl_serve._closed_nets(eng, [rec]) == [pytest.approx(-1.25)]


def test_rl_growth_arm_is_refused(tmp_path):
    """L6: an RL arm sized by growth is refused (rl_gate:growth), never sent above the minimum lot."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    eng.gate.limits = eng.gate.limits.model_copy(update={"growth_arms": frozenset({RL})})
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.GROWTH]


def test_engine_service_never_loads_rl_reward_and_score_replay_reads_no_fill():
    """L7: a fresh interpreter importing the engine service never loads rl_reward; score_replay and the helpers it
    calls never touch the ledger, a fill label or policy_rewards."""
    import subprocess
    import sys
    root = Path(__file__).resolve().parents[1]
    out = subprocess.run([sys.executable, "-c", "import sys, goldbot.ops.services.engine\n"
                          "print(sorted(k for k in sys.modules if k.endswith('rl_reward')))"],
                         cwd=root, capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1] == "[]"
    from tests.test_entry_refusals import RL_SERVING
    assert "ops/services/engine.py" in RL_SERVING
    tree = ast.parse((root / "goldbot" / "research" / "rl_reward.py").read_text())
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    seen, todo = set(), ["score_replay"]
    while todo:
        name = todo.pop()
        if name in seen or name not in funcs:
            continue
        seen.add(name)
        for n in ast.walk(funcs[name]):
            if isinstance(n, ast.Name) and n.id in funcs:
                todo.append(n.id)
            if isinstance(n, ast.Name):
                assert n.id not in ("_ledger", "label_fill_r_v2", "label_fill_r", "trade_reward"), (name, n.id)
            if isinstance(n, ast.Constant) and isinstance(n.value, str):
                assert "policy_rewards" not in n.value and "exploration_trades" not in n.value, (name, n.value)
    assert "score_replay" in seen and len(seen) > 3


# ================================================================================ trading-safety M3 amended
def _no_base_engine(tmp_path: Path, rl: Arm, base_specs: dict[str, Any], **kw: Any) -> tuple[Any, Any]:
    from goldbot.engine import Engine, EngineConfig
    from goldbot.risk.gate import RiskLimits
    from goldbot.telegram.approvals import ApprovalCenter
    from tests.test_exploration_engine import _Terminal
    arm_list = [rl, tl._control("C" + rl.arm_id, serves=rl.arm_id)]
    cfg = ExplorationConfig(enabled=True, budget_share=0.9, max_open_total=18,
                            pots={"intraday": Pot(gbp=48, max_open=8)}, arms=tuple(arm_list), learning_max_open=6,
                            base_specs=base_specs)
    pb = _Terminal(equity=10_000, adverse_slip_points=0.0)
    limits = RiskLimits(risk_per_trade=0.002, multiplier_bounds=(1.0, 1.0), max_positions=50, probe_only=True,
                        exploration_arms={a.arm_id: 40.0 for a in arm_list}, daily_loss_limit_abs=220.0)
    eng = Engine(EngineConfig(account_id="icm-probe", broker_name="icm", mode="demo", approval_mode="auto",
                              declared_class="raw", state_dir=str(tmp_path), owner_user_id=111, probe_only=True,
                              exploration_config=cfg), pb, [], {}, ApprovalCenter({111}), limits=limits)
    eng.cfg.rl_variant = "A"
    assert eng.exploration is not None
    from tests.test_rl_serving import _Pcs
    eng.exploration.dp_serve = _Pcs()
    P.publish(eng.exploration.db, _post(), preserve_ok=True, parent_sha=None, now=CLOSE - pd.Timedelta(hours=1))
    return eng, pb


def test_rl_row_without_base_is_sole_sender_and_claims(tmp_path):
    """M3 amended: an RL row whose base is not configured on the account loads when its base names a non-control spec
    row with the same rule body; it is the only sender (P(no higher sender) 1), and it claims before sending."""
    base_spec = tl._spec(BASE)
    eng, pb = _no_base_engine(tmp_path, _rl(), {BASE: base_spec})
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert len(_rl_sent(eng)) == 1, eng.decisions
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        assert [tuple(r) for r in conn.execute("SELECT base_arm, arm_id FROM candidate_claims")] == [(BASE, RL)]
    assert [m for t, m in _obs_mu(tmp_path, RL) if t == 1] == [pytest.approx(1.0)]


def test_rl_row_without_base_body_mismatch_refused(tmp_path):
    """M3 amended: refused when the base spec row is missing, a control, or its rule body differs; or another row
    names the same base."""
    rl = _rl()
    pots = {"intraday": Pot(gbp=48, max_open=8)}
    other_body = tl._spec(BASE).model_copy(update={"params": {"stop_usd": 6.0, "target_r": 2.0, "hold_bars": 4}})
    control = tl._spec(BASE, role="control", serves="X")
    for specs, match in (({}, "not configured"), ({BASE: other_body}, "rule body"),
                         ({BASE: control}, "control")):
        with pytest.raises(ValidationError, match=match):
            ExplorationConfig(enabled=True, pots=pots, arms=(rl,), base_specs=specs)
    twin = _rl(arm_id="XRL")
    with pytest.raises(ValidationError):
        ExplorationConfig(enabled=True, pots=pots, arms=(rl, twin), base_specs={BASE: tl._spec(BASE)})


def test_dp_row_without_base_still_refused():
    dp = _learn("L1DP")
    dp = dp.model_copy(update={"spec": dp.spec.model_copy(update={"deep_policy": True, "base_arm": BASE})})
    with pytest.raises(ValidationError, match="not configured"):
        ExplorationConfig(enabled=True, pots={"intraday": Pot(gbp=48, max_open=8)}, arms=(dp,),
                          base_specs={BASE: tl._spec(BASE)})


def test_rbr15rl_is_registered_on_each_variant_account_with_rl_policy_null():
    """prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md section 8: RBR15RL and its replay-only control RBRC15
    are on icm-demo, icm-probe and vantage-demo (each variant's account), with rl_policy null on every account (Phase
    B is its own config PR). icm-demo has no RBR15, so RBR15RL is its sole sender; on icm-probe and vantage-demo the
    base is present (the cohort) and the family is whole."""
    accs = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)
    assert all(a.rl_policy is None for a in accs.values())
    on = ["icm-demo", "icm-probe", "vantage-demo"]
    assert sorted(aid for aid, a in accs.items() if "RBR15RL" in a.exploration.arms) == on
    assert sorted(aid for aid, a in accs.items() if "RBRC15" in a.exploration.arms) == on
    for aid in on:
        cfg = exploration.config_for(accs[aid])
        assert cfg is not None and {"RBR15RL", "RBRC15"} <= {a.arm_id for a in cfg.arms}, aid
    assert "RBR15" not in accs["icm-demo"].exploration.arms
    assert all("RBR15" in accs[a].exploration.arms for a in ("icm-probe", "vantage-demo"))


def test_rbr15rl_is_retired_since_rl_v1_closed_by_dependency_so_it_neither_sends_nor_records_on_any_account():
    """prereg-amendment-2026-12-07-rbr15-control-erratum.md section 3: rl-v1 is closed by dependency (K 0, never
    started); RBR15RL keeps its frozen hash and registrations, is retired in the spec and stays `broker`, so it is
    in no account's `recording` and no order path; RBR15's family has no RL sender left."""
    row = {a.id: a for a in arms.load_arms(arms.REPO_ROOT / "config" / "exploration_arms.yaml")}["RBR15RL"]
    assert (row.retired_day, row.control_mode, arms.arm_hash(row)) == ("2026-12-07", "broker", row.config_hash)
    assert "rl-v1 closed by dependency" in str(row.retired_rule)
    accs = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)
    for aid in ("icm-demo", "icm-probe", "vantage-demo"):
        cfg = exploration.config_for(accs[aid])
        assert cfg is not None
        got = {a.arm_id: a for a in cfg.arms}["RBR15RL"]
        assert got.spec.retired and got.spec.control_mode == "broker", aid


# ======================================================== the vantage learning cohort with rl-v1 variant C (D3 section 6)
def _cohort_family_engine(tmp_path: Path, *, account: str = "vantage-demo", broker: str = "vantage",
                          variant: P.Variant = "C") -> tuple[Any, Any]:
    """vantage-demo as prereg-amendment-2026-12-01-vantage-learning-cohort.md section 6 runs it: the base (a retired
    strategy row, as RBR15) is a cohort member, its RL row serves variant C, and the RL row's dedicated control is
    configured. The cohort's caps are vantage's: GBP 15 per arm, GBP 30 a week, one open, 12 a day, 3 an hour."""
    from goldbot.engine import Engine, EngineConfig
    from goldbot.ops.accounts import LearningCohort
    from goldbot.risk.gate import RiskLimits
    from goldbot.telegram.approvals import ApprovalCenter
    from tests.test_exploration_engine import _Terminal
    from tests.test_rl_serving import _Pcs
    base_spec = tl._spec(BASE).model_copy(update={"role": "strategy", "learning": None, "retired_day": "2025-02-20",
                                                  "retired_rule": "test: retired, a cohort member as RBR15"})
    arm_list = [Arm(spec=base_spec, style="intraday"), _rl(), tl._control("C" + RL, serves=RL)]
    cohort = LearningCohort(prereg="p.md", arms=(BASE,), since="2025-03-01", until="2025-04-15", arm_loss_cap_gbp=15.0,
                            week_loss_cap_gbp=30.0, max_open_per_arm=1, max_per_day=12, max_per_hour=3)
    cfg = ExplorationConfig(enabled=True, budget_share=0.9, max_open_total=18,
                            pots={"intraday": Pot(gbp=48, max_open=8)}, arms=tuple(arm_list), learning_max_open=6,
                            cohort=cohort)
    pb = _Terminal(equity=10_000, adverse_slip_points=0.0)
    limits = RiskLimits(risk_per_trade=0.002, multiplier_bounds=(1.0, 1.0), max_positions=50, probe_only=True,
                        exploration_arms={a.arm_id: 15.0 for a in arm_list}, daily_loss_limit_abs=200.0)
    eng = Engine(EngineConfig(account_id=account, broker_name=broker, mode="demo", approval_mode="auto",
                              declared_class="raw", state_dir=str(tmp_path), owner_user_id=111, probe_only=True,
                              exploration_config=cfg), pb, [], {}, ApprovalCenter({111}), limits=limits)
    eng.cfg.rl_variant = variant
    assert eng.exploration is not None
    eng.exploration.dp_serve = _Pcs()
    P.publish(eng.exploration.db, _post(account=account, broker=broker, variant=variant), preserve_ok=True,
              parent_sha=None, now=CLOSE - pd.Timedelta(hours=1))
    return eng, pb


@pytest.fixture
def _cohort_day(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cohort's clock on the engine's test day (CLOSE is Tue 2025-03-04)."""
    from goldbot.engine import exploration_cohort
    monkeypatch.setattr(exploration_cohort, "_today", lambda eng: pd.Timestamp("2025-03-04", tz="UTC"))


@pytest.mark.usefixtures("_cohort_day")
def test_rbr15rl_on_vantage_with_its_cohort_base_is_a_whole_family(tmp_path):
    """Section 6 (M3 amendment's last clause): with RBR15 in vantage's cohort, RBR15RL is not a sole sender. The base
    decides first and sends (a cohort order); the RL row then decides, its decision row is logged, and it is refused
    `candidate_claimed:<base>` before the RiskGate: one order per candidate. Its candidate row logs mu x P(no higher
    sender sent) = 1 x (1 - 1) = 0."""
    eng, pb = _cohort_family_engine(tmp_path)
    gated = _spy_gate(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert [d["arm"] for d in _family_sent(eng)] == [BASE], eng.decisions
    assert _refused(eng, RL) == ["candidate_claimed:" + BASE]
    assert not any(i.arm_id == RL for i in gated)
    [row] = _decisions(tmp_path)
    assert row["arm_id"] == RL and row["base_arm_id"] == BASE and row["account_id"] == "vantage-demo"
    assert [m for t, m in _obs_mu(tmp_path, RL)] == [pytest.approx(0.0)]


@pytest.mark.usefixtures("_cohort_day")
def test_a_cap_stopped_cohort_base_records_no_send_so_rl_is_not_fail_closed(tmp_path):
    """Section 6 (trading-safety): once RBR15 has lost its GBP 15 cohort cap it stops sending for good and records
    replay-only. Its decision is a recorded no-send, never "missing", so RBR15RL is not refused
    `candidate_higher_undecided:` (fail closed): C decides alone, sends, and logs mu x P(no higher sender sent) = 1."""
    from goldbot.db import Database
    from goldbot.engine.exploration import LEDGER, ExplorationRecord
    sent = CLOSE - pd.Timedelta(days=1)
    rec = ExplorationRecord(client_order_id="old-1", account_id="vantage-demo", arm_id=BASE, family="x", tf="15m",
                            side=1, lots=0.01, signal_utc=sent, sent_utc=sent, atr_usd=5.0, stop_usd=5.0,
                            target_usd=10.0, hold_s=3600, fill_price=2400.0, stop_loss=2.0, cost=0.5,
                            exit_utc=sent + pd.Timedelta(minutes=30), exit_price=2384.0, exit_reason="stop",
                            pnl=-16.0, censored=False, evidence_class="learning_cohort")
    with Database.open(tmp_path, "aux").write() as conn:
        LEDGER.upsert(conn, rec)
    eng, pb = _cohort_family_engine(tmp_path)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert [d["arm"] for d in _family_sent(eng)] == [RL], eng.decisions
    assert not any(r.startswith(exit_policy.UNDECIDED) for r in _refused(eng, RL))
    assert [m for t, m in _obs_mu(tmp_path, RL) if t == 1] == [pytest.approx(1.0)]


def _family_sent(eng: Any) -> list[dict[str, Any]]:
    """The family's sends (its dedicated control's left out)."""
    from tests.test_exploration_engine import _sent
    return [d for d in _sent(eng) if not str(d["arm"]).startswith("C")]


# ================================================================================ quant HIGH 1: cost(x)
def test_rl_cost_is_sr_v4_live_cost_x_and_logged(tmp_path, monkeypatch):
    """Quant HIGH 1: cost(x) is sr_v4.live_cost_x on the sr-v4 gate's inputs (the base's served v0 night_share, the
    live slip, DTB3, the decision quote), and the decision row logs it as cost_r."""
    from goldbot.engine import sr_v4_inputs as V
    from goldbot.research import sr_v4
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    monkeypatch.setattr(rl_serve, "live_cost", rl_serve.__dict__["_live_cost"])     # the real one
    head = shadow_scoring.ServedModel(model_version="v4-L1", arm_id=BASE, status="active", spec_version="sr-v4",
                                      sha256="0" * 64, cutoff_ns=0, activation_ns=0, feature_versions=("f",),
                                      model=type("M", (), {"inputs": ("a", "b")})())
    monkeypatch.setattr(shadow_scoring, "load_models", lambda db, broker: ({BASE: (head,)}, []))
    params = V.ServingParams(model_version="v4-L1", night_share_v0=0.2, live_costs_sha="a" * 64,
                             fit_record_sha256="b" * 64, cost_priors_sha=sr_v4.cost_priors_sha256(sr_v4.DecisionCost()),
                             keep_share_2017_v0=0.5, written_ns=0)
    monkeypatch.setattr(V, "serving_params", lambda conn, mv, ns: params)
    monkeypatch.setattr(V, "live_slip", lambda conn, broker, d: V.SlipRead(broker="icm", session_day="2025-03-04", session="ny", row_ids=(1,), per_leg_usd=0.03))
    monkeypatch.setattr(V, "dtb3", lambda conn, d: V.Dtb3Read(value_date="2025-03-03", rate_pct=4.0))
    monkeypatch.setattr(V, "decision_quote", lambda bars, d: V.Quote(spread_usd=0.2, mid=2400.0, age_s=1.0))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [row] = _decisions(tmp_path)
    from goldbot.research.sr_v4_live import engine_hold_s
    hold = float(engine_hold_s(np.array([3]), "15m")[0])
    want = float(sr_v4.live_cost_x(pd.DataFrame({
        "side": [1.0], "stop_dist": [5.0], "spread_dec_usd": [0.2], "price_dec": [2400.0], "dtb3_pct": [4.0],
        "max_hold_s": [hold], "decision_utc": [CLOSE]}), night_share=0.2, slip_ub95_usd=0.03,
        dc=sr_v4.DecisionCost())[0])
    assert row["cost_r"] == pytest.approx(want) and math.isfinite(want)


def test_rl_missing_cost_input_is_stale(tmp_path, monkeypatch):
    """Quant HIGH 1: no served base v0, or any stale cost input, is rl_gate:stale (never the engine's cost)."""
    from goldbot.engine import sr_v4_inputs as V
    monkeypatch.setattr(rl_serve, "live_cost", rl_serve.__dict__["_live_cost"])
    monkeypatch.setattr(shadow_scoring, "load_models", lambda db, broker: ({}, []))
    eng, pb = _engine(tmp_path / "nomodel", [_rl()], post=_post())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _refused(eng, RL) == [rl_serve.STALE]

    def stale(*a: Any) -> Any:
        raise V.InputStale("no_slip", "x")

    head = shadow_scoring.ServedModel(model_version="v4-L1", arm_id=BASE, status="active", spec_version="sr-v4",
                                      sha256="0" * 64, cutoff_ns=0, activation_ns=0, feature_versions=("f",),
                                      model=object())
    monkeypatch.setattr(shadow_scoring, "load_models", lambda db, broker: ({BASE: (head,)}, []))
    monkeypatch.setattr(V, "serving_params", stale)
    eng, pb = _engine(tmp_path / "stale", [_rl()], post=_post())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _refused(eng, RL) == [rl_serve.STALE]


def test_rl_feature_cap_reads_the_base_served_sr_v4_columns(tmp_path, monkeypatch):
    """Quant LOW 12: the base row's served sr-v4 columns (at most 8) and the 7 rl-v1 inputs, within 40."""
    from goldbot.research import model
    seen: list[list[str]] = []
    monkeypatch.setattr(model, "check_feature_cap", lambda names: seen.append(list(names)))
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert seen and seen[0][-3:] == ["c1", "c2", "c3"] and len(seen[0]) == 7 + 3
    nine = _cost().model_copy(update={"base_columns": tuple(f"c{i}" for i in range(9))})
    monkeypatch.setattr(rl_serve, "live_cost", lambda *a, **k: nine)
    eng, pb = _engine(tmp_path / "nine", [_rl()], post=_post())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _refused(eng, RL) == [rl_serve.STALE]


# ================================================================================ quant HIGH 2: feasibility mask
def test_rl_decision_row_logs_d_cap(tmp_path):
    """Quant HIGH 2 (and TS M2): d_cap (the min-lot stop cap, within the arm's per-trade cap), min_lot and lot_cap are
    logged on the decision row before any send."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [row] = _decisions(tmp_path)
    assert row["d_cap"] is not None and row["d_cap"] > 5.0 and row["min_lot"] == pytest.approx(0.01)
    assert row["lot_cap"] == pytest.approx(0.01)


def test_rl_infeasible_take_masked_in_policy_and_ope(tmp_path, monkeypatch):
    """Quant HIGH 2: a $5 stop above a $2.40 cap masks every take: the served row is a skip (p_TS skip 1, gate
    rl_gate:infeasible) with d_cap logged, never an explore take; the base candidate row's feasibility is logged, so
    the update's shadow row of another variant is masked too; score_replay's mask reads that d_cap (no target)."""
    monkeypatch.setattr(P, "explore_u", lambda cid, variant: 0.01)            # an explore draw would take
    eng, pb = _engine(tmp_path, [_learn(BASE), _rl()], post=_post())
    eng.gate.limits = eng.gate.limits.model_copy(update={"risk_per_trade": 0.0002, "demo_unlimited": True})
    monkeypatch.setattr(shadow_scoring, "gate", _gate_for(BASE, REJECTED))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.STOP_CAP]
    [row] = _decisions(tmp_path)
    assert row["gate"] == rl_serve.INFEASIBLE and row["action"] == "skip" and row["p_ts_skip"] == 1.0
    assert row["d_cap"] == pytest.approx(2.4, abs=0.05)
    from goldbot.research.rl_log import read_feasibility
    feas = read_feasibility(exploration.ledger_db(str(tmp_path)), ["icm-probe"])
    assert feas and all(f.d_cap == pytest.approx(2.4, abs=0.05) for f in feas.values())
    from goldbot.research import rl_reward
    assert rl_reward.feasibility_mask(stop_dist=5.0, d_cap=row["d_cap"], min_lot=row["min_lot"],
                                      lot_cap=row["lot_cap"]) is not None


# ================================================================================ quant MEDIUM 6, LOW 8, 10, 11
def test_rl_gap_zero_only_without_rl_fills(tmp_path):
    """Quant MEDIUM 6 (gap now wired, goldbot/research/rl_gap.py): a closed RL fill of (broker, arm) that carries no
    logged propensity cannot be weighted, so the gap is never read as 0: the decision is stale (tests/test_rl_gap.py
    covers the estimator)."""
    tl._fill(tmp_path, "f0", RL, pnl=1.0, sent=CLOSE - pd.Timedelta(days=1))
    from goldbot.research.exploration_data import record_candidate
    record_candidate(exploration.ledger_db(str(tmp_path)), candidate_id="f0", account_id="icm-probe", broker="icm",
                     arm_id=RL, family="x", style="intraday", tf="15m", side=1,
                     decision_utc=CLOSE - pd.Timedelta(days=1), stop_dist=5.0, target_dist=10.0, max_hold_s=3600,
                     taken=True, mu=1.0)
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    U.mark(exploration.ledger_db(str(tmp_path)), "targets", "icm", _post().as_of_utc)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.STALE]


def test_rl_vantage_ledger_unread_gates_every_draw(tmp_path, monkeypatch):
    """Quant LOW 8: on vantage the 7c ledger read gates a skip draw too (rl_gate:ledger_unread on the row)."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post(take=False, broker="vantage"))
    assert eng.exploration is not None
    eng.exploration.broker = "vantage"

    def unread(*a: Any, **k: Any) -> Any:
        raise OSError("locked")

    monkeypatch.setattr(rl_serve, "_vantage", unread)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _refused(eng, RL) == [rl_serve.LEDGER_UNREAD]
    assert [r["gate"] for r in _decisions(tmp_path)] == [rl_serve.LEDGER_GATE]


def _decision_rows(db: Any, n: int, takes: int, *, start: pd.Timestamp, prefix: str) -> None:
    for k in range(n):
        take = k < takes
        p = (0.0, 0.0, 0.0, 1.0) if take else (1.0, 0.0, 0.0, 0.0)
        at = start + pd.Timedelta(minutes=k)
        record_decision(db, RlDecision(
            candidate_id=f"{prefix}{k}", variant_id="A", account_id="icm-probe", broker="icm", arm_id=RL,
            base_arm_id=BASE, side=1, decision_close_utc=at, action="take" if take else "skip",
            f_a=1.0 if take else 0.0, served=True, explore=False, p_ts_skip=p[0], p_ts_f025=p[1], p_ts_f050=p[2],
            p_ts_f100=p[3], epsilon=0.1, explore_u=0.99, posterior_sha="s",
            mu=(0.9 + 0.1 / 3) if take else 0.9, decided_utc=at))


def test_rl_breaker_resumes_after_a_passing_posterior(tmp_path):
    """Quant LOW 10: after a trip, a posterior that passed the pre-serve check clears it and the window and the day
    count only from its publication, so the old takes never re-trip it."""
    db = exploration.ledger_db(str(tmp_path))
    now = pd.Timestamp("2026-11-30 10:00", tz="UTC")
    P.publish(db, _post(), preserve_ok=True, parent_sha=None, now=now - pd.Timedelta(days=3))
    _decision_rows(db, 200, 61, start=now - pd.Timedelta(days=2), prefix="o")
    assert rl_serve._breaker(db, "icm-probe", "A", now) is True
    later = _post().model_copy(update={"as_of_utc": now})
    P.publish(db, later, preserve_ok=True, parent_sha=None, now=now + pd.Timedelta(hours=1))
    assert rl_serve._breaker(db, "icm-probe", "A", now + pd.Timedelta(hours=2)) is False


def test_rl_engine_bars_pcs_equal_truncated_store_pcs(tmp_path):
    """Quant LOW 11: at a decision inside a forming 1h bar and a forming 1d bar, dp-v1's live views built from the
    engine's bars equal the views built from the full store bars truncated at the decision (the forming bar never
    enters): the PCs are a function of these views, so they are equal too."""
    from goldbot.data.resample import resample_bars, ticks_to_1m
    from goldbot.engine import dp_serve
    from tests.test_exploration_engine import TICKS
    eng, _ = _engine(tmp_path, [_rl()])
    full = ticks_to_1m(TICKS)
    for dec in (pd.Timestamp("2025-03-06 14:37", tz="UTC"), pd.Timestamp("2025-03-07 03:12", tz="UTC")):
        eng.bars_1m = full[full["visible_at"] <= dec].reset_index(drop=True)
        rl_serve.wire(eng, "models", lambda d, *, bars, native_of: None)
        bars = rl_serve.engine_bars(eng)
        live = {tf: bars(RL, tf) for tf in ("15m", "1h", "1d")}
        from goldbot.engine import long_bars
        store = {"15m": resample_bars(full, "15m"), "1h": resample_bars(full, "1h"),
                 "1d": long_bars.daily_from_1m(full)}
        X1, ok1 = dp_serve.live_views(live, "15m", dec)
        X2, ok2 = dp_serve.live_views(store, "15m", dec)
        assert np.array_equal(X1, X2) and np.array_equal(ok1, ok2), dec


def test_wire_builds_one_long_history_per_engine(tmp_path, monkeypatch):
    """L3: the daily history reader is built once in wire and reused by every 1d bars read."""
    from goldbot.engine import long_bars
    built: list[int] = []
    real = long_bars.LongHistory

    class Counting(real):  # type: ignore[misc, valid-type]
        def __init__(self, *a: Any, **k: Any) -> None:
            built.append(1)
            super().__init__(*a, **k)

    monkeypatch.setattr(long_bars, "LongHistory", Counting)
    eng, pb = _engine(tmp_path, [_rl()])
    _at(eng, pb, CLOSE)
    rl_serve.wire(eng, "models", lambda d, *, bars, native_of: bars)
    assert eng.exploration is not None
    bars = eng.exploration.dp_serve
    bars(RL, "1d")
    bars(RL, "1d")
    assert len(built) == 1


# ================================================================================ quant HIGH 3, MEDIUM 4, 5 (update)
from tests import test_rl_update as tu  # noqa: E402


def _mark_shadow(db: Any, cutoff: pd.Timestamp) -> None:
    U.mark(db, "shadow", tu.BROKER, cutoff)


def test_rl_targets_waits_for_the_cutoffs_shadow_decisions(tmp_path, monkeypatch):
    """Quant HIGH 3: no target is written for a broker until rl_shadow's step for the same cutoff has finished."""
    from goldbot.ops import rl_targets
    from goldbot.research import rl_reward
    calls: list[Any] = []

    def score(db: Any, **k: Any) -> int:
        calls.append(k)
        return 0

    monkeypatch.setattr(rl_reward, "score_replay", score)
    db = tu._db(tmp_path)
    P.publish(db, _post(account="icm-probe"), preserve_ok=True, parent_sha=None,
              now=tu.CUTOFF - pd.Timedelta(days=5))
    now = tu.CUTOFF + pd.Timedelta(minutes=10)
    out = rl_targets.run(db, now, accounts=tu.ACCOUNTS)
    assert calls == [] and out["pending"] == ["icm:shadow"]
    _mark_shadow(db, tu.CUTOFF)
    rl_targets.run(db, now, accounts=tu.ACCOUNTS)
    assert [c["variant_id"] for c in calls] == ["A"]          # B and C have no posterior yet: not activated
    assert U.marked(db, "targets", tu.BROKER, tu.CUTOFF) is not None


def test_rl_targets_reports_each_brokers_cells_above_five_percent_geometry_unlogged(tmp_path, monkeypatch):
    """Quant condition on #588: the job's result carries, per broker, the cells whose geometry_unlogged share is
    above 5 % (`rl_reward.warn_geometry_unlogged`), the line health rl_chain WARNs on; none, nothing."""
    from goldbot.ops import rl_targets
    from goldbot.research import rl_reward
    over = {"icm-probe/RBR15": "3/20"}
    monkeypatch.setattr(rl_reward, "score_replay", lambda db, **k: 0)
    monkeypatch.setattr(rl_reward, "warn_geometry_unlogged", lambda db, *, broker: over)
    db = tu._db(tmp_path)
    _mark_shadow(db, tu.CUTOFF)
    out = rl_targets.run(db, tu.CUTOFF + pd.Timedelta(minutes=10), accounts=tu.ACCOUNTS)
    assert out["geometry_unlogged"] == {tu.BROKER: over}
    monkeypatch.setattr(rl_reward, "warn_geometry_unlogged", lambda db, *, broker: {})
    assert rl_targets.run(db, tu.CUTOFF + pd.Timedelta(minutes=10), accounts=tu.ACCOUNTS)["geometry_unlogged"] == {}


def test_rl_targets_writes_nothing_before_activation(tmp_path):
    """Quant HIGH 3: only events decided at or after the variant's first published posterior on the broker get a
    target; none before activation."""
    from goldbot.research import rl_reward
    from tests.test_rl_replay_targets import SETTLED, _labelled
    from tests.test_rl_reward import BROKER, TUE
    from tests.test_rl_reward import _db as rdb
    db = rdb(tmp_path)
    _labelled(db, "early", -0.2, 1, at=TUE - pd.Timedelta(hours=1))
    _labelled(db, "late", -0.2, 2, at=TUE + pd.Timedelta(minutes=30))
    n = rl_reward.score_replay(db, broker=BROKER, variant_id="A", now=SETTLED, decided_from=TUE)
    with db.connection() as conn:
        got = sorted({r[0] for r in conn.execute("SELECT candidate_id FROM policy_replay_targets")})
    assert n == 3 and got == ["late"]


def test_rl_fit_reads_no_target_before_activation(tmp_path):
    """Quant HIGH 3: the fit filters decision_ns >= activation (the variant's first published posterior on the
    broker); a target decided before it never moves the posterior."""
    shas = []
    for k, early in enumerate((5.0, -9.0)):
        db = tu._db(tmp_path / str(k))
        ctx = tu._stream(db, 60, net=-0.1, start=tu.DAY0 + pd.Timedelta(days=5))
        tu._cand(db, "early", at=tu.DAY0)
        for v in ("A", "B", "C"):
            tu._target(db, "early", variant=v, at=tu.DAY0, net=early)
        ctx["early"] = U.Context(arm_id="RBR15", side=1, cost_r=0.07, pcs={"pc1": 0.0})
        for acc in ("icm-probe", "icm-demo"):
            for v in U.VARIANTS:
                P.publish(db, _post(account=acc, variant=v), preserve_ok=True, parent_sha=None,
                          now=tu.DAY0 + pd.Timedelta(days=1))
        U.update_and_publish(db, tu.NOW, accounts=tu.ACCOUNTS, inputs=tu.Inputs(ctx))
        with db.connection() as conn:
            shas.append(sorted(r[0] for r in conn.execute("SELECT body FROM rl_posteriors WHERE published_ns > ?",
                                                          (int((tu.DAY0 + pd.Timedelta(days=1)).value),))))
    assert shas[0] == shas[1] and len(shas[0]) == 6


def test_rl_every_event_has_one_row_per_variant_including_the_serving_one(tmp_path):
    """Quant MEDIUM 4: the shadow step fills, one cutoff after the decision close, every event with no row for a
    variant, the serving one included (served 0, rl_gate:not_reached, p_TS from the posterior served then); the
    table allows at most one row per (event, variant)."""
    db = tu._db(tmp_path)
    at = tu.CUTOFF - pd.Timedelta(days=1, hours=5)
    tu._cand(db, "e1", at=at)
    for acc in ("icm-probe", "icm-demo"):
        for v in ("A", "B", "C"):
            P.publish(db, _post(account=acc, variant=v, arm="RBR15"), preserve_ok=True, parent_sha=None,
                      now=at - pd.Timedelta(hours=1))
    inp = tu.Inputs({"e1": U.Context(arm_id="RBR15", side=1, cost_r=0.07,
                                    pcs={"pc1": 0.0, "pc2": 0.0, "pc3": 0.0, "pc4": 0.0})})
    U.shadow_step(db, tu.NOW - pd.Timedelta(minutes=10), accounts=tu.ACCOUNTS, inputs=inp)
    with db.connection() as conn:
        rows = conn.execute("SELECT variant_id, account_id, served, gate FROM rl_decisions ORDER BY variant_id"
                            ).fetchall()
    got = {r[0]: (r[1], r[2], r[3]) for r in rows}
    assert set(got) == {"A", "B", "C"} and len(rows) == 3
    assert got["A"] == ("icm-probe", 0, U.NOT_REACHED) and got["B"] == ("icm-probe", 0, U.NOT_REACHED)
    assert got["C"][1] == 0 and got["C"][2] is None
    import sqlite3
    ek = event_key(tu.BROKER, "RBR15", at, 1)
    with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
        conn.execute("INSERT INTO rl_decisions (candidate_id, variant_id, event_key, account_id, broker, arm_id, "
                     "base_arm_id, side, decision_close_ns, action, f_a, served, explore, mu, p_ts_skip, p_ts_f025, "
                     "p_ts_f050, p_ts_f100, epsilon, explore_u, posterior_sha, gate, decided_ns, written_ns) VALUES "
                     "('dup', 'C', ?, 'icm-probe', 'icm', 'RBR15RL', 'RBR15', 1, 0, 'skip', 0, 0, 0, 1, 1, 0, 0, 0, "
                     "0.25, 0.5, 's', 'rl_gate:stale', 0, 0)", (ek,))


def test_rl_target_enters_the_first_update_after_its_day_settles(tmp_path, monkeypatch):
    """Quant MEDIUM 5: rl_shadow 21:05 -> rl_targets 21:10 -> rl_update 21:15, chained by markers: a target of a day
    that settled before the cutoff is read by that cutoff's update (written after 21:00 by the targets job)."""
    db = tu._db(tmp_path)
    ctx = tu._stream(db, 60, net=-0.1, start=tu.DAY0, variants=())
    at = tu.CUTOFF - pd.Timedelta(hours=30)                  # its day ended at 00:00, settled before the cutoff
    for v in ("A", "B", "C"):
        tu._target(db, "fresh", variant=v, at=at, net=-3.0, exit_at=at + pd.Timedelta(hours=1),
                   written=tu.CUTOFF + pd.Timedelta(minutes=10))
    tu._cand(db, "fresh", at=at)
    ctx["fresh"] = U.Context(arm_id="RBR15", side=1, cost_r=0.07, pcs={"pc1": 0.0})
    for v in ("A", "B", "C"):
        tu._target(db, "c-0", variant=v, at=tu.DAY0, net=-0.1)
    out = U.update_and_publish(db, tu.NOW, accounts=tu.ACCOUNTS, inputs=tu.Inputs(ctx), shadow=False,
                               require_targets=True)
    assert out["published"] == 0 and "icm:targets_pending" in out["not_started"]
    U.mark(db, "targets", tu.BROKER, tu.CUTOFF, at=tu.CUTOFF + pd.Timedelta(minutes=11))
    out = U.update_and_publish(db, tu.NOW, accounts=tu.ACCOUNTS, inputs=tu.Inputs(ctx), shadow=False,
                               require_targets=True)
    assert out["published"] == 6
    assert all(r["n_rows"] == 2 for r in out["rows"])        # c-0 and the fresh one, read the same cutoff


def test_rl_update_uses_the_logged_cost_for_decided_events(tmp_path):
    """Quant HIGH 1: the update's context for an event the engine decided carries the cost the decision logged."""
    db = tu._db(tmp_path)
    at = tu.DAY0
    ek = event_key(tu.BROKER, "RBR15", at, 1)
    record_decision(db, RlDecision(
        candidate_id="eng-1", variant_id="A", account_id="icm-probe", broker=tu.BROKER, arm_id="RBR15RL",
        base_arm_id="RBR15", side=1, decision_close_utc=at, action="skip", f_a=0.0, served=True, explore=False,
        p_ts_skip=1.0, p_ts_f025=0.0, p_ts_f050=0.0, p_ts_f100=0.0, epsilon=0.1, explore_u=0.99, posterior_sha="s",
        mu=0.9, decided_utc=at, cost_r=0.31))
    assert U.logged_costs(db, tu.BROKER, [ek]) == {ek: pytest.approx(0.31)}


# ================================================================================ quant sign-off C2, C3, ruling (b)
def test_rl_shadow_masks_a_candidate_with_no_feasibility_row(tmp_path):
    """Quant C2: a base candidate with no logged feasibility is masked in the shadow row (rl_gate:infeasible)."""
    db = tu._db(tmp_path)
    at = tu.CUTOFF - pd.Timedelta(hours=5)
    tu._cand(db, "e1", at=at, feasibility=False)
    for acc in ("icm-probe", "icm-demo"):
        for v in U.VARIANTS:
            P.publish(db, _post(account=acc, variant=v, arm="RBR15"), preserve_ok=True, parent_sha=None,
                      now=at - pd.Timedelta(hours=1))
    inp = tu.Inputs({"e1": U.Context(arm_id="RBR15", side=1, cost_r=0.07,
                                     pcs={"pc1": 0.0, "pc2": 0.0, "pc3": 0.0, "pc4": 0.0})})
    U.shadow_step(db, tu.NOW - pd.Timedelta(minutes=10), accounts=tu.ACCOUNTS, inputs=inp)
    with db.connection() as conn:
        rows = conn.execute("SELECT variant_id, gate, action FROM rl_decisions WHERE variant_id = 'C'").fetchall()
    assert [tuple(r) for r in rows] == [("C", "rl_gate:infeasible", "skip")]


def test_rl_activation_is_the_first_passing_posterior(tmp_path):
    """Quant C3: a posterior that failed the pre-serve check does not activate the variant."""
    db = tu._db(tmp_path)
    first, passing = tu.DAY0, tu.DAY0 + pd.Timedelta(days=2)
    P.publish(db, _post(variant="A"), preserve_ok=False, parent_sha=None, now=first)
    assert U.activation(db, "icm", "A") is None
    P.publish(db, _post(variant="A").model_copy(update={"as_of_utc": passing}), preserve_ok=True, parent_sha=None,
              now=passing)
    assert U.activation(db, "icm", "A") == int(passing.value)


def _cost_stubs(monkeypatch: pytest.MonkeyPatch, *, models: dict[str, Any], slips: dict[str, Any]) -> list[Any]:
    """The sr-v4 inputs stubbed per broker (`models`, `slips`); returns the calls (what each read was keyed by)."""
    from goldbot.engine import sr_v4_inputs as V
    from goldbot.research import sr_v4
    calls: list[Any] = []
    monkeypatch.setattr(rl_serve, "live_cost", rl_serve.__dict__["_live_cost"])

    def load(db: Any, broker: str) -> Any:
        calls.append(("models", broker))
        return models.get(broker, {}), []

    def params(conn: Any, mv: str, ns: int) -> Any:
        calls.append(("params", mv))
        return V.ServingParams(model_version=mv, night_share_v0=0.2, live_costs_sha="a" * 64,
                               fit_record_sha256="b" * 64,
                               cost_priors_sha=sr_v4.cost_priors_sha256(sr_v4.DecisionCost()), keep_share_2017_v0=0.5,
                               written_ns=0)

    def slip(conn: Any, broker: str, d: Any) -> Any:
        calls.append(("slip", broker))
        if broker not in slips:
            raise V.InputStale("no_slip", broker)
        return V.SlipRead(broker=broker, session_day="2025-03-04", session="ny", row_ids=(1,), per_leg_usd=slips[broker])

    monkeypatch.setattr(shadow_scoring, "load_models", load)
    monkeypatch.setattr(V, "serving_params", params)
    monkeypatch.setattr(V, "live_slip", slip)
    monkeypatch.setattr(V, "dtb3", lambda conn, d: V.Dtb3Read(value_date="2025-03-03", rate_pct=4.0))
    monkeypatch.setattr(V, "decision_quote", lambda bars, d: V.Quote(spread_usd=0.2, mid=2400.0, age_s=1.0))
    return calls


def _v0(version: str) -> Any:
    return shadow_scoring.ServedModel(model_version=version, arm_id=BASE, status="active", spec_version="sr-v4",
                                      sha256="0" * 64, cutoff_ns=0, activation_ns=0, feature_versions=("f",),
                                      model=type("M", (), {"inputs": ("a", "b")})())


def test_rl_cost_on_a_second_account_of_the_broker_reads_the_brokers_v0(tmp_path, monkeypatch):
    """Ruling (b): models, slip and serving params are keyed by broker, so a second icm account (icm-demo) reads icm's
    v0 and is never stale for want of its own; the row names the source model and broker."""
    calls = _cost_stubs(monkeypatch, models={"icm": {BASE: (_v0("v4-icm"),)}}, slips={"icm": 0.03})
    eng, pb = _engine(tmp_path, [_rl()], post=_post(account="icm-demo", variant="B"), variant="B")
    eng.cfg.account_id = "icm-demo"
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [row] = _decisions(tmp_path)
    assert row["cost_r"] is not None and row["gate"] is None
    assert (row["cost_model_version"], row["cost_broker"]) == ("v4-icm", "icm")
    assert ("models", "icm") in calls and ("slip", "icm") in calls


def test_rl_vantage_cost_uses_the_arms_icm_v0_night_share_with_vantage_inputs(tmp_path, monkeypatch):
    """Ruling (b): on vantage with no vantage v0, night_share, the cost-priors check and the base columns come from the
    arm's icm v0, while the quote, the slip cell and DTB3 are vantage's own; missing vantage slip rows are stale."""
    calls = _cost_stubs(monkeypatch, models={"icm": {BASE: (_v0("v4-icm"),)}}, slips={"vantage": 0.05})
    eng, pb = _engine(tmp_path / "ok", [_rl()], post=_post(broker="vantage"))
    assert eng.exploration is not None
    eng.exploration.broker = "vantage"
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [row] = _decisions(tmp_path / "ok")
    assert row["cost_r"] is not None and (row["cost_model_version"], row["cost_broker"]) == ("v4-icm", "icm")
    assert ("params", "v4-icm") in calls and ("slip", "vantage") in calls and ("slip", "icm") not in calls
    calls = _cost_stubs(monkeypatch, models={"icm": {BASE: (_v0("v4-icm"),)}}, slips={})
    eng, pb = _engine(tmp_path / "stale", [_rl()], post=_post(broker="vantage"))
    assert eng.exploration is not None
    eng.exploration.broker = "vantage"
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _refused(eng, RL) == [rl_serve.STALE]
    calls = _cost_stubs(monkeypatch, models={"vantage": {BASE: (_v0("v4-vantage"),)}, "icm": {BASE: (_v0("v4-icm"),)}},
                        slips={"vantage": 0.05})
    eng, pb = _engine(tmp_path / "own", [_rl()], post=_post(broker="vantage"))
    assert eng.exploration is not None
    eng.exploration.broker = "vantage"
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [row] = _decisions(tmp_path / "own")
    assert (row["cost_model_version"], row["cost_broker"]) == ("v4-vantage", "vantage")


# ================================================================================ trading-safety re-verify N1, N2
def test_rl_breaker_trips_again_after_a_later_posterior(tmp_path):
    """N1: after a trip cleared by P2, 61 non-explore takes in the trailing 200 after P2 trip again even once P3 is
    published (the window counts from the first passing posterior after the latest trip, not from every later one)."""
    db = exploration.ledger_db(str(tmp_path))
    now = pd.Timestamp("2026-11-30 10:00", tz="UTC")
    P.publish(db, _post(), preserve_ok=True, parent_sha=None, now=now - pd.Timedelta(days=5))
    _decision_rows(db, 200, 61, start=now - pd.Timedelta(days=4), prefix="o")
    assert rl_serve._breaker(db, "icm-probe", "A", now - pd.Timedelta(days=3)) is True
    p2 = now - pd.Timedelta(days=2)
    P.publish(db, _post().model_copy(update={"as_of_utc": p2}), preserve_ok=True, parent_sha=None, now=p2)
    _decision_rows(db, 200, 61, start=p2 + pd.Timedelta(hours=1), prefix="n")
    p3 = now - pd.Timedelta(hours=1)
    P.publish(db, _post().model_copy(update={"as_of_utc": p3}), preserve_ok=True, parent_sha=None, now=p3)
    assert rl_serve._breaker(db, "icm-probe", "A", now) is True


def test_rl_feasibility_of_an_rl_row_is_keyed_by_its_base_event(tmp_path):
    """N2: the feasibility an RL row logs carries its family's event key (base_arm, never the RL id)."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        keys = {r[0] for r in conn.execute("SELECT event_key FROM rl_feasibility")}
    assert keys == {event_key("icm", BASE, CLOSE, 1)}
