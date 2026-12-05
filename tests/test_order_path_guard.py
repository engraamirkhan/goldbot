"""Order-path guard (finding ENG-ORDER-PATH-GUARD, audit 2026-11-20 engineering debt 5). Design rule: "RiskGate is the
only path to an order"; "exits are never gated".

An AST walk over goldbot/ finds every ENTRY send site, in any spelling the code base uses:
- `<x>.place_order(...)` (the Broker protocol's one entry call; execution/broker.py) or a bare `place_order(...)`;
- `<x>.order_send(...)` (the MetaTrader5 terminal call; it sends entries and exits alike, so each function is listed);
- `order_send.send(...)` (engine/order_send.py, the engine's one send) and `<sender>.start(...)` on an order Sender;
- `<eng>._execute(...)` (Engine._execute: pending_orders row, then the send), `self._execute` inside class Engine only
  (the scheduler's `_execute` runs jobs);
- `<x>._call("place_order", ...)` (RemoteBroker's dispatch) and `getattr(b, "place_order")`.

Each site must be in ALLOWED, keyed (module, Class.function, kind) at its exact count: a new site fails until it is
listed with its reason, a second site in a listed function fails, and a stale entry fails until it is struck. A site
listed with `gated_by` must, in the same function, assign the result of that gate call to a name and read
`<name>.allowed` after it, both lexically before the send. Every other entry names the only way it is reached, and the
tests below pin those chains: `order_send.send` only from `Engine._execute`, `Engine._execute` only behind
`books.check` (which is `RiskGate.check` on every return that can allow), the bridge smoke's send only behind
`RiskGate.check_operational` (ADR 0021).

Exits stay ungated: `close` and `modify` are not entry sites, and no function that calls a broker's `close` or `modify`
may call a gate check (`test_no_exit_calls_a_risk_gate_check`).

Limits, stated plainly: "before" is source order inside one function, not a data-flow proof; a call through a
variable method name (the bridge server's `getattr(broker, method)`) is not seen. The bridge server is the transport for
the brain's RemoteBroker, whose one producer of "place_order" is listed here.
"""
from __future__ import annotations

import ast
import functools
from collections import Counter
from pathlib import Path
from typing import NamedTuple

GOLDBOT = Path(__file__).parents[1] / "goldbot"
EXPLORATION = GOLDBOT / "engine" / "exploration.py"
# measured 3,475 lines on 2026-12-05 (+25 so parallel lanes in flight merge); far above a sensible module size, so this
# cap only falls: a split moves code out and lowers it in the same PR, and raising it needs a CTO ruling (as runner.py)
EXPLORATION_LINE_CAP = 3500


class Site(NamedTuple):
    module: str        # path under goldbot/, posix
    function: str      # Class.function, or <module>
    kind: str          # place_order | order_send | order_send.send | sender.start | _execute | "place_order"


class Allowed(NamedTuple):
    sites: int         # how many sends of this kind the function makes
    reason: str
    gated_by: str | None = None   # a dotted call ("books.check") whose `.allowed` must be read before the send


# The sanctioned entry path, brain side: a gate site (RiskGate.check read) -> Engine._execute -> order_send.send ->
# order_send._send -> Broker.place_order (on this thread, or a Sender's). Then the broker adapters, which ARE the
# Broker.place_order the engine calls: RemoteBroker -> the bridge (its own checks) -> GuardedBroker -> MT5Broker.
ALLOWED: dict[Site, Allowed] = {
    # --- gate sites: each assigns the RiskGate's decision and reads `.allowed` before Engine._execute
    Site("engine/runner.py", "Engine._decide", "_execute"): Allowed(
        1, "the decision-bar entry (demo auto entry, ADR 0036): books.check is RiskGate.check on the account's state",
        "books.check"),
    Site("engine/runner.py", "Engine._apply_decision", "_execute"): Allowed(
        1, "the owner-approved entry: books.check runs again at the click on a fresh quote (re-check at approval)",
        "books.check"),
    Site("engine/cost_probe.py", "_place", "_execute"): Allowed(
        1, "every probe's and exploration arm's order core (engine/exploration.py sends through it): books.check, "
           "then the probe's own loss and budget caps", "books.check"),
    # --- the engine's one send, reached only from the gate sites above (pinned by the chain tests below)
    Site("engine/runner.py", "Engine._execute", "order_send.send"): Allowed(
        1, "Engine._execute: pending_orders row first, then the send; only called from the gate sites"),
    Site("engine/order_send.py", "_send", "place_order"): Allowed(
        1, "order_send._send on the tick thread (direct terminal or paper broker); only called from order_send.send"),
    Site("engine/order_send.py", "_send", "sender.start"): Allowed(
        1, "order_send._send through the bridge: the same order on the Sender's thread (its own client)"),
    Site("engine/order_send.py", "Flight.run", "place_order"): Allowed(
        1, "the Sender thread's call of the one order Sender.start was given by order_send._send"),
    # --- the broker adapters: they implement Broker.place_order, so they are what order_send._send calls
    Site("execution/bridge.py", "RemoteBroker.place_order", '"place_order"'): Allowed(
        1, "the brain's bridge client: Broker.place_order serialised to the bridge, the one producer of the method"),
    Site("execution/bridge.py", "make_handler.lane_call", "place_order"): Allowed(
        1, "bridge server: a place_order request from the brain onto the order lane (BACKLOG 135), after the "
           "bridge's own gate (token, terminal account); the lane's broker is a GuardedBroker"),
    Site("execution/bridge_lane.py", "serve_lane", "place_order"): Allowed(
        1, "order-lane child process: the bridge's order on its own terminal connection, through GuardedBroker"),
    Site("execution/bridge.py", "GuardedBroker.place_order", "place_order"): Allowed(
        1, "the bridge's last-line checks (magic block, lot ceiling, notional ceiling, terminal account, order age) "
           "and then the MT5 adapter: only ever refuses, never originates an order"),
    Site("execution/mt5_adapter.py", "MT5Broker.place_order", "order_send"): Allowed(
        1, "the MetaTrader5 terminal call for an entry: the end of the chain, reached through GuardedBroker"),
    Site("execution/mt5_adapter.py", "MT5Broker.modify", "order_send"): Allowed(
        1, "an EXIT (stop/target modify, TRADE_ACTION_SLTP): exits are never gated; listed only because the "
           "terminal spells entries and exits with the same order_send"),
    Site("execution/mt5_adapter.py", "MT5Broker.close", "order_send"): Allowed(
        1, "an EXIT (the closing deal): exits are never gated; listed only because the terminal spells entries and "
           "exits with the same order_send"),
    # --- the bridge smoke (ADR 0021): one owner-approved minimum lot, behind RiskGate.check_operational
    Site("ops/smoke.py", "_Run.send", "place_order"): Allowed(
        1, "bridge smoke round trip: only called from _Run.approve_and_trade after gd2 = self.decide(...) "
           "(RiskGate.check_operational) and gd2.allowed, at the owner's click (pinned below)"),
}


# ------------------------------------------------------------------ the finder
def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return "?"


def _kind(call: ast.Call, cls: str | None) -> str | None:
    """The entry-send kind of this call, or None (exits, reads and everything else)."""
    f = call.func
    if (_dotted(f) == "getattr" or _dotted(f).endswith("._call")) \
            and any(isinstance(a, ast.Constant) and a.value == "place_order" for a in call.args):
        return '"place_order"'
    if isinstance(f, ast.Name):
        return "place_order" if f.id == "place_order" else None
    if not isinstance(f, ast.Attribute):
        return None
    recv = _dotted(f.value)
    if f.attr == "place_order":
        return "place_order"
    if f.attr == "send" and recv == "order_send":
        return "order_send.send"
    if f.attr == "order_send":
        return "order_send"
    if f.attr == "start" and recv.split(".")[-1] in ("sender", "order_sender"):
        return "sender.start"
    if f.attr == "_execute" and (recv != "self" or cls == "Engine"):
        return "_execute"
    return None


def _functions(tree: ast.Module) -> list[tuple[str, str | None, ast.AST]]:
    """(Class.function, class, node) for every function, and (<module>, None, module) for the module body."""
    out: list[tuple[str, str | None, ast.AST]] = [("<module>", None, tree)]

    def visit(node: ast.AST, scope: list[str], cls: str | None) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, [*scope, child.name], child.name)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.append((".".join([*scope, child.name]), cls, child))
                visit(child, [*scope, child.name], cls)
    visit(tree, [], None)
    return out


def _own_calls(fn: ast.AST) -> list[ast.Call]:
    """The calls in this function's own body (nested functions and classes are their own scopes; lambdas are not)."""
    found: list[ast.Call] = []

    def walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, ast.Call):
                found.append(child)
            walk(child)
    walk(fn)
    return found


@functools.cache
def _modules(root: Path) -> dict[str, ast.Module]:
    """Every module under `root`, parsed once per test session (goldbot/ is ~500 files)."""
    return {p.relative_to(root).as_posix(): ast.parse(p.read_text(), filename=str(p))
            for p in sorted(root.rglob("*.py"))}


def entry_sites(root: Path) -> tuple[Counter[Site], dict[Site, list[tuple[ast.AST, ast.Call]]]]:
    """Every entry-send call under `root` by (module, function, kind), with the nodes for the gate check."""
    counts: Counter[Site] = Counter()
    nodes: dict[Site, list[tuple[ast.AST, ast.Call]]] = {}
    for mod, tree in _modules(root).items():
        for name, cls, fn in _functions(tree):
            for call in _own_calls(fn):
                kind = _kind(call, cls)
                if kind is not None:
                    site = Site(mod, name, kind)
                    counts[site] += 1
                    nodes.setdefault(site, []).append((fn, call))
    return counts, nodes


def _gated_before(fn: ast.AST, send: ast.Call, gate: str) -> bool:
    """In `fn`, `<name> = <gate>(...)` (or `<name>, ... = ...`) and then a read of `<name>.allowed`, both before `send`."""
    names: list[tuple[str, int]] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and _dotted(node.value.func) == gate \
                and node.lineno < send.lineno:
            target = node.targets[0]
            first = target.elts[0] if isinstance(target, ast.Tuple) and target.elts else target
            if isinstance(first, ast.Name):
                names.append((first.id, node.lineno))
    return any(isinstance(node, ast.Attribute) and node.attr == "allowed" and isinstance(node.value, ast.Name)
               and node.value.id == name and line < node.lineno <= send.lineno
               for name, line in names for node in ast.walk(fn))


def violations(root: Path, allowed: dict[Site, Allowed]) -> list[str]:
    """What breaks the order-path rule under `root`: unlisted sites, changed counts, stale entries, ungated sends."""
    counts, nodes = entry_sites(root)
    bad = [f"unlisted entry send {s.kind} in {s.module} {s.function} (x{n}): an entry goes out only behind "
           "RiskGate.check (list it with its reason and gate, or route it through Engine._execute)"
           for s, n in sorted(counts.items()) if s not in allowed]
    bad += [f"stale allow-list entry (strike it): {s}" for s in sorted(allowed) if s not in counts]
    bad += [f"{s.kind} in {s.module} {s.function}: {counts[s]} sites, listed {a.sites}; never add one"
            for s, a in sorted(allowed.items()) if s in counts and counts[s] != a.sites]
    for s, a in sorted(allowed.items()):
        if a.gated_by is None:
            continue
        for fn, call in nodes.get(s, []):
            if not _gated_before(fn, call, a.gated_by):
                bad.append(f"{s.kind} in {s.module} {s.function} line {call.lineno} is not behind "
                           f"`gd = {a.gated_by}(...)` and a read of `gd.allowed`")
    return bad


def _function(mod: str, qualname: str) -> ast.AST:
    tree = ast.parse((GOLDBOT / mod).read_text())
    return next(fn for name, _, fn in _functions(tree) if name == qualname)


def _callers(attr: str, *, receivers: tuple[str, ...] | None = None) -> set[tuple[str, str]]:
    """(module, function) of every call of `<recv>.<attr>(...)` or `<attr>(...)` under goldbot/."""
    out: set[tuple[str, str]] = set()
    for mod, tree in _modules(GOLDBOT).items():
        for name, _, fn in _functions(tree):
            for call in _own_calls(fn):
                f = call.func
                hit = (isinstance(f, ast.Attribute) and f.attr == attr
                       and (receivers is None or _dotted(f.value) in receivers)) \
                    or (receivers is None and isinstance(f, ast.Name) and f.id == attr)
                if hit:
                    out.add((mod, name))
    return out


# ------------------------------------------------------------------ the rule on goldbot/
def test_every_entry_send_is_listed_and_every_gated_one_reads_the_risk_gate_first():
    """"RiskGate is the only path to an order": each entry send in goldbot/ is an ALLOWED site at its count, with its
    reason, and a site listed with a gate assigns that gate's decision and reads `.allowed` before it sends."""
    bad = violations(GOLDBOT, ALLOWED)
    assert not bad, "\n".join(bad)


def test_every_allow_list_entry_states_its_reason():
    assert all(len(a.reason) >= 40 for a in ALLOWED.values()), "each allowed site needs a reason worth reading"


def test_order_send_send_is_reached_only_from_engine_execute():
    """engine/order_send.py `send` is the engine's one send; only `Engine._execute` calls it (pending_orders row first),
    and `_send` (the call on this thread or the Sender's) only from `send`."""
    assert _callers("send", receivers=("order_send",)) == {("engine/runner.py", "Engine._execute")}
    assert {c for c in _callers("_send") if c[0] == "engine/order_send.py"} == {("engine/order_send.py", "send")}


def test_engine_execute_is_called_only_behind_books_check():
    """Every caller of `Engine._execute` is a gated ALLOWED site (`books.check` read before the send)."""
    gated = {(s.module, s.function) for s, a in ALLOWED.items() if s.kind == "_execute" and a.gated_by == "books.check"}
    callers = {(s.module, s.function) for s in entry_sites(GOLDBOT)[0] if s.kind == "_execute"}
    assert callers and callers == gated


def test_books_check_is_risk_gate_check_on_every_return_that_can_allow():
    """engine/books.py `check`: every return is a refusal (`GateDecision(allowed=False, ...)`) or `ceiling(...)` of a
    `RiskGate.check` decision; `ceiling` only ever refuses (returns its `gd` or a refusal)."""
    check = _function("engine/books.py", "check")
    from_gate = {t.id for node in ast.walk(check) if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                 and _dotted(node.value.func) == "eng.gate.check" for t in node.targets if isinstance(t, ast.Name)}

    def refusal(v: ast.AST | None) -> bool:
        return isinstance(v, ast.Call) and _dotted(v.func) == "GateDecision" and any(
            k.arg == "allowed" and isinstance(k.value, ast.Constant) and k.value.value is False for k in v.keywords)

    def gated(v: ast.AST | None) -> bool:
        if not (isinstance(v, ast.Call) and _dotted(v.func) == "ceiling" and len(v.args) == 3):
            return False
        gd = v.args[2]
        return (isinstance(gd, ast.Call) and _dotted(gd.func) == "eng.gate.check") or \
            (isinstance(gd, ast.Name) and gd.id in from_gate)

    returns = [n.value for n in ast.walk(check) if isinstance(n, ast.Return)]
    assert returns and all(refusal(v) or gated(v) for v in returns)
    assert any(gated(v) for v in returns)
    ceiling = _function("engine/books.py", "ceiling")
    assert all(refusal(v) or (isinstance(v, ast.Name) and v.id == "gd")
               for v in (n.value for n in ast.walk(ceiling) if isinstance(n, ast.Return)))


def test_bridge_smoke_sends_only_behind_risk_gate_check_operational():
    """ADR 0021: `_Run.send` is called only from `_Run.approve_and_trade`, after `gd2 = self.decide(...)` and a read
    of `gd2.allowed`; `_Run.decide` returns `RiskGate.check_operational`'s decision."""
    smoke_callers = {c for c in _callers("send", receivers=("self",)) if c[0] == "ops/smoke.py"}
    assert smoke_callers == {("ops/smoke.py", "_Run.approve_and_trade")}
    caller = _function("ops/smoke.py", "_Run.approve_and_trade")
    send = next(c for c in _own_calls(caller) if _dotted(c.func) == "self.send")
    assert _gated_before(caller, send, "self.decide")
    decide = _function("ops/smoke.py", "_Run.decide")
    (ret,) = [n.value for n in ast.walk(decide) if isinstance(n, ast.Return)]
    assert isinstance(ret, ast.Tuple) and isinstance(ret.elts[0], ast.Call) \
        and _dotted(ret.elts[0].func) == "self.gate.check_operational"


def test_no_exit_calls_a_risk_gate_check():
    """"Exits are never gated": no function in goldbot/ that calls a broker's `close` or `modify` also calls
    `RiskGate.check`, `check_operational` or `books.check`."""
    gates = {"check", "check_operational"}
    bad = []
    for mod, tree in _modules(GOLDBOT).items():
        for name, _, fn in _functions(tree):
            calls = _own_calls(fn)
            exits = [c for c in calls if isinstance(c.func, ast.Attribute) and c.func.attr in ("close", "modify")
                     and "broker" in _dotted(c.func.value).split(".")[-1].lower()]
            gated = [c for c in calls if isinstance(c.func, ast.Attribute) and c.func.attr in gates
                     and _dotted(c.func.value).split(".")[-1] in ("gate", "books")]
            if exits and gated:
                bad.append(f"{mod} {name}")
    assert not bad, f"an exit next to a gate check: {bad}"


def test_exploration_py_stays_under_its_line_cap():
    """ENG-ORDER-PATH-GUARD "exploration.py capped": engine/exploration.py only shrinks (EXPLORATION_LINE_CAP)."""
    lines = len(EXPLORATION.read_text().splitlines())
    assert lines <= EXPLORATION_LINE_CAP, f"exploration.py has {lines} lines, over its cap of {EXPLORATION_LINE_CAP}: " \
        "move code out (exploration_*.py), never in"


# ------------------------------------------------------------------ the guard on deliberately bad code
GATED = '''
class Engine:
    def _execute(self, intent): ...

def decide(eng, intent, now):
    gd = books.check(eng, intent, now)
    if not gd.allowed:
        return None
    return eng._execute(intent)
'''


def _write(root: Path, src: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "mod.py").write_text(src)
    return root


def _gated_fixture() -> dict[Site, Allowed]:
    return {Site("mod.py", "decide", "_execute"): Allowed(1, "the fixture's gated entry", "books.check")}


def test_a_module_that_places_an_order_with_no_gate_fails_the_guard(tmp_path):
    root = _write(tmp_path / "bad", "def yolo(broker, intent):\n    return broker.place_order(intent)\n")
    bad = violations(root, {})
    assert len(bad) == 1 and "unlisted entry send place_order in mod.py yolo" in bad[0]


def test_the_finder_sees_every_spelling_of_an_entry_send(tmp_path):
    src = '''
class Engine:
    def go(self, i):
        self._execute(i)

class Scheduler:
    def run(self, job):
        self._execute(job)

def a(b, i, eng, mt5):
    b.place_order(i)
    place_order(i)
    mt5.order_send({})
    order_send.send(eng, i)
    eng.order_sender.start(i)
    eng._execute(i)
    b._call("place_order", i)
    getattr(b, "place_order")(i)
    b.close(1)
    b.modify(1, None, None)
'''
    counts, _ = entry_sites(_write(tmp_path / "all", src))
    assert counts == Counter({Site("mod.py", "a", "place_order"): 2, Site("mod.py", "a", "order_send"): 1,
                              Site("mod.py", "a", "order_send.send"): 1, Site("mod.py", "a", "sender.start"): 1,
                              Site("mod.py", "a", "_execute"): 1, Site("mod.py", "a", '"place_order"'): 2,
                              Site("mod.py", "Engine.go", "_execute"): 1})


def test_a_listed_site_whose_gate_is_read_before_the_send_passes(tmp_path):
    assert violations(_write(tmp_path / "ok", GATED), _gated_fixture()) == []


def test_a_listed_site_that_sends_before_reading_the_gate_fails(tmp_path):
    src = '''
def decide(eng, intent, now):
    res = eng._execute(intent)
    gd = books.check(eng, intent, now)
    return res if gd.allowed else None
'''
    bad = violations(_write(tmp_path / "late", src), _gated_fixture())
    assert len(bad) == 1 and "is not behind `gd = books.check(...)`" in bad[0]


def test_a_listed_site_that_calls_the_gate_but_never_reads_allowed_fails(tmp_path):
    src = "def decide(eng, intent, now):\n    gd = books.check(eng, intent, now)\n    return eng._execute(intent)\n"
    assert len(violations(_write(tmp_path / "unread", src), _gated_fixture())) == 1


def test_a_second_send_in_a_listed_function_and_a_stale_entry_both_fail(tmp_path):
    src = GATED.replace("return eng._execute(intent)", "eng._execute(intent)\n    return eng._execute(intent)")
    bad = violations(_write(tmp_path / "twice", src), {**_gated_fixture(),
                                                        Site("mod.py", "gone", "place_order"): Allowed(1, "gone")})
    assert any("2 sites, listed 1" in b for b in bad) and any("stale allow-list entry" in b for b in bad)
