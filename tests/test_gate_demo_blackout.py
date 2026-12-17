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


# ------------------------------------------------------------------------------------- F1: shock inside a tier-1 window
# Trading-safety review of ADR 0123, F1: with `blackout_entries` on, the engine stopped reading the news shock while a
# USD tier-1 window was in force, so a non-USD book (DE40 here: EUR only) lost its `news_shock` refusal on a capped
# account and its unlimited-epoch fill its `unlimited_market_state` exclusion. The shock is read whenever
# `shock_blackout_min` > 0 and kept apart (`_shock_event`); the primary book still reads the stricter tier-1 kind.
F1_AT = pd.Timestamp("2026-12-09 18:50", tz="UTC")      # a Wednesday, 10 minutes before FOMC
F1_SHOCK = {"title": "tariff headline", "received_utc": "2026-12-09T18:45:00+00:00", "kind": "news_shock"}


def _f1_engine(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, *, unlimited: bool, shock: bool = True,
               tier1: bool = True) -> Any:
    from types import SimpleNamespace

    from goldbot.engine import blackout, books
    from tests.test_mi_safety_review_310 import MultiPaper, _spec
    from tests.test_mi_safety_review_310 import _engine as _mi_engine
    eng = _mi_engine(tmp_path, MultiPaper(equity=10_000), (_spec("DE40", 7),), news_blackout=True)
    eng.gate.limits = eng.gate.limits.model_copy(update={"demo_unlimited": unlimited, "probe_only": True,
                                                         "blackout_entries": True})
    cal = pd.DataFrame({"ts_utc": [pd.Timestamp("2026-12-09 19:00", tz="UTC"),
                                   pd.Timestamp("2026-12-09 10:00", tz="UTC")],
                        "tier": [1 if tier1 else 3, 3], "title": ["FOMC", "German ZEW"],
                        "country": ["USD", "EUR"], "impact": ["high" if tier1 else "low", "low"]})
    eng.store = SimpleNamespace(read=lambda *a, **k: cal)  # type: ignore[assignment]
    monkeypatch.setattr(blackout, "engine_shock", lambda cache, *a, **k: (cache, dict(F1_SHOCK) if shock else None))
    for name in ("refresh_terms", "account_exposure"):            # the book's terms and exposure: not this rule
        monkeypatch.setattr(books, name, lambda *a, **k: None)
    monkeypatch.setattr(books, "problem", lambda *a, **k: None)
    return eng


def _f1_refresh(eng: Any, book: str | None) -> Any:
    """The blackout part of `_refresh_account` on `book` (None: gold, the primary), then the multi-book step."""
    from goldbot.engine import books
    from goldbot.execution.broker import Tick
    tick = Tick(ts_utc=F1_AT, bid=100.0, ask=100.5)
    with books.using(eng, eng.books[book] if book else eng.primary):
        ev = eng._blackout(F1_AT)
        eng.state.in_blackout, eng.state.blackout_kind = ev is not None, (ev.get("kind") or "tier1") if ev else None
        books.after_refresh(eng, tick, F1_AT)
        return eng.state.model_copy()


def test_f1_the_primary_book_is_refused_as_tier1_on_an_unlimited_account_when_a_shock_shares_the_window(
        tmp_path, monkeypatch) -> None:
    eng = _f1_engine(tmp_path, monkeypatch, unlimited=True)
    st = _f1_refresh(eng, None)
    assert st.in_blackout and st.blackout_kind == "tier1"
    assert "news_blackout" in eng.gate.account_reasons(st, F1_AT)


def test_f1_a_non_usd_book_keeps_its_news_shock_refusal_inside_a_usd_tier1_window_on_a_capped_account(
        tmp_path, monkeypatch) -> None:
    eng = _f1_engine(tmp_path, monkeypatch, unlimited=False)
    _f1_refresh(eng, None)
    st = _f1_refresh(eng, "DE40")
    assert st.in_blackout and st.blackout_kind == "news_shock"
    assert "news_blackout" in eng.gate.account_reasons(st, F1_AT)


def test_f1_an_unlimited_epoch_fill_on_a_non_usd_book_in_a_shock_inside_a_tier1_window_is_excluded(
        tmp_path, monkeypatch) -> None:
    from goldbot.engine import books, cost_probe
    from goldbot.research.evidence_exclusions import unlimited_market_state
    eng = _f1_engine(tmp_path, monkeypatch, unlimited=True)
    _f1_refresh(eng, None)
    _f1_refresh(eng, "DE40")
    with books.using(eng, eng.books["DE40"]):
        tags = cost_probe.evidence_tags(eng)
    assert tags["limits_epoch"] == "unlimited" and tags["blackout_kind"] == "news_shock"
    assert unlimited_market_state(tags)


@pytest.mark.parametrize("entries", [True, False])
def test_f1_without_a_tier1_window_the_shock_is_the_event_on_every_book_as_before(tmp_path, monkeypatch,
                                                                                   entries: bool) -> None:
    eng = _f1_engine(tmp_path, monkeypatch, unlimited=False, tier1=False)
    eng.gate.limits = eng.gate.limits.model_copy(update={"blackout_entries": entries})
    for book in (None, "DE40"):
        st = _f1_refresh(eng, book)
        assert st.in_blackout and st.blackout_kind == "news_shock"
    assert eng.primary._blackout_event == F1_SHOCK


def test_f1_with_no_window_and_no_shock_no_book_is_in_a_blackout(tmp_path, monkeypatch) -> None:
    eng = _f1_engine(tmp_path, monkeypatch, unlimited=False, tier1=False, shock=False)
    for book in (None, "DE40"):
        st = _f1_refresh(eng, book)
        assert not st.in_blackout and st.blackout_kind is None


def test_f1_with_blackout_entries_off_the_shock_still_replaces_the_tier1_event(tmp_path, monkeypatch) -> None:
    """The lifted account (ADR 0072 M2) keeps its rule: inside the tier-1 window the shock is the event."""
    eng = _f1_engine(tmp_path, monkeypatch, unlimited=False)
    eng.gate.limits = eng.gate.limits.model_copy(update={"blackout_entries": False})
    st = _f1_refresh(eng, None)
    assert st.in_blackout and st.blackout_kind == "news_shock"
