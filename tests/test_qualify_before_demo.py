"""Owner rule 2026-10-30 (ADR 0061): "every strategy should have been back tested and qualified before it is tested and
learn from live trades that are taken on demo accounts". A strategy arm sends a demo entry only with a passing
`qualification` on its own row (a screen on 2010-2017 AND a confirm on 2018-2025-09, verdict pass, measured costs, every
doc it cites present in the repo); random controls and cost arms are exempt by an explicit `role`. Enforced twice: the
loader stamps the refusal (`arms.load_arms`), the engine's arm selection refuses again from the row itself. A refused
arm stays configured (as a spec retirement), so an open position keeps every exit; a bad qualification refuses its arm
and never stops the engine."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import yaml

from goldbot.engine import cost_probe, exploration
from goldbot.instruments import registry
from goldbot.ops import accounts as acc_mod
from goldbot.ops import health
from goldbot.research import arm_rules, arms
from tests.test_exploration_engine import CLOSE, LOSS, QUALIFIED, SHORT, _arm, _at, _engine, _rule
from tests.test_focus_1215 import BXL_ARMS, BXL_TWINS, FOCUS_ARMS
from tests.test_gold_only_demo_1113 import RETIRED_1114  # every non-gold row (gold-only ruling)
from tests.test_learning_mi import MI_ARMS, MI_CONTROLS  # the multi-instrument learning pairs
from tests.test_retire_loss_arms_1112 import RETIRED_1113  # the six arms and five named I0 rows

SPEC = Path(__file__).resolve().parents[1] / "config" / "exploration_arms.yaml"
RULE = "unqualified (owner rule 2026-10-30)"
CONTROLS = "S0 S0R I0 W0 VI0 VW0 C1H VC1H ZCD ZCV F1C G1C F2C C30C XC15 VS0 WKS0 WKI0 GS1C".split()   # + ADR 0062
# multi-instrument demo (plan 2026-11-02): each listed instrument's own random controls S0-<key> / I0-<key>
INSTRUMENT_CONTROLS = {f"{g}-{k}" for k in registry().instruments if k != "XAUUSD" for g in ("S0", "I0")}
CONTROLS += sorted(INSTRUMENT_CONTROLS)
# execution/cost calibration controls (prereg-amendment-2026-11-10-execution-controls.md): run with no qualification
EXECUTION = {"icm-demo": {"IEX15", "IEX1H"}, "vantage-demo": {"VEX15", "VEX1H"}}
CONTROLS += sorted(set().union(*EXECUTION.values()))
# ADR 0061 amendment 2026-11-01 (owner instruction): GS1 runs unqualified as an owner experiment until 2026-11-27
OWNER_EXPERIMENTS = {"GS1"}
OWNER_UNTIL = pd.Timestamp("2026-11-27", tz="UTC")
COSTS = "F1A G1A".split()
# what each account may still enter on 2026-10-30 (exempt and not retired) and what it now refuses (registered strategy
# arms that A2 had not retired: the A2 retirements are refused anyway)
RUNNING = {"icm-demo": {"C1H", "G1A", "G1C", "I0", "W0", "ZCD", "GS1C"}
           | ({"GS1"} if pd.Timestamp.now(tz="UTC").normalize() <= OWNER_UNTIL else set()), "icm-probe": {"F1A", "F1C", "S0", "S0R"},
           "vantage-demo": {"VC1H", "VI0", "VW0", "ZCV"}, "vantage-247": {"WKS0", "WKI0"}}   # ADR 0062: controls only
# multi-instrument demo (lane L3): the random controls of the instruments each account lists run there too
for _acc in acc_mod.load_accounts(logins=False).values():
    if _acc.account_id in RUNNING:
        RUNNING[_acc.account_id] |= {f"{g}-{k}" for k in _acc.instruments for g in ("S0", "I0")}
for _aid, _ids in EXECUTION.items():
    RUNNING[_aid] |= _ids
NEWLY_REFUSED = {"icm-demo": {"BXR15", "BXR1H", "BXR30", "BXR4H", "XBB15", "Z10D", "Z3D", "Z4D", "Z6D", "Z7D", "Z9D"},
                 "icm-probe": {"S5A", "S5B", "Z1P", "Z2P", "Z4P", "Z5P", "Z7P"},
                 "vantage-demo": {"Z6V", "Z7V"}, "vantage-247": set()}
# ADR 0061 amendment 2026-11-02 (docs/research/learning-2026-11-02.md): the refused arms with a fixed bracket became
# learning rows, each with a matched control (ZCD/ZCV shared, LC* dedicated). They enter only once their K rows are in
# the registry: without it (CI, a checkout) they and the dedicated controls are refused, fail closed
LEARNING = {"icm-demo": {"Z10D", "Z3D", "Z4D", "Z6D", "Z7D", "Z9D"},
            "icm-probe": {"S5A", "S5B", "Z1P", "Z2P", "Z4P", "Z5P", "Z7P"}, "vantage-demo": {"Z6V", "Z7V"},
            "vantage-247": set()}
# ADR 0095 (demo learning cohort, 2026-11-24): Z3D/Z9D/Z10D moved from icm-demo to icm-probe's cohort, with their LC*
# controls
COHORT_MOVED = {"Z3D", "Z9D", "Z10D"}
LEARNING["icm-demo"] -= COHORT_MOVED
LEARNING["icm-probe"] |= COHORT_MOVED
NEWLY_REFUSED["icm-demo"] -= COHORT_MOVED
NEWLY_REFUSED["icm-probe"] |= COHORT_MOVED
LEARNING_CONTROLS = {k: {"LC" + a for a in v} for k, v in LEARNING.items()}      # one per arm (quant (2)/(3))
# learning-mi-2026-11-02.md (run since lane L3): each listed instrument's learning pair, refused without its K rows
MI_PAIRS = {a.account_id: {f"{g}-{k}" for k in a.instruments for g in ("LB", "LBC")}
            for a in acc_mod.load_accounts(logins=False).values() if a.account_id in LEARNING}
# the red-box week (prereg-amendment-2026-11-15-redbox-week.md): learning arms with dedicated replay-only controls,
# refused without their K rows like every learning pair
REDBOX = {"icm-probe": {"RB15", "RB1H", "RB4H"}, "icm-demo": set(), "vantage-demo": set(), "vantage-247": set()}
REDBOX_CONTROLS = {k: {"RBC" + a.removeprefix("RB") for a in v} for k, v in REDBOX.items()}
# GD-1 A1 (prereg-amendment-2026-11-20-gd1-asia-learning.md): a learning arm and its replay-only control per ICM host,
# refused without their K rows like every learning pair
GD1 = {"icm-demo": {"GD1D"}, "icm-probe": {"GD1P"}, "vantage-demo": set(), "vantage-247": set()}
GD1_CONTROLS = {k: {a[:3] + "C" + a[3:] for a in v} for k, v in GD1.items()}
# rl-v1 (prereg-2026-11-30-rl-v1.md section 7, R201): RBR15RL on each variant account
# (prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md), refused until its K row is booked
RL_ROWS = {"icm-demo": {"RBR15RL"}, "icm-probe": {"RBR15RL"}, "vantage-demo": {"RBR15RL"}, "vantage-247": set()}
# geo-v1 (prereg-2026-12-11-geo-v1.md section 7, slice S4): the GEO spec rows (role learning), registered on icm-probe
# until geo-v1 closed 2026-12-12 on its history read ABSTAIN; retired since and off every account
GEO_ROWS = {"icm-demo": set(), "icm-probe": {"Z9DGEO", "Z10DGEO", "Z5PGEO", "Z3DGEO", "RBR15GEO"}, "vantage-demo": set(), "vantage-247": set()}
# box-learn-v1 A4 (prereg-2026-12-15-box-learn-v1.md): the take-all learning arms and their replay-only twins on
# icm-probe only, refused until their K rows are booked like every learning pair
BXL = {"icm-demo": set(), "icm-probe": set(BXL_ARMS), "vantage-demo": set(), "vantage-247": set()}
BXL_CONTROLS = {k: {BXL_TWINS[a] for a in v} for k, v in BXL.items()}
NO_REGISTRY = Path("/nonexistent/research_registry.jsonl")
# retired 2026-11-06 (spec rows; prereg-amendment-2026-11-06-control-thinning.md, a5-signoff-2026-11-06.md): neither
# running nor in the qualification view's refused list (a retirement is its own refusal); still configured
RETIRED_1106 = {f"{f}{tf}" for f in ("BXR", "BXT", "BXF") for tf in ("15", "30", "1H", "4H")} | {
    "XBB15", "I0", "VI0", "C1H", "VC1H", "W0", "VW0", "ZCV", "S5A", "S5B", "Z4D", "Z4P", "Z6D", "Z6V", "Z7D", "Z7P",
    "Z7V", "LCS5A", "LCS5B", "LCZ4D", "LCZ4P", "LCZ6D", "LCZ6V", "LCZ7D", "LCZ7P", "LCZ7V"}
# retired 2026-11-07 (prereg-amendment-2026-11-07-kill-only.md section 4): the free-standing XAUJPY control
RETIRED_1107 = {"S0-XAUJPY"}
# retired 2026-11-09 (prereg-amendment-2026-11-10-execution-controls.md section 9): its cost cell complete (rule 4)
RETIRED_1109 = {"I0-XAUJPY"}
# retired 2026-11-13 (prereg-amendment-2026-11-13-h90-cost-budget.md): cost budget, with their controls
RETIRED_1113_COST = {"Z1P", "Z2P", "Z3D", "LCZ1P", "LCZ2P", "LCZ3D"}
# retired 2026-11-13 (prereg-amendment-2026-11-13-survivor-reads.md section 2): KILL on the 2010-17 replay
RETIRED_1113_SURVIVORS = {"Z10D", "Z9D", "Z5P", "LCZ10D", "LCZ9D", "LCZ5P"}
# retired 2026-11-13 (prereg-amendment-2026-11-15-replay-only-controls.md (a)): S1A/S1B, as the 2026-11-06 amendment said
RETIRED_1113_THINNING = {"S1A", "S1B"}
# retired 2026-11-22 (research-director red-box week review 2026-11-20): RB15, no edge, with its dedicated control
RETIRED_1122_REDBOX = {"RB15", "RBC15"}
# retired 2026-12-07 (prereg-amendment-2026-12-07-rbr15-control-erratum.md section 3): rl-v1 closed by dependency, K 0
RETIRED_1207_RL = {"RBR15RL"}
# retired 2026-11-22 (owner priority: only arms with evidence place orders): no history pass
RETIRED_1122_NO_EVIDENCE = {"GS1", "GS1C", "RB1H", "RBC1H", "RB4H", "RBC4H"}
# retired 2026-12-09 (prereg-amendment-2026-11-10-execution-controls.md section 4 rule 3): the sample stop's end date
RETIRED_1209_EXECUTION = {"VEX15", "VEX1H", "IEX1H"}
# retired 2026-12-15 (docs/research/ruling-2026-12-15-focus.md section 2): the last ten running rows, box-learn-v1 only
RETIRED_1215_FOCUS = set(FOCUS_ARMS)
RETIRED = RETIRED_1106 | RETIRED_1107 | RETIRED_1109 | RETIRED_1113 | RETIRED_1114 | RETIRED_1113_COST | RETIRED_1113_SURVIVORS \
    | RETIRED_1113_THINNING | RETIRED_1122_REDBOX | RETIRED_1122_NO_EVIDENCE | RETIRED_1207_RL | RETIRED_1209_EXECUTION \
    | RETIRED_1215_FOCUS


def _row(arm_id: str = "Q1", **extra: Any) -> dict[str, Any]:
    a = arms.Arm(id=arm_id, rule="tsmom", timeframe="4h", params={"config": {}})
    return {**a.model_dump(exclude={"entry_refused"}), "config_hash": arms.arm_hash(a), **extra}


def _load(tmp_path: Path, rows: list[dict[str, Any]], registry: Path | None = None) -> dict[str, arms.Arm]:
    """The rows through the loader, against `registry` (default: a registry file that is not there)."""
    path = tmp_path / "arms.yaml"
    path.write_text(yaml.safe_dump({"arms": rows}))
    reg = registry if registry is not None else tmp_path / "no-registry.jsonl"
    return {a.id: a for a in arms.load_arms(path, registry=reg)}


def _cells(**change: Any) -> dict[str, Any]:
    return {"london:market": {**QUALIFIED["cost_cells"]["london:market"], **change}}


# ------------------------------------------------------------------------------------------------ the load layer
def test_the_loader_keeps_an_unqualified_strategy_arm_configured_but_stamps_it_refused_for_entries(tmp_path) -> None:
    got = _load(tmp_path, [_row("Q1"), _row("Q2", qualification=QUALIFIED)])
    assert got["Q1"].entry_refused.startswith(RULE) and "no qualification" in got["Q1"].entry_refused
    assert got["Q2"].entry_refused == ""


def test_a_qualification_outside_the_hash_leaves_the_frozen_body_and_its_hash_alone() -> None:
    a = arms.Arm.model_validate(_row("Q1"))
    b = arms.Arm.model_validate(_row("Q1", qualification=QUALIFIED, role="strategy"))
    assert arms.arm_hash(a) == arms.arm_hash(b) == a.config_hash


@pytest.mark.parametrize("change, why", [
    ({"confirm": ""}, "invalid"),                                           # a screen alone is no qualification
    ({"screen": "docs/research/no-such-screen.md"}, "does not exist"),
    ({"confirm": "../outside.md"}, "does not exist"),
    ({"confirm": "docs/research/research-plan.md"}, "same reference"),
    ({"verdict": "fail"}, "verdict"),
    ({"verdict": "PASS"}, "verdict"),
    ({"cost_basis": "modelled"}, "cost_basis"),
    ({"confirm_window": "2018-01-01..2025-10-31"}, "holdout"),
    ({"screen_window": "2010-01-01..2018-06-30"}, "before the confirm"),
    ({"screen_window": "2010 to 2017"}, "window"),
])
def test_a_qualification_needs_a_screen_and_a_confirm_both_passing_on_measured_costs_before_the_holdout(
        tmp_path, change: dict[str, str], why: str) -> None:
    got = _load(tmp_path, [_row("Q1", qualification={**QUALIFIED, **change})])["Q1"]
    assert got.entry_refused.startswith(RULE) and why in got.entry_refused, got.entry_refused


def test_a_doc_reference_may_carry_an_anchor(tmp_path) -> None:
    q = {**QUALIFIED, "screen": "docs/research/research-plan.md#table-3"}
    assert _load(tmp_path, [_row("Q1", qualification=q)])["Q1"].entry_refused == ""


@pytest.mark.parametrize("ref", ["docs/research/\x00plan.md", "docs/" + "a" * 5_000 + ".md", "registry:" + "a" * 5_000,
                                 "registry:abc\x00", "/etc/hosts", "docs/research", ""])
def test_a_reference_the_filesystem_cannot_read_refuses_its_arm_and_never_raises(tmp_path, ref: str) -> None:
    got = _load(tmp_path, [_row("Q1", qualification={**QUALIFIED, "confirm": ref}), _row("Q2", qualification=QUALIFIED)])
    assert got["Q1"].entry_refused.startswith(RULE) and got["Q2"].entry_refused == ""


def test_a_registry_reference_must_name_a_row_of_the_registry_file_when_the_file_is_there(tmp_path) -> None:
    reg = tmp_path / "research_registry.jsonl"
    reg.write_text(json.dumps({"trial": 1, "config_hash": "abc123", "status": "evaluated"}) + "\nnot json\n")
    ok = {**QUALIFIED, "confirm": "registry:abc123"}
    assert _load(tmp_path, [_row("Q1", qualification=ok)], reg)["Q1"].entry_refused == ""
    miss = {**QUALIFIED, "confirm": "registry:fff999"}
    assert "does not exist" in _load(tmp_path, [_row("Q1", qualification=miss)], reg)["Q1"].entry_refused


def test_without_the_registry_file_a_registry_reference_needs_the_evaluators_commit(tmp_path) -> None:
    def why(ref: str) -> str:
        return _load(tmp_path, [_row("Q1", qualification={**QUALIFIED, "confirm": ref})])["Q1"].entry_refused
    assert why("registry:abc123@" + "0123456789abcdef" * 2 + "01234567") == ""
    for bad in ("registry:abc123", "registry:abc123@" + "z" * 40, "registry:abc123@abc1234", "registry:@" + "a" * 40):
        assert why(bad).startswith(RULE) and "does not exist" in why(bad), bad


@pytest.mark.parametrize("change, why", [
    ({"cost_table": ""}, "invalid"),                                        # the cost table version is cited
    ({"cost_cells": {}}, "no measured cost cell"),                          # no measured cell: nothing qualifies
    ({"cost_cells": _cells(from_prior=True)}, "prior"),
    ({"cost_cells": _cells(n=29)}, "fills"),
    ({"cost_cells": _cells(charged_usd=0.04)}, "worse"),                     # below the measured mean
    ({"cost_cells": _cells(mean_usd=0.01, charged_usd=0.02)}, "worse"),      # below the prior
    ({"cost_cells": {"london:market": "measured"}}, "invalid"),
])
def test_measured_costs_cite_the_table_and_every_cell_is_measured_on_enough_fills_at_the_worse_of_measured_and_prior(
        tmp_path, change: dict[str, Any], why: str) -> None:
    got = _load(tmp_path, [_row("Q1", qualification={**QUALIFIED, **change})])["Q1"]
    assert got.entry_refused.startswith(RULE) and why in got.entry_refused, got.entry_refused


@pytest.mark.parametrize("bad", ["pass", ["pass"], {"verdict": "pass"}, 7])
def test_a_malformed_qualification_refuses_its_arm_and_never_stops_the_load(tmp_path, bad: Any) -> None:
    got = _load(tmp_path, [_row("Q1", qualification=bad), _row("Q2", qualification=QUALIFIED)])
    assert got["Q1"].entry_refused.startswith(RULE) and got["Q2"].entry_refused == ""


def test_a_written_entry_refused_value_is_overwritten_by_the_loader(tmp_path) -> None:
    assert _load(tmp_path, [_row("Q1", entry_refused="")])["Q1"].entry_refused.startswith(RULE)


def test_the_control_role_is_exempt_and_a_control_role_on_a_strategy_body_is_refused(tmp_path) -> None:
    rnd = arms.Arm(id="R1", rule="random_bracket", timeframe="15m",
                   params={"minutes": [0], "stop_atr": 1.5, "target_r": 2.0, "hold_bars": 4})
    rows = [{**rnd.model_dump(exclude={"entry_refused"}), "config_hash": arms.arm_hash(rnd), "role": "control"},
            _row("FAKE", role="control")]
    got = _load(tmp_path, rows)
    assert got["R1"].entry_refused == ""
    assert got["FAKE"].entry_refused.startswith(RULE) and "control" in got["FAKE"].entry_refused


def test_the_cost_role_is_only_for_f1a_and_g1a_each_naming_its_own_prereg_cost_read(tmp_path) -> None:
    assert arms.COST_ARMS == {"F1A": ("O-11", 200), "G1A": ("O-12", 100)}
    got = _load(tmp_path, [_row("K1", role="cost", cost_read="O-11"), _row("F1A", role="cost"),
                           _row("G1A", role="cost", cost_read="O-11")])
    for arm_id in ("K1", "F1A", "G1A"):
        assert got[arm_id].entry_refused.startswith(RULE) and "cost" in got[arm_id].entry_refused, arm_id
    ok = _load(tmp_path, [_row("F1A", role="cost", cost_read="O-11"), _row("G1A", role="cost", cost_read="O-12")])
    assert ok["F1A"].entry_refused == ok["G1A"].entry_refused == ""


# ------------------------------------------------------------------------------------------------ the live spec
@pytest.fixture(scope="module")
def spec() -> dict[str, arms.Arm]:
    return {a.id: a for a in arms.load_arms(SPEC, registry=NO_REGISTRY)}


@pytest.fixture
def _no_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine's loads read no K rows (CI and a checkout have no registry): the learning class fails closed."""
    monkeypatch.setattr(arms, "REGISTRY_PATH", NO_REGISTRY)


def test_the_spec_names_f1as_and_g1as_cost_reads_outside_the_hash(spec) -> None:
    assert (spec["F1A"].cost_read, spec["G1A"].cost_read) == ("O-11", "O-12")
    assert all(a.cost_read == "" for i, a in spec.items() if i not in arms.COST_ARMS)


def test_f1as_forward_graduation_rule_is_withdrawn_with_a_dated_note_and_its_stops_stay() -> None:
    text = (SPEC.parents[1] / "docs" / "research" / "prereg-2026-10-26-time-structure.md").read_text()
    assert "**Graduation:** H-61's rule at 300, **and** F1A" not in text
    assert "owner rule 2026-10-30" in text and "futility" in text


def test_every_exempt_arm_carries_its_role_and_every_other_arm_is_a_strategy_refused_today(spec) -> None:
    dedicated = set().union(*LEARNING_CONTROLS.values()) | MI_CONTROLS | set().union(*REDBOX_CONTROLS.values()) \
        | set().union(*GD1_CONTROLS.values()) | set().union(*BXL_CONTROLS.values())
    from tests.test_replay_only_retired_arms import REPLAY_BORN_RETIRED
    replay_controls = {i for i in REPLAY_BORN_RETIRED if i.startswith("RBRC")}      # retired, never sent
    assert {i for i, a in spec.items() if a.role == "control"} == set(CONTROLS) | dedicated | replay_controls
    assert {i for i, a in spec.items() if a.role == "cost"} == set(COSTS)
    assert {i for i, a in spec.items() if a.role == "owner_experiment"} == OWNER_EXPERIMENTS
    assert {i for i, a in spec.items() if a.role == "learning"} == set().union(*LEARNING.values()) | MI_ARMS \
        | set().union(*REDBOX.values()) | set().union(*GD1.values()) | set().union(*RL_ROWS.values()) \
        | set().union(*GEO_ROWS.values()) | set().union(*BXL.values())
    for arm_id, a in spec.items():
        if a.role == "owner_experiment":
            assert (a.entry_refused == "") == (pd.Timestamp.now(tz="UTC").normalize() <= OWNER_UNTIL), arm_id
        elif a.role == "strategy":       # 2026-10-30: no family has qualified (H-16, H-80 R2, H-82..H-84, H-17 FAIL)
            assert a.entry_refused.startswith(RULE), arm_id
        elif a.role == "learning" or arm_id in dedicated:       # no K rows here: refused, fail closed
            assert a.entry_refused.startswith(arms.LEARNING_RULE), arm_id
        elif a.params.get("control") in OWNER_EXPERIMENTS:     # an owner experiment's control stops with it
            assert (a.entry_refused == "") == (pd.Timestamp.now(tz="UTC").normalize() <= OWNER_UNTIL), arm_id
        else:
            assert a.entry_refused == "", arm_id


def test_every_account_runs_only_its_exempt_arms_and_keeps_every_refused_arm_configured(_no_registry) -> None:
    for acc in acc_mod.load_accounts(logins=False).values():
        cfg = exploration.config_for(acc)
        if cfg is None:
            continue
        configured = {a.arm_id for a in cfg.arms}
        refused = exploration.entry_refused(cfg)
        assert configured - set(refused) - exploration.spec_retired(cfg) == RUNNING[acc.account_id] - RETIRED
        assert (NEWLY_REFUSED[acc.account_id] | LEARNING_CONTROLS[acc.account_id]) - RETIRED <= set(refused) \
            <= configured
        learning = LEARNING[acc.account_id] | LEARNING_CONTROLS[acc.account_id]
        assert all(refused[i].startswith(RULE) for i in NEWLY_REFUSED[acc.account_id] - learning - RETIRED)
        assert all(refused[i].startswith(arms.LEARNING_RULE) for i in learning - RETIRED)


def test_with_their_k_rows_the_learning_arms_and_their_dedicated_controls_run_too(tmp_path, monkeypatch) -> None:
    import importlib.util
    mod_spec = importlib.util.spec_from_file_location("k", SPEC.parents[1] / "scripts" / "record_learning_k_rows.py")
    assert mod_spec is not None and mod_spec.loader is not None
    mod = importlib.util.module_from_spec(mod_spec)
    mod_spec.loader.exec_module(mod)
    reg = tmp_path / "research_registry.jsonl"
    reg.write_text("".join(json.dumps({"config_hash": h, "family": arms.LEARNING_FAMILY}) + "\n"
                           for h in mod.k_rows(SPEC)))
    monkeypatch.setattr(arms, "REGISTRY_PATH", reg)
    monkeypatch.setattr(arms, "_now", lambda: pd.Timestamp("2026-11-04", tz="UTC"))   # vantage-demo pairs: 11-04
    for acc in acc_mod.load_accounts(logins=False).values():
        cfg = exploration.config_for(acc)
        if cfg is None:
            continue
        running = {a.arm_id for a in cfg.arms} - set(exploration.entry_refused(cfg)) - exploration.spec_retired(cfg)
        want = RUNNING[acc.account_id] | LEARNING[acc.account_id] | LEARNING_CONTROLS[acc.account_id] \
            | MI_PAIRS[acc.account_id]
        assert running == want - RETIRED, acc.account_id


# ------------------------------------------------------------------------------------------------ the engine layer
@pytest.fixture
def _fixed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(arm_rules.RULE_FUNCS, SHORT, _rule(-1))
    monkeypatch.setattr(cost_probe, "stop_loss", lambda *a, **k: LOSS)


def _unqualified(arm: exploration.Arm) -> exploration.Arm:
    """The arm as a row without a qualification, and without the loader's stamp: the engine must refuse it itself."""
    return arm.model_copy(update={"spec": arm.spec.model_copy(update={"qualification": None, "entry_refused": ""})})


def _sent(eng: Any) -> list[str]:
    return [d["arm"] for d in eng.decisions if str(d.get("action", "")).startswith("exploration:")]


def test_the_engine_never_enters_an_unqualified_arm_journals_why_and_enters_a_qualified_one(tmp_path, _fixed) -> None:
    eng, pb = _engine(tmp_path, [_arm("ok"), _unqualified(_arm("raw"))], qualify=False)
    ex = eng.exploration
    assert ex is not None and set(ex.arms) == {"ok", "raw"} and ex.retired == {"raw"}
    [j] = [d for d in eng.decisions if d.get("action") == "exploration_arm_unqualified"]
    assert j["arm"] == "raw" and j["rule"].startswith(RULE)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _sent(eng) == ["ok"]


def test_the_engine_refuses_an_arm_the_loader_stamped_even_with_a_qualification_on_its_row(tmp_path, _fixed) -> None:
    arm = _arm("stamped")
    stamped = arm.model_copy(update={"spec": arm.spec.model_copy(update={"entry_refused": RULE + ": test"})})
    eng, pb = _engine(tmp_path, [stamped], qualify=False)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert eng.exploration is not None and eng.exploration.retired == {"stamped"} and _sent(eng) == []


def test_an_exempt_control_without_a_qualification_enters(tmp_path, _fixed) -> None:
    arm = _unqualified(_arm("ctl"))
    ctl = arm.model_copy(update={"spec": arm.spec.model_copy(update={"role": "control",
                                                                     "params": {**arm.spec.params, "control": "t"}})})
    eng, pb = _engine(tmp_path, [ctl], qualify=False)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _sent(eng) == ["ctl"]


def test_a_position_opened_before_its_arm_was_refused_keeps_every_exit_after_a_restart(tmp_path, _fixed) -> None:
    arm = _arm("i-short", side=-1, stop_usd=15.0, target_r=3.0, hold_bars=8)   # stop and target out of the path
    eng, pb = _engine(tmp_path, [arm])
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [pid] = list(eng.open)
    eng2, _ = _engine(tmp_path, [_unqualified(arm)], pb=pb, qualify=False)
    eng2.open.clear()
    eng2._reconcile(CLOSE)
    eng2._retry_closes(CLOSE)
    assert pid in eng2.open and len(pb.positions()) == 1      # adopted, not closed as an orphan
    exploration.on_pass(eng2, _at(eng2, pb, CLOSE + pd.Timedelta(minutes=15)))
    assert _sent(eng2) == [] and pid in eng2.open


def test_one_arm_with_a_broken_qualification_never_stops_the_engine_and_the_others_enter(tmp_path, _fixed) -> None:
    arm = _arm("broken")
    broken = arm.model_copy(update={"spec": arm.spec.model_copy(update={"qualification": ["not", "a", "record"],
                                                                        "entry_refused": ""})})
    eng, pb = _engine(tmp_path, [_arm("ok"), broken], qualify=False)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert eng.exploration is not None and eng.exploration.retired == {"broken"} and _sent(eng) == ["ok"]


# ------------------------------------------------------------------------------------------------ health
def test_health_lists_the_exempt_arms_running_and_the_unqualified_arms_refused_per_account(tmp_path) -> None:
    from tests.test_health import make_ctx
    ctx = make_ctx(tmp_path).model_copy(update={"qualification": lambda: {
        "icm-demo": (["C1H", "I0"], ["XBB15", "Z3D"]), "vantage-demo": (["VI0"], [])}})
    c = health.check_qualification(ctx)
    assert c.name == "qualification" and c.status == "ok"
    assert c.reason == ("icm-demo: running C1H, I0; refused 2 (XBB15, Z3D); "
                        "vantage-demo: running VI0; refused 0")


def test_health_warns_when_an_exploring_account_has_no_arm_that_may_enter(tmp_path) -> None:
    from tests.test_health import make_ctx
    ctx = make_ctx(tmp_path).model_copy(update={"qualification": lambda: {"icm-demo": ([], ["XBB15"])}})
    assert health.check_qualification(ctx).status == "warn"


def test_the_runtime_qualification_view_matches_the_engine_per_account(_no_registry) -> None:
    view = exploration.qualification_by_account(acc_mod.enabled_accounts())
    for account_id, (running, refused) in view.items():
        assert set(running) == RUNNING[account_id] - RETIRED
        assert set(refused) == (NEWLY_REFUSED[account_id] | LEARNING_CONTROLS[account_id] | MI_PAIRS[account_id]
                                | REDBOX[account_id] | REDBOX_CONTROLS[account_id] | GD1[account_id]
                                | GD1_CONTROLS[account_id] | RL_ROWS[account_id] | BXL[account_id]
                                | BXL_CONTROLS[account_id]) - RETIRED   # GEO rows: off icm-probe


# ------------------------------------------------------------------------------------------------ the cost read's end
# 10:00 New York: inside F1A's pit window (prereg-amendment-2026-11-07 section 8 refuses F1A/F1C entries outside it)
PIT = pd.Timestamp("2025-03-04 15:00", tz="UTC")


def _cost_arm(arm_id: str = "F1A", read: str = "O-11") -> exploration.Arm:
    arm = _arm(arm_id)
    return arm.model_copy(update={"spec": arm.spec.model_copy(update={"qualification": None, "entry_refused": "",
                                                                      "role": "cost", "cost_read": read})})


def _fills(tmp_path: Path, arm_id: str, n: int, *, censored: int = 0) -> None:
    """`n` admissible fills of `arm_id` in aux.db's ledger (filled, closed by its own barrier, P&L recorded), and
    `censored` more that do not count."""
    db = exploration.ledger_db(str(tmp_path))
    t = pd.Timestamp("2025-03-03 10:00", tz="UTC")
    with db.write() as conn:
        for i in range(n + censored):
            exploration.LEDGER.upsert(conn, exploration.ExplorationRecord(
                client_order_id=f"{arm_id}-{i}", account_id="icm-probe", arm_id=arm_id, family="x", tf="15m", side=1,
                lots=0.01, signal_utc=t, sent_utc=t, atr_usd=5.0, stop_usd=5.0, target_usd=10.0, hold_s=3600,
                fill_price=2000.0, exit_utc=t + pd.Timedelta(hours=1), pnl=-1.0, censored=i >= n))


def test_a_cost_arm_runs_until_its_cost_read_has_its_admissible_fills(tmp_path, _fixed) -> None:
    _fills(tmp_path, "F1A", 199, censored=5)                                 # censored closes never count
    eng, pb = _engine(tmp_path, [_cost_arm()], qualify=False)
    exploration.on_pass(eng, _at(eng, pb, PIT))
    assert _sent(eng) == ["F1A"]


def test_a_cost_arm_whose_cost_read_is_complete_is_refused_with_its_paired_control(tmp_path, _fixed) -> None:
    _fills(tmp_path, "G1A", 100)
    ctl = _cost_arm("G1C").spec.model_copy(update={"role": "control", "cost_read": "",
                                                   "params": {**_cost_arm("G1C").spec.params, "control": "t"}})
    eng, pb = _engine(tmp_path, [_cost_arm("G1A", "O-12"), _arm("G1C").model_copy(update={"spec": ctl})],
                      qualify=False)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    ex = eng.exploration
    assert ex is not None and {"G1A", "G1C"} <= ex.retired and set(ex.arms) >= {"G1A", "G1C"}   # still configured
    done = [d for d in eng.decisions if d.get("action") == "exploration_arm_cost_read_complete"]
    assert sorted(d["arm"] for d in done) == ["G1A", "G1C"]
    assert all(d["rule"] == "cost read complete, qualify first" for d in done)
    assert _sent(eng) == []


def test_an_unreadable_fill_count_keeps_the_cost_arm_running_and_warns(tmp_path, _fixed, monkeypatch) -> None:
    eng, pb = _engine(tmp_path, [_cost_arm()], qualify=False)

    def boom(*a: Any, **k: Any) -> Any:
        raise OSError("disk")
    monkeypatch.setattr(exploration, "admissible_fills", boom)
    exploration.on_pass(eng, _at(eng, pb, PIT))
    assert _sent(eng) == ["F1A"]
    assert [d["arm"] for d in eng.decisions if d.get("action") == "exploration_cost_read_unread"] == ["F1A"]


def test_the_engine_starts_and_runs_its_other_arms_when_one_row_cites_an_unreadable_path(tmp_path, _fixed) -> None:
    arm = _arm("nul")
    bad = arm.model_copy(update={"spec": arm.spec.model_copy(update={
        "qualification": {**QUALIFIED, "confirm": "docs/\x00" + "a" * 5_000}, "entry_refused": ""})})
    eng, pb = _engine(tmp_path, [_arm("ok"), bad], qualify=False)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert eng.exploration is not None and "nul" in eng.exploration.retired and _sent(eng) == ["ok"]
