"""vantage-demo records its cohort arms' controls (learning lane 1, 2026-12-11; twin_report 12-06..12-11: six vantage
rows "control not recorded on broker"). The learning controls LCZ3D, LCZ5P, LCZ9D and LCZ10D (spec role control,
control_mode replay_only: recorded refused, never sent on any account) may be registered on the frozen icm-probe /
vantage-demo pair only (`SHARED_REPLAY_CONTROLS`), both demo and probe_only, on two brokers. Load refuses any other
holder, and the engine refuses at start a listed id whose spec row is not a replay_only control, so no edit can let an
order out through this rule. S1A/S1B's control S0 sends on icm-probe, so it is not shared (stated, not solved)."""
from __future__ import annotations

from pathlib import Path

import pytest

from goldbot.ops import accounts as acc_mod

# config/accounts.yaml before the 2026-12-19 focus de-registration (tests/pre_focus.py): the arms these tests
# read left the live file; the record keeps their mechanisms covered until removal waves W2/W3 delete them
from tests.pre_focus import PRE_FOCUS_ACCOUNTS
from tests.test_accounts import explorer

FOUR = ("LCZ3D", "LCZ5P", "LCZ9D", "LCZ10D")


def test_the_four_replay_only_controls_are_frozen_and_registered_on_vantage_demo_and_icm_probe() -> None:
    assert acc_mod.SHARED_REPLAY_CONTROLS == {frozenset({"icm-probe", "vantage-demo"}): frozenset(FOUR)}
    accs = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)
    for account in ("vantage-demo", "icm-probe"):
        assert set(FOUR) <= set(accs[account].exploration.arms), account
    assert acc_mod.shared_arm_problems(accs.values()) == []


def test_every_shared_control_is_a_replay_only_control_in_the_spec_so_it_never_sends() -> None:
    from goldbot.research import arms as arms_mod
    specs = {a.id: a for a in arms_mod.load_arms(arms_mod.REPO_ROOT / "config" / "exploration_arms.yaml")}
    for arm_id in FOUR:
        s = specs[arm_id]
        assert s.role == "control" and s.control_mode == "replay_only", arm_id


def test_a_shared_control_is_refused_off_the_pair_off_probe_only_or_for_an_unlisted_id() -> None:
    pair = [explorer("icm-probe", "icm", FOUR), explorer("vantage-demo", "vantage", FOUR)]
    assert acc_mod.shared_arm_problems(pair) == []
    assert acc_mod.shared_arm_problems([*pair, explorer("icm-demo", "icm", ("LCZ3D",))])
    assert acc_mod.shared_arm_problems([explorer("icm-probe", "icm", ("LCZ3D",)),
                                        explorer("icm-demo", "icm", ("LCZ3D",))])
    loose = explorer("vantage-demo", "vantage", ("LCZ9D",)).model_copy(update={"probe_only": False})
    assert acc_mod.shared_arm_problems([explorer("icm-probe", "icm", ("LCZ9D",)), loose])
    assert acc_mod.shared_arm_problems([explorer("icm-probe", "icm", ("LCZ1P",)),
                                        explorer("vantage-demo", "vantage", ("LCZ1P",))])
    same_broker = explorer("vantage-demo", "icm", ("LCZ5P",))
    assert acc_mod.shared_arm_problems([explorer("icm-probe", "icm", ("LCZ5P",)), same_broker])


def test_the_config_check_refuses_a_shared_control_whose_spec_row_could_send(tmp_path: Path) -> None:
    """The deploy preflight and CI; the engine's own start demotes the row (tests/test_config_fault_demotion.py)."""
    from goldbot.engine import exploration
    from goldbot.research import arms as arms_mod
    acc = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)["vantage-demo"]
    cfg = exploration.config_for(acc)
    assert cfg is not None and set(FOUR) <= {a.arm_id for a in cfg.arms}
    text = (arms_mod.REPO_ROOT / "config" / "exploration_arms.yaml").read_text()
    row = next(line for line in text.splitlines() if line.lstrip().startswith("- { id: LCZ9D,"))
    for bad in (row.replace("control_mode: replay_only", "control_mode: broker"),
                row.replace("role: control, control_mode: replay_only", "role: strategy")):
        spec = tmp_path / "arms.yaml"
        spec.write_text(text.replace(row, bad))
        with pytest.raises(ValueError, match="LCZ9D"):
            exploration.config_for(acc, spec_path=spec)


def test_the_spec_check_lives_in_accounts_and_the_engine_keeps_only_the_call() -> None:
    """Trading-safety review of lane 1: exploration.py is capped (test_order_path_guard), so the check sits beside
    SHARED_REPLAY_CONTROLS and the engine only calls it in config_for."""
    from goldbot.engine import exploration
    src = Path(exploration.__file__).read_text()
    assert "def shared_control_problems" not in src and "shared_control_problems(ex.arms, specs)" in src
    assert callable(acc_mod.shared_control_problems)
