"""No arm is hot-loaded (finding HOTLOAD-LEARNING-EVIDENCE; docs/research/ruling-2026-12-15-focus.md section 5, ADR 0125
W3): "Moot in W3 (hot-load removed; arm_registry holds 0 rows); guard test that no hot-load path exists".

An engine's arms are the ones its configuration gave it at its start. The aux.db table `arm_registry` and core.db
`arm_registry_seen` stay (migrations are additive) and hold nothing; a row found there at a start is reported, never
loaded. Exits are never gated: a position of an arm the engine does not know is closed at its first look, whatever that
table holds or whether it can be read."""
from __future__ import annotations

import ast
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.db import Database
from goldbot.engine import exploration
from goldbot.engine.exploration import Arm
from goldbot.ops import health
from goldbot.research import arm_rules
from goldbot.research.arms import Arm as SpecArm
from tests.test_exploration_engine import CLOSE, QUALIFIED, _arm, _at, _engine
from tests.test_exploration_engine import (
    _rules as _rules,  # noqa: F401  (autouse: the test arms' fixed rules)
)
from tests.test_spec_arm_demo_only import spec_arm

ROOT = Path(__file__).resolve().parents[1]
ACCOUNT, HOT = "icm-probe", "D2610-1"
REPORTED = "arm_registry_rows_not_loaded"


def _row() -> dict[str, Any]:
    """A discovered arm's frozen row, valid and qualified: the row the removed hot-load accepted and traded."""
    a = spec_arm()
    return {**a.model_dump(include={"id", "rule", "timeframe", "params", "max_open", "config_hash"}),
            "forward_only": True, "status": "run", "qualification": QUALIFIED}


def _insert(state_dir: Path, account: str = ACCOUNT) -> None:
    """The row written straight into aux.db, hash-chained as the removed writer chained it."""
    text, prev = json.dumps(_row(), sort_keys=True), "0" * 64
    digest = hashlib.sha256(f"{prev}|1|{account}|{HOT}|{text}|intraday|{5.0!r}|test|0".encode()).hexdigest()
    with Database.open(str(state_dir), "aux").write() as conn:
        conn.execute("INSERT INTO arm_registry (seq, account_id, arm_id, row, style, max_loss, source, recorded_ns, "
                     "prev_digest, digest) VALUES (1, ?, ?, ?, 'intraday', 5.0, 'test', 0, ?, ?)",
                     (account, HOT, text, prev, digest))


@pytest.fixture
def spec_rule_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    """The discovered arm's rule as a fixed long signal on the bar that just closed ($5 stop, 2 R, 4 bars)."""
    def gen(arm: SpecArm, ctx: arm_rules.RuleContext) -> pd.DataFrame:
        return pd.DataFrame({"idx": [len(ctx.bars) - 1], "side": [1], "risk_usd": [5.0], "target_r": [2.0],
                             "max_bars": [3]})
    monkeypatch.setitem(arm_rules.RULE_FUNCS, "spec_rule", gen)


def _ex(eng: Any) -> exploration.Exploration:
    assert eng.exploration is not None
    return eng.exploration


def _reported(eng: Any) -> list[dict[str, Any]]:
    return [d for d in eng.decisions if d.get("action") == REPORTED]


def _health(tmp_path: Path, eng: Any) -> health.Check:
    eng._write_state()
    return health.check_engine(health.HealthContext(state_dir=tmp_path, now=pd.Timestamp.now("UTC"),
                                                    get_secret=lambda k: None), ACCOUNT)


# ---------------------------------------------------------------- the engine
def test_a_row_written_to_the_arm_registry_under_a_running_engine_never_becomes_an_arm_or_an_order(
        tmp_path, spec_rule_signals):
    eng, pb = _engine(tmp_path, [_arm("peer")])
    ex = _ex(eng)
    arms, caps = dict(ex.arms), dict(eng.gate.limits.exploration_arms)
    _insert(tmp_path)
    for i in range(3):
        exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=15 * i)))
    assert ex.arms == arms and {a.arm_id for a in ex.cfg.arms} == {"peer"}
    assert eng.gate.limits.exploration_arms == caps
    assert not [t for t in eng.open.values() if t.agent_id == exploration.PREFIX + HOT]
    assert not [d for d in eng.decisions if d.get("agent") == exploration.PREFIX + HOT]


@pytest.mark.parametrize("account", [ACCOUNT, "another-account"])
def test_a_start_over_a_non_empty_arm_registry_loads_no_arm_and_reports_the_rows(tmp_path, account, spec_rule_signals):
    """Whichever account the row names: journalled once at the start, and health WARNs while the engine runs."""
    _insert(tmp_path, account)
    eng, pb = _engine(tmp_path, [_arm("peer")])
    tick = _at(eng, pb, CLOSE)
    exploration.on_pass(eng, tick)
    assert set(_ex(eng).arms) == {"peer"} and HOT not in eng.gate.limits.exploration_arms
    [said] = _reported(eng)
    assert said["rows"] == 1 and said["arms"] == [HOT] and said["error"] is None
    check = _health(tmp_path, eng)
    assert check.status in ("warn", "fail") and "arm_registry holds 1 row" in check.reason


def test_a_start_over_an_empty_arm_registry_reports_nothing(tmp_path):
    eng, pb = _engine(tmp_path, [_arm("peer")])
    _at(eng, pb, CLOSE)
    assert _reported(eng) == [] and "arm_registry" not in _health(tmp_path, eng).reason


def test_a_start_that_cannot_read_the_arm_registry_says_so_and_the_configured_arms_still_run(tmp_path, monkeypatch):
    from goldbot.engine import arm_registry

    def boom(db: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(arm_registry, "arm_ids", boom)
    eng, pb = _engine(tmp_path, [_arm("peer")])
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [said] = _reported(eng)
    assert said["error"] == "OperationalError" and said["rows"] is None
    assert [t.agent_id for t in eng.open.values()] == [exploration.PREFIX + "peer"]
    assert "arm_registry could not be read" in _health(tmp_path, eng).reason


def test_a_start_over_an_arm_registry_that_fails_in_any_other_way_still_starts_the_engine_and_its_exits(
        tmp_path, monkeypatch):
    """Trading-safety 2026-12-24: `Database.read` raises StateDbError (a RuntimeError) when WAL mode is not returned.
    Out of `Exploration.__init__` it stopped the start, and with it the exits the engine runs."""
    from goldbot.db import Database
    from goldbot.db.connection import StateDbError
    from goldbot.engine import arm_registry
    real = arm_registry.arm_ids

    def no_wal(db: Database) -> list[str]:
        with monkeypatch.context() as m:
            m.setattr(Database, "read", lambda self: (_ for _ in ()).throw(StateDbError("journal_mode is delete")))
            return real(db)
    monkeypatch.setattr(arm_registry, "arm_ids", no_wal)
    eng, pb = _engine(tmp_path, [_arm("peer")])
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [said] = _reported(eng)
    assert said["error"] == "StateDbError" and said["rows"] is None
    assert [t.agent_id for t in eng.open.values()] == [exploration.PREFIX + "peer"]
    assert "arm_registry could not be read" in _health(tmp_path, eng).reason


# ---------------------------------------------------------------- held positions
@pytest.mark.parametrize("registry", ["row", "empty", "unreadable"])
def test_a_held_position_of_an_arm_no_longer_configured_is_closed_at_the_first_look_and_retried_until_it_fills(
        tmp_path, monkeypatch, registry):
    """An arm the last process ran and this one does not know (hot-loaded by an older release, or dropped from the
    config): its position is adopted and closed at once, never held back by the state of the registry; a refused close
    stays due and is tried again."""
    from goldbot.engine import arm_registry
    eng, pb = _engine(tmp_path, [_arm("gone")])
    tick = _at(eng, pb, CLOSE)
    exploration.on_pass(eng, tick)
    [pid] = list(eng.open)
    if registry == "row":
        _insert(tmp_path)
    if registry == "unreadable":
        monkeypatch.setattr(arm_registry, "arm_ids", lambda db: (_ for _ in ()).throw(sqlite3.OperationalError("x")))
    again, _ = _engine(tmp_path, [_arm("peer")], pb=pb)
    _at(again, pb, CLOSE)
    again._reconcile(tick.ts_utc)
    assert pid in again.open and exploration.is_exploration(again.open[pid].agent_id)
    why: list[str] = []
    real = again._try_close

    def refused(p: int, reason: str, now: pd.Timestamp) -> None:
        why.append(reason)
    monkeypatch.setattr(again, "_try_close", refused)
    exploration.exits(again, tick.ts_utc)
    exploration.exits(again, tick.ts_utc)
    assert why == [exploration.ORPHAN_EXIT] * 2                    # at once, and again while it has not closed
    monkeypatch.setattr(again, "_try_close", real)
    exploration.exits(again, tick.ts_utc)
    assert pid not in {p.position_id for p in pb.positions()}


# ---------------------------------------------------------------- the guard: no hot-load path exists
SQL = re.compile(r"\b(?:FROM|INTO|UPDATE|JOIN|TABLE|EXISTS)\s+(?:arm_registry|arm_registry_seen)\b", re.I)
MUTATORS = {"update", "setdefault", "pop", "popitem", "clear", "__setitem__"}
# every place in goldbot/engine that changes a set of arms: the start, from the configuration it was given; and the one
# change of a running block, which replaces a row that is configured already by itself without its refusal stamp
# (`_Pass` is one pass's budget: its own copy of every book's arms, read only)
ARM_SET_SITES = {
    ("exploration.py", "Exploration.__init__"),
    ("exploration_learning.py", "_start_waiting"),
    ("exploration.py", "_Pass.__init__"),
}


def _sql_of(source: str) -> list[str]:
    """The SQL string constants of `source` that name either registry table."""
    return [n.value for n in ast.walk(ast.parse(source))
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and SQL.search(n.value)]


def _arm_set(node: ast.expr) -> bool:
    return isinstance(node, ast.Attribute) and node.attr in ("arms", "by_key")


def arm_set_changes(source: str) -> set[str]:
    """The functions of `source` that assign, extend or edit an `.arms` / `.by_key` map, or give a block another
    configuration (`ex.cfg = ...`)."""
    out: set[str] = set()

    def visit(node: ast.AST, name: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = name
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                inner = f"{name}.{child.name}" if name else child.name
            targets: list[ast.expr] = []
            if isinstance(child, ast.Assign | ast.Delete):
                targets = list(child.targets)
            elif isinstance(child, ast.AnnAssign | ast.AugAssign):
                targets = [child.target]
            for t in targets:
                if _arm_set(t) or (isinstance(t, ast.Subscript) and _arm_set(t.value)) or \
                        (isinstance(t, ast.Attribute) and t.attr == "cfg" and ast.unparse(t.value) in (
                            "ex", "eng.exploration")):
                    out.add(inner)
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) and \
                    child.func.attr in MUTATORS and _arm_set(child.func.value):
                out.add(inner)
            visit(child, inner)
    visit(ast.parse(source), "")
    return out


def test_only_the_start_report_reads_the_arm_registry_tables_and_nothing_writes_them():
    files = [p for d in ("goldbot", "scripts") for p in (ROOT / d).rglob("*.py")]
    named = {str(p.relative_to(ROOT)): sql for p in files if (sql := _sql_of(p.read_text()))}
    assert set(named) == {"goldbot/db/migrations.py", "goldbot/engine/arm_registry.py"}, sorted(named)
    assert all(s.strip().upper().startswith("SELECT") for s in named["goldbot/engine/arm_registry.py"])


def test_no_code_adds_an_arm_to_a_running_engine():
    """A new way to change a block's arms fails here until it is listed with what it changes."""
    found = {(p.name, f) for p in (ROOT / "goldbot" / "engine").glob("*.py") for f in arm_set_changes(p.read_text())}
    assert found == ARM_SET_SITES


@pytest.mark.parametrize("bad", ["ex.arms[a.arm_id] = a", "ex.arms.update({a.arm_id: a})", "ex.by_key[a.key] = a",
                                 "eng.exploration.arms = {}", "ex.cfg = ex.cfg.model_copy(update={'arms': (a,)})"])
def test_the_guard_finds_an_arm_added_to_a_running_block(bad):
    assert arm_set_changes(f"def f(eng, ex, a):\n    {bad}\n") == {"f"}


def test_the_arm_registry_module_only_reports():
    """Nothing in it takes an arm, a cap or an entry decision: its functions read the ids, journal and publish."""
    from goldbot.engine import arm_registry
    funcs = {n.name for n in ast.parse(Path(arm_registry.__file__).read_text()).body if isinstance(n, ast.FunctionDef)}
    assert funcs == {"arm_ids", "report", "published"}


@pytest.mark.parametrize("flags", [["--to-db", "state"], ["--learning"], ["--registry", "r.jsonl"]])
def test_the_registration_command_has_no_way_to_write_an_arm_for_a_running_engine(flags, capsys):
    from goldbot.ops import autodisc_register
    with pytest.raises(SystemExit) as exc:
        autodisc_register.main(["f" * 64, "--account", "icm-demo", "--prereg", "p.md#1", *flags])
    assert exc.value.code == 2 and "unrecognized arguments" in capsys.readouterr().err


def test_the_demo_fact_read_at_the_signal_needs_every_fact_to_say_demo(tmp_path, monkeypatch):
    """`cost_probe.demo_now` (read by the model gates, rl-v1, geo-v1 and dp-v1) moved out of the hot-load unchanged."""
    from goldbot.engine import cost_probe
    eng, _ = _engine(tmp_path, [Arm(spec=_arm("peer").spec, style="intraday")])
    assert cost_probe.demo_now(eng) is True
    for name, value in (("_terminal_trade_mode", "real"), ("_terminal_trade_mode", None)):
        with monkeypatch.context() as m:
            m.setattr(cost_probe, name, lambda e, v=value: v)
            assert cost_probe.demo_now(eng) is False
    with monkeypatch.context() as m:
        m.setattr(cost_probe, "_phase_file", lambda e: (_ for _ in ()).throw(OSError("unreadable")))
        assert cost_probe.demo_now(eng) is False
    facts: list[tuple[str, Any]] = [("mode", "live"), ("probe_only", False)]
    for field, fact in facts:
        with monkeypatch.context() as m:
            m.setattr(eng.cfg, field, fact)
            assert cost_probe.demo_now(eng) is False
