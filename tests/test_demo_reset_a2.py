"""Demo reset under A2 (docs/research/prereg-amendment-2026-10-30-kill-rules.md; evaluator ruling R4 in
config/arm_reads.yaml): "Retire now (on sign-off): every unit that made < 2 admissible fills a session day over
2026-10-27..10-30 and is not exempt", and "A retired unit keeps its K, its registry row and its arm id (never
reused)". The retirement is recorded on the arm's frozen spec row (`retired_day`, `retired_rule`, outside the hash), so
the row, the id and the hash stay; the engine refuses every new entry of a retired arm on every account and keeps it
configured, so an open position keeps its stop, target, hold and every exit (never closed as an orphan). The random
controls, the cost arms that feed a confirmation read (F1A/F1C, G1A/G1C) and H-80's runner (BXR*) stay active."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from goldbot.engine import cost_probe, exploration
from goldbot.ops import accounts as acc_mod
from goldbot.research import arm_rules, arms

# config/accounts.yaml before the 2026-12-19 focus de-registration (tests/pre_focus.py): the arms these tests
# read left the live file; the record keeps their mechanisms covered until removal waves W2/W3 delete them
from tests.pre_focus import PRE_FOCUS_ACCOUNTS
from tests.test_evidence_only_orders import NO_EVIDENCE_1122
from tests.test_exploration_engine import CLOSE, LOSS, SHORT, _arm, _at, _engine, _rule
from tests.test_focus_1215 import BXL_ROWS, FOCUS_ARMS
from tests.test_retire_loss_arms_1112 import RETIRED_1113  # the six arms and five named I0 rows

# research-director ruling 2026-11-13 (gold-only demo): every non-gold row, retired 2026-11-14
GOLD_ONLY = arms.GOLD_ONLY_RULE

SPEC = Path(__file__).resolve().parents[1] / "config" / "exploration_arms.yaml"
RULE = "A2 readability, 2026-10-30"
# R4's list, as the evaluator wrote it (the 51 the plan names, then the ids the plan left implicit); XBB15 is retired
# only on a measured rate below 2 a session day, which this lane could not read (aux.db is on the brain): it stays
A2 = ("S2A S2B S3A S3B MSA15 VMS15 S4 I2A I2B VI2A VI2B W1A W1B VW1A VW1B W2 VW2 MB15 MB30 MB1H VMB15 VMB30 VMB1H WFRI "
      "XIMNY XIMLN XMR15 XMR1H XAD1H XSO15 XEQ15 XTV1 VXBO1H VXBO15 VXTR1H VXTV2 VXRIP1H VXRT1H VXFK1H VXTL1H "
      "Z8P KA15 OBR15 KSQ1 KSQ4 DON4 DOND C30A PDC1 PDC4 F2A "
      "F2C C30C XC15 S6 I1 I3 W3 VS0 VS1A VS1B VS2A VS2B VS3A VS3B VS5A VS5B").split()
EXEMPT = ("S0 S0R I0 W0 VI0 VW0 C1H VC1H ZCD ZCV F1A F1C G1A G1C BXR15 BXR30 BXR1H BXR4H").split()
# retired 2026-11-06 (performance-analyst kill list: BXR*/XBB15 under A2, the controls they left unpaired; A5 signed:
# its learning arms and their twins, ZCV with Z6V/Z7V; prereg-amendment-2026-11-06-control-thinning.md)
RETIRED_1106 = {f"{f}{tf}" for f in ("BXR", "BXT", "BXF") for tf in ("15", "30", "1H", "4H")} | {
    "XBB15", "I0", "VI0", "C1H", "VC1H", "W0", "VW0", "ZCV", "S5A", "S5B", "Z4D", "Z4P", "Z6D", "Z6V", "Z7D", "Z7P",
    "Z7V", "LCS5A", "LCS5B", "LCZ4D", "LCZ4P", "LCZ6D", "LCZ6V", "LCZ7D", "LCZ7P", "LCZ7V"}
# retired 2026-11-07 (prereg-amendment-2026-11-07-kill-only.md section 4): the free-standing XAUJPY control
RETIRED_1107 = {"S0-XAUJPY"}
# retired 2026-11-09 (prereg-amendment-2026-11-10-execution-controls.md section 9): its cost cell complete (rule 4)
RETIRED_1107 |= {"I0-XAUJPY"}
# retired 2026-12-07 (prereg-amendment-2026-12-07-rbr15-control-erratum.md section 3): rl-v1 closed by dependency, K 0
RETIRED_1207 = frozenset({"RBR15RL"})
# the execution controls' sample stop, 2026-12-09 (prereg-amendment-2026-11-10-execution-controls.md section 4 rule 3)
RETIRED_1209 = frozenset({"VEX15", "VEX1H", "IEX1H"})
# geo-v1 closed 2026-12-12 on its history read ABSTAIN (prereg-2026-12-11-geo-v1.md section 5): its five GEO rows
RETIRED_1212 = frozenset({"Z9DGEO", "Z10DGEO", "Z5PGEO", "Z3DGEO", "RBR15GEO"})
# focus ruling 2026-12-15 (docs/research/ruling-2026-12-15-focus.md section 2): the last ten running rows
RETIRED_1215 = frozenset(FOCUS_ARMS)

# H-90 amendment 2026-11-13 (prereg-amendment-2026-11-13-h90-cost-budget.md): Z1P, Z2P, Z3D stopped on the cost
# budget (cost > gross/3) before F started, with their dedicated controls
COST_BUDGET_1113 = frozenset({"Z1P", "Z2P", "Z3D", "LCZ1P", "LCZ2P", "LCZ3D"})
# prereg-amendment-2026-11-13-survivor-reads.md section 2: KILL on the 2010-17 replay, with their controls
SURVIVOR_KILL_1113 = frozenset({"Z10D", "Z9D", "Z5P", "LCZ10D", "LCZ9D", "LCZ5P"})
# prereg-amendment-2026-11-15-replay-only-controls.md (a): the control-thinning amendment's "S0 stops with S1A/S1B on
# 2026-11-13", recorded on their rows (no entry since 2026-10-30)
THINNING_1113 = frozenset({"S1A", "S1B"})


@pytest.fixture(scope="module")
def spec() -> dict[str, arms.Arm]:
    return {a.id: a for a in arms.load_arms(SPEC)}            # hash-checked: a retirement never edits the frozen body


@pytest.fixture(scope="module")
def accounts() -> dict[str, acc_mod.Account]:
    return acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)


def test_the_a2_list_is_the_evaluators_sixty_seven_ids_without_a_duplicate() -> None:
    assert len(A2) == len(set(A2)) == 67


def test_every_a2_id_is_retired_on_its_own_registry_row_with_the_rule_and_keeps_its_id_and_hash(spec) -> None:
    for arm_id in A2:
        a = spec[arm_id]                                      # the row is still there (K and id kept)
        assert a.retired and a.retired_day == "2026-10-30", arm_id
        assert a.retired_rule.startswith(RULE), arm_id
        assert a.config_hash == arms.arm_hash(a)              # the frozen body is untouched


def test_nothing_but_the_a2_list_is_retired_and_every_control_and_exempt_arm_stays_active(spec) -> None:
    # besides A2: the owner's instrument decision of 2026-11-04 retired every row of a removed instrument
    from tests.test_learning_mi import REMOVED
    from tests.test_replay_only_retired_arms import REPLAY_BORN_RETIRED
    owner = {i for i, a in spec.items() if a.params.get("instrument") in REMOVED}
    assert all(spec[i].retired_day == "2026-11-04" for i in owner)
    assert all(str(spec[i].retired_day) == "2026-11-06" for i in RETIRED_1106)
    assert all(str(spec[i].retired_day) == "2026-11-13" for i in RETIRED_1113)
    gold_only = {i for i, a in spec.items() if a.retired_rule == GOLD_ONLY}
    assert all(spec[i].retired_day == "2026-11-14" for i in gold_only)
    assert all(str(spec[i].retired_day) == "2026-11-13" and "H-90 amendment 2026-11-13 cost budget" in spec[i].retired_rule
               for i in COST_BUDGET_1113)
    assert all(str(spec[i].retired_day) == "2026-11-13" and "survivor-reads section 2 KILL" in spec[i].retired_rule
               for i in SURVIVOR_KILL_1113)
    assert {i for i, a in spec.items() if a.retired} == \
        set(A2) | owner | RETIRED_1106 | RETIRED_1107 | RETIRED_1113 | gold_only | COST_BUDGET_1113 | SURVIVOR_KILL_1113 \
        | THINNING_1113 | NO_EVIDENCE_1122 | REPLAY_BORN_RETIRED | RETIRED_1207 | RETIRED_1209 | RETIRED_1212 \
        | RETIRED_1215
    assert all(str(spec[i].retired_day) == "2026-12-07" for i in RETIRED_1207)
    assert all(str(spec[i].retired_day) == "2026-12-09" for i in RETIRED_1209)
    assert all(str(spec[i].retired_day) == "2026-12-12" for i in RETIRED_1212)
    assert all(str(spec[i].retired_day) == "2026-12-15" for i in RETIRED_1215)
    # owner priority 2026-11-22 (only arms with evidence place orders): GS1/GS1C and the red-box arms, dated that day
    assert all(str(spec[i].retired_day) == "2026-11-22" for i in NO_EVIDENCE_1122)
    assert all(str(spec[i].retired_day) == "2026-11-13" and "control-thinning" in spec[i].retired_rule
               for i in THINNING_1113)
    for arm_id in {*EXEMPT} - RETIRED_1106 - RETIRED_1113 - COST_BUDGET_1113 - SURVIVOR_KILL_1113 - RETIRED_1215:
        assert not spec[arm_id].retired and spec[arm_id].status == "run", arm_id


def test_a_retirement_needs_its_rule_and_a_day_and_stays_outside_the_hash(spec) -> None:
    base = spec["S2A"].model_dump()
    with pytest.raises(ValueError, match="retired_rule"):
        arms.Arm.model_validate({**base, "retired_rule": ""})
    with pytest.raises(ValueError, match="retired_day"):
        arms.Arm.model_validate({**base, "retired_day": None})
    with pytest.raises(ValueError, match="retired_day"):
        arms.Arm.model_validate({**base, "retired_day": "30 Oct"})
    live = arms.Arm.model_validate({**base, "retired_day": None, "retired_rule": ""})
    assert not live.retired and arms.arm_hash(live) == arms.arm_hash(spec["S2A"])


def test_every_retired_arm_on_every_account_is_refused_by_the_engines_arm_selection_and_kept_configured(
        accounts) -> None:
    for acc in accounts.values():
        cfg = exploration.config_for(acc)
        if cfg is None:
            continue
        registered = set(acc.exploration.arms)
        running = {a.arm_id for a in cfg.arms}
        refused = exploration.spec_retired(cfg)
        for arm_id in registered & set(A2):
            # blocked rows were never selected; every other retired arm is selected only to keep managing its exits
            assert arm_id in refused or arm_id in cfg.dropped, (acc.account_id, arm_id)
        assert not refused & (set(EXEMPT) - RETIRED_1106 - RETIRED_1113 - RETIRED_1215)
        assert refused <= running


def test_retired_count_by_account(accounts) -> None:
    """The ids each account stops entering (registered there and on the A2 list)."""
    got = {k: len(set(a.exploration.arms) & set(A2)) for k, a in accounts.items() if a.exploration.enabled}
    assert got == {"icm-demo": 24, "icm-probe": 8, "vantage-demo": 20, "vantage-247": 0}    # ADR 0062: new controls


def test_every_pot_keeps_its_caps_and_sums_inside_the_budget_and_keeps_an_active_arm(accounts, spec) -> None:
    """Nothing is re-split: the pots and per-trade caps are the CFO's (tests/test_arms_wave2_registry.py), the controls'
    fixed shares unchanged; each pot still has an arm that may enter (a control at least)."""
    for acc in accounts.values():
        ex = acc.exploration
        if not ex.enabled:
            continue
        assert acc.daily_loss_limit_abs is not None
        if ex.pot_budgets:              # demo-limits ADR 0072: a pot without pot budgets is slots only
            assert sum(p.gbp or 0.0 for p in ex.pots.values()) <= ex.budget_share * acc.daily_loss_limit_abs + 1e-9
        assert all(a.max_loss <= {"scalp": 6.5, "intraday": 30.0, "swing": 40.0, "growth": 24.0}[str(a.style)]
                   for i, a in ex.arms.items() if i not in BXL_ROWS)
        # box-learn-v1 A4 "Caps and kill": the card's frozen per-trade caps (wide enough for D_T at 0.01 lot), above
        # the intraday ceiling on demo only (ADR 0072 demo limits); never on a real-money account
        assert all(ex.arms[i].max_loss == {"BXL15": 25.0, "BXLC15": 25.0, "BXL1H": 40.0, "BXLC1H": 40.0,
                                           "BXL4H": 65.0, "BXLC4H": 65.0}[i] and acc.mode == "demo"
                   for i in BXL_ROWS & set(ex.arms))
        for style in ex.pots:
            mine = [i for i, a in ex.arms.items() if a.style == style]
            assert sum(ex.arms[i].control_share or 0.0 for i in mine) <= 1
            # a pot of multi-instrument learning pairs only (learning-mi-2026-11-02.md) waits for lane L3 as they do
            waits = bool(mine) and all(spec[i].status == "blocked" and "L3" in spec[i].note for i in mine)
            # a pot whose last arms the 2026-11-06 decisions retired (icm-demo swing: W0) is empty on purpose
            emptied = any(i in RETIRED_1106 for i in mine)
            # a pot whose last arms the gold-only ruling of 2026-11-13 retired (icm-probe intraday) is empty on purpose
            emptied = emptied or any(spec[i].retired_rule == GOLD_ONLY for i in mine)
            # a pot whose last arms the owner priority of 2026-11-22 retired (only arms with evidence place orders;
            # icm-demo growth: GS1/GS1C) is empty on purpose: its caps stay, nothing in it can enter
            emptied = emptied or any(i in NO_EVIDENCE_1122 for i in mine)
            # the focus ruling 2026-12-15 retired every running row: no pot keeps an arm that may enter
            emptied = emptied or any(i in RETIRED_1215 for i in mine)
            assert waits or emptied or any(not spec[i].retired and spec[i].status == "run" for i in mine), \
                (acc.account_id, style)


def _retired(arm: exploration.Arm) -> exploration.Arm:
    return arm.model_copy(update={"spec": arm.spec.model_copy(update={"retired_day": "2026-10-30",
                                                                      "retired_rule": RULE})})


@pytest.fixture
def _fixed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(arm_rules.RULE_FUNCS, SHORT, _rule(-1))
    monkeypatch.setattr(cost_probe, "stop_loss", lambda *a, **k: LOSS)


def test_the_engine_sends_no_entry_of_a_spec_retired_arm_journals_it_and_runs_the_rest(tmp_path, _fixed) -> None:
    eng, pb = _engine(tmp_path, [_arm("ok"), _retired(_arm("gone"))])
    ex = eng.exploration
    assert ex is not None and set(ex.arms) == {"ok", "gone"} and ex.retired == {"gone"}
    assert [(d["arm"], d["rule"]) for d in eng.decisions if d.get("action") == "exploration_arm_retired"] \
        == [("gone", RULE)]
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert [d["arm"] for d in eng.decisions if str(d.get("action", "")).startswith("exploration:")] == ["ok"]


def test_a_position_opened_before_the_retirement_keeps_every_exit_after_a_restart(tmp_path, _fixed) -> None:
    arm = _arm("i-short", side=-1, stop_usd=15.0, target_r=3.0, hold_bars=8)   # stop and target out of the path
    eng, pb = _engine(tmp_path, [arm])
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [pid] = list(eng.open)
    eng2, _ = _engine(tmp_path, [_retired(arm)], pb=pb)
    eng2.open.clear()
    eng2._reconcile(CLOSE)
    eng2._retry_closes(CLOSE)
    assert pid in eng2.open and len(pb.positions()) == 1      # adopted, not closed as an orphan
    later = CLOSE + pd.Timedelta(minutes=15)
    exploration.on_pass(eng2, _at(eng2, pb, later))
    assert not [d for d in eng2.decisions if str(d.get("action", "")).startswith("exploration:")]
