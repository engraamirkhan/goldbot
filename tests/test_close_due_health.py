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
from goldbot.ops import health
from tests.test_close_retry_endurance import KILL, T0, _due, _held, _tick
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
    for rows in ([_row(4.9)], [], None):
        assert _check(tmp_path, rows).status == "ok"


def test_a_close_waiting_for_its_market_to_open_is_ok(tmp_path) -> None:
    assert _check(tmp_path, [_row(0, open_since=None)]).status == "ok"


def test_the_age_is_judged_at_the_state_write_and_a_state_no_engine_writes_says_nothing(tmp_path) -> None:
    assert _check(tmp_path, [_row(7)], age_s=4 * 60).status == "ok"             # 3 minutes due when it was written
    assert _check(tmp_path, [_row(20)], age_s=4 * 60).status == "fail"
    assert _check(tmp_path, [_row(60)], age_s=6 * 60).status == "ok"            # stopped: engine_loop's to report


@pytest.mark.parametrize("bad", ["x", 3, [None], [{"position": 1}], [_row(60, open_since="then")]])
def test_a_row_that_cannot_be_read_never_breaks_the_check_or_hides_another(tmp_path, bad) -> None:
    assert _check(tmp_path, bad).status == "ok"
    if isinstance(bad, list):
        assert _check(tmp_path, [*bad, _row(60)]).status == "fail"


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
    fake: Any = SimpleNamespace(books={**eng.books, "US500": other}, _host_now=eng._host_now)
    assert {(r["position"], r["symbol"]) for r in close_retry.published(fake)["closes_due_since"]} == {
        (a, eng.cfg.symbol), (7, "US500")}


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
