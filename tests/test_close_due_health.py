"""Trading-safety H-1 follow-up (2026-12-24): for as long as a decided close is not filled, a position the engine wants
out of stays open. `engine:<account>` FAILs when one has been due for more than five minutes of open market, whichever
book it belongs to; a closed market does not count, and a state file no engine is writing says nothing about now."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import close_retry
from goldbot.execution.broker import Tick
from goldbot.ops import health
from goldbot.ops.alert_log import REASON_WITHHELD, short_reason
from goldbot.ops.checks.engine import CLOSE_DUE_FAIL_S
from tests.test_close_retry_endurance import KILL, T0, _due, _held, _refuse, _tick
from tests.test_health import NOW, engine, make_ctx


def _row(minutes: float, **kw: Any) -> dict[str, Any]:
    return {"position": 111, "symbol": "XAUUSD", "action": KILL,
            "open_since": (NOW - pd.Timedelta(minutes=minutes)).isoformat(), **kw}


def _check(tmp_path: Path, rows: Any, age_s: float = 0, **kw: Any) -> health.Check:
    engine(tmp_path, age_s, closes_due_since=rows, **kw)
    return health.check_engine(make_ctx(tmp_path), "icm-demo")


def test_a_close_due_for_over_five_minutes_of_open_market_fails_and_names_it(tmp_path) -> None:
    c = _check(tmp_path, [_row(12), _row(1, position=222), _row(6, position=333, symbol="US500", action="time_exit")])
    assert c.name == "engine:icm-demo" and c.status == "fail"
    assert "2 decided close(s) not filled" in c.reason and "12 min" in c.reason
    assert f"111 XAUUSD {KILL}" in c.reason and "333 US500 time_exit" in c.reason and "222" not in c.reason


def test_a_close_due_for_less_than_five_minutes_or_none_due_is_ok(tmp_path) -> None:
    for rows in ([_row(4.9)], []):
        assert _check(tmp_path, rows).status == "ok"


def test_a_close_waiting_for_its_market_to_open_is_ok(tmp_path) -> None:
    assert _check(tmp_path, [_row(0, open_since=None)]).status == "ok"


def test_the_age_is_judged_at_the_state_write_and_a_state_no_engine_writes_says_nothing(tmp_path) -> None:
    assert _check(tmp_path, [_row(7)], age_s=4 * 60).status == "ok"             # 3 minutes due when it was written
    assert _check(tmp_path, [_row(20)], age_s=4 * 60).status == "fail"
    assert _check(tmp_path, [_row(60)], age_s=6 * 60).status == "ok"            # stopped: engine_loop's to report


@pytest.mark.parametrize("bad", ["x", 3, [None], [{"position": 1}], [_row(60, open_since="then")]])
def test_a_row_that_cannot_be_read_warns_and_never_breaks_the_check_or_hides_another(tmp_path, bad) -> None:
    c = _check(tmp_path, bad)
    assert c.status == "warn" and "cannot be read" in c.reason
    if isinstance(bad, list):
        assert _check(tmp_path, [*bad, _row(60)]).status == "fail"


# STUCK-CLOSE-ALERT-TEXT (reviews of b5cdf36e, 2026-12-24): the alert keeps its reason, is not sent for a holiday or for
# another symbol's closed market, and says what to do
def test_the_alert_log_keeps_the_reason_of_a_stuck_close_with_a_full_length_ticket(tmp_path) -> None:
    ticket = 1234567890
    c = _check(tmp_path, [_row(12, position=ticket)], open_without_model=[ticket])
    kept = short_reason(c.reason)
    assert c.status == "fail" and kept != REASON_WITHHELD and str(ticket) not in c.reason
    assert f"...7890 XAUUSD {KILL}" in c.reason
    lost = _check(tmp_path, [_row(12, position=ticket)], closed_records_lost=[ticket])
    assert short_reason(lost.reason) != REASON_WITHHELD and "...7890" in lost.reason


def test_a_stuck_close_names_the_position_and_the_step_to_take(tmp_path) -> None:
    c = _check(tmp_path, [_row(12)])
    assert "close them by hand in the terminal" in c.reason and "RUNBOOK, closes not filled" in c.reason


def test_a_position_already_gone_at_the_broker_warns_and_is_never_told_to_be_closed_by_hand(tmp_path) -> None:
    c = _check(tmp_path, [_row(12, gone=True)])
    assert c.status == "warn" and "by hand" not in c.reason
    assert "already gone at the broker" in c.reason and "nothing to close" in c.reason
    both = _check(tmp_path, [_row(12, gone=True), _row(8, position=222)])
    assert both.status == "fail" and "1 decided close(s) not filled for up to 8 min" in both.reason
    assert f"222 XAUUSD {KILL}): " in both.reason and "1 decided close(s) of a position already gone" in both.reason


def test_a_failed_publish_never_reads_as_nothing_stuck(tmp_path) -> None:
    c = _check(tmp_path, None)
    assert c.status == "warn" and "cannot be read" in c.reason
    assert _check(tmp_path, None, closes_due=[111]).status == "fail"            # a close is due, for how long is unknown
    assert _check(tmp_path, None, books={"US500": {"closes_due": [7]}}).status == "fail"
    assert _check(tmp_path, None, age_s=6 * 60).status == "ok"                  # no engine writes it: engine_loop's
    engine(tmp_path, 0)                                                         # nothing due: the key is not there
    assert health.check_engine(make_ctx(tmp_path), "icm-demo").status == "ok"


# ------------------------------------------------------------------------------------------- what the engine publishes
def _since(eng: Any) -> list[tuple[int, str | None]]:
    return [(r["position"], r["open_since"]) for r in close_retry.published(eng).get("closes_due_since", [])]


def test_the_engine_publishes_since_when_each_close_is_due_with_its_market_open(tmp_path) -> None:
    eng, _, (a, b) = _held(tmp_path)
    assert close_retry.published(eng) == {}                                 # an idle engine's state file is unchanged
    _due(eng, a)
    later = T0 + pd.Timedelta(minutes=6)
    assert _since(eng) == [(a, T0.isoformat())]
    eng._last_tick = _tick(later)
    _due(eng, b, "time_exit")
    assert _since(eng) == [(a, T0.isoformat()), (b, later.isoformat())]
    del eng._close_due[a]                                                   # filled; a later close starts anew
    assert _since(eng) == [(b, later.isoformat())]
    _due(eng, a)
    assert dict(_since(eng))[a] == later.isoformat()
    [row] = [r for r in close_retry.published(eng)["closes_due_since"] if r["position"] == b]
    assert row["symbol"] == eng.cfg.symbol and row["action"] == "time_exit"


def test_minutes_with_the_market_closed_do_not_count_and_the_count_starts_at_the_reopening(tmp_path) -> None:
    eng, _, (a, _) = _held(tmp_path)
    _due(eng, a)
    assert _since(eng)[0][1] == T0.isoformat()
    saturday, monday = pd.Timestamp("2025-03-08 12:00", tz="UTC"), pd.Timestamp("2025-03-10 10:00", tz="UTC")
    eng._last_tick = _tick(saturday)
    assert _since(eng) == [(a, None)]
    eng._last_tick = _tick(monday)
    assert _since(eng) == [(a, monday.isoformat())]


def test_a_close_due_in_a_book_that_is_not_the_active_one_is_published(tmp_path) -> None:
    eng, _, (a, _) = _held(tmp_path)
    _due(eng, a)
    other = SimpleNamespace(_close_due={7: ("time_exit", {"symbol": "US500"}, None)}, sessions=eng.sessions,
                            cfg=eng.cfg.model_copy(update={"symbol": "US500"}))
    fake: Any = SimpleNamespace(books={**eng.books, "US500": other}, _host_now=eng._host_now,
                                terminal=eng.terminal)
    assert {(r["position"], r["symbol"]) for r in close_retry.published(fake)["closes_due_since"]} == {
        (a, eng.cfg.symbol), (7, "US500")}


@pytest.mark.parametrize(("at", "shut"), [
    ("2025-04-18 14:00", True),             # Good Friday: gold does not trade, the static table says open
    ("2025-09-01 17:30", True),             # Labor Day after the early halt
    ("2025-09-01 14:00", False)])           # ... and before it
def test_an_exchange_holiday_or_an_early_close_is_not_open_market(tmp_path, at, shut) -> None:
    eng, _, (a, _) = _held(tmp_path)
    _due(eng, a)
    now = pd.Timestamp(at, tz="UTC")
    eng._last_tick = _tick(now)
    assert eng.sessions.entry_block(now) is None
    assert _since(eng) == [(a, None if shut else now.isoformat())]


def test_a_market_the_broker_calls_closed_with_no_quote_since_is_not_open_market(tmp_path) -> None:
    """The broker's own early close, on no calendar here: it answers market closed and stops quoting."""
    eng, pb, (a, b) = _held(tmp_path)
    _refuse(pb, {a}, 10018)
    now = [T0]
    eng.cfg.live_clock, eng.clock = True, lambda: now[0]
    eng._try_close(a, KILL, T0)
    _due(eng, b)
    now[0] = T0 + pd.Timedelta(minutes=4)
    assert dict(_since(eng)) == {a: None, b: now[0].isoformat()}            # b was never answered: it counts
    eng._last_tick = _tick(now[0])                                          # it quotes again
    assert dict(_since(eng))[a] == now[0].isoformat()


@pytest.mark.parametrize(("symbol", "at", "open_"), [
    ("US500", "2025-03-05 21:30", False),   # Wednesday 23:30 server: gold trades, the US index has closed
    ("EURUSD", "2025-03-04 22:30", True),   # Wednesday 00:30 server: gold's daily break, currencies trade
    ("EURUSD", "2025-09-01 17:30", True),   # a CME holiday closes gold, not currencies
    ("NOTLISTED", "2025-03-08 12:00", True)])       # unknown to the registry: counts as open
def test_another_symbols_close_is_judged_on_that_symbols_own_hours(tmp_path, symbol, at, open_) -> None:
    eng, _, (a, _) = _held(tmp_path)
    eng._close_due[a] = (KILL, {"symbol": symbol}, None)
    now = pd.Timestamp(at, tz="UTC")
    eng._last_tick = _tick(now)
    [row] = close_retry.published(eng)["closes_due_since"]
    assert row["symbol"] == symbol and (row["open_since"] is not None) == open_


def test_another_books_symbol_is_judged_on_the_hours_that_book_holds(tmp_path) -> None:
    eng, _, (a, _) = _held(tmp_path)
    eng._close_due[a] = (KILL, {"symbol": "US500"}, None)
    shut = SimpleNamespace(entry_block=lambda now: "market closed")
    book = SimpleNamespace(_close_due={}, sessions=shut, cfg=eng.cfg.model_copy(update={"symbol": "US500"}),
                           _last_tick=Tick(ts_utc=T0, bid=1.0, ask=1.1))
    eng.books["US500"] = book                                               # type: ignore[assignment]
    assert _since(eng) == [(a, None)]


def test_the_engine_publishes_a_position_it_no_longer_finds_at_the_broker_as_gone(tmp_path) -> None:
    eng, pb, (a, b) = _held(tmp_path)
    pos = pb._positions.pop(a)
    _due(eng, a)
    _due(eng, b)
    _refuse(pb, {a, b})
    eng._retry_closes(T0)
    rows = {r["position"]: r["gone"] for r in close_retry.published(eng)["closes_due_since"]}
    assert rows == {a: True, b: False}
    pb._positions[a] = pos                                                  # listed again: open, and closed as before
    eng._retry_closes(T0 + pd.Timedelta(seconds=30))
    assert {r["gone"] for r in close_retry.published(eng)["closes_due_since"]} == {False}


def test_a_position_the_broker_refuses_to_close_is_no_longer_called_gone(tmp_path) -> None:
    """A false empty read, then the terminal on another account: the closes go by ticket and no book says it is open."""
    eng, pb, (a, _) = _held(tmp_path)
    pos = pb._positions.pop(a)
    _due(eng, a)
    eng._retry_closes(T0)
    assert close_retry.published(eng)["closes_due_since"][0]["gone"]
    pb._positions[a] = pos
    eng.terminal.mismatch = "another account"
    assert not close_retry.published(eng)["closes_due_since"][0]["gone"]    # nothing can be read: not known to be gone
    eng.terminal.mismatch = None
    for code in (10013, 10018):
        eng._gone_looks[a] = 1
        _refuse(pb, {a}, code)
        eng._try_close(a, KILL, T0)
        assert not close_retry.published(eng)["closes_due_since"][0]["gone"]


def _foreign_due(tmp_path: Path, symbol: str, code: int) -> tuple[Any, list[pd.Timestamp], int]:
    eng, pb, (a, _) = _held(tmp_path)
    now = [T0]
    eng.cfg.live_clock, eng.clock = True, lambda: now[0]
    pb.set_quote(symbol, Tick(ts_utc=T0, bid=1.0, ask=1.1))
    _refuse(pb, {a}, code)
    eng._try_close(a, KILL, T0, symbol=symbol)
    return eng, now, a


@pytest.mark.parametrize(("symbol", "code", "after"), [
    ("EURUSD", 10017, 1),                   # trading disabled is no closed market
    ("NOTLISTED", 10017, 1),
    ("EURUSD", 10018, 6 * 60 + 10),         # an early close lasts hours, not for ever
    ("NOTLISTED", 10018, 6 * 60 + 10)])
def test_a_refused_close_with_a_frozen_quote_still_reaches_the_fail(tmp_path, symbol, code, after) -> None:
    eng, now, a = _foreign_due(tmp_path, symbol, code)
    first = None
    for m in range(after + 7):
        now[0] = T0 + pd.Timedelta(minutes=m)
        close_retry.ask_quotes(eng)
        [(_, since)] = _since(eng)
        first = since
    assert first is not None and (now[0] - pd.Timestamp(first)).total_seconds() > CLOSE_DUE_FAIL_S


def test_a_short_silence_of_the_quotes_does_not_restart_the_five_minutes(tmp_path) -> None:
    eng, pb, (a, _) = _held(tmp_path)
    now = [T0]
    eng.cfg.live_clock, eng.clock = True, lambda: now[0]
    _refuse(pb, {a}, 10018)
    eng._try_close(a, KILL, T0)
    for s in range(0, 400, 10):
        now[0] = T0 + pd.Timedelta(seconds=s)
        if s % 90 == 0:
            eng._last_tick = _tick(now[0])
        assert _since(eng) == [(a, T0.isoformat())]


def test_the_stop_coverage_alert_names_no_full_ticket(tmp_path) -> None:
    c = health.check_stop_coverage(_state(tmp_path, open_risk_positions=[
        {"position_id": 1234567890, "sl": None}, {"position_id": 1234567891, "sl": None}], open_positions=2,
        foreign_positions=[1234567891]), "icm-demo")
    assert c is not None and c.status == "fail" and short_reason(c.reason) != REASON_WITHHELD
    assert "own ...7890" in c.reason and "...7891" in c.reason and "12345" not in c.reason


def _state(tmp_path: Path, **kw: Any) -> Any:
    engine(tmp_path, 0, **kw)
    return make_ctx(tmp_path)


def test_a_session_table_that_cannot_say_counts_as_open_and_publishing_never_raises(tmp_path, monkeypatch) -> None:
    eng, _, (a, _) = _held(tmp_path)
    _due(eng, a)
    eng.sessions = None                                                     # type: ignore[assignment]
    assert _since(eng) == [(a, T0.isoformat())]
    monkeypatch.setattr(eng, "_host_now", lambda: 1 / 0)
    assert close_retry.published(eng) == {"closes_due_since": None}


def test_the_state_file_carries_it(tmp_path) -> None:
    import json
    eng, _, (a, _) = _held(tmp_path)
    _due(eng, a)
    eng._refresh_account(_tick(T0))
    eng._write_state()
    state = json.loads((tmp_path / "engine_icm-demo.json").read_text())
    assert [r["position"] for r in state["closes_due_since"]] == [a]
