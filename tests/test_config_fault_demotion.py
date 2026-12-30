"""Finding CONFIG-FAULT-STOPS-ENGINE (trading-safety review of carrier/cycle-1215, 2026-12-15): a config fault the engine
meets while it loads its exploration block (`exploration.config_for(state_dir=...)`) must not stop the engine, and with it
every exit the engine runs (time barrier, weekend flat, trail, orphan stops). Each fault demotes its own row as an
unlinked twin is (`demote_at_load`): kept configured, entries refused, journalled `exploration_arm_demoted`, exits run.

Without a state dir (the deploy preflight, CI, registration) the same fault still raises, so a deploy that carries one is
refused while the running engines keep running. What no demotion can make safe still refuses the start."""
from __future__ import annotations

import functools
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import pandas as pd
import pytest
import yaml

from goldbot.data.resample import ticks_to_1m
from goldbot.engine import Engine, EngineConfig, arm_snapshot, exploration
from goldbot.engine.exploration import Arm, ExplorationConfig
from goldbot.execution.broker import Tick
from goldbot.instruments import GOLD
from goldbot.ops import accounts as acc_mod
from goldbot.ops import entry_silence, health
from goldbot.research import arms as arms_mod
from goldbot.research.arms import Arm as SpecArm
from goldbot.research.arms import arm_hash
from goldbot.risk import RiskLimits
from goldbot.telegram.approvals import ApprovalCenter
from tests.test_entry_focus_1215 import IN_FOCUS, _ctx
from tests.test_exploration_engine import (
    CLOSE,
    LONG,
    QUALIFIED,
    TICKS,
    _at,
    _engine,
    _explore,
    _probe_account,
    _sent,
)
from tests.test_exploration_engine import (
    _rules as _rules,  # noqa: F401  (autouse: the test arms' fixed rules)
)

PREREG = "docs/research/learning-2026-11-02.md"
EVIDENCE = ("history pass: registry trial #7, config_hash " + "a" * 12
            + ", test PASS 2026-11-20 (docs/research/prereg-2026-11-20-gold-daily.md Result)")
DAY = pd.Timestamp("2025-03-01", tz="UTC")                               # the tests' engine clock is March 2025
PEER = "peer"                                                            # a healthy arm: it must go on entering


class Load(NamedTuple):
    """One faulty load: its rows, the account's registrations and settings, the rows it must demote and what they say."""
    rows: list[SpecArm]
    regs: dict[str, dict[str, Any]]
    demoted: dict[str, str]
    cohort: tuple[str, ...] = ()


# ------------------------------------------------------------------------------------------------ the rows
def _spec(arm_id: str, body: str | None = None, **update: Any) -> SpecArm:
    """A 5m arm of the long test rule, qualified unless told otherwise; `body` names the rule body it copies."""
    return SpecArm.model_validate({
        "id": arm_id, "rule": LONG, "timeframe": "5m", "max_open": 5, "qualification": QUALIFIED,
        "params": {"stop_usd": 5.0, "target_r": 2.0, "hold_bars": 5, "fixture_id": body or arm_id}, **update})


def _control(arm_id: str, serves: str = "null", **update: Any) -> SpecArm:
    """A random control that would send (broker mode, an evidence reference that resolves)."""
    base = _spec(arm_id)
    return base.model_copy(update={"role": "control", "qualification": None, "evidence": EVIDENCE,
                                   "params": {**base.params, "control": serves}, **update})


def _learning(arm_id: str, body: str | None = None, **update: Any) -> SpecArm:
    """A learning row that would send: its K row and its evidence resolve, its control `C<id>` is a row of the spec."""
    base = _spec(arm_id, body, qualification=None)
    block = {"prereg": PREREG, "k_id": arms_mod.learning_k_id(arm_id, arm_hash(base), PREREG), "control": "C" + arm_id,
             "loss_cap_gbp": arms_mod.RL_LOSS_CAP_GBP, "until": "2025-03-20", "since": "2025-03-01"}
    return base.model_copy(update={"role": "learning", "learning": block, "evidence": EVIDENCE, **update})


def _pair(arm_id: str, body: str | None = None, **update: Any) -> list[SpecArm]:
    return [_learning(arm_id, body, **update),
            _control("C" + arm_id, serves=arms_mod.LEARNING_CONTROL_PREFIX + arm_id, control_mode="replay_only")]


def _policy(arm_id: str, kind: str, base: str = "L1") -> list[SpecArm]:
    return _pair(arm_id, base, **{f"{kind}_policy": True, "base_arm": base})


GROWTH = {"sizing": "growth"}
SHARE = {"control_share": 0.6}


def _faults() -> dict[str, Load]:
    base = _spec("L1")
    return {
        "a shared rl-v1 id on a sending control": Load(
            [_control("RBRC15")], {}, {"RBRC15": "shared rl-v1 id RBRC15"}),
        "a shared replay-only control that could send": Load(
            [_control("LCZ9D")], {}, {"LCZ9D": "shared replay-only control LCZ9D"}),
        "an rl_policy row sized by growth": Load(
            [base, *_policy("L1RL", "rl")], {"L1RL": GROWTH}, {"L1RL": "minimum-lot sizing"}),
        "an rl_policy row with pyramid adds": Load(
            [base, *_policy("L1RL", "rl")], {"L1RL": {**GROWTH, "adds": 1}}, {"L1RL": "no pyramid adds"}),
        "a deep_policy row with pyramid adds": Load(
            [base, *_policy("L1DP", "deep")], {"L1DP": {**GROWTH, "adds": 1}}, {"L1DP": "never pyramids"}),
        "a GEO row on an account without geo_policy": Load(
            [base, *_policy("L1GEO", "geo")], {}, {"L1GEO": "a GEO row loads only"}),
        "a learning row sized by growth": Load(
            _pair("L2"), {"L2": GROWTH}, {"L2": "takes no growth sizing"}),
        "a learning row with pyramid adds": Load(
            _pair("L2"), {"L2": {**GROWTH, "adds": 1}}, {"L2": "takes no pyramid adds"}),
        "a policy row named by the learning cohort": Load(
            [base, *_policy("L1RL", "rl")], {}, {"L1RL": "never learning cohort members"}, cohort=("L1RL",)),
        "an rl_policy row whose rule body is not its base's": Load(
            [base, *_pair("L1RL", "another body", rl_policy=True, base_arm="L1")], {}, {"L1RL": "rule body"}),
        "a deep_policy row whose base is not on the account": Load(
            _policy("L1DP", "deep"), {}, {"L1DP": "is not configured on this account"}),
        "a policy row whose base is another policy row": Load(
            [base, *_policy("L1RL", "rl"), *_policy("L3RL", "rl", base="L1RL")], {}, {"L3RL": "is not a base row"}),
        "two rl_policy rows of one base": Load(
            [base, *_policy("L1RL", "rl"), *_policy("L1BRL", "rl")], {},
            {"L1RL": "two senders of one rank", "L1BRL": "two senders of one rank"}),
        "controls whose shares of a pot exceed 1": Load(
            [_control("k1"), _control("k2")], {"k1": SHARE, "k2": SHARE},
            {"k1": "shares of the scalp pot exceed 1", "k2": "shares of the scalp pot exceed 1"}),
    }


FAULTS = _faults()
RAISED = [k for k in FAULTS if not k.startswith("a learning row")]        # a learning row's sizing never raised


@pytest.fixture(autouse=True)
def _registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests' own registry: every learning K row, the geo-v1 trial and the trial EVIDENCE cites."""
    from tests.test_geo_rows_enter import k_row
    monkeypatch.setattr(arms_mod, "_now", lambda: DAY)
    k_ids = {r.learning["k_id"] for f in FAULTS.values() for r in f.rows if r.learning}
    rows = [{"trial": 7, "ts": "2026-11-20T00:00:00", "config_hash": "a" * 12, "family": "f", "status": "evaluated",
             "results": {"verdict": "PASS"}}, k_row(),
            *({"config_hash": k, "family": arms_mod.LEARNING_FAMILY} for k in sorted(k_ids))]
    path = tmp_path / "research_registry.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(arms_mod, "REGISTRY_PATH", path)


# ------------------------------------------------------------------------------------------------ the load
def _write(path: Path, specs: list[SpecArm]) -> Path:
    rows = [s.model_copy(update={"config_hash": arm_hash(s)}).model_dump(mode="json", exclude={"entry_refused"},
                                                                         exclude_defaults=True) for s in specs]
    path.write_text(yaml.safe_dump({"arms": rows}, sort_keys=False))
    return path


def _account(f: Load) -> acc_mod.Account:
    cohort = {} if not f.cohort else {"cohort": acc_mod.LearningCohort(
        prereg=PREREG, arms=f.cohort, since="2025-03-01", until="2025-03-20", arm_loss_cap_gbp=15.0,
        week_loss_cap_gbp=50.0, max_per_day=10, max_per_hour=2)}
    return _probe_account(exploration=_explore(
        arms={s.id: acc_mod.ExplorationArm(**{"max_loss": 6.5, "style": "scalp", **f.regs.get(s.id, {})})
              for s in [*f.rows, _spec(PEER)]},
        max_open_total=18, learning_max_open=4, pots={"scalp": acc_mod.ExplorationPot(gbp=20, max_open=8)}, **cohort))


def _config(tmp_path: Path, f: Load, *, engine: bool = True) -> ExplorationConfig:
    """`f` loaded as the engine loads it (its state dir given), or as the deploy preflight does."""
    cfg = exploration.config_for(_account(f), spec_path=_write(tmp_path / "arms.yaml", [*f.rows, _spec(PEER)]),
                                 spec_arms_path=tmp_path / "none.yaml", state_dir=tmp_path if engine else None)
    assert cfg is not None
    return cfg


def _started(tmp_path: Path, cfg: ExplorationConfig, pb: Any) -> Engine:
    """The engine service's start on `cfg`: the block it loaded, on gold's book."""
    limits = RiskLimits(risk_per_trade=0.002, multiplier_bounds=(1.0, 1.0), max_positions=50, probe_only=True,
                        exploration_arms={a.arm_id: 40.0 for a in cfg.arms}, daily_loss_limit_abs=220.0)
    return Engine(EngineConfig(account_id="icm-probe", broker_name="icm", mode="demo", approval_mode="auto",
                               declared_class="raw", state_dir=str(tmp_path), owner_user_id=111, probe_only=True,
                               exploration_config=exploration.book_config(cfg, GOLD)),
                  pb, [], {}, ApprovalCenter({111}), limits=limits)


def _open(tmp_path: Path, ids: list[str]) -> tuple[Any, dict[str, int], pd.Timestamp]:
    """One open position of each arm in `ids`, sent before the fault arrived: the terminal, the positions, the time."""
    eng, pb = _engine(tmp_path, [Arm(spec=_spec(i), style="scalp") for i in ids])
    at = _pass(eng, pb, CLOSE + pd.Timedelta(minutes=5))
    held = {tr.agent_id.removeprefix(exploration.PREFIX): pid for pid, tr in eng.open.items()}
    assert set(held) == set(ids), eng.decisions
    return pb, held, at


def _pass(eng: Engine, pb: Any, close: pd.Timestamp) -> pd.Timestamp:
    """The 5m minute pass just after `close`, at an unchanged price."""
    tick = _at(eng, pb, CLOSE)
    eng.bars_1m = ticks_to_1m(TICKS[TICKS["ts_utc"] < close])
    at = close + pd.Timedelta(seconds=2)
    eng._last_tick = Tick(ts_utc=at, bid=tick.bid, ask=tick.ask)
    exploration.on_pass(eng, eng._last_tick)
    return at


def _restarted(tmp_path: Path, name: str) -> tuple[Engine, Any, dict[str, int], pd.Timestamp]:
    """The engine restarted on the faulty config while each row the fault names holds a position."""
    f = FAULTS[name]
    pb, held, at = _open(tmp_path, sorted(f.demoted))
    eng = _started(tmp_path, _config(tmp_path, f), pb)
    eng.open.clear()
    eng._reconcile(at)
    return eng, pb, held, at


def _closed_by(eng: Engine, held: dict[str, int]) -> set[str]:
    return {d["action"] for d in eng.decisions if d.get("position") in held.values() and d["action"] != "adopt_orphan"}


# ------------------------------------------------------------------------------------------------ each fault class
@pytest.mark.parametrize("name", FAULTS)
def test_a_config_fault_demotes_its_own_rows_only_and_the_start_journals_them(tmp_path, name):
    f = FAULTS[name]
    cfg = _config(tmp_path, f)
    assert set(cfg.demoted) == set(f.demoted), cfg.demoted
    rows = {a.id: a for a in arms_mod.load_arms(tmp_path / "arms.yaml", check_hash=False)}
    assert all(rows[a].entry_refused == "" and rows[a].control_mode == "broker" for a in f.demoted)  # nothing else refuses it
    for arm_id, said in f.demoted.items():
        assert said in cfg.demoted[arm_id] and exploration.entry_refused(cfg)[arm_id] == cfg.demoted[arm_id]
    assert {a.arm_id for a in cfg.arms} == {PEER, *(r.id for r in f.rows)} and cfg.dropped == ()      # none dropped
    assert PEER not in exploration.entry_refused(cfg)
    eng, _, _, _ = _restarted(tmp_path, name)
    told = [(d["arm"], d["rule"]) for d in eng.decisions if d.get("action") == exploration.DEMOTED_ACTION]
    assert sorted(told) == sorted(cfg.demoted.items())


@pytest.mark.parametrize("name", FAULTS)
def test_a_row_demoted_for_a_config_fault_sends_no_entry_while_a_healthy_arm_still_does(tmp_path, name):
    eng, pb, _, at = _restarted(tmp_path, name)
    _pass(eng, pb, at.floor("min") + pd.Timedelta(minutes=5))
    sent = {d["arm"] for d in _sent(eng)}
    assert PEER in sent and not sent & set(FAULTS[name].demoted), eng.decisions


@pytest.mark.parametrize("name", FAULTS)
def test_the_open_position_of_a_row_demoted_for_a_config_fault_still_closes_at_its_hold(tmp_path, name):
    eng, pb, held, _ = _restarted(tmp_path, name)
    assert {pid: tr.agent_id for pid, tr in eng.open.items()} == {
        pid: exploration.PREFIX + a for a, pid in held.items()}                   # its own arm's, never an orphan
    opened = [t for tr in eng.open.values() if (t := tr.opened_utc) is not None]
    eng._retry_closes(max(opened) + pd.Timedelta(minutes=20))
    assert set(eng.open) == set(held.values())                                   # a config fault closes nothing early
    eng._retry_closes(max(opened) + pd.Timedelta(minutes=25))                     # its hold: 5 bars of 5m
    assert not eng.open and not pb.positions()
    assert _closed_by(eng, held) == {exploration.HOLD_EXIT}


@pytest.mark.parametrize("name", FAULTS)
def test_the_open_position_of_a_row_demoted_for_a_config_fault_keeps_its_stop_and_the_engine_enforces_it(tmp_path, name):
    f = FAULTS[name]
    pb, held, at = _open(tmp_path, sorted(f.demoted))
    stops = {p.position_id: p.sl for p in pb.positions()}
    eng = _started(tmp_path, _config(tmp_path, f), pb)
    eng.open.clear()
    eng._reconcile(at)
    assert {pid: tr.sl for pid, tr in eng.open.items()} == stops and None not in stops.values()
    px = float(TICKS[TICKS["ts_utc"] < CLOSE]["bid"].iloc[-1])
    for tr in eng.open.values():
        tr.sl = px + 0.5                                      # a stop the broker does not have: the engine's own check
    eng._stop_check(Tick(ts_utc=at + pd.Timedelta(seconds=1), bid=px, ask=px + 0.2))
    assert not eng.open and not pb.positions()
    assert _closed_by(eng, held) == {"engine_stop_close"}


@pytest.mark.parametrize("name", RAISED)
def test_the_deploy_preflight_which_loads_without_a_state_dir_still_refuses_a_config_fault(tmp_path, name):
    """goldbot-deploy.sh runs the target's `config_for(acc)` before anything restarts: a deploy that carries the fault
    is refused, so the engines keep running on the config they have."""
    f = FAULTS[name]
    with pytest.raises(ValueError, match=next(iter(f.demoted.values()))):
        _config(tmp_path, f, engine=False)


@pytest.mark.parametrize("name", ["a shared rl-v1 id on a sending control", "a learning row sized by growth"])
def test_health_warns_on_a_row_demoted_for_a_config_fault(tmp_path, monkeypatch, name):
    f = FAULTS[name]
    spec = _write(tmp_path / "arms.yaml", [*f.rows, _spec(PEER)])
    monkeypatch.setattr(exploration, "config_for", functools.partial(exploration.config_for, spec_path=spec,
                                                                     spec_arms_path=tmp_path / "none.yaml"))
    supply = entry_silence.supply_for(_account(f), ["5m"])
    assert supply is not None and set(supply.load_refused) == set(f.demoted)
    c = health.check_arm_load(_ctx(tmp_path, IN_FOCUS, {"icm-probe": supply}), "icm-probe")
    assert c is not None and c.status == "warn" and health._alerting(c.name, c.status)
    assert all(a in c.reason for a in f.demoted)
    assert set(exploration.qualification_by_account([_account(f)])[_account(f).account_id][1]) >= set(f.demoted)


# ------------------------------------------------------------------------------------------------ a file it cannot parse
def _remembered(tmp_path: Path, rows: list[SpecArm]) -> Load:
    """`rows` loaded cleanly once: the last good rows are in aux.db."""
    f = Load(rows, {}, {})
    assert _config(tmp_path, f).demoted == {}
    return f


def _load_text(tmp_path: Path, f: Load, spill: Callable[[Path], object]) -> ExplorationConfig:
    path = tmp_path / "arms.yaml"
    spill(path)
    cfg = exploration.config_for(_account(f), spec_path=path, spec_arms_path=tmp_path / "none.yaml", state_dir=tmp_path)
    assert cfg is not None
    return cfg


@pytest.mark.parametrize("spill", [
    lambda p: p.write_text(p.read_text() + "since: 2025-13-45\n"),              # YAML reads a date: a ValueError
    lambda p: p.write_bytes(p.read_bytes() + b"# \xff\xfe\n"),                  # not UTF-8: a UnicodeDecodeError
], ids=["impossible date", "not utf-8"])
def test_a_spec_file_that_fails_to_parse_as_a_value_error_keeps_every_arm_from_its_last_good_row(tmp_path, spill):
    f = _remembered(tmp_path, [_spec("a")])
    cfg = _load_text(tmp_path, f, spill)
    assert {a.arm_id for a in cfg.arms} == {"a", PEER} == set(exploration.entry_refused(cfg))
    assert all("unreadable" in w for w in cfg.invalid.values())


@pytest.mark.parametrize("bad", [None, {1: 1, "x": 2}], ids=["raises a TypeError", "cannot be hashed"])
def test_a_row_whose_check_raises_no_value_error_is_the_only_row_refused(tmp_path, monkeypatch, bad):
    """A rule's own check may raise a TypeError (`float(None)`), which is no pydantic ValidationError: the row alone is
    bad, not the whole file."""
    f = _remembered(tmp_path, [_spec("a")])

    def spill(path: Path) -> None:
        raw = yaml.safe_load(path.read_text())
        row = next(r for r in raw["arms"] if r["id"] == "a")
        if bad is None:
            row.update(rule="tick_surge", params={**row["params"], "stop_usd": None})
        else:
            row["params"]["stop_usd"] = bad
        path.write_text(yaml.safe_dump(raw))
    if bad is None:
        monkeypatch.setattr("goldbot.research.arm_rules_scalp.check", lambda arm: float(arm.params["stop_usd"]))
    cfg = _load_text(tmp_path, f, spill)
    refused = exploration.entry_refused(cfg)
    assert set(refused) == {"a"} and refused["a"].startswith(arm_snapshot.INVALID_RULE)


@pytest.mark.parametrize("text", ["arms: [ {id: \n", "since: 2025-13-45\n"])
def test_a_discovered_arm_file_that_cannot_be_read_never_stops_the_load(tmp_path, text):
    found = tmp_path / "found.yaml"
    found.write_text(text)
    f = Load([], {}, {})
    cfg = exploration.config_for(_account(f), spec_path=_write(tmp_path / "arms.yaml", [_spec(PEER)]),
                                 spec_arms_path=found, state_dir=tmp_path)
    assert cfg is not None and [a.arm_id for a in cfg.arms] == [PEER] and not exploration.entry_refused(cfg)


def test_an_unreadable_spec_demotes_an_rl_row_whose_base_is_registered_nowhere_instead_of_stopping(tmp_path):
    """The sole RL sender is judged against its base's spec row; an unreadable spec has none (the last good rows are kept
    for the registered arms only), and that used to stop the start the last good rows are there to save."""
    f = Load(_policy("L1RL", "rl"), {}, {})
    path = _write(tmp_path / "arms.yaml", [*f.rows, _spec("L1"), _spec(PEER)])
    kw: dict[str, Any] = {"spec_path": path, "spec_arms_path": tmp_path / "none.yaml", "state_dir": tmp_path}
    first = exploration.config_for(_account(f), **kw)
    assert first is not None and first.demoted == {}
    path.write_text("arms: [ {id: \n")
    cfg = exploration.config_for(_account(f), **kw)
    assert cfg is not None and set(cfg.demoted) == {"L1RL"} and "names no spec row" in cfg.demoted["L1RL"]
    assert set(exploration.entry_refused(cfg)) == {a.arm_id for a in cfg.arms}


@pytest.mark.parametrize("block", [["x"], "x", 3])
def test_an_exempt_data_arm_whose_learning_block_is_not_a_mapping_is_refused_and_never_raises(tmp_path, block):
    f = Load([_learning("BXL15").model_copy(update={"learning": block})], {}, {})
    cfg = _config(tmp_path, f)
    assert "BXL15" in exploration.entry_refused(cfg) and PEER not in exploration.entry_refused(cfg)


# ------------------------------------------------------------------------------------------------ never more permissive
def test_a_learning_row_waiting_for_its_first_day_is_not_started_on_it_while_a_config_fault_demotes_it(tmp_path):
    """ENG-LEARNING-SINCE starts a row refused only for its day; one demoted for a fault as well stays refused, and a
    fault on another row of the block does not keep a healthy one waiting past its day."""
    late = [r if not r.learning else r.model_copy(update={"learning": {**r.learning, "since": "2025-03-05"}})
            for r in _pair("L2")]
    assert set(_config(tmp_path, Load(late, {"L2": GROWTH}, {})).not_started) == set()
    other = Load([*late, _control("RBRC15")], {}, {})
    cfg = _config(tmp_path, other)
    assert set(cfg.demoted) == {"RBRC15"} and set(cfg.not_started) == {"L2", "CL2"}


def test_a_faulty_cohort_member_is_never_admitted_by_the_cohort(tmp_path, monkeypatch):
    """A cohort lifts a retirement and an unqualified refusal; a row demoted for a config fault stays out of it."""
    from goldbot.engine import exploration_cohort
    monkeypatch.setattr(exploration_cohort, "_today", lambda eng: pd.Timestamp("2025-03-04", tz="UTC"))
    f = Load([_control("LCZ9D", retired_day="2025-03-01", retired_rule="test")], {}, {}, cohort=("LCZ9D",))
    eng = _started(tmp_path, _config(tmp_path, f), _engine(tmp_path / "x", [])[1])
    assert eng.exploration is not None and eng.exploration.cohort == frozenset()
    assert "LCZ9D" in eng.exploration.retired


def test_a_block_built_in_code_still_raises_on_a_fault_no_demotion_names(tmp_path):
    f = FAULTS["two rl_policy rows of one base"]
    cfg = _config(tmp_path, f)
    fields = {k: getattr(cfg, k) for k in type(cfg).model_fields}
    with pytest.raises(ValueError, match="two senders of one rank"):
        ExplorationConfig(**{**fields, "demoted": {}})


# ------------------------------------------------------------------------------------------------ intended fail-loud
def test_two_arms_whose_order_keys_are_the_same_still_refuse_the_start(tmp_path):
    """The five-character key is how a position with no order row finds its arm: with two arms on one key no demotion
    says whose hold a position is under."""
    seen: dict[str, str] = {}
    for n in range(100_000):
        arm_id = f"k{n}"
        key = hashlib.sha1(arm_id.encode()).hexdigest()[:5]
        if key in seen:
            break
        seen[key] = arm_id
    with pytest.raises(ValueError, match="must be unique"):
        _config(tmp_path, Load([_spec(seen[key]), _spec(arm_id)], {}, {}))
