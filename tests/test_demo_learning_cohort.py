"""The demo learning cohort (ADR 0095; docs/research/prereg-amendment-2026-11-24-demo-learning-cohort.md).

Owner 2026-11-24, "it is quite concerning that it is not trading at all"; PD + research director + CFO: the ten retired
arms the self-retrain judges send real demo orders again, on icm-probe only, at 0.01 lot, as a capped learning cohort,
while their controls stay replay_only. They stay retired for promotion and learning weights.

* Config: the cohort is exactly the self-retrain's PRENAMED arms, on icm-probe only (no other account registers them),
  minimum lot, no control; caps GBP 15 per arm, GBP 50 a week for the ten, one open per arm, until 2027-01-15; their
  frozen rows keep their retirement; every control stays replay_only; GD-1 and every live account untouched.
* Engine: a member sends a minimum-lot order through the RiskGate and is stamped `learning_cohort`; a retired arm
  outside the cohort, a control or a replay-only row named in it never sends; one open per member; its loss cap stops
  it alone; the weekly cap holds all ten until Monday 00:00 UTC; nothing goes out before the first ledger read; the
  evidence stops it was retired by (daily review, cost read, cost suspension, learning block) do not apply to it.
* Exits are never gated: a cap never closes an open position.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import yaml

from goldbot.db import Database
from goldbot.engine import (
    Engine,
    EngineConfig,
    cost_probe,
    exploration,
    exploration_cohort,
    exploration_deregister,
)
from goldbot.engine.exploration import Arm, ExplorationConfig, ExplorationRecord, Pot
from goldbot.ops import accounts as acc_mod
from goldbot.ops.accounts import LearningCohort
from goldbot.research import arm_rules
from goldbot.research import arms as arms_mod
from goldbot.research.arms import Arm as SpecArm
from goldbot.research.self_retrain import PRENAMED
from goldbot.risk import RiskLimits
from goldbot.telegram.approvals import ApprovalCenter

# config/accounts.yaml before the 2026-12-19 focus de-registration (tests/pre_focus.py): the arms these tests
# read left the live file; the record keeps their mechanisms covered until removal waves W2/W3 delete them
from tests.pre_focus import PRE_FOCUS_ACCOUNTS
from tests.test_exploration_engine import CLOSE, LONG, LOSS, QUALIFIED, _actions, _at, _rule, _sent, _Terminal

ROOT = Path(__file__).parents[1]
DAY = pd.Timestamp("2025-03-04", tz="UTC")           # the engine's clock in these tests (CLOSE is Tue 2025-03-04)
CONTROLS = ("LCZ1P", "LCZ2P", "LCZ5P", "LCZ3D", "LCZ9D", "LCZ10D", "F1C", "RBRC15", "S0", "GD1CD", "GD1CP")


def _accounts() -> dict[str, Any]:
    return yaml.safe_load(PRE_FOCUS_ACCOUNTS.read_text())["accounts"]


def _spec_rows() -> dict[str, SpecArm]:
    return {a.id: a for a in arms_mod.load_arms(ROOT / "config" / "exploration_arms.yaml")}


# ------------------------------------------------------------------------------------------------ the config
def test_the_cohort_is_exactly_the_ten_arms_the_self_retrain_judges_and_lives_on_icm_probe_only() -> None:
    """The ten live on icm-probe; rl-v1's seven vantage arms are also in vantage-demo's own cohort
    (prereg-amendment-2026-12-01-vantage-learning-cohort.md), and on no other account."""
    from goldbot.research.rl_update import ARMS
    accounts = _accounts()
    with_cohort = {k: a["exploration"]["cohort"] for k, a in accounts.items() if (a.get("exploration") or {})
                   .get("cohort")}
    assert list(with_cohort) == ["icm-probe", "vantage-demo"]
    assert set(with_cohort["icm-probe"]["arms"]) == set(PRENAMED) and len(PRENAMED) == 10
    for arm_id in PRENAMED:
        on = [k for k, a in accounts.items() if arm_id in ((a.get("exploration") or {}).get("arms") or {})]
        assert on == (["icm-probe", "vantage-demo"] if arm_id in ARMS["vantage"] else ["icm-probe"]), (arm_id, on)


def test_the_cohort_caps_are_15_per_arm_50_a_week_one_open_each_until_2027_01_15() -> None:
    co = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)["icm-probe"].exploration.cohort
    assert co is not None
    assert (co.arm_loss_cap_gbp, co.week_loss_cap_gbp, co.max_open_per_arm) == (15.0, 50.0, 1)
    assert (co.since, co.until) == ("2026-11-24", "2027-01-15")
    assert (ROOT / co.prereg).is_file()


def test_every_cohort_arm_trades_the_minimum_lot_and_one_trade_never_loses_more_than_its_cap() -> None:
    acc = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)["icm-probe"]
    for arm_id in PRENAMED:
        reg = acc.exploration.arms[arm_id]
        assert reg.sizing == "min_lot" and reg.adds == 0 and reg.unit_lots is None, arm_id
        assert reg.control_share is None and reg.max_loss <= 15.0, arm_id


def test_the_cohort_arms_keep_their_retirement_and_send_through_the_broker_mode() -> None:
    rows = _spec_rows()
    # RBR15 is replay_only since the research-director ruling of 2026-12-07 (RBR15-WAIVER-HARM-WATCH: STOP); S1A, Z2P,
    # Z3D and F1A since the ruling of 2026-12-08 (PERF-BLEEDING-ARMS); Z9D since the ruling of 2026-12-11 (same finding);
    # Z5P and Z10D since the ruling of 2026-12-14 (geo-v1 ABSTAIN, survival first ADR 0106); S1B and Z1P since the
    # ruling of 2026-12-14 (EVIDENCE-ONLY-S1B-Z1P): every cohort member is replay_only, none sends
    stopped = {"RBR15", "S1A", "Z2P", "Z3D", "F1A", "Z9D", "Z5P", "Z10D", "S1B", "Z1P"}
    for arm_id in PRENAMED:
        mode = "replay_only" if arm_id in stopped else "broker"
        assert rows[arm_id].retired and rows[arm_id].control_mode == mode, arm_id


def test_every_control_of_the_cohort_and_of_gd1_stays_replay_only() -> None:
    rows = _spec_rows()
    for arm_id in CONTROLS:
        assert rows[arm_id].control_mode == "replay_only", arm_id


def test_gd1_is_not_in_the_cohort_and_keeps_its_learning_block_and_registrations() -> None:
    """Retired by the focus ruling 2026-12-15 (docs/research/ruling-2026-12-15-focus.md), outside the cohort, so its
    retirement stands; its registrations stay until the bridge-set wave so an open position keeps every exit."""
    rows, accounts = _spec_rows(), _accounts()
    for arm_id, acc in (("GD1D", "icm-demo"), ("GD1P", "icm-probe")):
        assert arm_id not in PRENAMED and rows[arm_id].role == "learning" and rows[arm_id].retired_day == "2026-12-15"
        assert accounts[acc]["exploration"]["arms"][arm_id] == {"style": "swing", "max_loss": 40.0}


def test_no_live_account_names_a_cohort_and_a_cohort_off_a_demo_probe_only_account_is_refused() -> None:
    accounts = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)
    assert all(a.exploration.cohort is None for a in accounts.values() if a.mode != "demo")
    probe = accounts["icm-probe"]
    with pytest.raises(ValueError):
        probe.model_validate({**probe.model_dump(), "mode": "live", "approval_mode": "propose"})
    with pytest.raises(ValueError):                         # every orders path of a cohort is demo probe_only
        probe.model_validate({**probe.model_dump(), "probe_only": False})


def _cohort(**kw: Any) -> dict[str, Any]:
    return {"prereg": "p.md", "arms": ["Z1P"], "since": "2026-11-24", "until": "2027-01-15", "arm_loss_cap_gbp": 15.0,
            "week_loss_cap_gbp": 50.0, "max_per_day": 30, "max_per_hour": 4, **kw}


@pytest.mark.parametrize("change, why", [
    ({"exploration_arm": {"style": "scalp", "max_loss": 6.5, "control_share": 0.05}}, "control"),
    ({"exploration_arm": {"style": "scalp", "max_loss": 20.0}}, "max_loss"),
    ({"cohort": {"arms": ["NOPE"]}}, "not registered"),
])
def test_a_cohort_arm_that_is_a_control_unregistered_or_above_the_arm_cap_is_refused_at_load(change, why) -> None:
    probe = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)["icm-probe"]
    ex = probe.exploration.model_dump()
    ex["arms"]["Z1P"] = change.get("exploration_arm", ex["arms"]["Z1P"])
    ex["cohort"] = _cohort(**change.get("cohort", {}))
    with pytest.raises(ValueError, match=why):
        probe.model_validate({**probe.model_dump(), "exploration": ex})


def test_a_cohort_runs_at_most_60_days_and_its_arm_cap_is_within_its_weekly_cap() -> None:
    with pytest.raises(ValueError, match="60 days"):
        LearningCohort(**_cohort(until="2027-02-28"))
    with pytest.raises(ValueError, match="weekly"):
        LearningCohort(**_cohort(arm_loss_cap_gbp=60.0))


def test_a_cohort_arm_registered_on_a_second_account_of_the_same_broker_is_refused() -> None:
    accounts = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)
    assert acc_mod.cohort_clashes(accounts.values()) is None
    demo = accounts["icm-demo"]
    ex = demo.exploration.model_dump()
    ex["arms"]["Z1P"] = {"style": "scalp", "max_loss": 6.5}
    moved = demo.model_validate({**demo.model_dump(), "exploration": ex})
    clash = acc_mod.cohort_clashes([accounts["icm-probe"], moved])
    assert clash is not None and "Z1P" in clash and "icm-demo" in clash


def _vantage_with(*, cohort: bool) -> acc_mod.Account:
    """The shipped vantage-demo, with or without its cohort (its arms registered either way)."""
    van = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)["vantage-demo"]
    ex = van.exploration.model_dump()
    if not cohort:
        ex["cohort"] = None
    return van.model_validate({**van.model_dump(), "exploration": ex})


def test_a_cohort_arm_on_another_broker_needs_that_accounts_own_cohort() -> None:
    """prereg-amendment-2026-12-01-vantage-learning-cohort.md section 5: vantage-demo registering RBR15 without a
    cohort of its own is a clash (its orders would be bound by no cohort); with its own cohort naming RBR15 there is
    none. Only the frozen pair and the seven ids pass."""
    probe = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)["icm-probe"]
    clash = acc_mod.cohort_clashes([probe, _vantage_with(cohort=False)])
    assert clash is not None and "RBR15" in clash and "vantage-demo" in clash
    assert acc_mod.cohort_clashes([probe, _vantage_with(cohort=True)]) is None
    other = _vantage_with(cohort=True)
    renamed = other.model_validate({**other.model_dump(), "account_id": "vantage-247x"})
    assert acc_mod.cohort_clashes([probe, renamed]) is not None          # another vantage account: refused


def test_vantage_cohort_ships_the_rl_v1_vantage_arms_with_tighter_caps() -> None:
    """Rule 1 and 2: arms == rl_update.ARMS["vantage"]; caps GBP 15 per arm, GBP 30 a week, one open, 12 a day and 3
    an hour, each at most icm-probe's; until at most 2027-01-15; the members keep icm-probe's per-trade caps at the
    minimum lot, no control; only RBR15, S1A and S1B are not role learning (rule 4: the others are N-1a refused)."""
    from goldbot.research.rl_update import ARMS
    accounts = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)
    van, probe = accounts["vantage-demo"], accounts["icm-probe"]
    co, ico = van.exploration.cohort, probe.exploration.cohort
    assert co is not None and ico is not None
    assert set(co.arms) == set(ARMS["vantage"]) and len(co.arms) == 7
    caps = (co.arm_loss_cap_gbp, co.week_loss_cap_gbp, co.max_open_per_arm, co.max_per_day, co.max_per_hour)
    assert caps == (15.0, 30.0, 1, 12, 3)
    assert all(v <= i for v, i in zip(caps, (ico.arm_loss_cap_gbp, ico.week_loss_cap_gbp, ico.max_open_per_arm,
                                             ico.max_per_day, ico.max_per_hour)))
    assert co.since >= "2026-12-02" and co.until <= "2027-01-15" and (ROOT / co.prereg).is_file()
    daily = van.exploration.daily
    assert daily is not None and daily.max_per_hour is not None and co.max_per_hour < daily.max_per_hour
    for arm_id in co.arms:
        reg, icm_reg = van.exploration.arms[arm_id], probe.exploration.arms[arm_id]
        assert (reg.style, reg.max_loss) == (icm_reg.style, icm_reg.max_loss), arm_id
        assert reg.sizing == "min_lot" and reg.adds == 0 and reg.control_share is None, arm_id
    rows = _spec_rows()
    assert {a for a in co.arms if rows[a].role != "learning"} == {"RBR15", "S1A", "S1B"}
    assert all(rows[a].retired for a in co.arms)
    # learning lane 1 (2026-12-11) supersedes "no LC* control on vantage": the cohort arms' replay-only learning
    # controls are registered, exactly ops.accounts.SHARED_REPLAY_CONTROLS' ids (never sent: tests/
    # test_vantage_replay_controls.py)
    shared = frozenset().union(*acc_mod.SHARED_REPLAY_CONTROLS.values())
    assert {f"LC{a}" for a in co.arms} & set(van.exploration.arms) == shared
    assert all(rows[a].role == "control" and rows[a].control_mode == "replay_only" for a in shared)
    from goldbot.research.self_retrain import count_only_arms
    assert count_only_arms([a for a in accounts.values() if a.enabled]) == {"vantage": frozenset(ARMS["vantage"])}


def test_an_account_naming_a_cohort_on_vantage_is_not_demo_unlimited() -> None:
    """Rule 3 (config pin): an unlimited account lifts the cohort's caps (ADR 0097), so every non-icm account with a
    cohort is demo_unlimited false; `Account._cohort_fenced` refuses it at load too."""
    accounts = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)
    named = [a for a in accounts.values() if a.exploration.cohort is not None and a.broker != "icm"]
    assert [a.account_id for a in named] == ["vantage-demo"]
    assert all(a.demo_unlimited is False for a in named)
    van = named[0]
    with pytest.raises(ValueError, match="demo_unlimited"):
        van.model_validate({**van.model_dump(), "demo_unlimited": True})


# ------------------------------------------------------------------------------------------------ the engine
@pytest.fixture(autouse=True)
def _rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """The always-long test rule, a fixed GBP 1 at every stop and every round trip, and the engine's start day."""
    monkeypatch.setitem(arm_rules.RULE_FUNCS, LONG, _rule(1))
    monkeypatch.setattr(cost_probe, "stop_loss", lambda *a, **k: LOSS)
    monkeypatch.setattr(exploration_cohort, "_today", lambda eng: DAY)


def _arm(arm_id: str, *, retired: bool = True, role: str = "strategy", control_mode: str = "broker",
         control_share: float | None = None, max_open: int = 5) -> Arm:
    spec = SpecArm(id=arm_id, rule=LONG, timeframe="15m", max_open=max_open,
                   # `fixture_id` (unread by the rule) keeps each arm's rule body its own: two broker rows with one
                   # body and no base_arm link are refused at load (FAMILY-UNLINKED-TWIN, exit_policy)
                   params={"stop_usd": 5.0, "target_r": 2.0, "hold_bars": 4, "fixture_id": arm_id},
                   qualification=QUALIFIED if role == "strategy" and not retired else None)
    upd: dict[str, Any] = {"role": role, "control_mode": control_mode}
    if retired:
        upd |= {"retired_day": "2025-02-20", "retired_rule": "test: retired for lack of evidence"}
    return Arm(spec=spec.model_copy(update=upd), style="intraday", control_share=control_share)


def _cohort_cfg(arms: tuple[str, ...], **kw: Any) -> LearningCohort:
    return LearningCohort(**{"prereg": "p.md", "arms": arms, "since": "2025-03-01", "until": "2025-04-15",
                             "arm_loss_cap_gbp": 15.0, "week_loss_cap_gbp": 50.0, "max_open_per_arm": 1,
                             "max_per_day": 30, "max_per_hour": 4, **kw})


def _engine(tmp_path: Path, arm_list: list[Arm], cohort: LearningCohort | None) -> tuple[Engine, Any]:
    cfg = ExplorationConfig(enabled=True, budget_share=0.9, max_open_total=18,
                            pots={"intraday": Pot(max_open=10)}, pot_budgets=False, arms=tuple(arm_list),
                            learning_max_open=6, cohort=cohort)
    pb = _Terminal(equity=10_000, adverse_slip_points=0.0)
    limits = RiskLimits(risk_per_trade=0.002, multiplier_bounds=(1.0, 1.0), max_positions=50, probe_only=True,
                        exploration_arms={a.arm_id: 15.0 for a in arm_list}, daily_loss_limit_abs=220.0)
    eng = Engine(EngineConfig(account_id="icm-probe", broker_name="icm", mode="demo", approval_mode="auto",
                              declared_class="raw", state_dir=str(tmp_path), owner_user_id=111, probe_only=True,
                              exploration_config=cfg),
                 pb, [], {}, ApprovalCenter({111}), limits=limits)
    return eng, pb


def _fill(state: Path, cid: str, arm_id: str, pnl: float | None, sent: pd.Timestamp) -> None:
    rec = ExplorationRecord(
        client_order_id=cid, account_id="icm-probe", arm_id=arm_id, family="x", tf="15m", side=1, lots=0.01,
        signal_utc=sent, sent_utc=sent, atr_usd=5.0, stop_usd=5.0, target_usd=10.0, hold_s=3600, fill_price=2400.0,
        stop_loss=2.0, cost=0.5, exit_utc=sent + pd.Timedelta(minutes=30), exit_price=2399.0, exit_reason="stop",
        pnl=pnl, censored=False)
    with Database.open(state, "aux").write() as conn:
        exploration.LEDGER.upsert(conn, rec)


def _arms_sent(eng: Engine) -> list[str]:
    return [d["arm"] for d in _sent(eng)]


def _refusals(eng: Engine, arm_id: str) -> list[str]:
    return [d["action"].removeprefix("exploration_refused:") for d in _actions(eng, "exploration_refused:")
            if d.get("arm") == arm_id]


def test_a_retired_cohort_arm_sends_a_minimum_lot_order_through_the_riskgate_stamped_learning_cohort(tmp_path):
    eng, pb = _engine(tmp_path, [_arm("Z1P"), _arm("Q")], _cohort_cfg(("Z1P",)))
    seen: list[Any] = []
    check = eng.gate.check

    def spy(intent: Any, *a: Any, **kw: Any) -> Any:
        gd = check(intent, *a, **kw)
        seen.append((intent, gd))
        return gd

    eng.gate.check = spy                                     # type: ignore[method-assign]
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _arms_sent(eng) == ["Z1P"], eng.decisions                       # Q: retired, not in the cohort
    [(intent, gd)] = seen
    assert intent.purpose == "exploration" and intent.arm_id == "Z1P" and gd.allowed
    assert intent.volume_max == intent.volume_min == 0.01 and gd.lots == pytest.approx(0.01)
    [rec] = exploration.trades(str(tmp_path), "icm-probe")
    assert rec.evidence_class == exploration_cohort.EVIDENCE_CLASS and rec.lots == pytest.approx(0.01)
    assert [d["arm"] for d in _actions(eng, exploration_cohort.ADMITTED)] == ["Z1P"]


def test_a_retired_arm_outside_the_cohort_and_an_engine_without_a_cohort_send_nothing(tmp_path):
    eng, pb = _engine(tmp_path / "a", [_arm("Z1P")], None)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _arms_sent(eng) == []


@pytest.mark.parametrize("arm, why", [
    (_arm("C", role="control"), "control"),
    (_arm("C", control_share=0.05), "control"),
    (_arm("C", control_mode="replay_only"), "replay_only"),
    (_arm("C", retired=False), "not retired"),
])
def test_a_control_a_replay_only_row_or_a_live_arm_named_in_the_cohort_never_joins_it(tmp_path, arm, why):
    eng, pb = _engine(tmp_path, [arm], _cohort_cfg(("C",)))
    ex = eng.exploration
    assert ex is not None and ex.cohort == frozenset()
    [j] = _actions(eng, exploration_cohort.REFUSED)
    assert j["arm"] == "C" and why in j["why"]
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    if arm.spec.retired:
        assert _arms_sent(eng) == []


def test_a_cohort_member_opens_at_most_one_position_though_its_frozen_row_allows_five(tmp_path):
    eng, pb = _engine(tmp_path, [_arm("Z1P", max_open=5)], _cohort_cfg(("Z1P",)))
    for k in range(3):
        exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=15 * k)))
    assert _arms_sent(eng) == ["Z1P"]
    assert set(_refusals(eng, "Z1P")) == {"cohort_max_open"}


def test_the_arm_loss_cap_stops_that_arm_for_good_and_the_others_keep_trading(tmp_path):
    _fill(tmp_path, "a", "Z1P", -9.0, pd.Timestamp("2025-03-03 10:00", tz="UTC"))
    _fill(tmp_path, "b", "Z1P", -6.0, pd.Timestamp("2025-03-03 11:00", tz="UTC"))
    _fill(tmp_path, "old", "Z2P", -40.0, pd.Timestamp("2025-02-27 11:00", tz="UTC"))    # before `since`: not counted
    eng, pb = _engine(tmp_path, [_arm("Z1P"), _arm("Z2P")], _cohort_cfg(("Z1P", "Z2P")))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _arms_sent(eng) == ["Z2P"]
    [cap] = _actions(eng, exploration_cohort.LOSS_CAP)
    assert cap["arm"] == "Z1P" and cap["loss"] == 15.0
    assert eng.exploration is not None and "Z1P" in eng.exploration.retired


def test_a_member_stopped_at_its_cap_records_replay_only_again_so_the_self_retrain_keeps_its_rows(tmp_path):
    from goldbot.research import exploration_data as ed
    _fill(tmp_path, "a", "Z1P", -15.0, pd.Timestamp("2025-03-03 10:00", tz="UTC"))
    eng, pb = _engine(tmp_path, [_arm("Z1P")], _cohort_cfg(("Z1P",)))
    for k in range(3):
        exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=15 * k)))
    assert _arms_sent(eng) == []
    obs = ed.read_obs(exploration.ledger_db(str(tmp_path)))
    z = obs[obs["arm_id"] == "Z1P"]
    assert len(z) == 3 and not z["taken"].any()
    assert set(z["blocked_reason"]) == {"replay_only"}


def test_an_entry_whose_loss_with_open_risk_would_reach_the_arm_cap_is_refused(tmp_path):
    _fill(tmp_path, "a", "Z1P", -13.0, pd.Timestamp("2025-03-03 10:00", tz="UTC"))     # 13 + 0 open + 1 + 1 = 15
    eng, pb = _engine(tmp_path, [_arm("Z1P")], _cohort_cfg(("Z1P",)))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _arms_sent(eng) == [] and _refusals(eng, "Z1P") == ["cohort_loss_cap"]


def test_the_weekly_cap_holds_every_member_and_the_week_read_starts_again_on_monday(tmp_path):
    for i, a in enumerate(("Z1P", "Z2P", "Z5P", "Z1P")):          # GBP 49 lost this week, no arm at its own cap
        _fill(tmp_path, f"w{i}", a, -12.25, pd.Timestamp("2025-03-03 08:00", tz="UTC") + pd.Timedelta(hours=i))
    eng, pb = _engine(tmp_path, [_arm("Z1P"), _arm("Z2P"), _arm("Z5P"), _arm("S1A")],
                      _cohort_cfg(("Z1P", "Z2P", "Z5P", "S1A"), arm_loss_cap_gbp=30.0))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))                  # 49 + 0 open + 2 >= 50: every member refused
    assert _arms_sent(eng) == []
    assert all(_refusals(eng, a) == ["cohort_week_cap"] for a in ("Z1P", "Z2P", "Z5P", "S1A"))
    _fill(tmp_path, "w9", "S1A", -1.0, pd.Timestamp("2025-03-04 09:00", tz="UTC"))     # GBP 50: held, said once
    ex = eng.exploration
    assert ex is not None
    exploration_cohort.refresh(eng, ex, CLOSE + pd.Timedelta(minutes=1))
    exploration_cohort.refresh(eng, ex, CLOSE + pd.Timedelta(minutes=2))
    [held] = _actions(eng, exploration_cohort.WEEK_CAP)
    assert held["week_loss"] == 50.0 and held["until"] == "2025-03-10T00:00:00+00:00"
    monday = pd.Timestamp("2025-03-10 09:00", tz="UTC")
    with Database.open(tmp_path, "aux").connection() as conn:
        got = exploration_cohort.read(conn, ex.cfg.cohort, ex.cohort, monday, {})   # type: ignore[arg-type]
    assert got.week_pnl == 0.0 and got.loss["Z1P"] == pytest.approx(24.5)
    assert exploration_cohort.week_start(CLOSE) == pd.Timestamp("2025-03-03", tz="UTC")


def test_no_cohort_entry_goes_out_until_the_ledger_has_been_read(tmp_path, monkeypatch):
    def fail(*a: Any, **k: Any) -> Any:
        raise OSError("disk")

    monkeypatch.setattr(exploration_cohort, "read", fail)
    eng, pb = _engine(tmp_path, [_arm("Z1P")], _cohort_cfg(("Z1P",)))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _arms_sent(eng) == [] and _refusals(eng, "Z1P") == ["cohort_unread"]
    assert len(_actions(eng, exploration_cohort.UNREAD)) == 1


def test_past_its_until_every_member_stops(tmp_path):
    eng, pb = _engine(tmp_path, [_arm("Z1P"), _arm("Z2P")], _cohort_cfg(("Z1P", "Z2P"), until="2025-03-03"))
    # the start day (2025-03-04) is past `until`: nobody joins
    assert eng.exploration is not None and eng.exploration.cohort == frozenset()
    eng, pb = _engine(tmp_path / "b", [_arm("Z1P"), _arm("Z2P")], _cohort_cfg(("Z1P", "Z2P"), until="2025-03-04"))
    ex = eng.exploration
    assert ex is not None and ex.cohort == {"Z1P", "Z2P"}
    exploration_cohort.refresh(eng, ex, pd.Timestamp("2025-03-05 08:00", tz="UTC"))
    assert sorted(d["arm"] for d in _actions(eng, exploration_cohort.EXPIRED)) == ["Z1P", "Z2P"]
    assert {"Z1P", "Z2P"} <= ex.retired


def test_the_evidence_stops_it_was_retired_by_do_not_stop_a_cohort_member(tmp_path):
    """Daily review retirement (aux.db), a completed cost read, an H-81/edge-cap suspension and the learning block's
    control check: the cohort's caps replace them for a member; a retired arm outside the cohort keeps all of them."""
    learning = _arm("Z3D", role="learning").spec.model_copy(update={"learning": {
        "prereg": "docs/research/learning-2026-11-02.md", "k_id": "0" * 12, "control": "LCZ3D", "loss_cap_gbp": 1.0,
        "until": "2025-03-20", "since": "2025-03-01"}})
    arms = [Arm(spec=learning, style="intraday"), _arm("F1A", role="cost")]
    eng, pb = _engine(tmp_path, arms, _cohort_cfg(("Z3D", "F1A")))
    ex = eng.exploration
    assert ex is not None and ex.cohort == {"Z3D", "F1A"} and not ({"Z3D", "F1A"} & ex.retired)
    assert not ({"Z3D", "F1A"} & ex.learning_group)
    from goldbot.research import daily_review
    with Database.open(tmp_path, "aux").write() as conn:
        conn.execute("INSERT INTO exploration_arm_status (broker, arm_id, status, day, rule, recorded_ns) VALUES "
                     "('icm', 'Z3D', 'retired', '2025-03-04', ?, 0)", (daily_review.RULES["Z"],))
    for i in range(arms_mod.COST_ARMS["F1A"][1]):
        _fill(tmp_path, f"c{i}", "F1A", 0.0, pd.Timestamp("2025-03-03 08:00", tz="UTC"))
    ex.cost_scale = {"Z3D": 0.0, "F1A": 0.0}
    exploration.refresh_retired(eng, ex, CLOSE)
    exploration.refresh_cost_reads(eng, ex, CLOSE)
    assert not ({"Z3D", "F1A"} & ex.retired)
    assert exploration_deregister.candidates(ex.cfg) == []


def test_a_cap_never_closes_an_open_position(tmp_path):
    eng, pb = _engine(tmp_path, [_arm("Z1P")], _cohort_cfg(("Z1P",)))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _arms_sent(eng) == ["Z1P"] and len(eng.open) == 1
    _fill(tmp_path, "big", "Z1P", -60.0, pd.Timestamp("2025-03-04 09:00", tz="UTC"))   # arm and week caps both hit
    exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=1)))
    assert len(eng.open) == 1 and len(pb.positions()) == 1                             # still open, every exit kept
    assert _actions(eng, exploration_cohort.LOSS_CAP) and _actions(eng, exploration_cohort.WEEK_CAP)


def test_a_stop_the_riskgate_floors_wider_is_judged_again_against_the_cohort_caps(tmp_path) -> None:
    """The order core re-checks every room on the loss at the gate's stop; the cohort's caps are two of them."""
    _fill(tmp_path, "a", "Z1P", -10.0, pd.Timestamp("2025-03-03 10:00", tz="UTC"))
    eng, pb = _engine(tmp_path, [_arm("Z1P"), _arm("Z2P")], _cohort_cfg(("Z1P", "Z2P")))
    ex = eng.exploration
    assert ex is not None
    exploration_cohort.refresh(eng, ex, CLOSE)
    got = exploration_cohort.rooms(ex, "Z1P", 0.5, {"Z1P": 1.0, "Z2P": 2.0})
    assert got == {"cohort_loss_cap": pytest.approx(15.0 - 10.0 - 1.0 - 0.5),
                   "cohort_week_cap": pytest.approx(50.0 - 10.0 - 3.0 - 0.5)}
    assert exploration_cohort.rooms(ex, "Q", 0.5, {}) == {}


def test_a_member_turned_replay_only_mid_week_keeps_its_earlier_fills_in_the_week_read(tmp_path) -> None:
    """COHORT-WEEK-READ-RETIRED-MEMBERS (trading-safety 2026-12-08): "the week read and the open-risk sum iterate every
    arm named in the cohort, not only admitted members". Z1P sent as a member on Monday, a deploy moved it to
    replay_only on Tuesday (it no longer joins at the start); its Monday loss still counts toward this ISO week."""
    _fill(tmp_path, "m", "Z1P", -25.0, pd.Timestamp("2025-03-03 10:00", tz="UTC"))   # Monday, sent as a member
    _fill(tmp_path, "n", "Z2P", -24.0, pd.Timestamp("2025-03-03 11:00", tz="UTC"))
    eng, pb = _engine(tmp_path, [_arm("Z1P", control_mode="replay_only"), _arm("Z2P")],
                      _cohort_cfg(("Z1P", "Z2P"), arm_loss_cap_gbp=30.0))
    ex = eng.exploration
    assert ex is not None and ex.cohort == {"Z2P"}
    exploration.on_pass(eng, _at(eng, pb, CLOSE))                  # 25 + 24 + 0 open + 2 >= 50: held
    assert ex.cohort_week_loss == pytest.approx(49.0)
    assert _arms_sent(eng) == [] and _refusals(eng, "Z2P") == ["cohort_week_cap"]


def test_an_open_position_of_a_named_arm_no_longer_admitted_counts_in_the_cohort_open_risk(tmp_path) -> None:
    """COHORT-WEEK-READ-RETIRED-MEMBERS: the weekly cap's open-risk sum (`send_refusal`, `rooms`) covers every arm
    named in the cohort, so a former member's position still open at its stop is not left out."""
    eng, pb = _engine(tmp_path, [_arm("Z1P", control_mode="replay_only"), _arm("Z2P")],
                      _cohort_cfg(("Z1P", "Z2P"), arm_loss_cap_gbp=30.0))
    ex = eng.exploration
    assert ex is not None and ex.cohort == {"Z2P"}
    exploration_cohort.refresh(eng, ex, CLOSE)
    ex.cohort_week_loss = 44.0
    held = {"Z1P": 5.0, "Z2P": 0.0}                                  # 44 + 5 open + 2 >= 50
    entries = {"cohort_day": 0, "cohort_hour": 0}
    assert exploration_cohort.send_refusal(ex, "Z2P", 2.0, held, entries) == "cohort_week_cap"
    assert exploration_cohort.rooms(ex, "Z2P", 0.5, held)["cohort_week_cap"] == pytest.approx(50.0 - 44.0 - 5.0 - 0.5)
    assert exploration_cohort.send_refusal(ex, "Z2P", 2.0, {"Z1P": None, "Z2P": 0.0}, entries) == "open_risk_unknown"


# ------------------------------------------------------------------------------------------------ health
def test_entry_silence_counts_the_cohort_arms_as_supply_only_inside_since_until(tmp_path, monkeypatch) -> None:
    """ADR 0095 as the engine starts it: a broker-mode member counts as supply though retired (in the spec and at its
    stop) while the cohort runs; a replay_only member never sends, so it stays retired; after `until` every member is
    blocked "cohort ended" (SRE 2026-12-10). Fixed clocks from the cohort's own dates, never the wall clock.
    Since the ruling of 2026-12-14 (EVIDENCE-ONLY-S1B-Z1P) no shipped member is broker-mode, so every one reads "spec
    retired"; the broker-mode path is read on a copy of the spec with S1B in its pre-ruling broker mode (hash-neutral)."""
    import functools

    from goldbot.engine import exploration as exploration_mod
    from goldbot.engine.exploration import ledger_db
    from goldbot.ops import entry_silence as es
    from goldbot.ops.health import DEFAULT_SESSIONS
    probe = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)["icm-probe"]
    shipped = es.supply_for(probe, ["1m", "5m", "15m", "30m", "1h", "4h"])
    assert shipped is not None and shipped.cohort is not None
    assert {a: shipped.arms[a].blocked for a in PRENAMED} == dict.fromkeys(PRENAMED, "spec retired")
    text = (ROOT / "config" / "exploration_arms.yaml").read_text()
    line = next(x for x in text.splitlines() if x.startswith("  - { id: S1B,"))
    spec = tmp_path / "exploration_arms.yaml"
    spec.write_text(text.replace(line, line.replace("control_mode: replay_only", "control_mode: broker")))
    monkeypatch.setattr(exploration_mod, "config_for", functools.partial(exploration_mod.config_for, spec_path=spec))
    s = es.supply_for(probe, ["1m", "5m", "15m", "30m", "1h", "4h"])
    assert s is not None and s.cohort is not None
    rows = {a.id: a for a in arms_mod.load_arms(spec)}
    broker = {a for a in PRENAMED if rows[a].control_mode == "broker"}
    assert broker, "no broker-mode cohort member left to check"
    assert {a: s.arms[a].blocked for a in broker} == {a: None for a in broker}
    assert {a: s.arms[a].blocked for a in set(PRENAMED) - broker} == {a: "spec retired"
                                                                        for a in set(PRENAMED) - broker}
    assert s.arms["RBR1H"].blocked == "spec retired"                     # a retired arm outside the cohort
    stopped = sorted(broker)[0]
    with ledger_db(str(tmp_path)).write() as conn:                       # retired at its stop by the daily review
        conn.execute("INSERT INTO exploration_arm_status (broker, arm_id, status, day, rule, recorded_ns) "
                     "VALUES (?, ?, 'retired', ?, 'test stop', 0)", (s.broker, stopped, s.cohort.since))
    noon = pd.Timedelta(hours=12)
    inside = es.evaluate(s, tmp_path / "aux.db", "icm-probe", pd.Timestamp(s.cohort.since, tz="UTC") + noon,
                         DEFAULT_SESSIONS)
    assert broker <= set(inside.enterable) and es.COHORT_ENDED not in inside.blocked
    after = es.evaluate(s, tmp_path / "aux.db", "icm-probe",
                        pd.Timestamp(s.cohort.until, tz="UTC") + pd.Timedelta(days=1) + noon, DEFAULT_SESSIONS)
    assert not broker & set(after.enterable)
    assert after.blocked.get(es.COHORT_ENDED, 0) == len(broker) - 1      # the stopped one reads its stop
    assert after.blocked.get("retired at its stop", 0) >= 1


def test_the_health_detail_shows_the_cohort_week_to_date_pnl_and_the_weekly_hold(tmp_path) -> None:
    from goldbot.ops import entry_silence as es
    co = _cohort_cfg(("Z1P", "Z2P"))
    s = es.AccountSupply(broker="icm", cohort=co)
    _fill(tmp_path, "a", "Z1P", -20.0, pd.Timestamp("2025-03-03 10:00", tz="UTC"))
    _fill(tmp_path, "b", "Z2P", -31.0, pd.Timestamp("2025-03-04 10:00", tz="UTC"))
    line = es.cohort_line(s, tmp_path / "aux.db", CLOSE)
    assert line is not None and "week to date -51.00 of the -50 cap over 2 closes" in line
    assert "held to Mon 2025-03-10 00:00 UTC" in line and "cap: Z1P, Z2P" in line
    assert es.cohort_line(es.AccountSupply(broker="icm"), tmp_path / "aux.db", CLOSE) is None



# ------------------------------------------------------------------------------------------------ review round 1
def test_every_self_retrain_arm_is_replay_only_or_named_in_a_cohort_on_an_account_that_registers_it() -> None:
    """Quant C1: the self-retrain's candidate rows never stop, whatever the cohort does."""
    rows = _spec_rows()
    accounts = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)
    for arm_id in PRENAMED:
        named = [n for n, a in accounts.items() if a.exploration.cohort is not None
                 and arm_id in a.exploration.cohort.arms and arm_id in a.exploration.arms]
        assert rows[arm_id].control_mode == "replay_only" or named, arm_id


@pytest.mark.parametrize("since, until", [("2025-03-01", "2025-03-03"), ("2025-03-05", "2025-04-15")])
def test_a_named_cohort_arm_refused_at_start_past_until_records_replay_only_and_never_queues(tmp_path, since, until):
    """Quant C1 / trading-safety L1 (and the start's date gate both ways): refused by the window only, it records."""
    from goldbot.research import exploration_data as ed
    eng, pb = _engine(tmp_path, [_arm("Z1P")], _cohort_cfg(("Z1P",), since=since, until=until))
    ex = eng.exploration
    assert ex is not None and ex.cohort == frozenset() and "Z1P" in ex.retired and "Z1P" in ex.recording
    [j] = _actions(eng, exploration_cohort.REFUSED)
    assert ("ended after" if until < "2025-03-04" else "starts on") in j["why"]
    for k in range(3):
        exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=15 * k)))
        assert not [s for s in ex.queue if s.arm_id == "Z1P"]
    assert _arms_sent(eng) == []
    obs = ed.read_obs(exploration.ledger_db(str(tmp_path)))
    z = obs[obs["arm_id"] == "Z1P"]
    assert len(z) == 3 and not z["taken"].any() and set(z["blocked_reason"]) == {"replay_only"}


def test_a_close_not_yet_recorded_counts_toward_the_arm_cap_so_a_same_pass_re_entry_is_refused(tmp_path):
    """Trading-safety M1: the sweep queues the close, its record is written after `on_pass`; until it lands the close
    is charged at its row's loss at the stop plus its cost (1 + 1 here): 12 + 2 + the new 2 reaches 15."""
    from tests.test_exploration_engine import _stopped_at_the_broker
    _fill(tmp_path, "a", "Z1P", -12.0, pd.Timestamp("2025-03-03 10:00", tz="UTC"))
    eng, pb = _engine(tmp_path, [_arm("Z1P")], _cohort_cfg(("Z1P",)))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))                     # 12 + 0 open + 2 = 14: sent
    assert _arms_sent(eng) == ["Z1P"]
    _stopped_at_the_broker(eng, pb)                                   # in eng._closes, no ledger close yet
    exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=15)))
    assert _arms_sent(eng) == ["Z1P"] and _refusals(eng, "Z1P") == ["cohort_loss_cap"]


def test_a_given_up_close_of_unknown_arm_holds_every_cohort_entry(tmp_path):
    eng, pb = _engine(tmp_path, [_arm("Z1P")], _cohort_cfg(("Z1P",)))
    eng._records_lost = [999]                                         # no ledger row: whose it was is unknown
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _arms_sent(eng) == [] and _refusals(eng, "Z1P") == ["cohort_unread"]
    assert _actions(eng, exploration_cohort.UNREAD)[0]["error"] == "LookupError"


def test_the_cohort_at_its_hourly_count_leaves_the_accounts_hour_to_other_arms(tmp_path, monkeypatch):
    """Trading-safety M2: 4 cohort fills this hour stop the cohort (its own max_per_hour 4), while the account's 8 an
    hour still admits a GD1P-like arm outside the cohort."""
    from goldbot.engine import exploration_budget as budget
    from goldbot.ops.accounts import DailyEntries
    monkeypatch.setattr(budget, "session_budgets", lambda *a, **k: {s: 100 for s in budget.SEGMENTS})
    with Database.open(tmp_path, "aux").write() as conn:
        for i in range(4):
            exploration.LEDGER.upsert(conn, ExplorationRecord(
                client_order_id=f"h{i}", account_id="icm-probe", arm_id="Z1P", family="x", tf="15m", side=1, lots=0.01,
                signal_utc=CLOSE, sent_utc=CLOSE, atr_usd=5.0, stop_usd=5.0, target_usd=10.0, hold_s=3600,
                position_id=100 + i, fill_price=2400.0, stop_loss=1.0, cost=0.5,
                exit_utc=CLOSE + pd.Timedelta(seconds=1), exit_price=2400.0, exit_reason="target", pnl=0.0))
    eng, pb = _engine(tmp_path, [_arm("Z1P"), _arm("G", retired=False)], _cohort_cfg(("Z1P",)))
    assert eng.exploration is not None
    eng.exploration.cfg = eng.exploration.cfg.model_copy(update={"daily": DailyEntries(
        max_per_day=85, max_per_hour=8, scalp_day_cap=None)})
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _arms_sent(eng) == ["G"] and _refusals(eng, "Z1P") == ["cohort_hourly_entries"]


def test_a_restart_re_admits_a_capped_member_but_sends_nothing_before_the_first_read(tmp_path):
    _fill(tmp_path, "a", "Z1P", -15.0, pd.Timestamp("2025-03-03 10:00", tz="UTC"))
    eng, pb = _engine(tmp_path, [_arm("Z1P")], _cohort_cfg(("Z1P",)))
    ex = eng.exploration
    assert ex is not None and ex.cohort == {"Z1P"} and not ex.cohort_ok        # re-admitted, its losses not read
    assert exploration_cohort.send_refusal(ex, "Z1P", 1.0, {}, {}) == "cohort_unread"
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert _arms_sent(eng) == [] and _actions(eng, exploration_cohort.LOSS_CAP)


def test_the_weekly_cap_charges_a_loss_in_the_week_it_closed(tmp_path):
    """Trading-safety L2: sent on Friday, closed on Monday, the loss is this week's."""
    rec = ExplorationRecord(
        client_order_id="fri", account_id="icm-probe", arm_id="Z1P", family="x", tf="15m", side=1, lots=0.01,
        signal_utc=pd.Timestamp("2025-02-28 20:00", tz="UTC"), sent_utc=pd.Timestamp("2025-02-28 20:00", tz="UTC"),
        atr_usd=5.0, stop_usd=5.0, target_usd=10.0, hold_s=3600, fill_price=2400.0, stop_loss=2.0, cost=0.5,
        exit_utc=pd.Timestamp("2025-03-03 00:05", tz="UTC"), exit_price=2399.0, exit_reason="stop", pnl=-7.0)
    with Database.open(tmp_path, "aux").write() as conn:
        exploration.LEDGER.upsert(conn, rec)
        got = exploration_cohort.read(conn, _cohort_cfg(("Z1P",), since="2025-02-24"), ("Z1P",), CLOSE, {})
    assert got.week_pnl == -7.0 and got.loss["Z1P"] == 7.0


def test_only_the_daily_reviews_evidence_stops_are_waived_for_a_member(tmp_path):
    """Trading-safety L3: an arm-lifecycle (or any other) retirement of a member is honoured; the daily review's
    evidence stops are what the cohort's caps replace."""
    from goldbot.research import arm_lifecycle, daily_review
    eng, pb = _engine(tmp_path, [_arm("Z1P"), _arm("Z2P")], _cohort_cfg(("Z1P", "Z2P")))
    ex = eng.exploration
    assert ex is not None
    with Database.open(tmp_path, "aux").write() as conn:
        for arm_id, rule in (("Z1P", daily_review.COST_RULE), ("Z2P", f"{arm_lifecycle.RULE}: kill rule")):
            conn.execute("INSERT INTO exploration_arm_status (broker, arm_id, status, day, rule, recorded_ns) "
                         "VALUES ('icm', ?, 'retired', '2025-03-04', ?, 0)", (arm_id, rule))
    exploration.refresh_retired(eng, ex, CLOSE)
    assert "Z1P" not in ex.retired and "Z2P" in ex.retired
