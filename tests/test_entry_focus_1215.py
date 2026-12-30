"""Entries under the owner's focus directive 2026-12-15 (box-learn-v1 only; CTO removal plan W1, health part).

* entry_silence: "no armed strategy (focus)" reads ok inside the focus window when every configured arm is off by a
  recorded decision; anything else (an arm refused for a fault, a date outside the window) is judged as before.
* arm_load:<account> (REGISTRY-MISSING-HEALTH): a running arm demoted or refused at load for a registry or evidence
  reason WARNs, and the warning is told on Telegram.
* A learning row waiting for its K row to be booked (and its dedicated twin) is off by decision through its `since` day,
  not a fault: both checks read ok with the reason. From the next day the same refusal WARNs again.
* So is a row refused only because its `since` day has not come (the engine starts it on that day by itself).
* arm_load also reads what the RUNNING engine refuses (`arms_refused` in its state file): an arm it loaded refused and
  a start now would run, or start on its day, WARNs until that engine is restarted.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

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


# ------------------------------------------------------------------------------------------------ K booking pending
SINCE = "2026-12-19"


def _bxl_view(refused: dict[str, str], pending: dict[str, str], registry_ok: bool = True) -> AccountSupply:
    arms = {**_all_off(), **{a: ArmSupply(kind="edge", blocked="unqualified") for a in refused}}
    return AccountSupply(broker="icm", arms=arms, load_refused=refused, pending_k=pending, would_run=len(refused),
                         registry_readable=registry_ok)


PENDING = {"BXL15": "EVIDENCE-ONLY-ORDERS: k_id df05891978ed does not resolve in the registry; demoted at load, exits run",
           "BXLC15": "ADR 0061 learning: the dedicated control of BXL15 stops with them"}


def _both(tmp_path: Path, now: pd.Timestamp, s: AccountSupply) -> tuple[health.Check, health.Check]:
    c = _ctx(tmp_path, now, {ACC: s})
    silence, load = health.check_entry_silence(c, ACC), health.check_arm_load(c, ACC)
    assert silence is not None and load is not None
    return silence, load


def test_rows_waiting_for_their_k_booking_keep_the_focus_state_and_read_ok_with_the_reason(tmp_path):
    silence, load = _both(tmp_path, IN_FOCUS, _bxl_view(PENDING, dict.fromkeys(PENDING, SINCE)))
    assert silence.status == "ok" and silence.reason.startswith("no armed strategy (focus") and "K booking" in silence.reason
    assert load.status == "ok" and "BXL15" in load.reason and "K booking" in load.reason and SINCE in load.reason


def test_a_k_row_still_missing_after_the_rows_first_day_warns_on_both_checks(tmp_path):
    late = pd.Timestamp("2026-12-21 10:30", tz="UTC")                        # the Monday after `since`
    silence, load = _both(tmp_path, late, _bxl_view(PENDING, dict.fromkeys(PENDING, SINCE)))
    assert silence.status == "warn" and load.status == "warn" and "does not resolve" in load.reason


def test_a_pending_k_row_never_hides_another_fault_or_an_unreadable_registry(tmp_path):
    other = {**PENDING, "GD1D": "EVIDENCE-ONLY-ORDERS: trial #3440 not in the registry; demoted at load, exits run"}
    silence, load = _both(tmp_path, IN_FOCUS, _bxl_view(other, dict.fromkeys(PENDING, SINCE)))
    assert silence.status == "warn" and load.status == "warn" and "GD1D" in load.reason
    _, load = _both(tmp_path, IN_FOCUS, _bxl_view(PENDING, {}, registry_ok=False))
    assert load.status == "warn" and "research registry" in load.reason


def _config(monkeypatch, reason: str, registry_ok: bool = True) -> AccountSupply:
    """`supply_for` over the real BXL15 row and its twin, refused as the loader refuses them."""
    from types import SimpleNamespace

    from goldbot.engine import exploration
    from goldbot.engine.exploration import Pot
    from goldbot.research.arms import LEARNING_RULE, Arm
    from tests.test_box_level_break import _rows
    rows = _rows()
    why = {"BXL15": reason, "BXLC15": f"{LEARNING_RULE}: the dedicated control of BXL15 stops with them"}
    arms = tuple(exploration.Arm(spec=Arm(**rows[a]).model_copy(update={"entry_refused": w}), style="intraday",
                                 control_share=0.01 if a == "BXLC15" else None) for a, w in why.items())
    cfg = exploration.ExplorationConfig(enabled=True, arms=arms, pots={"intraday": Pot(gbp=40, max_open=5)},
                                        learning_max_open=1)
    monkeypatch.setattr(exploration, "config_for", lambda acc, **k: cfg)
    monkeypatch.setattr(es, "registry_readable", lambda: registry_ok)
    s = es.supply_for(SimpleNamespace(mode="demo", broker="icm", lot=0.01), ["15m"])  # type: ignore[arg-type]
    assert s is not None
    return s


def test_the_supply_names_a_learning_row_refused_only_for_its_unbooked_k_row_and_its_twin(monkeypatch):
    from goldbot.research.arms import LEARNING_RULE
    unbooked = "k_id df05891978ed does not resolve in the registry"
    for reason in (f"{LEARNING_RULE}: {unbooked}",
                   f"EVIDENCE-ONLY-ORDERS: data-arm exemption: {LEARNING_RULE}: {unbooked}; demoted at load, exits run"):
        s = _config(monkeypatch, reason)
        assert set(s.pending_k) == {"BXL15", "BXLC15"} and set(s.pending_k.values()) == {SINCE}
    assert not _config(monkeypatch, f"{LEARNING_RULE}: {unbooked}", registry_ok=False).pending_k


@pytest.mark.parametrize("reason", [
    "k_id df05891978ed is not BXL15's own K row", "the prereg doc 'docs/x.md' does not exist",
    "k_id df05891978ed is not a learning_class K row of the registry (fail closed)"])
def test_any_other_load_refusal_of_a_learning_row_is_not_a_pending_booking(monkeypatch, reason):
    from goldbot.research.arms import LEARNING_RULE
    s = _config(monkeypatch, f"{LEARNING_RULE}: {reason}")
    assert not s.pending_k and "BXL15" in s.load_refused


# ------------------------------------------------------------------------------------------------ waiting for the day
def _not_started(refused: tuple[str, ...] = ("BXL15", "BXLC15"), **arms: ArmSupply) -> AccountSupply:
    off = {a: ArmSupply(kind="edge", blocked="unqualified") for a in refused}
    return AccountSupply(broker="icm", arms={**_all_off(), **off, **arms}, would_run=len(off),
                         not_started=dict.fromkeys(refused, SINCE))


def test_rows_waiting_only_for_their_first_day_read_ok_on_both_checks_with_the_day(tmp_path):
    silence, load = _both(tmp_path, IN_FOCUS, _not_started())
    assert silence.status == "ok" and silence.reason.startswith("no armed strategy (focus")
    assert load.status == "ok"
    for c in (silence, load):
        assert "BXL15" in c.reason and "start" in c.reason and SINCE in c.reason


def test_a_row_waiting_for_its_day_never_hides_an_arm_refused_for_a_fault(tmp_path):
    s = _not_started(GD1D=ArmSupply(kind="edge", blocked="unqualified"))
    assert _both(tmp_path, IN_FOCUS, s)[0].status == "warn"


def test_the_supply_reads_the_real_rows_booked_before_their_day_as_waiting_not_as_a_load_fault(tmp_path, monkeypatch):
    """The 45-day run is refused as "more than 45 days away" until `since`: a date, not a fault."""
    s = _real_supply(tmp_path, monkeypatch, "2026-12-18 14:00")
    bxl = {"BXL15", "BXL1H", "BXL4H", "BXLC15", "BXLC1H", "BXLC4H"}
    assert set(s.not_started) == bxl and set(s.not_started.values()) == {SINCE}
    assert not bxl & set(s.load_refused) and not s.pending_k
    assert es.focus_state(s, pd.Timestamp("2026-12-18 14:00", tz="UTC"))[0] == "ok"           # type: ignore[index]


def _real_supply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, now: str) -> AccountSupply:
    from goldbot.config import load_settings
    from goldbot.ops import accounts as acc_mod
    from goldbot.research import arms as A
    reg = tmp_path / "research_registry.jsonl"
    reg.write_text("".join(json.dumps({"config_hash": k, "family": A.LEARNING_FAMILY}) + "\n"
                           for k in A.EVIDENCE_EXEMPT_DATA_ARMS.values()))
    monkeypatch.setattr(A, "REGISTRY_PATH", reg)
    monkeypatch.setattr(A, "_now", lambda: pd.Timestamp(now, tz="UTC"))
    s = es.supply_for(acc_mod.load_accounts(logins=False)[ACC], load_settings().engine.timeframes_live)
    assert s is not None
    return s


# ------------------------------------------------------------------------------------------------ the running engine
UNBOOKED = "ADR 0061 learning: k_id df05891978ed does not resolve in the registry"


def _state(tmp_path: Path, **state: Any) -> None:
    (tmp_path / f"engine_{ACC}.json").write_text(json.dumps(state))


@pytest.mark.parametrize("now", ["2026-12-18 14:00", "2026-12-21 14:00"])
def test_an_arm_the_engine_loaded_refused_before_its_k_row_was_booked_warns_until_a_restart(tmp_path, monkeypatch, now):
    """The registry reads fine now, so the config alone says the arm runs (or starts on its day): the engine does not."""
    s = _real_supply(tmp_path, monkeypatch, now)
    c = _ctx(tmp_path, pd.Timestamp(now, tz="UTC"), {ACC: s})
    _state(tmp_path, arms_refused={"BXL15": UNBOOKED, "BXLC15": "stops with them", "Z3V": "retired long ago"})
    load = health.check_arm_load(c, ACC)
    assert load is not None and load.status == "warn" and health._alerting(load.name, load.status)
    assert "BXL15" in load.reason and "does not resolve" in load.reason and "restart" in load.reason
    assert "Z3V" not in load.reason                                   # refused by the config too: nothing differs
    _state(tmp_path, arms_refused={})                                 # the engine restarted
    load = health.check_arm_load(c, ACC)
    assert load is not None and load.status == "ok"


@pytest.mark.parametrize("state", [None, {}, {"arms_refused": None}, {"arms_refused": ["x"]}])
def test_an_engine_that_publishes_no_refusals_is_not_compared(tmp_path, monkeypatch, state):
    s = _real_supply(tmp_path, monkeypatch, "2026-12-21 14:00")
    if state is not None:
        _state(tmp_path, **state)
    load = health.check_arm_load(_ctx(tmp_path, pd.Timestamp("2026-12-21 14:00", tz="UTC"), {ACC: s}), ACC)
    assert load is not None and load.status == "ok"
