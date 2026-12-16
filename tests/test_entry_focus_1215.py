"""Entries under the owner's focus directive 2026-12-15 (box-learn-v1 only; CTO removal plan W1, health part).

* entry_silence: "no armed strategy (focus)" reads ok inside the focus window when every configured arm is off by a
  recorded decision; anything else (an arm refused for a fault, a date outside the window) is judged as before.
* arm_load:<account> (REGISTRY-MISSING-HEALTH): a running arm demoted or refused at load for a registry or evidence
  reason WARNs, and the warning is told on Telegram.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from goldbot.ops import entry_silence as es
from goldbot.ops import health
from goldbot.ops.entry_silence import AccountSupply, ArmSupply
from goldbot.ops.health import HealthContext

ACC = "icm-probe"
IN_FOCUS = pd.Timestamp("2026-12-16 10:30", tz="UTC")       # a Wednesday, London open, inside the focus window
BEFORE = pd.Timestamp("2026-11-09 10:30", tz="UTC")         # a Monday before the directive


# ------------------------------------------------------------------------------------------------ focus state
def _ctx(tmp_path: Path, now: pd.Timestamp, view: dict[str, AccountSupply]) -> HealthContext:
    return HealthContext(state_dir=tmp_path, now=now, get_secret=lambda k: None, entry_supply=lambda: view)


def _all_off() -> dict[str, ArmSupply]:
    """icm-probe after W1: the ten arms retired in the spec (rows kept, K-neutral), a replay_only control left."""
    arms = {a: ArmSupply(kind="edge", blocked="spec retired") for a in ("Z3V", "Z5V", "GD1D", "GD1P", "S0R")}
    arms["OLD"] = ArmSupply(kind="edge", blocked="not run")
    arms["GD1CD"] = ArmSupply(kind="control", replay_only=True)
    return arms


def _silence(tmp_path: Path, now: pd.Timestamp, arms: dict[str, ArmSupply]) -> health.Check | None:
    view = {ACC: AccountSupply(broker="icm", arms=arms)}
    return health.check_entry_silence(_ctx(tmp_path, now, view), ACC)


def test_no_armed_strategy_reads_ok_inside_the_focus_window(tmp_path):
    c = _silence(tmp_path, IN_FOCUS, _all_off())
    assert c is not None and c.status == "ok"
    assert c.reason.startswith("no armed strategy (focus 2026-12-15") and "box-learn-v1" in c.reason


def test_the_same_supply_before_the_directive_still_warns(tmp_path):
    c = _silence(tmp_path, BEFORE, _all_off())
    assert c is not None and c.status == "warn" and "no exploration arm may enter" in c.reason


def test_past_the_focus_review_date_it_warns_again(tmp_path):
    late = pd.Timestamp(es.FOCUS.review_by) + pd.Timedelta(days=1, hours=10, minutes=30)
    late = late.tz_localize("UTC")
    while late.weekday() >= 5:
        late += pd.Timedelta(days=1)
    c = _silence(tmp_path, late, _all_off())
    assert c is not None and c.status == "warn" and "focus review date" in c.reason


@pytest.mark.parametrize("why", ["unqualified", "timeframe dark", es.NOT_SLOT])
def test_an_arm_refused_for_a_fault_is_never_masked_by_the_focus(tmp_path, why):
    """Once box-learn rows exist, a row refused at load (or dark, or with no slot) is a fault: judged as before."""
    arms = {**_all_off(), "BOX15": ArmSupply(kind="edge", blocked=why)}
    c = _silence(tmp_path, IN_FOCUS, arms)
    assert c is not None and c.status == "warn" and "no armed strategy" not in c.reason


def test_an_armed_arm_is_judged_by_its_fills_not_the_focus(tmp_path):
    arms = {**_all_off(), "BOX15": ArmSupply(kind="edge")}
    c = _silence(tmp_path, IN_FOCUS, arms)
    assert c is not None and "no armed strategy" not in c.reason


# ------------------------------------------------------------------------------------------------ arm_load
def _load(tmp_path: Path, refused: dict[str, str], registry_ok: bool = True) -> health.Check | None:
    view = {ACC: AccountSupply(broker="icm", arms={"GD1D": ArmSupply(kind="edge", blocked="unqualified")},
                               load_refused=refused, registry_readable=registry_ok)}
    return health.check_arm_load(_ctx(tmp_path, IN_FOCUS, view), ACC)


def test_a_running_arm_demoted_at_load_warns_and_is_told(tmp_path):
    c = _load(tmp_path, {"GD1D": "EVIDENCE-ONLY-ORDERS: trial #3440 not in the registry; demoted at load, exits run"})
    assert c is not None and c.name == f"arm_load:{ACC}" and c.status == "warn"
    assert "GD1D" in c.reason and "EVIDENCE-ONLY-ORDERS" in c.reason
    assert health._alerting(c.name, c.status)


def test_an_unreadable_registry_warns_even_before_a_row_is_refused(tmp_path):
    c = _load(tmp_path, {}, registry_ok=False)
    assert c is not None and c.status == "warn" and "research registry" in c.reason


def test_nothing_refused_at_load_is_ok_and_no_learning_account_has_no_line(tmp_path):
    c = _load(tmp_path, {})
    assert c is not None and c.status == "ok"
    assert health.check_arm_load(_ctx(tmp_path, IN_FOCUS, {}), ACC) is None


def test_load_refusals_come_from_the_loaders_own_demotion_and_learning_refusal():
    """The view keeps a row the loader demoted (cfg.demoted) and a learning row refused for a registry reason; a
    learning run that simply ended is no fault."""
    from goldbot.research.arms import LEARNING_RULE
    assert es.load_fault(f"{LEARNING_RULE}: k_id K-1 does not resolve in the registry")
    assert es.load_fault(f"{LEARNING_RULE}: the prereg doc 'docs/x.md' does not exist")
    assert not es.load_fault(f"{LEARNING_RULE}: the learning run of A ended after 2026-12-01")
    assert not es.load_fault(f"{LEARNING_RULE}: the learning run of A starts on 2027-01-01, not yet")
    assert not es.load_fault("arm hash mismatch: config_hash 'x' != 'y'")
