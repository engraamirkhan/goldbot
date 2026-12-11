"""RL reward rl-v1 action classes (quant review M3 and card T1; goldbot/research/rl_reward.py `action_of`).

Every reason a candidate can be blocked for is in exactly one class: the policy's own skip (0), an operational block
(0, flagged `blocked:<reason>`), a deterministic infeasibility (a mask: no reward, flagged `mask:<reason>` and
`arm:<arm>` so the report counts it per account and arm), or a RiskGate / cap refusal (-c_cap, an explicit
allowlist). Anything else is unclassified: reward NULL, flagged `blocked_unclassified`. The guard below reads every
reason the engine can record (its source, by AST) and fails on one no class names."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pandas as pd
import pytest

from goldbot.engine import entry_refusals, exit_policy, geo_serve, long_bars, shadow_scoring
from goldbot.engine.exploration import BROKER_BAR_LATE
from goldbot.research import arm_rules, arm_rules_redbox, arm_rules_scalp, rl_reward
from goldbot.research.rl_reward import Penalties
from tests.test_rl_reward import BROKER, _candidate, _db, _replay, _score

ROOT = Path(__file__).resolve().parents[1] / "goldbot"
# the engine's reason emitters: calls whose positional arguments are a blocked reason
EMIT_CALLS = {"refuse", "_block", "candidate", "_skipped"}
# functions whose returned strings are blocked reasons, by file
REASON_FUNCS = {
    "engine/exploration.py": {"terminal_refusal"},
    "engine/exploration_budget.py": {"daily_refusal"},
    "engine/exploration_cohort.py": {"max_open_refusal", "send_refusal", "rooms", "shadow_refusal"},
    "engine/exploration_pyramid.py": {"plan"},
    "engine/arm_registry.py": {"entry_refusal", "bracket_refusal"},
    "research/arm_rules_spec.py": {"bracket_mismatch"},
}


def _consts(path: Path) -> dict[str, str]:
    """A module's top-level string constants."""
    out: dict[str, str] = {}
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            out.update({t.id: node.value.value for t in node.targets if isinstance(t, ast.Name)})
    return out


def _strings(node: ast.AST, consts: dict[str, str]) -> set[str]:
    """String constants, module constants and f-string literal prefixes (to their first ':', then 'x') under `node`."""
    if isinstance(node, ast.JoinedStr):
        head = node.values[0] if node.values else None
        if isinstance(head, ast.Constant) and ":" in str(head.value):
            return {str(head.value).split(":")[0] + ": x"}
        return set()
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        # `PREFIX + "tail"` (e.g. exit_policy.FALLBACK_REFUSAL + "refuse"): the prefix is the reason's class key,
        # read like an f-string's literal head; a prefix from another module is read by its attribute's value here
        left = node.left
        name = left.attr if isinstance(left, ast.Attribute) else getattr(left, "id", None)
        prefix: object = consts.get(name) if name else (left.value if isinstance(left, ast.Constant) else None)
        if prefix is None and isinstance(left, ast.Attribute):
            from goldbot.engine import exit_policy, geo_serve
            owner = geo_serve if ast.unparse(left.value) == "geo_serve" else exit_policy
            prefix = getattr(owner, left.attr, None)
        if isinstance(prefix, str) and prefix.endswith(":"):
            return {prefix[:-1] + ": x"}
    if isinstance(node, ast.Constant):
        return {node.value} if isinstance(node.value, str) else set()
    if isinstance(node, ast.Name):
        return {consts[node.id]} if node.id in consts else set()
    out: set[str] = set()
    for child in ast.iter_child_nodes(node):
        out |= _strings(child, consts)
    return out


def _from_emitters(path: Path) -> set[str]:
    tree, consts = ast.parse(path.read_text()), _consts(path)
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name in EMIT_CALLS:
                for a in node.args:
                    out |= {s for s in _strings(a, consts) if s and not s.startswith(" ")}
        elif isinstance(node, ast.Assign):
            target = ast.unparse(node.targets[0])
            if target == "ps.why" and isinstance(node.value, ast.Constant):
                out |= _strings(node.value, consts)
            if target == "rooms" and isinstance(node.value, ast.Dict):
                out |= {k.value for k in node.value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
            if target.startswith("rooms[") and isinstance(node.targets[0], ast.Subscript):
                out |= _strings(node.targets[0].slice, consts)
    return out


def _from_returns(path: Path, funcs: set[str]) -> set[str]:
    tree, consts = ast.parse(path.read_text()), _consts(path)
    out: set[str] = set()
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef) and fn.name in funcs:
            for r in ast.walk(fn):
                if isinstance(r, ast.Return) and r.value is not None:
                    if isinstance(r.value, ast.Dict):
                        out |= {str(k.value) for k in r.value.keys if isinstance(k, ast.Constant)}
                    elif isinstance(r.value, ast.Constant | ast.Name | ast.JoinedStr | ast.IfExp | ast.BoolOp):
                        out |= _strings(r.value, consts)
    return out


def _gate_tokens(path: Path) -> set[str]:
    """Every reason a RiskGate decision can carry: appended to a reasons list, added to one, returned as one, or
    passed as `reasons=`."""
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "append" and \
                ast.unparse(node.func.value).endswith(("reasons", "out")):
            for a in node.args:
                out |= _strings(a, {})
        elif isinstance(node, ast.AugAssign) and ast.unparse(node.target).endswith("reasons"):
            out |= _strings(node.value, {})
        elif isinstance(node, ast.keyword) and node.arg == "reasons":
            out |= _strings(node.value, {})
        elif isinstance(node, ast.Return) and isinstance(node.value, ast.List):
            out |= _strings(node.value, {})
    return {s for s in out if s and s != "x"}


def engine_reasons() -> set[str]:
    """Every blocked reason the engine can record on a candidate (main's sources)."""
    reasons = _from_emitters(ROOT / "engine/exploration.py") | _from_emitters(ROOT / "engine/cost_probe.py")
    reasons |= _from_emitters(ROOT / "engine/long_bars.py")
    for rel, funcs in REASON_FUNCS.items():
        reasons |= _from_returns(ROOT / rel, funcs)
    reasons |= _gate_tokens(ROOT / "risk/gate.py") | _gate_tokens(ROOT / "engine/books.py")
    reasons |= {r.name for r in entry_refusals.REFUSALS} | {entry_refusals.ERROR_PREFIX + "window_0207"}
    reasons |= {arm_rules.STOP_LT_FLOOR, arm_rules.STOP_GT_CAP, arm_rules_scalp.SPREAD_WIDE,
                arm_rules_redbox.NO_NEXT_BOX, arm_rules_redbox.REPLAY_ONLY, BROKER_BAR_LATE, long_bars.WEEKEND,
                shadow_scoring.GATE_REFUSAL + "m-1"}
    # geo-v1 (engine/geo_serve.py `decide` / `intent`): its own refusals and its two prefixes
    reasons |= {*geo_serve.GEO_REFUSALS, geo_serve.OFF + "not_demo", geo_serve.SKIP + "abc"}
    # the multi-symbol joins of a gate decision (`cost_probe._place`: ",".join(gd.reasons)) are read token by token
    return {r for r in reasons if r and r not in {",", "exploration:", "cap", "refused", "sent"}}


def test_the_engine_reason_census_finds_the_known_emitters():
    """The census is not empty by accident: it sees each emitter kind."""
    got = engine_reasons()
    for r in ("global_cap", "arm_runaway", "cohort_week_cap", "daily_entries", "group_closed", "registry_unverified",
              "bracket_late: x", "spread_too_wide", "symbol_mismatch", "window_0207", "stop_gt_cap", "arm_retired",
              "probe_loss_above_cap", "native_stop_above_cap", "thin_cell_complete", "weekend"):
        assert r in got, r
    assert len(got) > 120


def test_geo_reasons_are_classified_off_operational_skip_skip_the_rest_masks():
    """geo-v1 (trading-safety on c8686955): `geo_off:*` is operational (fail closed, nothing judged), `geo_skip:*` the
    model's own skip, and the shadow, stop-cap, not-learning and cohort refusals deterministic masks."""
    assert rl_reward.classify(geo_serve.OFF + "no_vector") == "operational"
    assert rl_reward.classify(geo_serve.SKIP + "abc") == "skip"
    assert {rl_reward.classify(r) for r in geo_serve.GEO_REFUSALS} == {"mask"}
    assert geo_serve.OFF[:-1] + ": x" in engine_reasons()          # the census sees `geo_serve.OFF + "..."`


def test_every_block_reason_the_engine_emits_is_classified():
    unclassified = sorted(r for r in engine_reasons() if rl_reward.classify(r) == "unclassified")
    assert unclassified == []


def test_the_classes_do_not_overlap_and_refused_is_an_explicit_allowlist():
    named = [rl_reward.SKIP_REASONS, rl_reward.OPERATIONAL_REASONS, rl_reward.MASK_REASONS, rl_reward.REFUSED_REASONS]
    for i, a in enumerate(named):
        for b in named[i + 1:]:
            assert not a & b, a & b
    assert rl_reward.classify("global_cap") == "refused" and rl_reward.classify("spread_too_wide") == "refused"
    assert rl_reward.classify("something_new") == "unclassified"


@pytest.mark.parametrize("reason", ["rl_gate:kill_unread", "rl_gate:nonfinite", "rl_gate:stale",
                                    "candidate_claimed:icm-demo", "family_netting_second_order",
                                    "open_risk_unknown", "rl_ledger_unread"])
def test_rl_gate_and_multi_sender_and_netting_blocks_are_operational_and_score_zero(reason):
    assert rl_reward.classify(reason) == "operational"
    action, flags = rl_reward.action_of(False, reason, arm_id="a")
    assert action == "skipped" and flags == (f"blocked:{reason}",)


def test_a_gate_decision_joining_several_reasons_is_classified_by_its_worst_token():
    assert rl_reward.classify("spread_too_wide,max_positions") == "refused"
    assert rl_reward.classify("spread_too_wide,invalid_volume") == "mask"         # infeasible whatever else
    assert rl_reward.classify("spread_too_wide,no_such_reason") == "unclassified"
    assert rl_reward.classify("invalid:daily_cap") == "refused"


def test_scored_blocks_by_class(tmp_path):
    """Skip 0; operational 0 named; mask no reward, named per account and arm; refusal -c_cap; unknown NULL flagged."""
    db = _db(tmp_path)
    cases = {"b-skip": "control_thinned", "b-op": "rl_gate:kill_unread", "b-mask": "stop_above_cap",
             "b-cap": "pot_slots", "b-new": "something_new"}
    for cid, why in cases.items():
        _candidate(db, cid, taken=False, blocked=why)
        _replay(db, cid, 0.4)
    got = _score(db, penalties=Penalties(cap=0.02))
    flags = {cid: json.loads(got.loc[cid, "flags"]) for cid in cases}
    assert (got.loc["b-skip", "action"], got.loc["b-skip", "reward"]) == ("skipped", 0.0)
    assert (got.loc["b-op", "action"], got.loc["b-op", "reward"]) == ("skipped", 0.0)
    assert "blocked:rl_gate:kill_unread" in flags["b-op"]
    assert got.loc["b-mask", "action"] == "masked" and pd.isna(got.loc["b-mask", "reward"])
    assert {"mask:stop_above_cap", "arm:a"} <= set(flags["b-mask"]) and got.loc["b-mask", "account_id"]
    assert got.loc["b-cap", "action"] == "refused" and got.loc["b-cap", "reward"] == pytest.approx(-0.02)
    assert got.loc["b-new", "action"] == "unclassified" and pd.isna(got.loc["b-new", "reward"])
    assert "blocked_unclassified" in flags["b-new"]
    assert all(got.loc[c, "counterfactual"] == pytest.approx(0.4) for c in cases)    # logged on every class
    assert set(got.index) == set(cases) and BROKER


def test_the_candidate_claim_and_family_room_codes_are_classified():
    """Trading-safety M1 on the candidate claim (engine/exit_policy.py constants, emitted by the one-order-per-candidate
    claim and the family room): a later sender refused by a claim or an undecided higher sender, and an unreadable
    claim, are operational; the family's netting refusal is operational; the family room is a refusal."""
    assert rl_reward.classify(exit_policy.CLAIMED + "RBR15") == "operational"
    assert rl_reward.classify(exit_policy.UNDECIDED + "RBR15DP") == "operational"
    assert rl_reward.classify(exit_policy.CLAIM_UNREADABLE) == "operational"
    assert rl_reward.classify(exit_policy.FAMILY_NETTING) == "operational"
    assert rl_reward.classify(exit_policy.FAMILY_ROOM) == "refused"
