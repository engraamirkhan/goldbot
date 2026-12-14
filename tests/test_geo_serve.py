"""geo-v1 serving (architecture 2026-12-11 sections 1, 3, 4 and 6, slice S3): `<ARM>GEO` learning rows decide exit
geometry, skip and size-down through `engine/geo_serve.py`, behind the RiskGate; stops are never widened, exits are
never gated, and a suspended, unloaded or corrupt model sends nothing (`geo_off:<why>`, WARN) while open trades and the
base arm go on. S1 (the model) and S2 (the store) are written in parallel: every test serves a fake of the
`geo_serve.GeoStore` / `GeoModel` interfaces.
"""
from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from goldbot.engine import exit_policy, exploration, geo_serve
from goldbot.engine.exploration import Arm
from goldbot.engine.geo_serve import GeoDecision, GeoPointer, TemplateScore
from goldbot.ops import accounts as acc_mod
from goldbot.research import arms, geo_templates, rl_exits
from goldbot.research.arms import Arm as SpecArm
from goldbot.risk.gate import Intent
from tests import test_exploration_demo_limits as tl
from tests.test_exploration_demo_limits import (
    _rules as _rules,  # noqa: F401  (autouse: the test rules, £1 at a stop)
)
from tests.test_exploration_engine import CLOSE, _actions, _at, _sent
from tests.test_geo_rows_enter import k_row as geo_k_row

GEO, BASE, OTHER = "L1GEO", "L1", "L2"
DRAWS = geo_serve.draws      # the real seeded draws (the engine tests pin the branch)
ATR = 4.0            # G1-G4 stop 4.0 (inside the arm's $5 stop), G5-G7 stop 6.0 (wider: never feasible)


# ---------------------------------------------------------------------------------------------- fakes
class FakeModel:
    """S1's served model as geo_serve reads it: fixed (mean, q20, q80) per template."""

    def __init__(self, sha: str = "a" * 64, scores: dict[int, tuple[float, float, float]] | None = None,
                 sigma_ref: float = 1.0, columns: tuple[str, ...] = ("atr14", "side", "arm", "tf", "tpl")) -> None:
        self.model_sha, self.sigma_ref, self.columns = sha, sigma_ref, columns
        self.scores = scores if scores is not None else {0: (0.05, 0.01, 0.6), 1: (0.20, 0.02, 0.6)}
        self.calls = 0

    def score(self, features: Any, *, arm_id: str, tf: str, side: int, templates: Any) -> list[TemplateScore]:
        self.calls += 1
        return [TemplateScore(template=t, mean=m, q20=a, q80=b) for t, (m, a, b) in self.scores.items()
                if t in templates]


class FakeStore:
    """S2's store as geo_serve reads it (`GeoStore`): a pointer, models by sha, the suspension and the decisions."""

    def __init__(self, model: FakeModel | None = None, verdict: str | None = "PASS") -> None:
        self.model = model if model is not None else FakeModel()
        self.pointer: GeoPointer | None = GeoPointer(model_sha=self.model.model_sha, verdict=verdict)
        self.decisions: dict[str, GeoDecision] = {}
        self.suspended_shas: set[str] = set()
        self.fail: set[str] = set()

    def _maybe(self, what: str) -> None:
        if what in self.fail:
            raise OSError(f"{what} unreadable")

    def serving(self) -> GeoPointer | None:
        self._maybe("serving")
        return self.pointer

    def load(self, model_sha: str) -> Any:
        self._maybe("load")
        return self.model

    def suspended(self, model_sha: str) -> bool:
        self._maybe("suspended")
        return model_sha in self.suspended_shas

    def decision(self, candidate_id: str) -> GeoDecision | None:
        self._maybe("decision")
        return self.decisions.get(candidate_id)

    def put_decision(self, d: GeoDecision) -> GeoDecision:
        self._maybe("put_decision")
        return self.decisions.setdefault(d.candidate_id, d)


def _vector(atr: float | None = ATR) -> Any:
    return lambda eng, ex, arm, s: {"atr14": atr, "rsi14": 50.0}


def _serve(store: FakeStore, **kw: Any) -> geo_serve.GeoServe:
    return geo_serve.GeoServe(store, "icm-probe", vector=kw.pop("vector", _vector()), **kw)


# ---------------------------------------------------------------------------------------------- engine fixtures
@pytest.fixture(autouse=True)
def _registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(arms, "_now", lambda: tl.LOAD_DAY)
    reg = tmp_path / "research_registry.jsonl"
    reg.write_text("".join(json.dumps({"config_hash": arms.learning_k_id(i, arms.arm_hash(tl._spec(i)), tl.PREREG),
                                       "family": arms.LEARNING_FAMILY}) + "\n" for i in (GEO, BASE, OTHER))
                   + json.dumps(geo_k_row()) + "\n")        # a GEO row enters only on the card's K row
    monkeypatch.setattr(arms, "REGISTRY_PATH", reg)


@pytest.fixture(autouse=True)
def _model_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every engine test draws the model branch, no pass-through, unless it says otherwise."""
    monkeypatch.setattr(geo_serve, "draws", lambda cid: (0.10, 0.5, 0.9))


def _learn(arm_id: str, **kw: Any) -> Arm:
    return Arm(spec=tl._spec(arm_id, control="C" + arm_id, **kw), style="intraday")


def _geo_arm(arm_id: str = GEO, base: str = BASE) -> Arm:
    arm = _learn(arm_id)
    return arm.model_copy(update={"spec": arm.spec.model_copy(update={"geo_policy": True, "base_arm": base})})


def _engine(tmp_path: Path, arm_list: list[Arm], serve: geo_serve.GeoServe | None) -> tuple[Any, Any]:
    ids = {a.arm_id for a in arm_list}
    for base in sorted({a.spec.base_arm for a in arm_list if a.spec.base_arm} - ids):
        b = _learn(base)                       # the GEO row's base, silent unless the test configures it
        arm_list = [*arm_list, b.model_copy(update={"spec": b.spec.model_copy(
            update={"retired_day": "2025-03-02", "retired_rule": "test: the GEO row's silent base"})})]
    controls = [tl._control("C" + a.arm_id, serves=a.arm_id) for a in arm_list if a.spec.role == "learning"]
    eng, pb = tl._engine(tmp_path, [*arm_list, *controls])
    assert eng.exploration is not None
    eng.exploration.geo = serve
    return eng, pb


def _refused(eng: Any, arm_id: str) -> list[str]:
    return [d["action"].removeprefix("exploration_refused:") for d in _actions(eng, "exploration_refused:")
            if d.get("arm") == arm_id]


def _geo_sent(eng: Any) -> list[dict]:
    return [d for d in _sent(eng) if d.get("arm") == GEO]


def _spy_gate(eng: Any) -> list[Intent]:
    seen: list[Intent] = []
    check = eng.gate.check

    def spy(intent: Intent, *a: Any, **k: Any) -> Any:
        seen.append(intent)
        return check(intent, *a, **k)

    eng.gate.check = spy
    return seen


# ---------------------------------------------------------------------------------------------- order path
@pytest.mark.parametrize("sigma_ref, f", [(1.0, 1.0), (0.5 * 0.58 / (2 * geo_serve.Z80), 0.5), (1e-6, 0.25)])
def test_geo_intent_passes_risk_gate_with_size_scale_at_most_1(tmp_path, sigma_ref, f):
    """Section 1.3: the GEO order is a `deep_policy` Intent carrying f as `size_scale` in [0.25, 1] (never above 1:
    size only scales down), with the chosen template's bracket, and it goes through `RiskGate.check`, the only path
    to an order."""
    store = FakeStore(FakeModel(sigma_ref=sigma_ref))
    eng, pb = _engine(tmp_path, [_geo_arm()], _serve(store))
    gated = _spy_gate(eng)
    tick = _at(eng, pb, CLOSE)
    exploration.on_pass(eng, tick)
    [row] = _geo_sent(eng)
    [intent] = [i for i in gated if i.arm_id == GEO]
    assert intent.deep_policy and intent.size_scale is not None and 0.25 <= intent.size_scale <= 1.0
    assert intent.size_scale == pytest.approx(f)
    [size] = [d for d in _actions(eng, "exploration_geo_size") if d["proposal"] == row["proposal"]]
    assert size["size_scale"] == pytest.approx(f) and size["note"] == ("min_lot_noop" if f < 1 else "")   # reading 4
    assert intent.atr_usd == pytest.approx(ATR)                 # G1: 1.0 x ATR, inside the arm's $5 stop
    assert row["geo_template"] == 1 and row["geo_branch"] == "model"
    [d] = store.decisions.values()
    assert d.template == 1 and d.stop_usd == pytest.approx(ATR) and d.target_usd == pytest.approx(1.5 * ATR)


def test_geo_lot_never_exceeds_arm_lot(tmp_path):
    """Quant condition on S1: net R is in units of the arm's own stop at a fixed lot, so a template with a tighter stop
    than the arm's never raises the lot. The GEO Intent's lot ceiling is its minimum lot (the arm's lot is never
    below it), even on a growth-sized row whose rooms would buy more lots at the tighter stop."""
    eng, pb = _engine(tmp_path, [_geo_arm()], _serve(FakeStore()))
    eng.gate.limits = eng.gate.limits.model_copy(update={"growth_arms": frozenset({GEO}), "risk_per_trade": 0.05})
    gated = _spy_gate(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [geo] = [i for i in gated if i.arm_id == GEO]
    assert geo.volume_max == pytest.approx(geo.volume_min) and geo.atr_usd < 5.0      # a tighter stop, no more lots
    assert _geo_sent(eng)
    [g_fill] = [t for t in eng.open.values() if t.agent_id == exploration.PREFIX + GEO]
    assert g_fill.lots == pytest.approx(geo.volume_min)          # the minimum lot: never above the arm's own lot


def test_the_stop_cap_goes_to_the_order_core_and_the_geo_stop_is_journalled(tmp_path, monkeypatch):
    """Trading-safety LOW-2: `intent` returns the d_cap it checked and the order core gets it as `max_stop` (a stop the
    gate floors past it is refused there too), as on the DP path. INFO-5: the journalled `stop_usd` is the GEO stop."""
    eng, pb = _engine(tmp_path, [_geo_arm()], _serve(FakeStore()))
    seen: list[Any] = []
    place = exploration.cost_probe._place

    def spy(e: Any, db: Any, intent: Any, *a: Any, **k: Any) -> Any:
        if intent.arm_id == GEO:
            seen.append((e.gate.max_stop_distance(intent, e.state), k.get("max_stop")))
        return place(e, db, intent, *a, **k)

    monkeypatch.setattr(exploration.cost_probe, "_place", spy)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [(d_cap, max_stop)] = seen
    assert max_stop is not None and max_stop == pytest.approx(d_cap)
    [row] = _geo_sent(eng)
    assert row["stop_usd"] == pytest.approx(ATR)


def test_a_geo_row_loads_only_on_a_demo_icm_geo_policy_account():
    """Trading-safety LOW-3: `exploration.config_for` refuses an `<ARM>GEO` row at load unless the account is demo,
    icm and sets `geo_policy` (`geo_serve.check_row`)."""
    import inspect
    base: dict[str, Any] = dict(account_id="x", broker="icm", server="s", login=None, terminal_path="t",
                                server_tz="UTC", symbol="XAUUSD", magic_base=1, enabled=True, mode="demo")
    ok = acc_mod.Account(**base, geo_policy=True)
    spec = _geo_arm().spec
    geo_serve.check_row(ok, spec)
    geo_serve.check_row(acc_mod.Account(**base), tl._spec(OTHER))            # not a GEO row: nothing to check
    for acc in (acc_mod.Account(**base), ok.model_copy(update={"mode": "live"}),
                ok.model_copy(update={"broker": "vantage"})):
        with pytest.raises(ValueError, match="GEO row"):
            geo_serve.check_row(acc, spec)
    assert "geo_serve.check_row(acc, spec)" in inspect.getsource(exploration.config_for)


def test_the_unwired_warn_is_rate_limited_per_arm(tmp_path, caplog):
    """INFO-5: with no serving object, a GEO row's `geo_off:not_loaded` WARN is logged once per arm per WARN_EVERY_S,
    never on every signal; every refusal is still journalled."""
    eng, pb = _engine(tmp_path, [_geo_arm()], None)
    _at(eng, pb, CLOSE)
    assert eng.exploration is not None
    s = exploration.Pending(arm_id=GEO, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=4)
    with caplog.at_level(logging.WARNING, logger="goldbot.geo_serve"):
        for i in range(3):
            r = geo_serve.decide(eng, eng.exploration, _ps(), eng.exploration.arms[GEO], s, f"cid-{i}", {})
            assert r.refusal == geo_serve.OFF + "not_loaded"
    assert caplog.text.count("geo-v1 sends nothing") == 1


def test_the_geo_order_carries_the_templates_sl_and_tp(tmp_path):
    """SL and TP are attached at entry (section 1.5): the request's stop and target are the chosen template's."""
    eng, pb = _engine(tmp_path, [_geo_arm()], _serve(FakeStore()))
    seen: list[Any] = []
    place = pb.place_order

    def spy(req: Any) -> Any:
        if req.client_order_id in eng._orders and eng._orders[req.client_order_id].agent_id == exploration.PREFIX + GEO:
            seen.append(req)
        return place(req)

    pb.place_order = spy
    tick = _at(eng, pb, CLOSE)
    exploration.on_pass(eng, tick)
    [req] = seen
    assert req.sl == pytest.approx(tick.ask - ATR, abs=0.01) and req.tp == pytest.approx(tick.ask + 1.5 * ATR, abs=0.01)


def test_a_template_wider_than_the_arms_stop_is_never_chosen():
    """Reading 1, "stop never widened": G5-G7 (1.5 x ATR = 6) are wider than the arm's $5 stop, so they are removed
    before they are scored or drawn, however good the model says they are; G0 is always there."""
    feas = geo_serve.brackets(arm_stop=5.0, arm_target=10.0, atr=ATR)
    assert sorted(feas) == [0, 1, 2, 3, 4]
    assert all(stop <= 5.0 for stop, _ in feas.values())
    scores = {t: TemplateScore(template=t, mean=0.1 * t, q20=0.01, q80=0.5) for t in range(8)}
    c = geo_serve.choose(scores, feas, (0.1, 0.99, 0.9), sigma_ref=1.0)
    assert c.template == 4
    assert sorted(geo_serve.brackets(arm_stop=5.0, arm_target=10.0, atr=None)) == [0]     # no ATR: G0 only
    rnd = geo_serve.choose(scores, feas, (0.99, 0.999, 0.9), sigma_ref=1.0)
    assert rnd.branch == "random" and rnd.template in feas


def test_template_above_the_stop_cap_is_refused_not_widened(tmp_path):
    """Section 1.3: the existing `exit_policy.feasible` mask runs on the chosen bracket against
    `RiskGate.max_stop_distance` (no ADR 0097 demo exception): above it the GEO row is refused, never sent wider."""
    eng, pb = _engine(tmp_path, [_geo_arm()], _serve(FakeStore()))
    eng.gate.limits = eng.gate.limits.model_copy(update={"risk_per_trade": 0.0002, "demo_unlimited": True})
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _geo_sent(eng) and _refused(eng, GEO) == [geo_serve.STOP_CAP]


# ---------------------------------------------------------------------------------------------- demo fence
def test_off_demo_sends_nothing(tmp_path, caplog, monkeypatch):
    """Section 4: "not demo now" sends nothing on the GEO row (`geo_off:not_demo`, WARN); the model is never asked,
    no decision is written, and the other arms go on."""
    store = FakeStore()
    eng, pb = _engine(tmp_path, [_geo_arm(), _learn(OTHER)], _serve(store))
    monkeypatch.setattr(exploration.cost_probe, "_terminal_trade_mode", lambda e: "real")
    gated = _spy_gate(eng)
    with caplog.at_level(logging.WARNING, logger="goldbot.geo_serve"):
        exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _geo_sent(eng) and _refused(eng, GEO) == [geo_serve.OFF + "not_demo"]
    assert store.model.calls == 0 and not store.decisions
    assert not any(i.arm_id == GEO for i in gated)
    assert "not demo" in caplog.text


def test_real_money_account_refused_at_load():
    """Real money never serves geo-v1: `geo_serve.load` refuses a live account (and any broker but icm, reading 6),
    and `geo_policy: true` on a live account fails at load."""
    base: dict[str, Any] = dict(account_id="x", broker="icm", server="s", login=None, terminal_path="t",
                                server_tz="UTC", symbol="XAUUSD", magic_base=1, enabled=True, mode="live")
    with pytest.raises(ValidationError, match="geo_policy"):
        acc_mod.Account(**base, geo_policy=True)
    with pytest.raises(ValidationError, match="geo_policy"):
        acc_mod.Account(**{**base, "mode": "demo", "broker": "vantage"}, geo_policy=True)
    demo = acc_mod.Account(**{**base, "mode": "demo"}, geo_policy=True)
    assert geo_serve.load(demo, FakeStore()).on
    with pytest.raises(ValueError, match="real money"):
        geo_serve.load(demo.model_copy(update={"mode": "live"}), FakeStore())
    with pytest.raises(ValueError, match="geo_policy"):
        geo_serve.load(demo.model_copy(update={"geo_policy": False}), FakeStore())
    with pytest.raises(ValueError, match="icm"):
        geo_serve.load(demo.model_copy(update={"broker": "vantage"}), FakeStore())


def test_geo_policy_is_off_on_every_account_since_the_close_and_only_the_five_retired_geo_rows_carry_it():
    """S3 shipped the plumbing with geo-v1 off everywhere; S4 switched on icm-probe and the five GEO rows. geo-v1
    closed 2026-12-12 on its history read ABSTAIN (prereg section 5, no serving): no account serves it, the five rows
    stay in the spec (retired) and no discovered (spec_rule) row carries it."""
    assert not any(a.geo_policy for a in acc_mod.load_accounts().values())
    assert {r.id for r in arms.load_arms(exploration.SPEC_PATH, check_hash=False) if r.geo_policy} == {"Z9DGEO", "Z10DGEO", "Z5PGEO", "Z3DGEO", "RBR15GEO"}
    assert not any(r.geo_policy for r in arms.load_arms(exploration.SPEC_ARMS_PATH, check_hash=False))


# ---------------------------------------------------------------------------------------------- shadow and fail-closed
@pytest.mark.parametrize("u0", [0.10, 0.80, 0.95], ids=["model_draw", "control_draw", "random_draw"])
def test_a_shadow_pointer_scores_every_candidate_on_the_model_branch_and_sends_nothing_even_under_pass(
        tmp_path, monkeypatch, u0):
    """Quant ruling 2026-12-11 (shadow bootstrap): a SHADOW model scores every GEO candidate without the split
    (branch model, p_action 1, shadow, its model_sha logged), never sends, never sizes and never moves a stop, even
    when the history gate is PASS; the base arm is untouched."""
    monkeypatch.setattr(geo_serve, "draws", lambda cid: (u0, 0.5, 0.9))
    store = FakeStore(verdict="PASS")
    store.pointer = GeoPointer(model_sha=store.model.model_sha, verdict="PASS", state="shadow")
    eng, pb = _engine(tmp_path, [_geo_arm(), _learn(OTHER)], _serve(store))
    gated = _spy_gate(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _geo_sent(eng) and _refused(eng, GEO) == [geo_serve.SHADOW]
    assert not any(i.arm_id == GEO for i in gated)                         # never reached the RiskGate
    [d] = store.decisions.values()
    assert (d.branch, d.p_action, d.shadow, d.sends, d.pointer) == ("model", 1.0, True, False, "shadow")
    assert d.template == 1 and d.keep and not d.explored and d.model_sha == store.model.model_sha
    assert not any(t.agent_id == exploration.PREFIX + GEO for t in eng.open.values())
    assert [x["arm"] for x in _sent(eng) if x["arm"] == OTHER] == [OTHER]


def test_a_held_pointer_sends_nothing_and_writes_no_decision_even_under_pass(tmp_path):
    """The rate tripwire (card section 10a): while held, GEO rows serve G0 with no sends; the base arm goes on."""
    store = FakeStore(verdict="PASS")
    store.pointer = GeoPointer(model_sha=store.model.model_sha, verdict="PASS", held=True)
    eng, pb = _engine(tmp_path, [_geo_arm(), _learn(OTHER)], _serve(store))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _geo_sent(eng) and _refused(eng, GEO) == [geo_serve.OFF + "rate_hold"]
    assert store.decisions == {} and [x["arm"] for x in _sent(eng) if x["arm"] == OTHER] == [OTHER]


def test_a_shadow_pointer_records_the_models_skip_as_a_skip():
    scores = {0: TemplateScore(template=0, mean=0.05, q20=-0.2, q80=0.6),
              1: TemplateScore(template=1, mean=0.10, q20=-0.1, q80=0.6)}
    c = geo_serve.shadow_choice(scores, {0: (5.0, 7.5), 1: (4.0, 6.0)}, sigma_ref=1.0)
    assert (c.branch, c.template, c.keep, c.sends, c.p_action, c.explored) == ("model", None, False, False, 1.0, False)


@pytest.mark.parametrize("verdict", [None, "NULL", "ABSTAIN", "HARMFUL"])
def test_before_history_pass_geo_rows_log_decisions_and_send_nothing(tmp_path, verdict):
    """Reading 5: before the history PASS the GEO row writes its decision (so the shadow read has it) and sends
    nothing; the base arm is unaffected."""
    store = FakeStore(verdict=verdict)
    eng, pb = _engine(tmp_path, [_geo_arm(), _learn(OTHER)], _serve(store))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _geo_sent(eng) and _refused(eng, GEO) == [geo_serve.SHADOW]
    [d] = store.decisions.values()
    assert d.shadow and d.template == 1
    assert [x["arm"] for x in _sent(eng) if x["arm"] == OTHER] == [OTHER]


@pytest.mark.parametrize("case, why", [
    ("no_pointer", "no_pointer"),
    ("pointer_unreadable", "pointer_unreadable"),
    ("artifact", "artifact:OSError"),
    ("sha_mismatch", "sha_mismatch"),
    ("column_cap", "column_cap"),
    ("suspended", "suspended"),
    ("suspension_unreadable", "suspension_unreadable"),
    ("decisions_unreadable", "decisions_unreadable"),
    ("decision_unwritable", "decision_unwritable"),
    ("no_vector", "no_vector"),
    ("score_failed", "score_failed"),
    ("not_loaded", "not_loaded"),
])
def test_corrupt_artifact_or_unreadable_suspension_sends_nothing(tmp_path, caplog, case, why):
    """Section 4, "serving fails closed": a missing or corrupt pointer or artifact, a sha mismatch, an unreadable
    suspension or decision table, no vector or a failed or non-finite score sends nothing on the GEO row
    (`geo_off:<why>`, WARN, counted); the other arms send."""
    store = FakeStore()
    serve: geo_serve.GeoServe | None = _serve(store)
    if case == "no_pointer":
        store.pointer = None
    elif case == "pointer_unreadable":
        store.fail.add("serving")
    elif case == "artifact":
        store.fail.add("load")
    elif case == "sha_mismatch":
        store.model.model_sha = "b" * 64
    elif case == "column_cap":
        store.model.columns = tuple(f"c{i}" for i in range(41))
    elif case == "suspended":
        store.suspended_shas.add(store.model.model_sha)
    elif case == "suspension_unreadable":
        store.fail.add("suspended")
    elif case == "decisions_unreadable":
        store.fail.add("decision")
    elif case == "decision_unwritable":
        store.fail.add("put_decision")
    elif case == "no_vector":
        serve = _serve(store, vector=lambda *a: None)
    elif case == "score_failed":
        store.model.scores = {0: (math.nan, 0.0, 1.0), 1: (0.2, 0.02, 0.6)}
    elif case == "not_loaded":
        serve = None
    eng, pb = _engine(tmp_path, [_geo_arm(), _learn(OTHER)], serve)
    gated = _spy_gate(eng)
    with caplog.at_level(logging.WARNING, logger="goldbot.geo_serve"):
        exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _geo_sent(eng) and _refused(eng, GEO) == [geo_serve.OFF + why]
    assert not any(i.arm_id == GEO for i in gated)
    assert [x["arm"] for x in _sent(eng) if x["arm"] == OTHER] == [OTHER]
    assert "geo-v1" in caplog.text
    if serve is not None:
        assert serve.counts[why] == 1


def test_restart_replays_recorded_decision(tmp_path):
    """Section 1.4: the decision is written once, keyed by the candidate id, before the claim; a restart replays the
    recorded decision and never redraws it, even when the served model now scores otherwise."""
    store = FakeStore()
    serve = _serve(store)
    eng, pb = _engine(tmp_path, [_geo_arm()], serve)
    tick = _at(eng, pb, CLOSE)
    s = exploration.Pending(arm_id=GEO, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=4)
    assert eng.exploration is not None
    arm = eng.exploration.arms[GEO]
    first = geo_serve.decide(eng, eng.exploration, _ps(), arm, s, "cid-1", {})
    assert first.refusal is None and first.decision is not None and first.decision.template == 1
    # the restart: a new serving object, a model that would now pick template 3 and draw the random branch
    store.model.scores = {0: (0.05, 0.01, 0.6), 3: (0.9, 0.5, 0.9)}
    calls = store.model.calls
    again = geo_serve.decide(eng, eng.exploration, _ps(), arm, s, "cid-1", {})
    fresh = _serve(store)
    eng.exploration.geo = fresh
    replay = geo_serve.decide(eng, eng.exploration, _ps(), arm, s, "cid-1", {})
    assert again.decision == first.decision and replay.decision == first.decision
    assert store.model.calls == calls                     # the model is never asked again for a recorded candidate
    assert list(store.decisions) == ["cid-1"]
    del tick


def test_a_decision_written_by_another_sender_first_wins(tmp_path):
    """Write-once: when the row is already there (a concurrent decide, a crash after the write), the stored row is
    the one acted on."""
    store = FakeStore()
    eng, pb = _engine(tmp_path, [_geo_arm()], _serve(store))
    _at(eng, pb, CLOSE)
    assert eng.exploration is not None
    s = exploration.Pending(arm_id=GEO, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=4)
    first = geo_serve.decide(eng, eng.exploration, _ps(), eng.exploration.arms[GEO], s, "cid-2", {})
    assert first.decision is not None
    other = first.decision.model_copy(update={"template": 0, "stop_usd": 5.0, "target_usd": 10.0})
    store.decisions["cid-3"] = other
    got = geo_serve.decide(eng, eng.exploration, _ps(), eng.exploration.arms[GEO], s, "cid-3", {})
    assert got.decision == other


class _P:
    mu: float | None = None


def _ps() -> Any:
    return _P()


# ---------------------------------------------------------------------------------------------- family (rl-v1 card 7)
def test_base_claim_refuses_geo_sender(tmp_path):
    """One candidate, one order: the base row decides first and sends; the GEO row (rank after base, DP and RL) is
    refused `candidate_claimed:<base>` before the RiskGate, and the model is never asked."""
    store = FakeStore()
    eng, pb = _engine(tmp_path, [_geo_arm(), _learn(BASE)], _serve(store))
    gated = _spy_gate(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert [x["arm"] for x in _sent(eng) if not x["arm"].startswith("C")] == [BASE]
    assert _refused(eng, GEO) == [exit_policy.CLAIMED + BASE]
    assert not any(i.arm_id == GEO for i in gated)
    assert exit_policy.rank(_geo_arm()) == exit_policy.SENDERS.index("geo") == 3


# ---------------------------------------------------------------------------------------------- propensities
def test_propensity_logged_for_model_control_random_and_pass_through():
    """Section 5, "Demo forward read": served split 0.72 model, 0.20 G0, 0.08 random (a uniform feasible template),
    from the sha-seeded draws; 10 % pass-through of model skips. Every branch logs P(send | x) and P(its action | x)."""
    feas = geo_serve.brackets(arm_stop=5.0, arm_target=10.0, atr=ATR)        # 5 feasible templates
    keep = {0: TemplateScore(template=0, mean=0.0, q20=-0.1, q80=0.4),
            1: TemplateScore(template=1, mean=0.3, q20=0.05, q80=0.7)}
    skip = {t: v.model_copy(update={"q20": -0.2}) for t, v in keep.items()}
    m = geo_serve.choose(keep, feas, (0.10, 0.5, 0.5), sigma_ref=1.0)
    assert (m.branch, m.template, m.sends, m.keep, m.explored) == ("model", 1, True, True, False)
    assert m.p_send == pytest.approx(1.0) and m.p_action == pytest.approx(0.72 + 0.08 / 5)
    c = geo_serve.choose(skip, feas, (0.80, 0.5, 0.5), sigma_ref=1.0)
    assert (c.branch, c.template, c.sends, c.size_scale) == ("control", 0, True, 1.0)
    assert c.p_send == pytest.approx(0.20 + 0.08 + 0.72 * 0.10) and c.p_action == pytest.approx(0.20 + 0.08 / 5)
    r = geo_serve.choose(skip, feas, (0.95, 0.5, 0.5), sigma_ref=1.0)
    assert r.branch == "random" and r.template == sorted(feas)[2] and r.size_scale == 1.0
    assert r.p_action == pytest.approx(0.08 / 5)
    p = geo_serve.choose(skip, feas, (0.10, 0.5, 0.05), sigma_ref=1.0)
    assert (p.branch, p.sends, p.explored, p.template) == ("model", True, True, 1)
    assert p.p_action == pytest.approx(0.72 * 0.10 + 0.08 / 5)
    s = geo_serve.choose(skip, feas, (0.10, 0.5, 0.5), sigma_ref=1.0)
    assert (s.branch, s.sends, s.template) == ("model", False, None)
    assert s.p_action == pytest.approx(0.72 * 0.90) and s.p_send == pytest.approx(c.p_send)
    # the draws are the candidate's own, seeded: a replay draws the same
    assert DRAWS("x") == DRAWS("x") and DRAWS("x") != DRAWS("y")
    assert all(0.0 <= u < 1.0 for u in DRAWS("x"))


def test_psi_drift_caps_size_at_half():
    """Reading 7: PSI > 0.25 on a model column caps f at 0.5 (DESIGN "Drift and health")."""
    feas = geo_serve.brackets(arm_stop=5.0, arm_target=10.0, atr=ATR)
    keep = {1: TemplateScore(template=1, mean=0.3, q20=0.05, q80=0.07)}
    assert geo_serve.choose(keep, feas, (0.1, 0.5, 0.5), sigma_ref=1.0).size_scale == 1.0
    assert geo_serve.choose(keep, feas, (0.1, 0.5, 0.5), sigma_ref=1.0, f_cap=0.5).size_scale == 0.5


@pytest.mark.parametrize("u, taken, mu", [((0.10, 0.5, 0.9), 0, 0.352), ((0.10, 0.5, 0.05), 1, 0.352),
                                          ((0.80, 0.5, 0.9), 1, 0.352)])
def test_a_skipped_candidates_row_carries_its_propensity(tmp_path, monkeypatch, u, taken, mu):
    """The candidate row's mu is P(send | x): a model skip refused `geo_skip:` keeps 0.352 (0.20 + 0.08 + 0.72 x
    0.10), as do the pass-through and the control that sent it."""
    from tests.test_dp_serving_guarantees import _obs_mu
    monkeypatch.setattr(geo_serve, "draws", lambda cid: u)
    store = FakeStore(FakeModel(scores={0: (0.0, -0.3, 0.3), 1: (0.1, -0.2, 0.4)}))
    eng, pb = _engine(tmp_path, [_geo_arm()], _serve(store))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [(got_taken, got_mu)] = _obs_mu(tmp_path, GEO)
    assert got_taken == taken and got_mu == pytest.approx(mu), eng.decisions


# ---------------------------------------------------------------------------------------------- the geo-v1 mover
def _open_geo(tmp_path: Path, template: int, *, serve: geo_serve.GeoServe | None = None) -> tuple[Any, Any, int]:
    """An engine with one open GEO ticket whose recorded decision is `template`."""
    store = FakeStore(FakeModel(scores={0: (0.05, 0.01, 0.6), template: (0.5, 0.1, 0.6)}))
    serve = serve if serve is not None else _serve(store)
    eng, pb = _engine(tmp_path, [_geo_arm()], serve)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [pid] = [p for p, t in eng.open.items() if t.agent_id == exploration.PREFIX + GEO]
    return eng, pb, pid


def _path(eng: Any, entry: float, highs: list[float]) -> pd.DataFrame:
    """1m bars from the decision close whose high (bid and ask alike) walks through `highs`, low a cent under entry."""
    ts = pd.date_range(CLOSE, periods=len(highs), freq="1min", tz="UTC")
    lo = entry - 0.01
    return pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1),
                         **{f"{q}_{k}": v for q in ("bid", "ask") for k, v in
                            (("open", [entry] * len(highs)), ("high", highs), ("low", [lo] * len(highs)),
                             ("close", [entry] * len(highs)))},
                         "tick_count": 10, "spread_mean": 0.0, "spread_max": 0.0})


def test_suspended_model_still_trails_open_ticket(tmp_path, monkeypatch):
    """Section 1.5: the mover needs no model. With the model suspended (and then with its artifact unreadable) an open
    G1 ticket (break-even at +1 R) still has its stop moved to the entry once +1 R was reached."""
    eng, pb, pid = _open_geo(tmp_path, 1)
    tr = eng.open[pid]
    assert eng.exploration is not None
    serve = eng.exploration.geo
    serve.store.suspended_shas.add(serve.store.model.model_sha)
    serve.store.fail.add("load")
    serve._at = None                                    # the next read sees the suspension
    entry, risk = float(tr.open_price), ATR
    moved: list[float] = []
    monkeypatch.setattr(eng, "_tighten_stop", lambda p, t, pos, sl: moved.append(sl))
    complete = _path(eng, entry, [entry + 0.5, entry + risk + 0.1, entry + 0.2])
    geo_serve.trail(eng, eng.exploration, complete, CLOSE + pd.Timedelta(minutes=3))
    assert moved == [pytest.approx(entry, abs=0.006)]          # the instrument's digits
    # no serving object loads (a load refused or not wired): the store-only reader keeps break-even running
    store = eng.exploration.geo.store
    eng.exploration.geo, eng.exploration.geo_store = None, store
    moved.clear()
    geo_serve.trail(eng, eng.exploration, complete, CLOSE + pd.Timedelta(minutes=3))
    assert moved == [pytest.approx(entry, abs=0.006)]
    # nothing to read the template from at all: the broker stops stand, nothing raises
    eng.exploration.geo_store = None
    moved.clear()
    geo_serve.trail(eng, eng.exploration, complete, CLOSE + pd.Timedelta(minutes=3))
    assert moved == []


def test_trail_measures_the_excursion_from_the_fill_not_the_decision_close(tmp_path, monkeypatch):
    """Trading-safety LOW-4: a high between the decision close and the fill was never the trade's; break-even arms only
    on bars that open at or after max(decision close, fill)."""
    eng, pb, pid = _open_geo(tmp_path, 1)
    tr = eng.open[pid]
    assert eng.exploration is not None
    entry = float(tr.open_price)
    tr.opened_utc = CLOSE + pd.Timedelta(minutes=2)              # filled two minutes after the decision close
    moved: list[float] = []
    monkeypatch.setattr(eng, "_tighten_stop", lambda p, t, pos, sl: moved.append(sl))
    before_fill = _path(eng, entry, [entry + ATR + 0.5, entry + ATR + 0.5, entry + 0.2, entry + 0.3])
    geo_serve.trail(eng, eng.exploration, before_fill, CLOSE + pd.Timedelta(minutes=4))
    assert moved == []
    after_fill = _path(eng, entry, [entry + 0.1, entry + 0.1, entry + 0.2, entry + ATR + 0.1])
    geo_serve.trail(eng, eng.exploration, after_fill, CLOSE + pd.Timedelta(minutes=4))
    assert moved == [pytest.approx(entry, abs=0.006)]


def test_trail_never_loosens_stop(tmp_path, monkeypatch):
    """The `geo-v1` mover only ratchets: a trail level below the stop in force is never sent, and the level itself is
    monotone in the best excursion (bar for bar `rl_exits.fixed_template`'s rule)."""
    eng, pb, pid = _open_geo(tmp_path, 2)                # G2: 1.0 x ATR stop, ATR trail
    tr = eng.open[pid]
    assert eng.exploration is not None
    entry = float(tr.open_price)
    moved: list[float] = []
    monkeypatch.setattr(eng, "_tighten_stop", lambda p, t, pos, sl: moved.append(sl))
    complete = _path(eng, entry, [entry + 0.5 * ATR, entry + 1.6 * ATR])
    geo_serve.trail(eng, eng.exploration, complete, CLOSE + pd.Timedelta(minutes=2))
    assert moved == [pytest.approx(entry + 0.6 * ATR, abs=0.006)]      # best 1.6 R - trail 1.0 R
    tr.sl = entry + 0.9 * ATR                                   # already tighter than the trail
    moved.clear()
    geo_serve.trail(eng, eng.exploration, complete, CLOSE + pd.Timedelta(minutes=2))
    assert moved == []
    g2 = geo_templates.TEMPLATES[2]
    levels = [geo_templates.stop_level_r(g2, b) for b in np.linspace(-1, 3, 41)]
    assert all(b >= a for a, b in zip(levels, levels[1:], strict=False)) and min(levels) == -1.0


def test_live_stop_rule_is_the_history_replay_rule():
    """Train and serve on one rule: walking a path with `stop_level_r` from earlier bars exits where
    `rl_exits.fixed_template` (the labeller's replay) exits, for every template."""
    rng = np.random.default_rng(7)
    from goldbot.research.rl_sim import SimCosts
    costs = SimCosts.w2()
    for _ in range(40):
        steps = rng.normal(0.05, 0.6, 30)
        close = np.cumsum(steps)
        hi, lo = close + np.abs(rng.normal(0, 0.3, 30)), close - np.abs(rng.normal(0, 0.3, 30))
        op = np.concatenate([[0.0], close[:-1]])
        hi, lo = np.maximum(hi, np.maximum(op, close)), np.minimum(lo, np.minimum(op, close))
        ep = rl_exits.Episode(open_r=op, high_r=hi, low_r=lo, close_r=close, swap_r=np.zeros(30), k=0.0, day="d",
                              weight=1.0, decision_utc=CLOSE, end_utc=CLOSE)
        for t in geo_templates.TEMPLATES[1:]:
            want = rl_exits.fixed_template(ep, geo_templates.as_dense(t, 2.0), costs=costs)
            best, got = -np.inf, None
            for j in range(30):
                st = geo_templates.stop_level_r(t, best)
                if op[j] <= st:
                    got = op[j]
                elif lo[j] <= st:
                    got = st
                elif hi[j] >= float(t.target_r or 0):
                    got = float(t.target_r or 0)
                elif j == 29:
                    got = close[j]
                if got is not None:
                    break
                best = max(best, hi[j])
            assert got == pytest.approx(want), (t, want, got)


def test_one_stop_mover_per_geo_ticket(tmp_path, monkeypatch):
    """dp-v1 G3 for GEO tickets: exactly one stop-mover, `geo-v1`; the H-80 runner trail never moves a GEO ticket even
    when its rule is a runner; a GEO row never pyramids (refused at load) and never runs a runner rule."""
    geo = _geo_arm()
    assert exit_policy.stop_mover(geo) == geo_serve.GEO_MOVER
    assert not exit_policy.may_move_stop(geo, exit_policy.H80_TRAIL)
    with pytest.raises(ValidationError, match="pyramid"):
        Arm(spec=geo.spec, style="intraday", adds=1)
    with pytest.raises(exit_policy.StopOwnerConflict):
        exit_policy.assert_single_mover([geo.model_construct(**{**dict(geo), "adds": 1})])
    monkeypatch.setattr(exploration, "_is_runner", lambda arm: True)
    assert exit_policy.stop_mover(geo) == geo_serve.GEO_MOVER
    eng, pb, pid = _open_geo(tmp_path, 1)
    from goldbot.research import arm_rules_clock_box as K
    monkeypatch.setattr(K, "runner_stop_at", lambda path, closes, entry, side, *a: entry + side * 10.0)
    monkeypatch.setattr(exploration, "_runner_terms", lambda *a: (CLOSE, 2400.0, 0.5))
    moved: list[int] = []
    monkeypatch.setattr(eng, "_tighten_stop", lambda p, *a: moved.append(p))
    monkeypatch.setattr(geo_serve, "trail", lambda *a: None)    # the H-80 trail alone
    exploration.trail(eng, CLOSE + pd.Timedelta(minutes=15))
    assert pid not in moved


def test_a_geo_row_is_a_learning_row_with_its_base_and_no_runner():
    """Load refusals of the `<ARM>GEO` row (research/arms.py): role learning, the GEO suffix, an explicit base_arm,
    one policy per row."""
    spec = tl._spec(GEO)
    ok = spec.model_copy(update={"geo_policy": True, "base_arm": BASE})
    assert SpecArm.model_validate(ok.model_dump()).geo_policy
    with pytest.raises(ValidationError, match="base_arm"):
        SpecArm.model_validate({**ok.model_dump(), "base_arm": None})
    with pytest.raises(ValidationError, match="GEO"):
        SpecArm.model_validate({**ok.model_dump(), "id": "L1X"})
    with pytest.raises(ValidationError, match="learning"):
        SpecArm.model_validate({**ok.model_dump(), "role": "strategy", "learning": None})
    with pytest.raises(ValidationError, match="never both"):
        SpecArm.model_validate({**ok.model_dump(), "deep_policy": True})
