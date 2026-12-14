"""One candidate, one order (trading-safety HIGH-1 on #554/#577; rl-v1 card section 7, applied to the sr-v4 base row and
`<ARM>DP` now, `<ARM>RL` rows later by the same field): a candidate is keyed (account, base_arm, decision close, side),
`base_arm` is an explicit row field never parsed from an id, senders decide in the fixed order base -> DP -> RL, the
sender writes a claim in aux.db before the send and every later sender is refused `candidate_claimed:<arm>` before
the RiskGate, a claim with no order survives a restart, and base, DP and RL share ONE ARM_RUNAWAY_FRAC room and never
net into each other's ticket. Exits are never gated.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from pydantic import ValidationError

from goldbot.engine import exit_policy, exploration, shadow_scoring
from goldbot.engine.exploration import Arm, ExplorationConfig, Pending, Pot
from goldbot.research import arms
from goldbot.research.arms import Arm as SpecArm
from tests import test_exploration_demo_limits as tl
from tests.test_dp_serving_guarantees import KEEP, REJECT, _dp_engine, _Heads, _learn, _obs_mu, _refused
from tests.test_exploration_demo_limits import (
    _rules as _rules,  # noqa: F401  (autouse: the test rules, £1 at a stop)
)
from tests.test_exploration_engine import CLOSE, _at, _sent

BASE, DP, OTHER_BASE = "L1", "L1DP", "X9"
EARLIER = CLOSE - pd.Timedelta(minutes=15)


@pytest.fixture(autouse=True)
def _registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The learning arms' K rows in a registry of the test's own (overrides test_dp_serving_guarantees' fixture)."""
    monkeypatch.setattr(arms, "_now", lambda: tl.LOAD_DAY)
    reg = tmp_path / "research_registry.jsonl"
    specs = [tl._spec(i) for i in (BASE, DP, OTHER_BASE, "L1V4", "L1RL")] + [tl._spec(DP, body=OTHER_BASE)]
    reg.write_text("".join(json.dumps({"config_hash": arms.learning_k_id(s.id, arms.arm_hash(s), tl.PREREG),
                                       "family": arms.LEARNING_FAMILY}) + "\n" for s in specs))
    monkeypatch.setattr(arms, "REGISTRY_PATH", reg)


def _dp(base: str = BASE, arm_id: str = DP) -> Arm:
    arm = _learn(arm_id, body=base)                         # its base's rule body (check_families)
    return arm.model_copy(update={"spec": arm.spec.model_copy(update={"deep_policy": True, "base_arm": base})})


def _retired(arm_id: str) -> Arm:
    """A base row retired on its spec row: configured (its positions keep every exit), its rule silent."""
    arm = _learn(arm_id)
    return arm.model_copy(update={"spec": arm.spec.model_copy(update={"retired_day": "2025-03-02",
                                                                      "retired_rule": "test retirement"})})


def _members_sent(eng: Any) -> list[str]:
    return [d["arm"] for d in _sent(eng) if not d["arm"].startswith("C")]


def _passes(eng: Any, pb: Any, close: pd.Timestamp, n: int = 3) -> None:
    """`n` passes just after `close`, a few seconds apart (PER_PASS sends at most 4 a pass, the controls among them)."""
    tick = _at(eng, pb, close)
    for k in range(n):
        exploration.on_pass(eng, tick.model_copy(update={"ts_utc": tick.ts_utc + pd.Timedelta(seconds=3 * k)}))


def _claims(state: Path) -> list[tuple[str, str, int, int, str]]:
    with exploration.ledger_db(str(state)).connection() as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT account_id, base_arm, side, decision_ns, arm_id FROM candidate_claims ORDER BY claimed_ns")]


def _gate_for(arm_id: str, verdict: shadow_scoring.GateVerdict | None) -> Any:
    """`shadow_scoring.gate` standing in for the base row's sr-v4 gate: `verdict` for `arm_id`, not gated otherwise."""
    return lambda eng, ex, arm, s, pid: verdict if arm.arm_id == arm_id else None


REJECTED = shadow_scoring.GateVerdict(keep=False, sample=False, score=0.2, model_version="sr-v4-test",
                                      propensity=0.1, u=0.5)
SAMPLED = REJECTED.model_copy(update={"sample": True, "u": 0.05})


# ---------------------------------------------------------------------------------------------- one order
def test_one_order_per_candidate_base_and_dp(tmp_path, monkeypatch):
    """On the unlimited demo (ADR 0097 `free` skips the same-side and slot caps) the base row and its DP row see the
    same candidate: the base row decides first and sends, its claim stands in aux.db, and the DP row is refused
    `candidate_claimed:L1` before the RiskGate, never sent."""
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP))
    eng.gate.limits = eng.gate.limits.model_copy(update={"demo_unlimited": True})
    gated: list[str] = []
    check = eng.gate.check

    def spy(intent: Any, *a: Any, **k: Any) -> Any:
        gated.append(intent.arm_id)
        return check(intent, *a, **k)

    eng.gate.check = spy
    _passes(eng, pb, CLOSE)
    assert _members_sent(eng) == [BASE], eng.decisions
    assert _refused(eng, DP) == ["candidate_claimed:" + BASE]
    assert DP not in gated
    [(acct, base, side, _, holder)] = _claims(tmp_path)
    assert (acct, base, side, holder) == ("icm-probe", BASE, 1, BASE)
    # the refused DP candidate is still recorded (shadow-scored) with mu_own x P(base sends nothing) = 1 x (1 - 1)
    assert _obs_mu(tmp_path, DP) == [(0, 0.0)]


def test_a_broker_reject_of_the_base_order_still_refuses_the_lower_rl_sender_one_order_per_candidate(
        tmp_path, monkeypatch):
    """Trading-safety B1 on #588: the base row's order gets a definite broker reject (10016 invalid stops); its claim
    was written in before_send, so the lower `<ARM>RL` row on the same candidate is refused `candidate_claimed:L1`
    and the broker sees exactly one order for the candidate, never a second one after the reject."""
    from goldbot.engine import rl_serve
    from goldbot.execution.broker import OrderResult
    from goldbot.research import rl_posterior as P
    from tests.test_rl_serving import RL, _engine, _post, _rl
    monkeypatch.setattr(P, "explore_u", lambda cid, variant: 0.99)
    monkeypatch.setattr(rl_serve, "live_cost", lambda *a, **k: rl_serve.CostRead(
        cost_r=0.05, model_version="sr-v4-test", base_columns=()))
    eng, pb = _engine(tmp_path, [_learn(BASE), _rl()], post=_post())
    orders: list[str] = []

    def reject(intent: Any) -> OrderResult:
        orders.append(intent.client_order_id)
        return OrderResult(ok=False, retcode=10016, order_id=None, position_id=None, filled_lots=0.0, price=None,
                           message="Invalid stops")
    pb.place_order = reject
    _passes(eng, pb, CLOSE)
    sent = [d for d in _sent(eng) if not d["arm"].startswith("C")]           # the members (controls replay apart)
    assert [(d["arm"], d["action"]) for d in sent] == [(BASE, "exploration:auto_rejected:10016")], eng.decisions
    assert [o for o in orders if o in {d["proposal"] for d in _sent(eng) if d["arm"] in (BASE, RL)}] == \
        [sent[0]["proposal"]]                                                  # one order reached the broker
    assert _refused(eng, RL) == ["candidate_claimed:" + BASE]
    assert [c[-1] for c in _claims(tmp_path) if c[1] == BASE] == [BASE]      # the claim stands after the reject
    assert _obs_mu(tmp_path, BASE) == [(0, 1.0)]                              # recorded not taken, mu kept


def test_a_base_row_its_gate_refused_lets_the_dp_row_send_and_claim(tmp_path, monkeypatch):
    """The base row decided first and sent nothing (its sr-v4 gate rejected it and the explore draw did not take it):
    the DP row is the candidate's one sender and its claim names it."""
    monkeypatch.setattr(shadow_scoring, "gate", _gate_for(BASE, REJECTED))
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP))
    _passes(eng, pb, CLOSE)
    assert _members_sent(eng) == [DP], eng.decisions
    assert [c[-1] for c in _claims(tmp_path)] == [DP]


def test_a_refused_dp_row_logs_its_own_propensity_times_the_chance_the_base_sent_nothing(tmp_path, monkeypatch):
    """rl-v1 card 7: a refused lower sender's logged propensity = mu_own(a|x) x the product over higher senders of
    P(no send|x) from their logged propensities: the base row was an explore sample (P(send) 0.1), so 1.0 x 0.9."""
    monkeypatch.setattr(shadow_scoring, "gate", _gate_for(BASE, SAMPLED))
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP))
    _passes(eng, pb, CLOSE)
    assert _members_sent(eng) == [BASE]
    assert _refused(eng, DP) == ["candidate_claimed:" + BASE]
    [(taken, mu)] = _obs_mu(tmp_path, DP)
    assert taken == 0 and mu == pytest.approx(0.9)


def test_a_sent_dp_row_logs_its_own_propensity_times_the_chance_the_base_sent_nothing(tmp_path, monkeypatch):
    """prereg-amendment-2026-12-01: "DP therefore sends only on candidates its base did not send; its logged propensity
    is mu_DP x the product over higher senders of (1 - their logged propensity)": the base row was rejected with an
    explore chance of 0.1 and not drawn, the DP row kept it (mu_DP 1.0) and sent, logged 0.9."""
    monkeypatch.setattr(shadow_scoring, "gate", _gate_for(BASE, REJECTED))
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP))
    _passes(eng, pb, CLOSE)
    assert _members_sent(eng) == [DP]
    [(taken, mu)] = _obs_mu(tmp_path, DP)
    assert taken == 1 and mu == pytest.approx(0.9)


@pytest.mark.parametrize("base_verdict, mu", [(REJECTED, exit_policy.EXPLORE_P * 0.9), (None, 0.0)])
def test_a_rejected_unsampled_dp_row_logs_its_own_propensity_times_the_chance_the_base_sent_nothing(
        tmp_path, monkeypatch, base_verdict, mu):
    """Quant review 1: a DP row its E1 rejected and whose explore draw missed (refused `dp_rejected:`, before the
    family block) still logs mu_DP x P(no higher sender sent): the base row rejected with an explore chance of 0.1 and
    not drawn gives 0.10 x 0.9; a base row that kept and sent gives 0."""
    monkeypatch.setattr(shadow_scoring, "gate", _gate_for(BASE, base_verdict))
    monkeypatch.setattr(exit_policy, "explore_u", lambda cid: 0.5)              # >= EXPLORE_P: the draw misses
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(REJECT))
    _passes(eng, pb, CLOSE)
    assert _members_sent(eng) == ([] if base_verdict is not None else [BASE])
    [(taken, got)] = _obs_mu(tmp_path, DP)
    assert taken == 0 and got == pytest.approx(mu), eng.decisions


def test_p_no_higher_sender_sent_is_one_minus_the_sum_of_their_logged_propensities(monkeypatch):
    """Quant review 2: at most one sender sends, so P(no higher sender sent) = 1 - the sum of the higher senders'
    logged propensities, clamped at 0 (never the product of 1 - p). Base 0.1 and DP's joint 0.9: 0; base 0.1 and DP's
    joint 0.45 (its own 0.5 x 0.9): 0.45."""
    from types import SimpleNamespace
    rl = _learn("L1RL")
    rl = rl.model_copy(update={"spec": rl.spec.model_copy(update={"base_arm": BASE})})
    arms_ = {BASE: _learn(BASE), DP: _dp(), "L1RL": rl}
    monkeypatch.setattr(exit_policy, "rank", lambda a: {BASE: 0, DP: 1, "L1RL": 2}[a.arm_id])
    key = exit_policy.CandidateKey(account_id="a", base_arm=BASE, decision_ns=10**18, side=1)
    for dp_joint, want in ((0.9, 0.0), (0.45, 0.45)):
        ex = SimpleNamespace(arms=arms_, family_decided={key: {BASE: (0.1, False), DP: (dp_joint, False)}},
                             deregistered=set(), retired=frozenset(), recording=frozenset())
        why, p_none = exit_policy.higher_refusal(ex, arms_["L1RL"], key)   # type: ignore[arg-type]
        assert why is None and p_none == pytest.approx(want)


def test_the_dp_row_waits_while_its_base_row_is_still_queued_and_decides_after_it(tmp_path, monkeypatch):
    """A sender decides only after every higher sender on that candidate has recorded its decision: while the base
    row's signal waits (here for its gate's vector) the DP row's waits with it, and neither is sent."""
    waits = {"on": True}
    monkeypatch.setattr(shadow_scoring, "gate_waits",
                        lambda eng, ex, s, now: waits["on"] and s.arm_id == BASE)
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP))
    tick = _at(eng, pb, CLOSE)
    exploration.on_pass(eng, tick)
    assert _members_sent(eng) == [] and not _refused(eng, DP)
    assert eng.exploration is not None and {s.arm_id for s in eng.exploration.queue} >= {BASE, DP}
    waits["on"] = False
    exploration.on_pass(eng, tick.model_copy(update={"ts_utc": tick.ts_utc + pd.Timedelta(seconds=3)}))
    assert _members_sent(eng) == [BASE] and _refused(eng, DP) == ["candidate_claimed:" + BASE]


def test_a_higher_sender_with_no_recorded_decision_counts_as_sending(tmp_path, monkeypatch):
    """Fail closed: the base row is configured and may send, but no decision of it on this candidate is recorded (its
    signal never reached the queue): the DP row is refused `candidate_higher_undecided:L1`, propensity 0."""
    pending = exploration._pending
    monkeypatch.setattr(exploration, "_pending",
                        lambda arm, rows, through: [] if arm.arm_id == BASE else pending(arm, rows, through))
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP))
    _passes(eng, pb, CLOSE)
    assert _refused(eng, DP) == ["candidate_higher_undecided:" + BASE]
    assert _obs_mu(tmp_path, DP) == [(0, 0.0)] and not _members_sent(eng)


def test_a_higher_sender_whose_order_was_already_sent_refuses_the_lower_one_as_claimed(tmp_path):
    """Trading-safety follow-up: the base row's candidate is a `duplicate` (its order id was sent before, e.g. before
    a restart), so `_enter` records no candidate row for it, but its decision is recorded as sent: the DP row is
    refused `candidate_claimed:L1` even with no claim row, never `candidate_higher_undecided` and never sent."""
    first, pb = _dp_engine(tmp_path / "first", [_learn(BASE), _dp()], heads=_Heads(KEEP))
    _passes(first, pb, CLOSE)
    assert _members_sent(first) == [BASE]
    eng, pb2 = _dp_engine(tmp_path / "second", [_learn(BASE), _dp()], heads=_Heads(KEEP))
    eng.sent_ids |= {d["proposal"] for d in _sent(first) if d["arm"] == BASE}
    _passes(eng, pb2, CLOSE)
    assert _members_sent(eng) == [] and _refused(eng, DP) == ["candidate_claimed:" + BASE], eng.decisions


def test_a_row_with_base_arm_always_claims_whether_or_not_its_family_is_complete(tmp_path, monkeypatch):
    """Trading-safety L1: a row naming a base_arm claims its candidate on every send, even when the family is not
    complete on the host at that moment (here `in_family` says no)."""
    monkeypatch.setattr(exit_policy, "in_family", lambda ex, arm: False)
    eng, pb = _dp_engine(tmp_path, [_retired(BASE), _dp()], heads=_Heads(KEEP))
    _passes(eng, pb, CLOSE)
    assert _members_sent(eng) == [DP]
    assert [c[-1] for c in _claims(tmp_path)] == [DP]


def test_a_decision_note_that_fails_never_stops_the_candidate_record(tmp_path, monkeypatch, caplog):
    """Trading-safety L2: noting a family decision runs inside `candidate()`'s guard: a failure is logged and the
    candidate row is still written (the lower sender then finds the decision missing: refused, fail closed)."""
    def broken(*a: Any, **k: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(exit_policy, "note_decision", broken)
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP))
    _passes(eng, pb, CLOSE)
    assert _members_sent(eng) == [BASE]
    assert [t for t, _ in _obs_mu(tmp_path, BASE)] == [1]
    assert _refused(eng, DP) == ["candidate_higher_undecided:" + BASE]
    assert "family decision" in caplog.text


def test_claim_write_failure_sends_nothing(tmp_path, monkeypatch):
    """Trading-safety L3: the claim cannot be written (a locked or broken aux.db): the sender is refused
    `candidate_claim_unreadable` after the gate and before the send; no order goes out on the candidate."""
    def locked(*a: Any, **k: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(exit_policy, "claim", locked)
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP))
    _passes(eng, pb, CLOSE)
    assert _members_sent(eng) == [] and not [p for p, t in eng.open.items() if not t.agent_id.endswith(
        ("CL1", "CL1DP", "CL1V4"))], eng.decisions
    assert _refused(eng, BASE) == ["candidate_claim_unreadable"] == _refused(eng, DP)


def test_claim_race_after_gate_sends_nothing(tmp_path):
    """Trading-safety L3: another sender claims the candidate between the claim read (before the RiskGate) and the
    claim write (after it): the insert fails on the key, the sender is refused `candidate_claimed:<holder>` and
    nothing is sent; the lower sender then finds the claim and is refused too."""
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP))
    ex = eng.exploration
    assert ex is not None
    check = eng.gate.check

    def racing(intent: Any, *a: Any, **k: Any) -> Any:
        gd = check(intent, *a, **k)
        if intent.arm_id == BASE:
            s = Pending(arm_id=BASE, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=5)
            exit_policy.claim(ex.db, exit_policy.candidate_key(eng, ex.arms[BASE], s), "RACER", "racer-cid")
        return gd

    eng.gate.check = racing
    _passes(eng, pb, CLOSE)
    assert _members_sent(eng) == [], eng.decisions
    assert _refused(eng, BASE) == ["candidate_claimed:RACER"] == _refused(eng, DP)


def test_retired_base_passed_over_claim_still_checked(tmp_path):
    """Trading-safety L3: a retired (silent) base row decides nothing and is passed over, so the DP row is not refused
    `candidate_higher_undecided`; a claim the base wrote before it retired still refuses the DP row."""
    eng, pb = _dp_engine(tmp_path, [_retired(BASE), _dp()], heads=_Heads(KEEP))
    ex = eng.exploration
    assert ex is not None
    s = Pending(arm_id=DP, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=5)
    exit_policy.claim(ex.db, exit_policy.candidate_key(eng, ex.arms[DP], s), BASE, "before-retirement")
    _passes(eng, pb, CLOSE)
    assert _members_sent(eng) == [] and _refused(eng, DP) == ["candidate_claimed:" + BASE], eng.decisions


# ---------------------------------------------------------------------------------------------- restart
def test_claim_survives_restart(tmp_path):
    """A claim written before a crash that left no order (the DP row claimed, then the process died before the send)
    still stands after a restart: the candidate is never re-sent and never passed down to another sender."""
    eng, _ = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP))
    s = Pending(arm_id=DP, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=5)
    ex = eng.exploration
    assert ex is not None
    key = exit_policy.candidate_key(eng, ex.arms[DP], s)
    exit_policy.claim(ex.db, key, DP, "cid-before-the-crash")
    assert not eng.open
    eng2, pb2 = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP))
    _passes(eng2, pb2, CLOSE)
    assert _members_sent(eng2) == [], eng2.decisions
    assert _refused(eng2, BASE) == ["candidate_claimed:" + DP] == _refused(eng2, DP)
    assert [c[-1] for c in _claims(tmp_path)] == [DP]


def test_a_second_claim_on_one_candidate_is_refused_by_the_database(tmp_path):
    """The claim table keys the candidate: a second insert on (account, base_arm, decision close, side) raises, so two
    senders can never both hold one (append-only: a claim is never changed or removed)."""
    db = exploration.ledger_db(str(tmp_path))
    key = exit_policy.CandidateKey(account_id="a", base_arm=BASE, decision_ns=1, side=1)
    assert exit_policy.claimed_by(db, key) is None
    exit_policy.claim(db, key, BASE, "c1")
    with pytest.raises(exit_policy.CandidateClaimed, match=BASE):
        exit_policy.claim(db, key, DP, "c2")
    assert exit_policy.claimed_by(db, key) == BASE
    with pytest.raises(sqlite3.DatabaseError, match="append-only"), db.write() as conn:
        conn.execute("DELETE FROM candidate_claims")


# ---------------------------------------------------------------------------------------------- family room, netting
def _base_open_then_dp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **kw: Any) -> Any:
    """The base row sends at EARLIER (its position open, £1 at its stop), then at CLOSE its gate refuses and the DP row
    is the candidate's sender: what the family's open position allows it."""
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP), **kw)
    eng.gate.limits = eng.gate.limits.model_copy(update={"demo_unlimited": True})
    _passes(eng, pb, EARLIER)
    assert _members_sent(eng) == [BASE], eng.decisions
    eng.decisions.clear()                       # what follows is CLOSE's candidate alone
    monkeypatch.setattr(shadow_scoring, "gate", _gate_for(BASE, REJECTED))
    return eng, pb


def test_family_runaway_room_unlimited_demo(tmp_path, monkeypatch):
    """Base, DP and RL together within ONE ARM_RUNAWAY_FRAC room of the closed-balance high-water mark, on every
    account; ADR 0097 `free` does not lift it. A room of 2.5: the DP row alone fits its own arm room (2.5 - £1 round
    trip >= £1 at the stop), but with the base row's £1 open it does not (2.5 - 1 - 1 < 1): refused `family_runaway`."""
    monkeypatch.setattr(exploration, "ARM_RUNAWAY_FRAC", 2.5 / 10_000)
    eng, pb = _base_open_then_dp(tmp_path, monkeypatch)
    assert eng.gate.unlimited()
    _passes(eng, pb, CLOSE)
    assert _refused(eng, DP) == ["family_runaway"], eng.decisions
    assert _members_sent(eng) == []
    # control: the same DP order with its base row retired (silent, nothing open) fits the family room and is sent
    eng2, pb2 = _dp_engine(tmp_path / "alone", [_retired(BASE), _dp()], heads=_Heads(KEEP))
    eng2.gate.limits = eng2.gate.limits.model_copy(update={"demo_unlimited": True})
    _passes(eng2, pb2, CLOSE)
    assert _members_sent(eng2) == [DP], eng2.decisions


def test_the_family_room_sums_every_members_loss_and_open_risk_and_refuses_an_unknown_one():
    """The family room: realised loss today + open risk at the stops of every member + this trade's round trip; an
    unknown open risk of any member (or its order in flight) is None (refused `open_risk_unknown`)."""
    room = exit_policy.family_room(10_000.0, (BASE, DP, "L1RL"), lost={BASE: 3.0, "L1RL": 2.0},
                                   held={BASE: 4.0, DP: 1.0}, in_flight=False, cost=1.5)
    assert room == pytest.approx(exploration.ARM_RUNAWAY_FRAC * 10_000 - 3.0 - 2.0 - 4.0 - 1.0 - 1.5)
    assert exit_policy.family_room(10_000.0, (BASE, DP), lost={}, held={BASE: None}, in_flight=False, cost=1.0) is None
    assert exit_policy.family_room(10_000.0, (BASE, DP), lost={}, held={}, in_flight=True, cost=1.0) is None


def test_family_netting_refusal(tmp_path, monkeypatch):
    """On a netting host a family member's open position refuses any other member's new order
    (`family_netting_second_order`): one policy never modifies another's volume."""
    eng, pb = _base_open_then_dp(tmp_path, monkeypatch)
    assert eng.exploration is not None
    eng.exploration.netting = True
    _passes(eng, pb, CLOSE)
    assert _refused(eng, DP) == ["family_netting_second_order"], eng.decisions


def test_a_family_members_order_in_flight_refuses_the_others_on_a_netting_host(tmp_path):
    from goldbot.engine.runner import SentOrder
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP))
    ex = eng.exploration
    assert ex is not None
    ex.netting = True
    eng._orders["x"] = SentOrder(client_order_id="x", ts_utc=CLOSE, agent_id=exploration.PREFIX + BASE, side=1,
                                 magic=1, lots=0.01, max_bars=4, sl=1.0, tp=2.0)
    assert exit_policy.family_netting_refusal(eng, ex, ex.arms[DP]) == "family_netting_second_order"
    assert exit_policy.family_netting_refusal(eng, ex, ex.arms[BASE]) is None     # its own order: arm_max_open's
    ex.netting = False
    assert exit_policy.family_netting_refusal(eng, ex, ex.arms[DP]) is None


# ---------------------------------------------------------------------------------------------- base_arm
def test_base_arm_field_not_suffix(tmp_path, monkeypatch):
    """The family is the explicit `base_arm` field, never the id: `L1DP` whose base_arm is `X9` is X9's sender (X9
    sends, L1DP refused `candidate_claimed:X9`), and the plain `L1` beside it is no member of that family."""
    assert not hasattr(exit_policy, "sibling") and not hasattr(exit_policy, "pair_active")
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _learn(OTHER_BASE), _dp(base=OTHER_BASE)], heads=_Heads(KEEP))
    ex = eng.exploration
    assert ex is not None
    assert exit_policy.base_of(ex.arms[DP]) == OTHER_BASE and exit_policy.base_of(ex.arms[BASE]) == BASE
    assert [a.arm_id for a in exit_policy.members(ex.arms, OTHER_BASE)] == [OTHER_BASE, DP]
    assert [a.arm_id for a in exit_policy.members(ex.arms, BASE)] == [BASE]
    _passes(eng, pb, CLOSE)
    assert sorted(_members_sent(eng)) == [BASE, OTHER_BASE], eng.decisions
    assert _refused(eng, DP) == ["candidate_claimed:" + OTHER_BASE]


def test_a_dp_row_without_base_arm_is_refused_at_load():
    spec = tl._spec(DP)
    body = spec.model_dump()
    with pytest.raises(ValidationError, match="base_arm"):
        SpecArm(**{**body, "deep_policy": True})
    with pytest.raises(ValidationError, match="base_arm"):
        SpecArm(**{**body, "deep_policy": True, "base_arm": DP})          # never its own base
    with pytest.raises(ValidationError, match="base_arm"):
        SpecArm(**{**body, "base_arm": BASE})                              # only a DP (later RL) row names one
    assert SpecArm(**{**body, "deep_policy": True, "base_arm": BASE}).base_arm == BASE
    # a row edited in memory (model_copy skips the row's validator) is refused again by the account's config
    bare = _learn(DP)
    bare = bare.model_copy(update={"spec": bare.spec.model_copy(update={"deep_policy": True})})
    with pytest.raises(ValidationError, match="base_arm"):
        ExplorationConfig(enabled=True, pots={"intraday": Pot(gbp=48, max_open=8)}, arms=(bare,))
    # a base_arm that names another family's lower sender is refused too: the base row is <ARM> or <ARM>V4
    with pytest.raises(ValidationError, match="base_arm"):
        ExplorationConfig(enabled=True, pots={"intraday": Pot(gbp=48, max_open=8)},
                          arms=(_learn(BASE), _dp(), _dp(base=DP, arm_id="L2DP")))


def _config(*arm_list: Arm) -> ExplorationConfig:
    return ExplorationConfig(enabled=True, pots={"intraday": Pot(gbp=48, max_open=8)}, arms=arm_list)


def test_a_dp_row_whose_base_is_not_configured_on_the_account_is_refused_at_load():
    """Trading-safety M3: a DP row without its base row on the account would be a sender with no higher sender."""
    with pytest.raises(ValidationError, match="not configured"):
        _config(_dp())
    assert _config(_learn(BASE), _dp()).arms[1].arm_id == DP


def test_a_dp_row_whose_rule_timeframe_or_params_differ_from_its_base_is_refused_at_load():
    """Trading-safety M3: the DP row decides on its base row's candidates, so its frozen rule body is the base's."""
    for change in ({"rule": tl.SHORT}, {"timeframe": "1h"}, {"params": {"stop_usd": 6.0, "target_r": 2.0,
                                                                        "hold_bars": 4}}):
        dp = _dp()
        dp = dp.model_copy(update={"spec": dp.spec.model_copy(update=change)})
        with pytest.raises(ValidationError, match="rule body"):
            _config(_learn(BASE), dp)


def test_two_dp_rows_on_one_base_are_refused_at_load():
    """Trading-safety M3: one sender per rank in a family (base, DP, RL), or the fixed order is ambiguous."""
    with pytest.raises(ValidationError, match="rank"):
        _config(_learn(BASE), _dp(), _dp(arm_id="L2DP"))


def test_two_sending_rows_with_one_rule_body_and_no_base_arm_link_are_refused_at_load():
    """FAMILY-UNLINKED-TWIN (trading-safety ruling on FAMILY-ONE-ORDER 2026-12-07): families are defined only by
    `base_arm`, so a V4 or copy row with the base's rule body and no link is its own family and would send on the same
    candidate with its own runaway room. Load refuses it; linked, replay_only or a different body loads."""
    twin = _learn("L1V4", body=BASE)                        # L1's body byte for byte, no base_arm
    with pytest.raises(ValidationError, match="unlinked twin"):
        _config(_learn(BASE), twin)
    with pytest.raises(ValueError, match="unlinked twin"):
        exit_policy.check_unlinked_twins([_learn(BASE), twin])
    # a replay_only twin never sends; a linked DP row is one family; another side is another rule body
    quiet = twin.model_copy(update={"spec": twin.spec.model_copy(update={"control_mode": "replay_only"})})
    assert len(_config(_learn(BASE), quiet).arms) == 2
    assert len(_config(_learn(BASE), _dp()).arms) == 2
    assert len(_config(_learn(BASE), _learn("L1S", side=-1, body=BASE)).arms) == 2


def test_no_configured_account_has_an_unlinked_twin():
    """FAMILY-UNLINKED-TWIN: the real config/accounts.yaml with config/exploration_arms.yaml loads on every account with
    exploration (the load runs `check_unlinked_twins`); checked again directly over each account's arms."""
    from goldbot.ops import accounts as acc_mod
    loaded = 0
    for acc in acc_mod.load_accounts(logins=False).values():
        cfg = exploration.config_for(acc)
        if cfg is None:
            continue
        exit_policy.check_unlinked_twins(cfg.arms)
        loaded += 1
    assert loaded >= 3


# ---------------------------------------------------------------------------------------------- exits
def test_exits_of_a_family_member_close_when_the_claim_table_is_unreadable(tmp_path, monkeypatch):
    """Exits are never gated: with the claim table unreadable every new entry of the family is refused
    (`candidate_claim_unreadable`), and the open DP position still closes at its time exit."""
    monkeypatch.setattr(shadow_scoring, "gate", _gate_for(BASE, REJECTED))
    eng, pb = _dp_engine(tmp_path, [_learn(BASE), _dp()], heads=_Heads(KEEP))
    _passes(eng, pb, EARLIER)
    [pid] = [p for p, t in eng.open.items() if t.agent_id == exploration.PREFIX + DP]

    def broken(*a: Any, **k: Any) -> Any:
        raise sqlite3.DatabaseError("file is not a database")

    monkeypatch.setattr(exit_policy, "claimed_by", broken)
    monkeypatch.setattr(exit_policy, "claim", broken)
    _passes(eng, pb, CLOSE)
    assert _refused(eng, DP) == ["candidate_claim_unreadable"], eng.decisions
    tr = eng.open[pid]
    tr.bars_held = tr.max_bars
    eng._manage_open(pd.DataFrame())
    eng._retry_closes(CLOSE + pd.Timedelta(seconds=5))
    assert pid not in eng.open


def test_the_new_refusals_have_owner_words():
    from goldbot.telegram.labs import OTHER_REASON, refusal_word
    for code in ("candidate_claimed:L1", "candidate_higher_undecided:L1", "candidate_claim_unreadable",
                 "family_runaway", "family_netting_second_order", "open_risk_unknown"):
        assert refusal_word(code) != OTHER_REASON, code
