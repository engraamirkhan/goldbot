"""dp-v1 serving guarantees G1-G8 (docs/research/prereg-2026-11-29-deep-policy.md section 9a: "Code guarantees before
serving (TS; each with a named test; trading-safety re-verifies before Phase B)"). Each guarantee's named test is here,
with the supporting cases beside it. Nothing is switched on: no account sets `deep_policy`, no arm row is a DP arm and
no head is served (`Exploration.dp_heads` is None), so every test that sends a DP order serves a stub head itself.
"""
from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from pydantic import ValidationError

from goldbot.engine import exit_policy, exploration
from goldbot.engine.exit_policy import Bracket, HeadOutput
from goldbot.engine.exploration import Arm, ExplorationConfig, Pot
from goldbot.ops import accounts as acc_mod
from goldbot.ops.services import engine as svc
from goldbot.research import arms
from goldbot.research.arms import Arm as SpecArm
from goldbot.risk import sizing
from goldbot.risk.gate import AccountState, Intent, RiskGate, RiskLimits
from tests import test_exploration_demo_limits as tl
from tests.test_exploration_demo_limits import (
    _rules as _rules,  # noqa: F401  (autouse: the test rules, £1 at a stop)
)
from tests.test_exploration_engine import CLOSE, _actions, _at, _sent

NOW = pd.Timestamp("2026-11-30 10:00", tz="UTC")
DP, V4, OTHER = "L1DP", "L1V4", "L1"


# ---------------------------------------------------------------------------------------------- gate fixtures
def _state(**kw: Any) -> AccountState:
    base: dict[str, Any] = dict(equity=100_000, balance_closed_hwm=100_000, day_start_equity=100_000,
                                week_start_equity=100_000, open_positions=0, margin_used=0.0, last_tick_age_s=1.0,
                                spread_points=20.0)
    return AccountState(**{**base, **kw})


def _intent(tmp_path: Path, **kw: Any) -> Intent:
    """A demo signal with a positive edge on a $5 stop: 0.5 % of 100,000 is 500 at the stop, so 1.00 lot unscaled."""
    base: dict[str, Any] = dict(agent_id="dp-test", side=1, p=0.6, target_atr=2.0, stop_atr=1.0, atr_usd=5.0,
                                cost_atr=0.1, multiplier=1.0, price=2400.0, volume_min=0.01, volume_max=2.0,
                                account_mode="demo", phase_file=tmp_path / "phase_state.json",
                                terminal_trade_mode="demo")
    return Intent(**{**base, **kw})


def _gate(**kw: Any) -> RiskGate:
    return RiskGate(RiskLimits(**{"probe_only": True, **kw}))


# ---------------------------------------------------------------------------------------------- G1
@pytest.mark.parametrize("f, lots, note", [
    (1.5, 1.00, ""),                       # clamped to 1: never above the gate's own size (never Intent.multiplier)
    (math.nan, 1.00, "fallback_non_finite"),
    (math.inf, 1.00, "fallback_non_finite"),
    (-1.0, 0.25, ""),                      # clamped up to F_MIN
    (0.1, 0.25, ""),
    (0.5, 0.50, ""),
])
def test_size_scale_clamps_and_demo_only(tmp_path, f, lots, note):
    """G1: a separate `size_scale`, isfinite-checked (non-finite: the S1 fallback f = 1, noted), clamped to
    [F_MIN, 1] and applied after `sizing.effective_risk` as min(eff.target, eff.target x f); the realised f after the
    lot rounding is on the decision."""
    d = _gate().check(_intent(tmp_path, size_scale=f), _state(), NOW)
    assert d.allowed, d.reasons
    assert d.lots == pytest.approx(lots)
    assert d.size_scale == pytest.approx(lots / 1.0) and d.size_scale_note == note


def test_size_scale_is_ignored_off_demo_at_check_time(tmp_path, caplog):
    """G1: ignored unless `is_demo` holds and `real_money()` is false AT CHECK TIME (config load alone is not enough):
    a terminal that reports real, a live registry mode, a live gate in the phase file, a non-probe_only account."""
    (tmp_path / "live").mkdir()
    (tmp_path / "live" / "phase_state.json").write_text(json.dumps({"gates_passed": ["paper_to_tiny_live"]}))
    cases = [(_gate(), dict(terminal_trade_mode="real")), (_gate(), dict(account_mode="live")),
             (_gate(), dict(phase_file=tmp_path / "live" / "phase_state.json")), (_gate(probe_only=False), {})]
    for gate, kw in cases:
        with caplog.at_level(logging.WARNING, logger="goldbot.risk"):
            d = gate.check(_intent(tmp_path, size_scale=0.25, **kw), _state(), NOW)
        assert d.size_scale is None and d.size_scale_note == "ignored_not_demo", kw
        assert d.lots == pytest.approx(1.0) or not d.allowed, (kw, d)
    assert "size_scale ignored" in caplog.text


@pytest.mark.parametrize("state", [{}, dict(equity=1_000, balance_closed_hwm=1_000, day_start_equity=1_000,
                                            week_start_equity=1_000), dict(spread_points=40.0)])
@pytest.mark.parametrize("f", [0.25, 0.5, math.nan, -3.0, 1.5])
def test_real_money_decisions_are_identical_with_or_without_size_scale(tmp_path, state, f):
    """Real money provably unaffected (§9): on a real-money account the decision with any size_scale is the decision
    without one, field for field, except the note saying it was ignored."""
    gate = _gate(real_money=True)
    plain = gate.check(_intent(tmp_path), _state(**state), NOW)
    scaled = gate.check(_intent(tmp_path, size_scale=f), _state(**state), NOW)
    assert scaled.size_scale_note == "ignored_not_demo"
    assert scaled.model_copy(update={"size_scale_note": ""}) == plain


def test_size_scale_does_nothing_at_the_minimum_lot(tmp_path):
    """G1: S1 cannot size below `volume_min`, so it does nothing on an arm already at the minimum lot, and never turns
    an allowed minimum-lot order into a refusal: 0.5 % of 1,000 is exactly one minimum lot at a $5 stop."""
    st = dict(equity=1_000, balance_closed_hwm=1_000, day_start_equity=1_000, week_start_equity=1_000)
    plain = _gate().check(_intent(tmp_path), _state(**st), NOW)
    d = _gate().check(_intent(tmp_path, size_scale=0.25), _state(**st), NOW)
    assert plain.allowed and d.allowed and d.lots == plain.lots == pytest.approx(0.01)
    assert d.size_scale == pytest.approx(1.0) and d.size_scale_note == "min_lot_noop"


def test_size_scale_is_not_the_multiplier_and_scales_after_effective_risk(tmp_path):
    """HIGH-2: the multiplier's clamp allows 1.5x (0.75 % here: 1.50 lots); size_scale scales the gate's own target,
    after that clamp, and never above it."""
    plain = _gate().check(_intent(tmp_path, multiplier=1.5), _state(), NOW)
    half = _gate().check(_intent(tmp_path, multiplier=1.5, size_scale=0.5), _state(), NOW)
    assert plain.lots == pytest.approx(1.5) and half.lots == pytest.approx(0.75)
    assert _gate().check(_intent(tmp_path, size_scale=1.5), _state(), NOW).lots == pytest.approx(1.0)


def test_scale_lots_matches_min_of_target_and_scaled_target():
    eff = sizing.EffectiveRisk(risk_frac=0.005, mult=1.0, target=0.005, max_risk=0.01)
    sz = sizing.size_lots(equity=100_000, risk=eff, stop_distance=5.0, contract_oz=100, volume_min=0.01,
                          volume_step=0.01, volume_max=2.0)
    for f in (0.25, 0.37, 1.0):
        want = sizing.size_lots(equity=100_000, risk=eff.model_copy(update={"target": min(eff.target, eff.target * f),
                                                                             "mult": eff.mult * f}),
                                stop_distance=5.0, contract_oz=100, volume_min=0.01, volume_step=0.01, volume_max=2.0)
        got = sizing.scale_lots(sz, f, volume_min=0.01, volume_step=0.01, equity=100_000)
        assert got.lots == pytest.approx(want.lots) and not got.refused


# ---------------------------------------------------------------------------------------------- G2
def test_stop_cap_no_free_exception_and_floor_recheck(tmp_path):
    """G2: `max_stop_distance` is the minimum-lot arithmetic WITHOUT the ADR 0097 `free` exception (on an unlimited
    demo the gate would send the minimum lot at any stop), it filters every template before it is scored or drawn,
    and the gate re-checks it on its own floored stop: above d_cap, template 0, or no send; never wider."""
    st = _state(equity=1_000, balance_closed_hwm=1_000, day_start_equity=1_000, week_start_equity=1_000)
    free = RiskGate(RiskLimits(probe_only=True, demo_unlimited=True, risk_per_trade=0.005))
    capped = RiskGate(RiskLimits(probe_only=True, risk_per_trade=0.005))
    probe = _intent(tmp_path)
    # 1.2 x 0.5 % of 1,000 = 6 at the stop for one minimum lot (0.01 x 100 oz): d_cap = $6, the same with or without
    # the unlimited flag
    assert free.max_stop_distance(probe, st) == pytest.approx(6.0)
    assert capped.max_stop_distance(probe, st) == pytest.approx(6.0)
    # the free exception would send a $20 stop at the minimum lot (3.3x the R); a DP intent is refused instead
    wide = _intent(tmp_path, atr_usd=20.0)
    assert free.check(wide, st, NOW).allowed
    d = free.check(wide.model_copy(update={"deep_policy": True}), st, NOW)
    assert not d.allowed and d.reasons == ["stop_above_cap"]
    # the asked stop is inside d_cap but the gate floors it to the stops level plus the spread: re-checked on that
    inside = _intent(tmp_path, atr_usd=5.5, stops_level_points=600, deep_policy=True)
    d = free.check(inside, st, NOW)
    assert not d.allowed and d.reasons == ["stop_above_cap"] and d.stop_distance > 6.0
    assert free.check(inside.model_copy(update={"stops_level_points": 0.0}), st, NOW).allowed
    # every template is filtered before it is scored or drawn; the gate's floored stop decides the fallback
    brackets = (Bracket(template=0, stop_usd=5.0, target_usd=10.0), Bracket(template=1, stop_usd=8.0, target_usd=8.0),
                Bracket(template=2, stop_usd=float("nan"), target_usd=4.0))
    assert [b.template for b in exit_policy.feasible(brackets, 6.0)] == [0]
    assert exit_policy.feasible(brackets, None) == ()
    assert exit_policy.recheck(brackets[1], 5.9, 6.0) == "send"
    assert exit_policy.recheck(brackets[1], 6.5, 6.0) == "template0"
    assert exit_policy.recheck(brackets[0], 6.5, 6.0) == "refuse"
    assert exit_policy.recheck(brackets[0], 5.0, None) == "refuse"


def test_stop_cap_includes_the_exploration_arms_own_cap(tmp_path):
    st = _state(equity=1_000, balance_closed_hwm=1_000, day_start_equity=1_000, week_start_equity=1_000)
    gate = RiskGate(RiskLimits(probe_only=True, demo_unlimited=True, exploration_arms={"A": 3.0}))
    explore = _intent(tmp_path, purpose="exploration", arm_id="A", volume_max=0.01)
    assert gate.max_stop_distance(explore, st) == pytest.approx(3.0)       # 3.00 / (0.01 x 100 oz)
    assert gate.max_stop_distance(explore.model_copy(update={"commission_usd_per_oz": 0.5}), st) == pytest.approx(2.5)
    assert gate.max_stop_distance(explore.model_copy(update={"acct_per_usd": None, "account_currency": "GBP"}),
                                  st) is None                                # no conversion: nothing is feasible


# ---------------------------------------------------------------------------------------------- engine fixtures
@pytest.fixture(autouse=True)
def _registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The learning arms' K rows (the DP arm, its V4 twin and a plain learning arm) in a registry of the test's own."""
    monkeypatch.setattr(arms, "_now", lambda: tl.LOAD_DAY)
    reg = tmp_path / "research_registry.jsonl"
    specs = (tl._spec(DP, body=V4), tl._spec(V4), tl._spec(OTHER))     # the DP row carries its V4 base's rule body
    reg.write_text("".join(json.dumps({"config_hash": arms.learning_k_id(s.id, arms.arm_hash(s), tl.PREREG),
                                       "family": arms.LEARNING_FAMILY}) + "\n" for s in specs))
    monkeypatch.setattr(arms, "REGISTRY_PATH", reg)


def _learn(arm_id: str, **kw: Any) -> Arm:
    """A learning arm with its own dedicated control `C<arm_id>` named in its block (`_dp_engine` configures it)."""
    return Arm(spec=tl._spec(arm_id, control="C" + arm_id, **kw), style="intraday")


def _dp_arm(arm_id: str = DP, base: str = V4, **kw: Any) -> Arm:
    """A DP row; its explicit `base_arm` (rl-v1 card 7) is the V4 row, configured only where a test adds it."""
    arm = _learn(arm_id, **{"body": base, **kw})          # its base's rule body (check_families)
    return arm.model_copy(update={"spec": arm.spec.model_copy(update={"deep_policy": True, "base_arm": base})})


def _pair_sent(eng: Any) -> list[str]:
    """The learning arms sent (their dedicated controls left out)."""
    return [d["arm"] for d in _sent(eng) if not d["arm"].startswith("C")]


class _Heads:
    """A stub of the served heads (the serving lane's object): fixed outputs, V4 served unless told otherwise."""

    def __init__(self, out: HeadOutput | None, v4: bool = True) -> None:
        self.out, self.v4 = out, v4
        self.calls: list[str] = []

    def decide(self, arm_id: str, s: Any) -> HeadOutput | None:
        self.calls.append(arm_id)
        return self.out

    def v4_served(self, arm_id: str) -> bool:
        return self.v4


def _dp_engine(tmp_path: Path, arm_list: list[Arm], *, heads: _Heads | None = None, flag: bool = True,
               **kw: Any) -> tuple[Any, Any]:
    # trading-safety M3: a DP row's base row is configured on the account. A test that does not configure it gets it
    # retired (silent: it decides nothing, so the DP row is its candidates' only sender, as before)
    ids = {a.arm_id for a in arm_list}
    for base in sorted({a.spec.base_arm for a in arm_list if a.spec.base_arm} - ids):
        b = _learn(base)
        arm_list = [*arm_list, b.model_copy(update={"spec": b.spec.model_copy(
            update={"retired_day": "2025-03-02", "retired_rule": "test: the DP row's silent base"})})]
    controls = [tl._control("C" + a.arm_id, serves=a.arm_id) for a in arm_list if a.spec.role == "learning"]
    eng, pb = tl._engine(tmp_path, [*arm_list, *controls], **kw)
    eng.cfg.deep_policy = flag
    if eng.exploration is not None:
        eng.exploration.dp_heads = heads
    return eng, pb


def _refused(eng: Any, arm_id: str) -> list[str]:
    return [d["action"].removeprefix("exploration_refused:") for d in _actions(eng, "exploration_refused:")
            if d.get("arm") == arm_id]


def _dp_sent(eng: Any) -> list[dict]:
    return [d for d in _sent(eng) if d.get("arm") == DP]


KEEP = HeadOutput(keep=True, size_scale=0.5, model_version="dp-v1-test")


# ---------------------------------------------------------------------------------------------- G3
def test_dp_v4_candidate_bound_and_netting_refusal(tmp_path):
    """G3, as the rl-v1 card section 7 tightened it (trading-safety HIGH-1): the DP row and its base row (here the V4
    row its explicit `base_arm` names) are ONE order per candidate: the base row decides first and sends, the DP row
    is refused `candidate_claimed:L1V4` before the RiskGate, on a hedging and on a netting host alike. The family's
    one runaway room and the netting refusal across candidates are tests/test_candidate_claim.py's."""
    for sub, netting in (("hedging", False), ("netting", True)):
        eng, pb = _dp_engine(tmp_path / sub, [_dp_arm(), _learn(V4)], heads=_Heads(KEEP))
        assert eng.exploration is not None
        eng.exploration.netting = netting
        exploration.on_pass(eng, _at(eng, pb, CLOSE))
        assert _pair_sent(eng) == [V4], (sub, eng.decisions)
        assert _refused(eng, DP) == ["candidate_claimed:" + V4], sub


def test_a_dp_arm_whose_template_0_stop_is_above_the_cap_is_not_sent(tmp_path):
    """G2 in the engine: at 0.02 % risk a trade, 1.2 x 0.02 % of 10,000 = 2.40 at the stop for one minimum lot, so d_cap
    is $2.40: the arm's $5 template-0 stop is refused before the gate is asked (on this unlimited demo the gate's
    minimum-lot exception would have sent it), and nothing else about the account changes."""
    eng, pb = _dp_engine(tmp_path, [_dp_arm()], heads=_Heads(KEEP))
    eng.gate.limits = eng.gate.limits.model_copy(update={"risk_per_trade": 0.0002, "demo_unlimited": True})
    gated: list[Intent] = []
    check = eng.gate.check

    def spy(intent: Intent, *a: Any, **k: Any) -> Any:
        gated.append(intent)
        return check(intent, *a, **k)

    eng.gate.check = spy
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _dp_sent(eng) and _refused(eng, DP) == ["dp_stop_above_cap"]
    assert not any(i.arm_id == DP for i in gated)
    assert eng.gate.max_stop_distance(gated[0].model_copy(update={"purpose": "signal"}), eng.state) == \
        pytest.approx(2.4, abs=1e-3)           # less the round-trip commission per oz


def test_single_stop_mover_per_ticket(tmp_path, monkeypatch):
    """G3: exactly one stop-mover per ticket, asserted. A DP ticket's stop belongs to its exit policy (nobody until
    xl-v1 is signed for DP: template 0's bracket stands), so the H-80 runner trail never moves it even when the arm's
    rule is a runner, while the trail still moves the other runners' stops; a DP arm never pyramids (refused at load)."""
    dp, plain = _dp_arm(), _learn(OTHER)
    assert exit_policy.stop_mover(dp) is None and exit_policy.stop_mover(plain) is None
    with pytest.raises(ValidationError, match="pyramid"):
        Arm(spec=dp.spec, style="intraday", adds=1)
    exit_policy.assert_single_mover([dp, plain])
    with pytest.raises(exit_policy.StopOwnerConflict):
        exit_policy.assert_single_mover([dp.model_construct(**{**dict(dp), "adds": 1})])
    owners: dict[int, str] = {}
    assert exit_policy.claim_stop(owners, 7, exit_policy.H80_TRAIL) and exit_policy.claim_stop(owners, 7, "h80_trail")
    with pytest.raises(exit_policy.StopOwnerConflict):
        exit_policy.claim_stop(owners, 7, exit_policy.XL_MOVER)
    # every rule a runner: the trail is armed for every ticket; it moves the control's, never the DP ticket's
    monkeypatch.setattr(exploration, "_is_runner", lambda arm: True)
    assert exit_policy.stop_mover(plain) == exit_policy.H80_TRAIL and exit_policy.stop_mover(dp) is None
    assert not exit_policy.may_move_stop(dp, exit_policy.H80_TRAIL) and not exit_policy.may_move_stop(dp, "xl-v1")
    eng, pb = _dp_engine(tmp_path, [_dp_arm()], heads=_Heads(KEEP))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    owner = {t.agent_id: pid for pid, t in eng.open.items()}
    assert set(owner) == {exploration.PREFIX + DP, exploration.PREFIX + "C" + DP}
    from goldbot.research import arm_rules_clock_box as K
    # a trail stop 10 beyond the entry on the trade's own side: armed (past +1 R of 0.5) on every ticket
    monkeypatch.setattr(K, "runner_stop_at", lambda path, closes, entry, side, *a: entry + side * 10.0)
    monkeypatch.setattr(exploration, "_runner_terms", lambda *a: (CLOSE, 2400.0, 0.5))
    moved: list[int] = []
    monkeypatch.setattr(eng, "_tighten_stop", lambda pid, *a: moved.append(pid))
    exploration.trail(eng, CLOSE + pd.Timedelta(minutes=15))
    assert moved == [owner[exploration.PREFIX + "C" + DP]]


# ---------------------------------------------------------------------------------------------- G4
def test_deep_policy_never_acts_off_demo(tmp_path, caplog, monkeypatch):
    """G4: the demo checks run at every decision (cfg.mode demo, `is_demo` now, not real money), and `deep_policy` is
    refused at load off demo. A non-demo account never gates, samples, scales or sends a DP arm; a WARN is raised."""
    heads = _Heads(KEEP)
    eng, pb = _dp_engine(tmp_path, [_dp_arm(), _learn(OTHER)], heads=heads)
    monkeypatch.setattr(exploration.cost_probe, "_terminal_trade_mode", lambda e: "real")
    checked: list[Intent] = []
    check = eng.gate.check

    def spy(intent: Intent, *a: Any, **k: Any) -> Any:
        checked.append(intent)
        return check(intent, *a, **k)

    eng.gate.check = spy
    with caplog.at_level(logging.WARNING, logger="goldbot.exit_policy"):
        exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _dp_sent(eng) and heads.calls == []          # never gated, sampled or scaled
    assert "deep_policy_not_demo" in _refused(eng, DP)
    assert not any(i.deep_policy or i.size_scale is not None for i in checked)
    assert "deep_policy" in caplog.text and "not demo" in caplog.text
    # the account flag off: a DP arm sends nothing either
    eng2, pb2 = _dp_engine(tmp_path / "off", [_dp_arm()], heads=heads, flag=False)
    exploration.on_pass(eng2, _at(eng2, pb2, CLOSE))
    assert not _dp_sent(eng2) and _refused(eng2, DP) == ["deep_policy_off"]
    # the gate: a DP intent off demo is refused whatever the engine did
    d = RiskGate(RiskLimits(probe_only=True)).check(_intent(tmp_path, deep_policy=True, terminal_trade_mode="real"),
                                                    _state(), NOW)
    assert not d.allowed and "deep_policy_not_demo" in d.reasons
    d = RiskGate(RiskLimits(probe_only=True, real_money=True)).check(_intent(tmp_path, deep_policy=True), _state(), NOW)
    assert not d.allowed and "deep_policy_not_demo" in d.reasons


def test_deep_policy_is_refused_at_load_off_demo():
    base: dict[str, Any] = dict(account_id="x", broker="icm", server="s", login=None, terminal_path="t",
                                server_tz="UTC", symbol="XAUUSD", magic_base=1, enabled=True, mode="live")
    with pytest.raises(ValidationError, match="deep_policy"):
        acc_mod.Account(**base, deep_policy=True)
    demo = acc_mod.Account(**{**base, "mode": "demo"}, deep_policy=True)
    assert svc.engine_deep_policy(demo) is True
    assert svc.engine_deep_policy(demo.model_copy(update={"mode": "live"})) is False
    assert svc.engine_deep_policy(acc_mod.Account(**{**base, "mode": "demo"})) is False


def test_no_account_and_no_arm_has_deep_policy_on():
    """This PR is the safety plumbing only: no account, no arm row and no served head switch dp-v1 on."""
    assert not any(a.deep_policy for a in acc_mod.load_accounts().values())
    rows = arms.load_arms(exploration.SPEC_PATH, check_hash=False) + \
        arms.load_arms(exploration.SPEC_ARMS_PATH, check_hash=False)
    assert not any(r.deep_policy for r in rows)
    assert exit_policy.XL_SIGNED_FOR_DP is False


# ---------------------------------------------------------------------------------------------- G5
def test_dp_fallback_ladder_and_fail_closed_explore(tmp_path, monkeypatch):
    """G5: every ladder level is logged as `fallback_level`; the refuse level sends nothing; explore never sends while
    the ladder has failed closed (propensity 0)."""
    lad = exit_policy.ladder
    assert lad(KEEP, True, 0.5).fallback_level == "dp" and lad(KEEP, True, 0.5).size_scale == 0.5
    s1 = lad(HeadOutput(keep=True, size_scale=math.nan), True, 0.5)
    assert s1.fallback_level == "s1_fallback" and s1.size_scale == 1.0 and s1.sends
    s1b = lad(HeadOutput(keep=True, size_scale=None), True, 0.5)
    assert s1b.fallback_level == "s1_fallback" and s1b.size_scale == 1.0
    for out in (None, HeadOutput(keep=None, size_scale=0.5)):
        v4 = lad(out, True, 0.0)                              # u = 0 would explore: it never does here
        assert v4.fallback_level == "v4_only" and not v4.sends and not v4.explored and v4.propensity == 0.0
    ref = lad(KEEP, False, 0.0)
    assert ref.fallback_level == "refuse" and not ref.sends and not ref.explored and ref.propensity == 0.0
    rej = lad(HeadOutput(keep=False, size_scale=0.5), True, 0.05)
    assert rej.sends and rej.explored and rej.propensity == pytest.approx(exit_policy.EXPLORE_P)
    rej = lad(HeadOutput(keep=False, size_scale=0.5), True, 0.5)
    assert not rej.sends and rej.propensity == pytest.approx(exit_policy.EXPLORE_P)
    # in the engine: each level is journalled with the candidate, and a failed-closed ladder sends nothing
    monkeypatch.setattr(exit_policy, "explore_u", lambda cid: 0.0)
    for heads, level in ((_Heads(None), "v4_only"), (_Heads(KEEP, v4=False), "refuse"), (None, "v4_only")):
        eng, pb = _dp_engine(tmp_path / level / str(heads is None), [_dp_arm()], heads=heads)
        exploration.on_pass(eng, _at(eng, pb, CLOSE))
        assert not _dp_sent(eng)
        [row] = [d for d in _actions(eng, "exploration_refused:dp_fallback") if d["arm"] == DP]
        assert row["fallback_level"] == level and row["dp_propensity"] == 0.0
    eng, pb = _dp_engine(tmp_path / "keep", [_dp_arm()], heads=_Heads(HeadOutput(keep=True, size_scale=math.inf)))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [row] = _dp_sent(eng)
    assert row["fallback_level"] == "s1_fallback" and row["size_scale"] == 1.0


def test_dp_artifact_missing_engine_continues(tmp_path, caplog):
    """G5: a missing or sha-mismatched artifact turns DP off (no heads) without blocking the engine: the other arms
    still send."""
    art = tmp_path / "dp.json"
    with caplog.at_level(logging.WARNING, logger="goldbot.exit_policy"):
        assert exit_policy.load_heads(art, "0" * 64, lambda b: _Heads(KEEP)) is None      # missing
        art.write_text("{}")
        assert exit_policy.load_heads(art, "0" * 64, lambda b: _Heads(KEEP)) is None      # sha mismatch
        import hashlib
        sha = hashlib.sha256(art.read_bytes()).hexdigest()
        def broken(body: bytes) -> _Heads:
            raise ValueError("unparseable artifact")

        assert exit_policy.load_heads(art, sha, broken) is None                           # the build raises
        assert exit_policy.load_heads(art, sha, lambda b: _Heads(KEEP)) is not None
    assert "DP off" in caplog.text
    eng, pb = _dp_engine(tmp_path / "e", [_dp_arm(), _learn(OTHER)], heads=None)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _pair_sent(eng) == [OTHER] and not _dp_sent(eng)


# ---------------------------------------------------------------------------------------------- G6
def test_dp_order_has_sltp_and_persisted_client_id(tmp_path):
    """G6: every DP order carries its SL and TP in the request, and its client id is persisted (pending_orders row,
    `sending`) before the send, through the one order core (`cost_probe._place`) behind the RiskGate."""
    eng, pb = _dp_engine(tmp_path, [_dp_arm()], heads=_Heads(KEEP))
    seen: list[tuple[Any, Any]] = []
    place = pb.place_order

    def spy(req: Any) -> Any:
        row = eng._orders.get(req.client_order_id)
        if row is not None and row.agent_id == exploration.PREFIX + DP:
            seen.append((req, row.status))
        return place(req)

    pb.place_order = spy
    gated: list[Intent] = []
    check = eng.gate.check

    def gspy(intent: Intent, *a: Any, **k: Any) -> Any:
        if intent.arm_id == DP:
            gated.append(intent)
        return check(intent, *a, **k)

    eng.gate.check = gspy
    tick = _at(eng, pb, CLOSE)
    exploration.on_pass(eng, tick)
    [(req, status)] = seen
    assert status == "sending"
    assert req.sl == pytest.approx(tick.ask - 5.0, abs=0.01) and req.tp == pytest.approx(tick.ask + 10.0, abs=0.01)
    [intent] = gated
    assert intent.deep_policy and intent.size_scale == 0.5 and intent.purpose == "exploration"


# ---------------------------------------------------------------------------------------------- G7
def test_dp_arms_learning_not_cohort(tmp_path, monkeypatch):
    """G7: `<ARM>DP` is `role: learning` and never a cohort member, so the learning loss cap counts every fill."""
    with pytest.raises(ValidationError, match="learning"):
        SpecArm(id="X1DP", rule=tl.LONG, timeframe="15m", params={"stop_usd": 5.0, "target_r": 2.0, "hold_bars": 4},
                deep_policy=True)
    with pytest.raises(ValidationError, match="DP"):
        SpecArm.model_validate({**tl._spec(OTHER).model_dump(), "deep_policy": True})
    cohort = acc_mod.LearningCohort(prereg="x.md", arms=(DP,), since="2025-03-01", until="2025-03-20",
                                    arm_loss_cap_gbp=10.0, week_loss_cap_gbp=20.0, max_per_day=5, max_per_hour=2)
    with pytest.raises(ValidationError, match="cohort"):
        ExplorationConfig(enabled=True, pots={"intraday": Pot(gbp=48, max_open=8)}, arms=(_dp_arm(),), cohort=cohort)
    # in the engine: a DP arm made a cohort member anyway is refused; its learning loss cap counts every fill
    eng, pb = _dp_engine(tmp_path, [_dp_arm()], heads=_Heads(KEEP))
    assert eng.exploration is not None
    eng.exploration.cohort = frozenset({DP})
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _dp_sent(eng) and "dp_in_cohort" in _refused(eng, DP)
    # an explore-sample DP fill (never edge evidence) still counts toward the arm's loss cap (100): 99 lost + this
    # trade's £1 at the stop + £1 round trip reaches it, so the next DP order is refused at the send
    from goldbot.db import Database
    rec = exploration.ExplorationRecord(
        client_order_id="a", account_id="icm-probe", arm_id=DP, family="x", tf="15m", side=1, lots=0.01,
        signal_utc=pd.Timestamp("2025-03-03 10:00", tz="UTC"), sent_utc=pd.Timestamp("2025-03-03 10:00", tz="UTC"),
        atr_usd=5.0, stop_usd=5.0, target_usd=10.0, hold_s=3600, fill_price=2400.0, stop_loss=2.0, cost=0.5,
        exit_utc=pd.Timestamp("2025-03-03 10:30", tz="UTC"), exit_price=2399.0, exit_reason="stop", pnl=-99.0,
        evidence_class="explore_sample")
    (tmp_path / "cap").mkdir()
    with Database.open(tmp_path / "cap", "aux").write() as conn:
        exploration.LEDGER.upsert(conn, rec)
    eng2, pb2 = _dp_engine(tmp_path / "cap", [_dp_arm()], heads=_Heads(KEEP))
    exploration.on_pass(eng2, _at(eng2, pb2, CLOSE))
    assert not _dp_sent(eng2) and _refused(eng2, DP) == ["learning_loss_cap"]


# ---------------------------------------------------------------------------------------------- G8
def test_dp_template0_until_xl_signed(tmp_path, monkeypatch):
    """G8: DP trades use template 0 (the arm's own xt-v1 bracket) until xl-v1 is amended and signed for DP: a head
    asking for another template is served template 0."""
    assert exit_policy.served_template(3) == 0 and exit_policy.served_template(0) == 0
    monkeypatch.setattr(exit_policy, "XL_SIGNED_FOR_DP", True)
    assert exit_policy.served_template(3) == 3
    monkeypatch.setattr(exit_policy, "XL_SIGNED_FOR_DP", False)
    eng, pb = _dp_engine(tmp_path, [_dp_arm()], heads=_Heads(KEEP.model_copy(update={"template": 2})))
    tick = _at(eng, pb, CLOSE)
    exploration.on_pass(eng, tick)
    [row] = _dp_sent(eng)
    assert row["template"] == 0
    [tr] = [t for t in eng.open.values() if t.agent_id == exploration.PREFIX + DP]
    assert tr.sl == pytest.approx(tick.ask - 5.0, abs=0.01) and tr.tp == pytest.approx(tick.ask + 10.0, abs=0.01)


# ---------------------------------------------------------------------------------------------- quant (comment 7255018168)
def _obs_mu(tmp_path: Path, arm_id: str) -> list[tuple[int, float]]:
    """(taken, mu) of each candidate row of `arm_id` in exploration_obs."""
    import sqlite3
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        conn.row_factory = sqlite3.Row
        return [(int(r["taken"]), float(r["mu"])) for r in
                conn.execute("SELECT taken, mu FROM exploration_obs WHERE arm_id = ?", (arm_id,))]


def _dp_rows(eng: Any) -> list[dict]:
    return [d for d in eng.decisions if d.get("arm") == DP and "dp_propensity" in d
            and str(d.get("action", "")).startswith(("exploration:", "exploration_refused:"))]


REJECT = HeadOutput(keep=False, size_scale=0.5, model_version="dp-v1-test")


@pytest.mark.parametrize("case, heads, u, taken, mu", [
    ("kept", _Heads(KEEP), 0.5, 1, 1.0),
    ("rejected", _Heads(REJECT), 0.5, 0, exit_policy.EXPLORE_P),
    ("explored", _Heads(REJECT), 0.05, 1, exit_policy.EXPLORE_P),
    ("failed_closed", None, 0.0, 0, 0.0),
    ("off_demo", _Heads(KEEP), 0.0, 0, 0.0),
    ("cohort", _Heads(KEEP), 0.0, 0, 0.0),
])
def test_dp_candidate_mu(tmp_path, monkeypatch, case, heads, u, taken, mu):
    """Quant: each DP candidate's recorded mu is its propensity (1.0 kept, EXPLORE_P rejected whether or not the
    explore draw sent it, 0 when the ladder failed closed, off demo or for a cohort arm), and equals the
    `dp_propensity` its decision record journals."""
    monkeypatch.setattr(exit_policy, "explore_u", lambda cid: u)
    if case == "off_demo":
        monkeypatch.setattr(exploration.cost_probe, "_terminal_trade_mode", lambda e: "real")
    eng, pb = _dp_engine(tmp_path, [_dp_arm()], heads=heads)
    if case == "cohort":
        assert eng.exploration is not None
        eng.exploration.cohort = frozenset({DP})
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [(got_taken, got_mu)] = _obs_mu(tmp_path, DP)
    assert got_taken == taken and got_mu == pytest.approx(mu), eng.decisions
    [row] = _dp_rows(eng)
    assert row["dp_propensity"] == pytest.approx(got_mu)


def test_dp_evidence_class(tmp_path, monkeypatch):
    """Quant: a kept DP fill is `model_kept`, an explored one `explore_sample` (both NOT_EDGE_EVIDENCE); neither is
    ever the arm's role class (`learning`)."""
    from goldbot.research.evidence_exclusions import NOT_EDGE_EVIDENCE
    got: dict[str, str] = {}
    for case, heads, u in (("kept", _Heads(KEEP), 0.5), ("explored", _Heads(REJECT), 0.05)):
        monkeypatch.setattr(exit_policy, "explore_u", lambda cid, u=u: u)
        eng, pb = _dp_engine(tmp_path / case, [_dp_arm()], heads=heads)
        exploration.on_pass(eng, _at(eng, pb, CLOSE))
        [rec] = [r for r in exploration.trades(str(tmp_path / case), "icm-probe") if r.arm_id == DP]
        got[case] = str(rec.evidence_class)
    assert got == {"kept": "model_kept", "explored": "explore_sample"}
    assert set(got.values()) <= set(NOT_EDGE_EVIDENCE) and "learning" not in got.values()


def test_dp_arm_not_sr_v2_gateable(tmp_path, monkeypatch):
    """Quant: a DP arm's entries are the deep policy's alone: `arm_gateable` is False, `gate_eligible_arms` leaves it
    out (a plain learning arm beside it stays in), and the sr-v2 gate is never called for it in `_send`."""
    from types import SimpleNamespace

    from goldbot.engine import shadow_scoring
    dp, plain = _dp_arm(), _learn(OTHER)
    assert not shadow_scoring.arm_gateable(dp) and shadow_scoring.arm_gateable(plain)
    v4 = _learn(V4)
    silent = v4.model_copy(update={"spec": v4.spec.model_copy(update={"retired_day": "2025-03-02",
                                                                      "retired_rule": "test: silent base"})})
    cfg = ExplorationConfig(enabled=True, pots={"intraday": Pot(gbp=48, max_open=8)}, arms=(dp, plain, silent))
    monkeypatch.setattr(exploration, "config_for", lambda acc, **k: cfg)
    acc = SimpleNamespace(enabled=True, model_gate=True, mode="demo", exploration=SimpleNamespace(enabled=True),
                          broker="icm", account_id="icm-demo")
    assert shadow_scoring.gate_eligible_arms([acc]) == {"icm": frozenset({OTHER})}
    called: list[str] = []
    monkeypatch.setattr(shadow_scoring, "gate", lambda eng, ex, arm, s, pid: called.append(arm.arm_id))
    monkeypatch.setattr(shadow_scoring, "gate_waits", lambda *a: False)    # no vector wait: L1 reaches the gate
    eng, pb = _dp_engine(tmp_path, [dp, plain], heads=_Heads(KEEP))
    eng.cfg.model_gate = True
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert OTHER in called and DP not in called
    assert _dp_sent(eng)


@pytest.mark.parametrize("growth, realised, note", [(True, 1 / 3, ""), (False, 1.0, "min_lot_noop")])
def test_dp_realised_f_journalled(tmp_path, growth, realised, note):
    """G1 / quant: every DP order journals exactly one `exploration_dp_size` row whose realised f is the gate's own
    (`GateDecision.size_scale`, after the lot rounding, not the asked 0.5): a growth-sized order the gate sizes at
    0.03 lots, scaled to 0.01 (0.015 floored to the step: realised 1/3), and a minimum-lot order where f is a no-op."""
    eng, pb = _dp_engine(tmp_path, [_dp_arm()], heads=_Heads(KEEP))
    if growth:
        eng.gate.limits = eng.gate.limits.model_copy(update={"growth_arms": frozenset({DP})})
    seen: list[Any] = []
    check = eng.gate.check

    def spy(intent: Intent, *a: Any, **k: Any) -> Any:
        gd = check(intent, *a, **k)
        if intent.arm_id == DP:
            seen.append((gd, check(intent.model_copy(update={"size_scale": None}), *a, **k)))
        return gd

    eng.gate.check = spy
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [(gd, unscaled)] = seen
    assert gd.allowed and unscaled.allowed, gd.reasons
    [row] = [d for d in eng.decisions if d.get("action") == "exploration_dp_size"]
    assert row["realised_f"] == gd.size_scale == pytest.approx(realised) and row["note"] == note == gd.size_scale_note
    assert row["lots"] == gd.lots and gd.size_scale == pytest.approx(gd.lots / unscaled.lots)
    assert (unscaled.lots > 0.01 + 1e-9) is growth


def test_a_dp_arm_that_is_not_learning_logs_dp_not_learning(tmp_path):
    """Trading-safety LOW 1 on #554: a DP arm that is not learning class (refused at load; here forced in memory) is
    refused `dp_not_learning`, never mislabelled `dp_in_cohort`."""
    eng, pb = _dp_engine(tmp_path, [_dp_arm()], heads=_Heads(KEEP))
    _at(eng, pb, CLOSE)
    ex = eng.exploration
    assert ex is not None
    arm = ex.arms[DP]
    strategy = arm.model_copy(update={"spec": arm.spec.model_copy(update={"role": "strategy"})})
    s = exploration.Pending(arm_id=DP, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=4)
    assert exit_policy.decide(eng, ex, strategy, s, "cid") == (None, "dp_not_learning")
    assert exit_policy.decide(eng, ex, arm, s, "cid")[1] is None
    ex.cohort = frozenset({DP})
    assert exit_policy.decide(eng, ex, arm, s, "cid") == (None, "dp_in_cohort")
