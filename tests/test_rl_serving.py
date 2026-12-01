"""rl-v1 serving on the engine (H-112, docs/research/prereg-2026-11-30-rl-v1.md sections 3, 7, 7a R1-R12, 7c, 9;
TRACEABILITY R201 slice A; goldbot/engine/rl_serve.py). Each 7a guarantee's named test is here. Nothing is switched
on in the repo: no account names an `rl_policy` variant, so every test that decides an RL candidate sets the engine's
`rl_variant`, publishes a posterior of its own and serves stub PCs.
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

from goldbot.engine import exit_policy, exploration, rl_serve
from goldbot.engine.exploration import Arm, ExplorationConfig, Pending
from goldbot.ops import accounts as acc_mod
from goldbot.ops.services import engine as svc
from goldbot.research import arms
from goldbot.research import rl_posterior as P
from goldbot.risk.gate import Intent, RiskGate, RiskLimits
from tests import test_exploration_demo_limits as tl
from tests.test_dp_serving_guarantees import _dp_engine, _gate, _intent, _learn, _refused, _state
from tests.test_exploration_demo_limits import (
    _rules as _rules,  # noqa: F401  (autouse: the test rules, £1 at a stop)
)
from tests.test_exploration_engine import CLOSE, _at, _sent

BASE, RL, OTHER = "L1", "L1RL", "L2"
COLUMNS = ("arm:L1", "pc1", "side_pc1", "pc2", "side_pc2", "pc3", "pc4")
NOW = pd.Timestamp("2026-11-30 10:00", tz="UTC")


@pytest.fixture(autouse=True)
def _registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The learning arms' K rows in a registry of the test's own (overrides the imported modules' fixtures)."""
    monkeypatch.setattr(arms, "_now", lambda: tl.LOAD_DAY)
    reg = tmp_path / "research_registry.jsonl"
    reg.write_text("".join(json.dumps({"config_hash": arms.learning_k_id(i, arms.arm_hash(tl._spec(i)), tl.PREREG),
                                       "family": arms.LEARNING_FAMILY}) + "\n" for i in (BASE, RL, OTHER)))
    monkeypatch.setattr(arms, "REGISTRY_PATH", reg)


@pytest.fixture(autouse=True)
def _no_explore(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Thompson action, not an explore draw, unless a test says otherwise."""
    monkeypatch.setattr(P, "explore_u", lambda cid, variant: 0.99)


# ---------------------------------------------------------------------------------------------- fixtures
def _rl(base: str = BASE, arm_id: str = RL) -> Arm:
    arm = _learn(arm_id, loss_cap=130.0)
    return arm.model_copy(update={"spec": arm.spec.model_copy(update={"rl_policy": True, "base_arm": base})})


def _post(*, take: bool = True, account: str = "icm-probe", variant: P.Variant = "A",
          broker: str = "icm") -> P.Posterior:
    """A degenerate posterior (zero covariance: every draw is its mean): take at f 1 (`take`) or skip everything."""
    m = 5.0 if take else -5.0
    d = len(COLUMNS)
    zero = tuple(tuple(0.0 for _ in range(d)) for _ in range(d))
    acts = tuple(P.ActionPosterior(f=f, mean=(m * f, *(0.0,) * (d - 1)), cov=zero, sigma2=1.0,
                                   es=-1.0 if variant == "B" else None, n_rows=10, prior_rows=5.0)
                 for f in (0.25, 0.5, 1.0))
    return P.Posterior(account_id=account, broker=broker, variant_id=variant, as_of_utc=CLOSE - pd.Timedelta(hours=2),
                       columns=COLUMNS, actions=acts)


class _Pcs:
    """A stub of dp-v1's served PCs (`DpServe.pcs`)."""

    def __init__(self, value: Any = 0.1) -> None:
        self.value = value
        self.calls: list[str] = []

    def pcs(self, arm_id: str, s: Any) -> np.ndarray | None:
        self.calls.append(arm_id)
        return None if self.value is None else np.full(24, float(self.value))


def _engine(tmp_path: Path, arm_list: list[Arm], *, post: P.Posterior | None = None, published: pd.Timestamp | None = None,
            variant: str | None = "A", pcs: Any = None, **kw: Any) -> tuple[Any, Any]:
    eng, pb = _dp_engine(tmp_path, arm_list, heads=None, flag=False, **kw)
    eng.cfg.rl_variant = variant
    ex = eng.exploration
    assert ex is not None
    ex.dp_serve = _Pcs() if pcs is None else pcs
    if post is not None:
        P.publish(ex.db, post, preserve_ok=True, parent_sha=None, now=published or CLOSE - pd.Timedelta(hours=1))
    return eng, pb


def _rl_sent(eng: Any) -> list[dict]:
    return [d for d in _sent(eng) if d.get("arm") == RL]


def _decisions(state: Path) -> list[dict[str, Any]]:
    with exploration.ledger_db(str(state)).connection() as conn:
        cur = conn.execute("SELECT * FROM rl_decisions ORDER BY written_ns")
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def _spy_gate(eng: Any) -> list[Intent]:
    seen: list[Intent] = []
    check = eng.gate.check

    def spy(intent: Intent, *a: Any, **k: Any) -> Any:
        seen.append(intent)
        return check(intent, *a, **k)

    eng.gate.check = spy
    return seen


def _pending(arm_id: str = RL) -> Pending:
    return Pending(arm_id=arm_id, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=4)


# ---------------------------------------------------------------------------------------------- R5 one order
def test_rl_one_order_per_candidate(tmp_path):
    """R5: the base row decides first and sends; the RL row decides (its row is logged) and is refused
    `candidate_claimed:L1` before the RiskGate, never sent."""
    eng, pb = _engine(tmp_path, [_learn(BASE), _rl()], post=_post())
    gated = _spy_gate(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert [d["arm"] for d in _sent(eng) if not d["arm"].startswith("C")] == [BASE], eng.decisions
    assert _refused(eng, RL) == ["candidate_claimed:" + BASE]
    assert not any(i.arm_id == RL for i in gated)
    [row] = _decisions(tmp_path)
    assert row["arm_id"] == RL and row["base_arm_id"] == BASE and row["served"] == 1


def test_rl_claim_survives_restart(tmp_path):
    """R5: a claim written before a crash that left no order still stands after a restart: never re-sent."""
    eng, _ = _engine(tmp_path, [_rl()], post=_post())
    ex = eng.exploration
    assert ex is not None
    exit_policy.claim(ex.db, exit_policy.candidate_key(eng, ex.arms[RL], _pending()), RL, "cid-before-the-crash")
    eng2, pb2 = _engine(tmp_path, [_rl()])
    exploration.on_pass(eng2, _at(eng2, pb2, CLOSE))
    assert not _rl_sent(eng2) and _refused(eng2, RL) == ["candidate_claimed:" + RL]


# ---------------------------------------------------------------------------------------------- R10 kill latch
def test_rl_kill_latch_survives_restart(tmp_path):
    """R10: a kill latched in SQLite is read by a new engine before any RL send: refused `rl_gate:killed`, and the
    decision is still logged (the variant's p_TS kept: shadow scoring continues)."""
    eng, _ = _engine(tmp_path, [_rl()], post=_post())
    assert eng.exploration is not None
    P.latch_kill(eng.exploration.db, "icm-probe", "A", "KR2", "test", now=CLOSE - pd.Timedelta(days=1))
    eng2, pb2 = _engine(tmp_path, [_rl()])
    exploration.on_pass(eng2, _at(eng2, pb2, CLOSE))
    assert not _rl_sent(eng2) and _refused(eng2, RL) == [rl_serve.KILLED]
    [row] = _decisions(tmp_path)
    assert row["gate"] == rl_serve.KILLED and row["action"] == "skip" and row["mu"] == 1.0
    assert row["p_ts_f100"] == 1.0                     # the posterior's own p_TS, kept on a gated row (quant G1)


def test_rl_kill_unread_fails_closed(tmp_path, monkeypatch):
    """R10 / section 9: an unreadable latch store, or an unreadable fill ledger, sends nothing (`rl_gate:kill_unread`)."""
    eng, pb = _engine(tmp_path / "latch", [_rl()], post=_post())
    with monkeypatch.context() as m:
        m.setattr(P, "kill_state", lambda db, a, v: "unread")
        exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.KILL_UNREAD]

    def unread(*a: Any) -> Any:
        raise OSError("ledger locked")

    monkeypatch.setattr(rl_serve, "_ledger_rows", unread)
    eng, pb = _engine(tmp_path / "ledger", [_rl()], post=_post())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.KILL_UNREAD]


def test_rl_no_latch_row_is_not_a_kill(tmp_path):
    """Section 9: no latch row for (account, variant) is not a kill: the take is sent."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    assert eng.exploration is not None
    assert P.kill_state(eng.exploration.db, "icm-probe", "A") == "clear"
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert len(_rl_sent(eng)) == 1, eng.decisions


def test_rl_kill_falls_back_and_shadow_continues(tmp_path):
    """R8 / KR2: 33 unreadable RL fills at -(1 + 0.25) R each reach -41.25 R <= -40 R: the kill is latched before the
    decision returns, the RL row sends nothing from that decision, its decision is still logged, and every other arm
    (here another learning arm) goes on under its own rules."""
    for k in range(33):
        tl._fill(tmp_path, f"old-{k}", RL, pnl=None, sent=CLOSE - pd.Timedelta(days=1, minutes=k))
    eng, pb = _engine(tmp_path, [_rl(), _learn(OTHER)], post=_post())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.KILLED]
    assert OTHER in [d["arm"] for d in _sent(eng)]
    assert eng.exploration is not None
    assert P.kill_state(eng.exploration.db, "icm-probe", "A") == "killed"
    assert [r["gate"] for r in _decisions(tmp_path)] == [rl_serve.KILLED]


def test_rl_kill_rules_kr1_and_kr2():
    """KR2 at -40 R exactly, not at -39 R; KR1 (rows clipped at +-10 R, so a -1 R row is a small bet) trips on a long
    steady loss and never on a fair coin of +-1 R or on a few losers (section 9: KR2 binds first at these rates)."""
    assert rl_serve.kill_rule([-1.0] * 40) == ("KR2", rl_serve.kill_rule([-1.0] * 40)[1])     # type: ignore[index]
    assert rl_serve.kill_rule([-1.0] * 39) is None
    assert rl_serve.kr1_trips([-1.0] * 70) and not rl_serve.kr1_trips([-1.0] * 39)
    assert rl_serve.kill_rule([-2.0] * 15 + [1.0] * 0) is None and rl_serve.kr1_trips([-5.0] * 15)
    assert not rl_serve.kr1_trips([1.0, -1.0] * 200)
    assert not rl_serve.kr1_trips([-1.0] * 3)


# ---------------------------------------------------------------------------------------------- R8 artifacts
def test_rl_artifact_missing_engine_continues(tmp_path, monkeypatch, caplog):
    """R8: no dp-v1 PCs (DP off), no posterior, or an error inside the decision: the RL row is refused, the engine
    never raises and the other arms send."""
    eng, pb = _engine(tmp_path / "nopcs", [_rl(), _learn(OTHER)], post=_post())
    assert eng.exploration is not None
    eng.exploration.dp_serve = None
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.STALE]
    assert OTHER in [d["arm"] for d in _sent(eng)]

    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("store gone")

    monkeypatch.setattr(rl_serve, "_decide", boom)
    eng, pb = _engine(tmp_path / "boom", [_rl(), _learn(OTHER)], post=_post())
    with caplog.at_level(logging.WARNING, logger="goldbot.rl_serve"):
        exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.STALE]
    assert OTHER in [d["arm"] for d in _sent(eng)] and "rl-v1 decision" in caplog.text


def test_rl_wire_loads_dp_serve_only_for_a_serving_account_and_never_raises(tmp_path):
    eng, _ = _engine(tmp_path, [_rl()])
    ex = eng.exploration
    assert ex is not None
    ex.dp_serve = None
    seen: list[Any] = []

    def load(d: str, *, bars: Any, native_of: Any) -> str:
        seen.append((d, native_of(RL)))
        return "served"

    rl_serve.wire(eng, "models", load)
    assert ex.dp_serve == "served" and seen == [("models", "15m")]

    def broken(d: str, **k: Any) -> Any:
        raise ValueError("bad pin")

    rl_serve.wire(eng, "models", broken)
    assert ex.dp_serve is None
    eng.cfg.rl_variant = None
    rl_serve.wire(eng, "models", lambda d, **k: "served")
    assert ex.dp_serve is None                       # an account that serves no variant loads nothing


# ---------------------------------------------------------------------------------------------- breaker
def _decision_rows(db: Any, n: int, takes: int, *, day: pd.Timestamp) -> None:
    from goldbot.research.rl_log import RlDecision, record_decision
    for k in range(n):
        take = k < takes
        p = (0.0, 0.0, 0.0, 1.0) if take else (1.0, 0.0, 0.0, 0.0)
        at = day + pd.Timedelta(minutes=k)
        record_decision(db, RlDecision(
            candidate_id=f"c{k}", variant_id="A", account_id="icm-probe", broker="icm", arm_id=RL, base_arm_id=BASE,
            side=1, decision_close_utc=at, action="take" if take else "skip", f_a=1.0 if take else 0.0, served=True,
            explore=False, p_ts_skip=p[0], p_ts_f025=p[1], p_ts_f050=p[2], p_ts_f100=p[3], epsilon=0.1,
            explore_u=0.99, posterior_sha="s", mu=(0.9 + 0.1 / 3) if take else 0.9, decided_utc=at))


@pytest.mark.parametrize("takes, trips", [(60, False), (61, True)])
def test_rl_breaker_60_of_200_trips_at_61_not_60(tmp_path, takes, trips):
    """Section 7: more than 60 non-explore takes in the trailing 200 candidates trips, 60 does not; a trip is written
    and holds until a newer posterior passes the pre-serve check."""
    db = exploration.ledger_db(str(tmp_path))
    P.publish(db, _post(), preserve_ok=True, parent_sha=None, now=NOW - pd.Timedelta(days=3))
    _decision_rows(db, 200, takes, day=NOW - pd.Timedelta(days=2))
    assert rl_serve.breaker_counts(db, "icm-probe", "A", rl_serve._ns(NOW.normalize()))[0] == takes
    assert rl_serve._breaker(db, "icm-probe", "A", NOW) is trips
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM rl_breaker_trips").fetchone()[0] == int(trips)
    if trips:
        later = _post().model_copy(update={"as_of_utc": NOW})
        P.publish(db, later, preserve_ok=True, parent_sha=None, now=NOW + pd.Timedelta(hours=1))
        _decision_rows_skip_only(db, NOW + pd.Timedelta(hours=2))
        assert rl_serve._breaker(db, "icm-probe", "A", NOW + pd.Timedelta(hours=3)) is False


def _decision_rows_skip_only(db: Any, at: pd.Timestamp) -> None:
    from goldbot.research.rl_log import RlDecision, record_decision
    for k in range(200):
        t = at + pd.Timedelta(seconds=k)
        record_decision(db, RlDecision(
            candidate_id=f"s{k}", variant_id="A", account_id="icm-probe", broker="icm", arm_id=RL, base_arm_id=BASE,
            side=1, decision_close_utc=t, action="skip", f_a=0.0, served=True, explore=False, p_ts_skip=1.0,
            p_ts_f025=0.0, p_ts_f050=0.0, p_ts_f100=0.0, epsilon=0.1, explore_u=0.99, posterior_sha="s", mu=0.9,
            decided_utc=t - pd.Timedelta(days=1)))


@pytest.mark.parametrize("day, takes, trips", [(5, 3, False), (5, 4, True), (20, 6, False), (20, 7, True),
                                               (0, 3, False)])
def test_rl_breaker_daily_max3_or_30pct(day, takes, trips):
    """Section 7: more than max(3, 0.30 x the UTC day's candidates) non-explore takes in one day trips."""
    assert rl_serve.breaker_trips(0, day, takes) is trips


def test_rl_breaker_trip_refuses_in_the_engine(tmp_path):
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    assert eng.exploration is not None
    _decision_rows(eng.exploration.db, 4, 4, day=CLOSE.normalize())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.BREAKER]


# ---------------------------------------------------------------------------------------------- 7c vantage
def test_rl_vantage_caps_hold_when_unlimited(tmp_path):
    """Section 7c on vantage, with ADR 0097 `free` on: 20 a day, 3 an hour, 4 per arm a day, one open per arm, GBP 15
    per arm since activation, GBP 35 per ISO week; none is lifted by the unlimited demo."""
    def eng_at(sub: str) -> tuple[Any, Any]:
        e, p = _engine(tmp_path / sub, [_rl()], post=_post(broker="vantage"))
        e.gate.limits = e.gate.limits.model_copy(update={"demo_unlimited": True})
        assert e.exploration is not None
        e.exploration.broker = "vantage"
        return e, p

    caps = rl_serve.VANTAGE_CAPS
    assert (caps.lot, caps.open_per_arm, caps.fills_day, caps.fills_hour, caps.fills_arm_day, caps.arm_loss_gbp,
            caps.week_loss_gbp) == (0.01, 1, 20, 3, 4, 15.0, 35.0)
    # the baseline sends
    eng, pb = eng_at("ok")
    assert eng.gate.unlimited()
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert len(_rl_sent(eng)) == 1, eng.decisions
    # one open per arm
    exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=15)))
    assert rl_serve.V_OPEN in _refused(eng, RL)
    # counts from the ledger: 3 this hour; 4 for the arm today; 20 across the RL arms today
    # (the clock hour from 20:00: three sends in its first second; the arm's day: four sends two hours apart)
    for sub, n, step, code in (("hour", 3, pd.Timedelta(milliseconds=100), rl_serve.V_HOUR),
                               ("armday", 4, -pd.Timedelta(hours=2), rl_serve.V_ARM_DAY)):
        for k in range(n):
            tl._fill(tmp_path / sub, f"{sub}{k}", RL, pnl=1.0,
                     sent=CLOSE + step * k if step > pd.Timedelta(0) else CLOSE + step * (k + 1))
        e, p = eng_at(sub)
        exploration.on_pass(e, _at(e, p, CLOSE))
        assert not _rl_sent(e) and _refused(e, RL) == [code], (sub, e.decisions)
    ex = eng.exploration
    assert ex is not None
    for k in range(20):
        tl._fill(tmp_path / "day", f"d{k}", "XRL" if k % 2 else RL, pnl=1.0,
                 sent=CLOSE.normalize() + pd.Timedelta(minutes=10 + 30 * k))
    e, p = eng_at("day")
    e.exploration.arms["XRL"] = _rl(arm_id="XRL")         # a second RL arm of the account
    exploration.on_pass(e, _at(e, p, CLOSE))
    assert _refused(e, RL) == [rl_serve.V_DAY]
    # GBP 15 per arm: a £14.5 loss since activation leaves less than this trade's £1 loss + £1 round trip
    tl._fill(tmp_path / "loss", "l0", RL, pnl=-14.5, sent=CLOSE - pd.Timedelta(days=1))
    e, p = eng_at("loss")
    exploration.on_pass(e, _at(e, p, CLOSE))
    assert _refused(e, RL) == [rl_serve.V_ARM_LOSS]
    # GBP 35 per ISO week across the RL arms (Monday 00:00 UTC; CLOSE is a Tuesday)
    tl._fill(tmp_path / "week", "w0", "XRL", pnl=-34.0, sent=CLOSE - pd.Timedelta(hours=20))
    e, p = eng_at("week")
    e.exploration.arms["XRL"] = _rl(arm_id="XRL")
    exploration.on_pass(e, _at(e, p, CLOSE))
    assert _refused(e, RL) == [rl_serve.V_WEEK_LOSS]
    assert rl_serve.vantage_rooms(None, held_arm=0, held_rl=0, cost=0) == {}


def test_rl_vantage_ledger_unread_sends_nothing(tmp_path, monkeypatch):
    eng, pb = _engine(tmp_path, [_rl()], post=_post(broker="vantage"))
    assert eng.exploration is not None
    eng.exploration.broker = "vantage"

    def unread(*a: Any, **k: Any) -> Any:
        raise OSError("locked")

    monkeypatch.setattr(rl_serve, "_vantage", unread)          # the KR read succeeded; the 7c read failed
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.LEDGER_UNREAD]
    assert [r["gate"] for r in _decisions(tmp_path)] == [rl_serve.LEDGER_GATE]


# ---------------------------------------------------------------------------------------------- R1 demo only
def test_rl_policy_never_acts_off_demo(tmp_path, monkeypatch, caplog):
    """R1: off demo at the decision (the terminal real), nothing is decided, logged, scaled or sent; WARN."""
    pcs = _Pcs()
    eng, pb = _engine(tmp_path, [_rl()], post=_post(), pcs=pcs)
    monkeypatch.setattr(exploration.cost_probe, "_terminal_trade_mode", lambda e: "real")
    gated = _spy_gate(eng)
    with caplog.at_level(logging.WARNING, logger="goldbot.rl_serve"):
        exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.NOT_DEMO]
    assert pcs.calls == [] and _decisions(tmp_path) == []
    assert not any(i.arm_id == RL for i in gated)
    assert "not demo" in caplog.text
    eng2, pb2 = _engine(tmp_path / "off", [_rl()], post=_post(), variant=None)
    exploration.on_pass(eng2, _at(eng2, pb2, CLOSE))
    assert _refused(eng2, RL) == [rl_serve.OFF]


def test_rl_gate_refuses_off_demo(tmp_path):
    """R1: an RL Intent is `deep_policy`, so the RiskGate refuses it off demo whatever the engine did; the engine's
    variant exists only on a demo probe_only account."""
    d = RiskGate(RiskLimits(probe_only=True)).check(_intent(tmp_path, deep_policy=True, size_scale=0.5,
                                                            terminal_trade_mode="real"), _state(), NOW)
    assert not d.allowed and "deep_policy_not_demo" in d.reasons
    d = RiskGate(RiskLimits(probe_only=True, real_money=True)).check(_intent(tmp_path, deep_policy=True), _state(), NOW)
    assert not d.allowed and "deep_policy_not_demo" in d.reasons
    base: dict[str, Any] = dict(account_id="x", broker="icm", server="s", login=None, terminal_path="t",
                                server_tz="UTC", symbol="XAUUSD", magic_base=1, enabled=True, mode="demo",
                                probe_only=True)
    demo = acc_mod.Account(**{**base, "probe_only": False}).model_copy(
        update={"probe_only": True, "rl_policy": acc_mod.RlPolicy(variant="B")})
    assert svc.engine_rl_variant(demo) == "B"
    assert svc.engine_rl_variant(demo.model_copy(update={"mode": "live"})) is None
    assert svc.engine_rl_variant(demo.model_copy(update={"probe_only": False})) is None
    assert svc.engine_rl_variant(demo.model_copy(update={"rl_policy": None})) is None


# ---------------------------------------------------------------------------------------------- fail closed
def test_rl_stale_posterior_sends_nothing(tmp_path):
    """Section 7 / R1: a posterior published more than 49 h ago, another account's, or none: `rl_gate:stale`."""
    for sub, post, at in (("old", _post(), CLOSE - pd.Timedelta(hours=50)),
                          ("other", _post(account="icm-demo"), None), ("none", None, None)):
        eng, pb = _engine(tmp_path / sub, [_rl()], post=post, published=at)
        exploration.on_pass(eng, _at(eng, pb, CLOSE))
        assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.STALE], sub
        [row] = _decisions(tmp_path / sub)
        assert row["gate"] == rl_serve.STALE and row["p_ts_skip"] == 1.0 and row["mu"] == 1.0


def test_rl_pcs_none_is_stale(tmp_path):
    """Section 7: no dp-v1 vector for the candidate (`DpServe.pcs` None) is `rl_gate:stale`, explore included."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post(), pcs=_Pcs(None))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.STALE]
    [row] = _decisions(tmp_path)
    assert row["gate"] == rl_serve.STALE and row["explore"] == 0


def test_rl_nonfinite_input_is_a_logged_skip(tmp_path):
    eng, pb = _engine(tmp_path, [_rl()], post=_post(), pcs=_Pcs(math.nan))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.NONFINITE]


def test_rl_skip_is_the_policy_own_skip_with_its_propensity(tmp_path):
    """A posterior that skips everything: refused `rl_skip:A`, the candidate row's mu is P(send) = eps (0.10)."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post(take=False))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.SKIP + "A"]
    [row] = _decisions(tmp_path)
    assert row["action"] == "skip" and row["gate"] is None and row["mu"] == pytest.approx(0.9)
    from tests.test_dp_serving_guarantees import _obs_mu
    assert [m for _, m in _obs_mu(tmp_path, RL)] == [pytest.approx(0.1)]


def test_rl_a_candidate_is_decided_once(tmp_path):
    """R6: a decision row is never rewritten: a second decision on the candidate (a restart) is refused."""
    eng, _ = _engine(tmp_path, [_rl()], post=_post())
    ex = eng.exploration
    assert ex is not None
    pid = exploration.pending_id(eng, ex.arms[RL], _pending())
    first = rl_serve.decide(eng, ex, ex.arms[RL], _pending(), pid, now=CLOSE)
    assert first[0] is not None and first[1] is None
    assert rl_serve.decide(eng, ex, ex.arms[RL], _pending(), pid, now=CLOSE) == (None, rl_serve.DECIDED)


# ---------------------------------------------------------------------------------------------- R2-R4, R6
def test_rl_orders_only_through_riskgate(tmp_path):
    """R2: the RL order goes through `cost_probe._place` and `RiskGate.check`; a gate refusal sends nothing."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    gated = _spy_gate(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [intent] = [i for i in gated if i.arm_id == RL]
    assert intent.deep_policy and intent.size_scale == 1.0 and intent.purpose == "exploration"
    assert len(_rl_sent(eng)) == 1
    eng2, pb2 = _engine(tmp_path / "deny", [_rl()], post=_post())
    eng2.gate.limits = eng2.gate.limits.model_copy(update={"exploration_arms": {}})
    exploration.on_pass(eng2, _at(eng2, pb2, CLOSE))
    assert not _rl_sent(eng2) and not eng2.open


def test_rl_stop_cap(tmp_path):
    """R4: d_cap without the ADR 0097 exception: the $5 template-0 stop above a $2.40 cap is refused before the gate."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    eng.gate.limits = eng.gate.limits.model_copy(update={"risk_per_trade": 0.0002, "demo_unlimited": True})
    gated = _spy_gate(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.STOP_CAP]
    assert not any(i.arm_id == RL for i in gated)


def test_rl_propensity_before_send(tmp_path, monkeypatch):
    """R6: the decision row (mu, p_TS, the explore draw) is written before the client id is persisted and the order
    sent; the explore draw sends at f from the draw, logged with mu eps/3 + (1-eps) p_TS."""
    monkeypatch.setattr(P, "explore_u", lambda cid, variant: 0.05)      # an explore draw: f = 0.5 (0.05/0.1 in thirds)
    eng, pb = _engine(tmp_path, [_rl()], post=_post(take=False))
    from goldbot.db.connection import now_ns
    at_send: list[int] = []
    place = pb.place_order

    def spy(req: Any) -> Any:
        row = eng._orders.get(req.client_order_id)
        if row is not None and row.agent_id == exploration.PREFIX + RL:
            at_send.append(now_ns())
        return place(req)

    pb.place_order = spy
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [sent] = _rl_sent(eng)
    assert sent["size_scale"] == 0.5 and sent["rl_explored"] is True
    [row] = _decisions(tmp_path)
    assert row["explore"] == 1 and row["f_a"] == 0.5 and row["mu"] == pytest.approx(0.1 / 3)
    assert row["written_ns"] < at_send[0]
    assert any(d["action"] == "exploration_rl_sample" for d in eng.decisions)


def test_rl_order_has_sltp_and_persisted_client_id(tmp_path):
    """R6: SL and TP in the request, the client id persisted (`sending`) before the send."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    seen: list[tuple[Any, Any]] = []
    place = pb.place_order

    def spy(req: Any) -> Any:
        row = eng._orders.get(req.client_order_id)
        if row is not None and row.agent_id == exploration.PREFIX + RL:
            seen.append((req, row.status))
        return place(req)

    pb.place_order = spy
    tick = _at(eng, pb, CLOSE)
    exploration.on_pass(eng, tick)
    [(req, status)] = seen
    assert status == "sending"
    assert req.sl == pytest.approx(tick.ask - 5.0, abs=0.01) and req.tp == pytest.approx(tick.ask + 10.0, abs=0.01)


def test_rl_failure_never_blocks_exits(tmp_path, monkeypatch):
    """R12: with every rl-v1 input broken (no PCs, the latch unreadable, the decision raising), an open RL position
    still closes at its stop: exits never call rl-v1."""
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    tick = _at(eng, pb, CLOSE)
    exploration.on_pass(eng, tick)
    assert len(_rl_sent(eng)) == 1 and eng.open
    assert eng.exploration is not None
    eng.exploration.dp_serve = None
    monkeypatch.setattr(P, "kill_state", lambda *a: "unread")

    def boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("an exit path called rl-v1")

    monkeypatch.setattr(rl_serve, "decide", boom)
    [pos] = [t for t in eng.open.values() if t.agent_id == exploration.PREFIX + RL]
    through = tick.model_copy(update={"ts_utc": tick.ts_utc + pd.Timedelta(minutes=1), "bid": tick.bid - 8.0,
                                      "ask": tick.ask - 8.0})
    pb.on_tick(through)
    eng.on_tick(through)
    assert not any(t.agent_id == exploration.PREFIX + RL for t in eng.open.values()), pos
    exploration.exits(eng, through.ts_utc)


def test_size_scale_clamps_and_demo_only_rl(tmp_path):
    """R3: f rides `size_scale` (never the multiplier), clamped to [0.25, 1], applied min(target, target x f) at the
    gate, never above the unscaled lots; off demo the RL Intent is refused, never sent with the scale ignored."""
    gate = _gate()
    for f, lots in ((0.25, 0.25), (0.5, 0.5), (1.0, 1.0), (1.5, 1.0)):
        d = gate.check(_intent(tmp_path, deep_policy=True, size_scale=f), _state(), NOW)
        assert d.allowed and d.lots == pytest.approx(lots), (f, d.reasons)
    d = gate.check(_intent(tmp_path, deep_policy=True, size_scale=0.5, terminal_trade_mode="real"), _state(), NOW)
    assert not d.allowed and "deep_policy_not_demo" in d.reasons


# ---------------------------------------------------------------------------------------------- precedence, movers
def test_rl_is_rank_2_with_no_stop_mover_and_never_pyramids():
    rl, base = _rl(), _learn(BASE)
    assert exit_policy.rank(rl) == 2 and exit_policy.rank(base) == 0
    assert exit_policy.stop_mover(rl) is None
    with pytest.raises(ValidationError, match="pyramid"):
        Arm(spec=rl.spec, style="intraday", adds=1)
    with pytest.raises(exit_policy.StopOwnerConflict):
        exit_policy.assert_single_mover([rl.model_construct(**{**dict(rl), "adds": 1})])
    from goldbot.engine import shadow_scoring
    assert not shadow_scoring.arm_gateable(rl)


def test_rl_feature_cap_is_asserted_at_serve_time(tmp_path, monkeypatch):
    """Section 3: rl-v1's inputs + the base row's sr-v4 columns are within 40; `check_feature_cap` runs per decision."""
    from goldbot.research import model
    seen: list[int] = []
    real = model.check_feature_cap
    def spy(names: list[str]) -> None:
        seen.append(len(names))
        real(names)

    monkeypatch.setattr(model, "check_feature_cap", spy)
    eng, pb = _engine(tmp_path, [_rl()], post=_post())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert seen == [7 + rl_serve.BASE_SR_V4_MAX] and seen[0] <= 40


# ---------------------------------------------------------------------------------------------- owner text, classes
def test_every_rl_refusal_has_owner_text_and_a_reward_class():
    from goldbot.api import entry_status as es
    from goldbot.research import rl_reward
    from goldbot.telegram import labs
    for code in rl_serve.RL_REFUSALS:
        key = code.split(":", 1)[0]
        r = es.REASONS[key]
        assert r.kind == "wait" and r.text and "_" not in r.text, code
        assert labs.refusal_word(code) != labs.OTHER_REASON, code
        assert rl_reward.classify(code) != "unclassified", code
    assert rl_reward.classify(rl_serve.SKIP + "A") == "skip"
    assert rl_reward.classify(rl_serve.STOP_CAP) == "mask" and rl_reward.classify(rl_serve.LOT_CAP) == "mask"
    assert rl_reward.classify(rl_serve.V_WEEK_LOSS) == "refused"
    assert rl_reward.classify(rl_serve.LEDGER_UNREAD) == "operational"


# ---------------------------------------------------------------------------------------------- the repo's state
def test_no_account_serves_rl_yet_and_rbr15rl_is_rbr15_body_on_icm_probe():
    """Reading 1: rl_policy stays null on every account (Phase B is its own config PR); RBR15RL is RBR15's rule body
    byte for byte under its own id and hash, registered on icm-probe beside its base."""
    accs = acc_mod.load_accounts(logins=False)
    assert not any(a.rl_policy for a in accs.values())
    rows = {r.id: r for r in arms.load_arms(exploration.SPEC_PATH, check_hash=True)}
    rl, base = rows["RBR15RL"], rows["RBR15"]
    assert rl.rl_policy and rl.base_arm == "RBR15" and rl.role == "learning"
    assert (rl.rule, rl.timeframe, rl.params, rl.max_open) == (base.rule, base.timeframe, base.params, base.max_open)
    assert rl.config_hash == arms.arm_hash(rl) != base.config_hash
    assert rl.learning["k_id"] == arms.learning_k_id("RBR15RL", arms.arm_hash(rl), rl.learning["prereg"])
    assert "RBR15RL" in accs["icm-probe"].exploration.arms and "RBR15" in accs["icm-probe"].exploration.arms
    cfg = exploration.config_for(accs["icm-probe"])
    assert cfg is not None and {"RBR15", "RBR15RL"} <= {a.arm_id for a in cfg.arms}


# ---------------------------------------------------------------------------------------------- rl_targets
def test_rl_targets_runs_after_rl_update_and_settles_only_to_the_cutoff(tmp_path, monkeypatch):
    """Slice B risks 1-2: the replay-target job is scheduled after rl_update and passes the last 21:00 UTC cutoff as
    `now`, so no day the cutoff had not settled gets a target; only eligible accounts' brokers, every variant."""
    from goldbot.config import load_settings
    from goldbot.ops import rl_targets
    from goldbot.research import rl_reward
    sch = load_settings().scheduler
    assert sch.rl_targets.kind == "daily" == sch.rl_update.kind
    assert pd.Timedelta(sch.rl_targets.at + ":00") > pd.Timedelta(sch.rl_update.at + ":00")
    calls: list[tuple[str, str, pd.Timestamp]] = []
    def score(db: Any, *, broker: str, variant_id: str, now: pd.Timestamp, arms: Any) -> int:
        calls.append((broker, variant_id, now))
        return 0

    monkeypatch.setattr(rl_reward, "score_replay", score)
    base: dict[str, Any] = dict(server="s", login=None, terminal_path="t", server_tz="UTC", symbol="XAUUSD",
                                magic_base=1, enabled=True, mode="demo")
    accs = [acc_mod.Account(account_id="icm-probe", broker="icm", **base).model_copy(update={"probe_only": True}),
            acc_mod.Account(account_id="icm-live", broker="icm2", **{**base, "mode": "live"})]
    out = rl_targets.run(exploration.ledger_db(str(tmp_path)), pd.Timestamp("2026-12-02 21:45", tz="UTC"),
                         accounts=accs)
    cutoff = pd.Timestamp("2026-12-02 21:00", tz="UTC")
    assert calls == [("icm", v, cutoff) for v in ("A", "B", "C")] and out["cutoff"] == cutoff.isoformat()
    calls.clear()
    rl_targets.run(exploration.ledger_db(str(tmp_path)), pd.Timestamp("2026-12-02 20:59", tz="UTC"), accounts=accs)
    assert {c[2] for c in calls} == {pd.Timestamp("2026-12-01 21:00", tz="UTC")}


def test_rl_targets_job_is_registered():
    from goldbot.ops import jobs
    assert jobs.JOBS["rl_targets"] is jobs.rl_targets


# ---------------------------------------------------------------------------------------------- load refusals
def test_rl_exploration_config_refuses_cohort_membership():
    from goldbot.engine.exploration import Pot
    cohort = acc_mod.LearningCohort(prereg="x.md", arms=(RL,), since="2025-03-01", until="2025-03-20",
                                    arm_loss_cap_gbp=10.0, week_loss_cap_gbp=20.0, max_per_day=5, max_per_hour=2)
    with pytest.raises(ValidationError, match="cohort"):
        ExplorationConfig(enabled=True, pots={"intraday": Pot(gbp=48, max_open=8)},
                          arms=(_learn(BASE), _rl()), cohort=cohort)
