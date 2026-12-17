"""TIER1-CALENDAR-FAIL-CLOSED (trading-safety review 2026-12-11 of ADR 0123): "with news_blackout on, an empty or stale
calendar fails closed as calendar_unavailable, the free account included; a test with an empty calendar on icm-probe's
shipped limits refuses the entry. Exits are never gated." The engine (`blackout.current`) says whether the archived
calendar can judge the tier-1 window; RiskGate refuses wherever the window itself would refuse."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.config import load_settings
from goldbot.data.econ_calendar import parse_ff_week
from goldbot.data.store import Store
from goldbot.engine import exploration
from goldbot.execution.broker import Tick
from goldbot.ops import accounts as acc_mod
from goldbot.ops import health
from goldbot.ops.services.engine import engine_limits
from goldbot.risk.gate import RiskGate, RiskLimits
from tests.test_entry_windows import _engine as _windows_engine
from tests.test_entry_windows import _intent, _week
from tests.test_exploration_engine import CLOSE, _at, _engine
from tests.test_exploration_engine import _arm as _xarm
from tests.test_exploration_engine import (
    _rules as _rules,  # noqa: F401 - autouse: the rule and the fixed loss
)
from tests.test_gate_exploration import _arm, _limits, _state

TIER1 = ["CPI", "NFP", "FOMC", "PCE"]
THU = pd.Timestamp("2026-12-17 12:00", tz="UTC")
H = pd.Timedelta(hours=1)


def _shipped(account_id: str) -> RiskLimits:
    return engine_limits(load_settings(), acc_mod.load_accounts(logins=False)[account_id])


def _judged(tmp_path: Path, limits: RiskLimits, at: pd.Timestamp, *, week: str | None = "2026-12-17",
            fetched: pd.Timestamp | None = None, data: bool = True, broken: bool = False) -> Any:
    """The engine (news blackout on, as every service starts it) refreshed at `at` on an archive holding the Forex
    Factory week of `week` (None: empty) fetched at `fetched`."""
    eng: Any
    eng, pb = _windows_engine(tmp_path, limits, data=data)
    eng.cfg = eng.cfg.model_copy(update={"news_blackout": True})
    if week is not None and data:
        eng.store.append("calendar_events", parse_ff_week(_week(week), fetched if fetched is not None else at - 6 * H,
                                                          TIER1), source="forexfactory")
    if broken:
        def unreadable(*a: Any, **k: Any) -> None:
            raise OSError("disk gone")
        eng.store.read = unreadable
    _tick(eng, pb, at)
    return eng


def _tick(eng: Any, pb: Any, at: pd.Timestamp) -> None:
    tick = Tick(ts_utc=at, bid=2400.0, ask=2400.2)
    pb.on_tick(tick)
    eng._refresh_account(tick)


# ------------------------------------------------------------------------------------------------ entries
@pytest.mark.parametrize("fault", [dict(week=None), dict(broken=True), dict(data=False),
                                   dict(fetched=THU - pd.Timedelta(days=8)), dict(week="2026-12-09")],
                         ids=["empty", "unreadable", "no_store", "fetched_8_days_ago", "last_week_only"])
@pytest.mark.parametrize("account_id", ["icm-probe", "icm-demo", "vantage-demo"])
def test_a_calendar_that_cannot_judge_the_tier1_window_refuses_entries_on_every_shipped_account(
        tmp_path, account_id, fault) -> None:
    lim = _shipped(account_id)
    assert lim.blackout_entries and not lim.tier2.enabled and not lim.holidays.enabled
    eng = _judged(tmp_path, lim, THU, **fault)
    assert eng.state.tier1_calendar_unavailable
    assert eng.gate.account_reasons(eng.state, THU).count("calendar_unavailable") == 1


def test_an_empty_calendar_refuses_a_data_arms_entry_on_icm_probes_shipped_unlimited_limits(tmp_path) -> None:
    lim = _shipped("icm-probe")
    assert lim.demo_unlimited
    healthy = RiskGate(lim).check(_arm(tmp_path), _state(), THU)
    refused = RiskGate(lim).check(_arm(tmp_path), _state(tier1_calendar_unavailable=True), THU)
    assert not refused.allowed and "calendar_unavailable" in refused.reasons
    assert set(refused.reasons) - set(healthy.reasons) == {"calendar_unavailable"}


def test_real_money_limits_refuse_an_entry_with_no_calendar() -> None:
    d = RiskGate(RiskLimits()).check(_intent(), _state(tier1_calendar_unavailable=True), THU)
    assert not d.allowed and "calendar_unavailable" in d.reasons


def test_a_healthy_calendar_adds_no_refusal(tmp_path) -> None:
    eng = _judged(tmp_path, _shipped("icm-probe"), THU)
    assert not eng.state.tier1_calendar_unavailable and not eng.state.calendar_unavailable
    assert "calendar_unavailable" not in eng.gate.account_reasons(eng.state, THU)


def test_an_account_that_trades_through_the_tier1_window_needs_no_calendar_for_it(tmp_path) -> None:
    """`blackout_entries` off (a demo option, shipped on no account): the window refuses nothing, so neither does its
    missing calendar."""
    gate = RiskGate(_limits(blackout_entries=False))
    assert "calendar_unavailable" not in gate.account_reasons(_state(tier1_calendar_unavailable=True), THU)
    eng = _judged(tmp_path, _shipped("icm-probe").model_copy(update={"blackout_entries": False}), THU, week=None)
    assert not eng.state.tier1_calendar_unavailable


def test_entries_resume_once_the_calendar_is_fetched(tmp_path) -> None:
    eng = _judged(tmp_path, _shipped("icm-probe"), THU, week=None)
    eng.store.append("calendar_events", parse_ff_week(_week("2026-12-17"), THU, TIER1), source="forexfactory")
    _tick(eng, eng.broker, THU + pd.Timedelta(minutes=6))                        # the 5-minute re-read
    assert not eng.state.tier1_calendar_unavailable
    assert "calendar_unavailable" not in eng.gate.account_reasons(eng.state)


# ------------------------------------------------------------------------------------------------ what stale is not
@pytest.mark.parametrize("at,week,fetched", [
    ("2026-12-18 21:30", "2026-12-18", "2026-12-18 06:10"),                  # the last half hour before the weekend
    ("2026-12-20 23:05", "2026-12-21", "2026-12-20 18:00"),                  # the Sunday open, on the Sunday fetch
    ("2026-12-24 17:00", "2026-12-24", "2026-12-24 06:10"),                  # Christmas Eve
    ("2026-12-27 23:05", "2026-12-28", "2026-12-27 18:00"),                  # the open after the Christmas weekend
    ("2026-12-31 17:00", "2026-12-31", "2026-12-31 06:10"),
    ("2027-01-03 23:05", "2027-01-04", "2027-01-03 18:00"),
])
def test_a_weekend_or_a_holiday_never_makes_a_healthy_calendar_stale(tmp_path, at, week, fetched) -> None:
    eng = _judged(tmp_path, _shipped("icm-probe"), pd.Timestamp(at, tz="UTC"), week=week,
                  fetched=pd.Timestamp(fetched, tz="UTC"))
    assert not eng.state.tier1_calendar_unavailable, eng._tier1_fault


# ------------------------------------------------------------------------------------------------ exits
@pytest.mark.usefixtures("_rules")
def test_an_unreadable_calendar_never_stops_an_exit(tmp_path, monkeypatch) -> None:
    """The read raised out of the account refresh before; now it refuses entries and the pass goes on."""
    eng, pb = _engine(tmp_path, [_xarm("s", hold_bars=4)])
    quote = _at(eng, pb, CLOSE)
    exploration.on_pass(eng, quote)
    [pid] = list(eng.open)
    eng.cfg = eng.cfg.model_copy(update={"news_blackout": True})
    eng.store = Store(tmp_path / "data")

    def unreadable(*a: Any, **k: Any) -> None:
        raise OSError("disk gone")
    monkeypatch.setattr(eng.store, "read", unreadable)
    late = Tick(ts_utc=CLOSE + 3 * H, bid=quote.bid, ask=quote.ask)
    pb.on_tick(late)
    eng._refresh_account(late)
    assert "calendar_unavailable" in eng.gate.account_reasons(eng.state)

    def no_gate(*a: Any, **k: Any) -> None:
        raise AssertionError("an exit called the entry gate")
    for name in ("check", "check_operational", "account_reasons"):
        monkeypatch.setattr(RiskGate, name, no_gate)
    eng._policy_close(pid, eng.open[pid], "time_exit")
    assert pid not in eng.open and not pb.positions()


# ------------------------------------------------------------------------------------------------ the owner is told
def _checks(state: Path, now: pd.Timestamp) -> dict[str, str]:
    ctx = health.HealthContext(state_dir=state, now=now, get_secret=lambda k: None)
    return {c.name: c.status for c in health.check_entry_windows(ctx, "icm-demo")}


def test_health_fails_when_the_tier1_calendar_stays_unavailable_with_the_market_open(tmp_path) -> None:
    eng = _judged(tmp_path / "e", _shipped("icm-demo"), THU, week=None)
    w = eng._windows_state()
    assert w["enabled"] == {"tier1": True, "tier2": False, "reopen": False, "holidays": False}
    assert w["calendar_unavailable"] and w["calendar_unavailable_reason"] == "no events archived around now"
    (tmp_path / "engine_icm-demo.json").write_text(json.dumps({"account": "icm-demo", "windows": w}))
    late = _checks(tmp_path, THU + pd.Timedelta(minutes=31))
    assert late["entry_windows:icm-demo:calendar"] == "fail"
    saturday = _checks(tmp_path, THU + pd.Timedelta(days=2))
    assert "entry_windows:icm-demo:calendar_age" not in saturday and "fail" not in saturday.values()
