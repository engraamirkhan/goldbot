"""The news blackout on a demo learning host (owner 2026-11-02: "fix the limits of our system to trade ... for the
system to be not bound to test, learn and improve signals"; the demo-limits ADR). `RiskLimits.blackout_entries`
(default True) decides whether `AccountState.in_blackout` refuses an entry; only a demo probe_only account with
`news_blackout_entries: false` gets False (`ops.services.engine.blackout_entries`). Every other account-level reason,
the weekend's included, still refuses.

NEWS-WINDOW-DEMO-ENTRIES ruling (research director 2026-12-11; ADR 0072 item 4 and ADR 0097 amended): "Restore the
tier-1 no-new-entry window on every demo account, the unlimited one included. Exits are never gated." A tier-1 window
with `blackout_entries` refuses an entry even on an ADR 0097 unlimited account; the shock branch is unchanged."""
from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

from goldbot.config import load_settings
from goldbot.data.econ_calendar import blackout_window
from goldbot.data.resample import ticks_to_1m
from goldbot.engine import exploration
from goldbot.ops import accounts as acc_mod
from goldbot.ops.services.engine import engine_limits
from goldbot.risk.gate import RiskGate, RiskLimits
from tests.test_exploration_engine import (
    CLOSE,
    TICKS,
    _at,
    _engine,
    _rules,  # noqa: F401 - the always-long rule and the fixed loss
)
from tests.test_exploration_engine import _arm as _xarm
from tests.test_gate_exploration import NOW, _arm, _check, _limits, _state


def test_the_default_limits_refuse_an_entry_in_a_news_blackout(tmp_path) -> None:
    assert RiskLimits().blackout_entries is True
    d = _check(_arm(tmp_path), in_blackout=True)
    assert not d.allowed and "news_blackout" in d.reasons


def test_with_blackout_entries_off_an_entry_in_a_news_blackout_is_allowed(tmp_path) -> None:
    d = _check(_arm(tmp_path), _limits(blackout_entries=False), in_blackout=True, blackout_kind="tier1")
    assert d.allowed, d.reasons


def test_with_blackout_entries_off_the_account_level_list_leaves_the_blackout_out_and_keeps_the_weekend() -> None:
    gate = RiskGate(_limits(blackout_entries=False))
    assert "news_blackout" not in gate.account_reasons(_state(in_blackout=True, blackout_kind="tier1"), NOW)
    assert "weekend" in gate.account_reasons(_state(in_blackout=True, blackout_kind="tier1", weekend=True), NOW)


def test_m2_a_news_shock_or_a_blackout_of_unknown_kind_refuses_even_with_blackout_entries_off(tmp_path) -> None:
    """Trading-safety M2: only the tier-1 calendar window is lifted on a demo learning host; an unscheduled news shock
    still refuses entries, and so does a blackout whose kind the engine did not say (fail closed)."""
    for kind in ("news_shock", None):
        d = _check(_arm(tmp_path), _limits(blackout_entries=False), in_blackout=True, blackout_kind=kind)
        assert not d.allowed and "news_blackout" in d.reasons, kind


def test_with_blackout_entries_off_every_other_halt_still_refuses(tmp_path) -> None:
    for state, reason in ((dict(weekend=True), "weekend"), (dict(in_rollover=True), "rollover"),
                          (dict(owner_halt=True), "owner_halt"), (dict(stale_bars=True), "stale_data")):
        d = _check(_arm(tmp_path), _limits(blackout_entries=False), in_blackout=True, blackout_kind="tier1", **state)
        assert not d.allowed and reason in d.reasons and "news_blackout" not in d.reasons


# ------------------------------------------- NEWS-WINDOW-DEMO-ENTRIES ruling 2026-12-11 (ADR 0072 item 4, ADR 0097)
# "Restore the tier-1 no-new-entry window on every demo account, the unlimited one included. Exits are never gated."
def _unlimited(**kw: Any) -> RiskLimits:
    """An ADR 0097 unlimited demo probe_only account (`free` in `account_reasons`)."""
    return _limits(demo_unlimited=True, **kw)


def test_an_unlimited_demo_account_with_blackout_entries_refuses_an_entry_in_a_tier1_window(tmp_path) -> None:
    gate = RiskGate(_unlimited(blackout_entries=True))
    assert gate.unlimited()
    assert "news_blackout" in gate.account_reasons(_state(in_blackout=True, blackout_kind="tier1"), NOW)
    d = _check(_arm(tmp_path), _unlimited(blackout_entries=True), in_blackout=True, blackout_kind="tier1")
    assert not d.allowed and "news_blackout" in d.reasons


def test_an_unlimited_demo_account_with_blackout_entries_off_still_enters_in_a_tier1_window(tmp_path) -> None:
    d = _check(_arm(tmp_path), _unlimited(blackout_entries=False), in_blackout=True, blackout_kind="tier1")
    assert d.allowed, d.reasons


def test_the_news_shock_on_an_unlimited_demo_account_keeps_its_adr_0097_behaviour(tmp_path) -> None:
    """Out of the ruling's scope (no shock-window fills in its sample; its unasked gap 2): a shock, or a window of
    unknown kind, does not refuse an unlimited account, whatever `blackout_entries` says."""
    for entries in (True, False):
        for kind in ("news_shock", None):
            d = _check(_arm(tmp_path), _unlimited(blackout_entries=entries), in_blackout=True, blackout_kind=kind)
            assert d.allowed, (entries, kind, d.reasons)


@pytest.mark.usefixtures("_rules")
def test_an_exit_inside_the_tier1_window_on_an_unlimited_account_is_never_refused(tmp_path, monkeypatch) -> None:
    """A position opened before the window closes at its own hold inside it; the entry gate is never asked."""
    eng, pb = _engine(tmp_path, [_xarm("s", tf="1m", style="scalp", hold_bars=5)])
    minute = CLOSE + pd.Timedelta(minutes=1)
    tick = _at(eng, pb, CLOSE)
    eng.bars_1m = ticks_to_1m(TICKS[TICKS["ts_utc"] < minute])
    exploration.on_pass(eng, tick.model_copy(update={"ts_utc": minute + pd.Timedelta(seconds=2)}))
    [pid] = list(eng.open)
    opened = eng.open[pid].opened_utc
    assert opened is not None
    eng.gate.limits = eng.gate.limits.model_copy(update={"demo_unlimited": True, "blackout_entries": True})
    eng.state.in_blackout, eng.state.blackout_kind = True, "tier1"
    assert "news_blackout" in eng.gate.account_reasons(eng.state, NOW)        # the window binds this account

    def no_gate(*a: Any, **k: Any) -> None:
        raise AssertionError("an exit called the entry gate")
    for name in ("check", "check_operational", "account_reasons"):           # code review LOW 1: every gate path
        monkeypatch.setattr(RiskGate, name, no_gate)
    eng._retry_closes(opened + pd.Timedelta(seconds=300))                  # the 1m arm's 5-bar hold, host clock
    assert pid not in eng.open and not pb.positions()


def test_replay_of_the_2026_12_09_18_50_utc_entry_before_fomc_is_refused_on_icm_probe(tmp_path) -> None:
    """Regression (the -5.42 R gap stop, entered 10 minutes before FOMC at 19:00 UTC): icm-probe's shipped limits,
    unlimited under ADR 0097, refuse an entry at 18:50 UTC on 2026-12-09 inside the settings' tier-1 window."""
    s = load_settings()
    lim = engine_limits(s, acc_mod.load_accounts(logins=False)["icm-probe"])
    assert lim.demo_unlimited and lim.blackout_entries
    at = pd.Timestamp("2026-12-09 18:50", tz="UTC")
    cal = pd.DataFrame({"ts_utc": [pd.Timestamp("2026-12-09 19:00", tz="UTC")], "tier": [1], "title": ["FOMC"]})
    assert blackout_window(cal, at, s.risk.blackout.before_min, s.risk.blackout.after_min) is not None
    st = _state(in_blackout=True, blackout_kind="tier1")
    assert "news_blackout" in RiskGate(lim).account_reasons(st, at)
    d = RiskGate(lim).check(_arm(tmp_path), st, at)
    assert not d.allowed and "news_blackout" in d.reasons
