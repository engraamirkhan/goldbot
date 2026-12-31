"""Finding CLOSED-TRADES-ABSENT: an account whose closed-trade record holds nothing is one of two very different things.
"No trade closed yet" (a new account, a fresh install) is legitimate and silent; "the closes are known from another
record" is missing evidence: the limits controller holds and a dq_event says so, never a silent empty list."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.db import Database
from goldbot.engine import bar_close
from goldbot.engine.cost_probe import LEDGER as PROBES
from goldbot.engine.cost_probe import ProbeRecord
from goldbot.engine.exploration import LEDGER as EXPLORATION
from goldbot.engine.exploration import ExplorationRecord
from goldbot.ops.gates_phase import append_closed_trade, closed_trade_file, evaluate_gates, load_closed_trades
from goldbot.ops.health import AccountRef, HealthContext
from goldbot.ops.ledger import REPORTS, LedgerReport, TradeDiff
from goldbot.ops.limits_job import limits_job
from goldbot.risk.adaptive import AdaptiveState, AdaptiveStore
from tests import test_broker_ledger as bl
from tests import test_closed_trades as ct
from tests.test_adaptive_limits_wiring import (
    CALM,
    DAY,
    FLOOR,
    MODELS,
    SLOT,
    S,
    _acc,
    _closed,
    _decide,
    _engine_file,
    _night,
    _save,
    _Sink,
    phase_file,  # noqa: F401  (a fixture)
)

ACC = "icm-demo"
NOW = pd.Timestamp("2026-10-27 23:05", tz="UTC")
ABSENT = "closed_trades_absent"
GOOD, BAD = (1.5, -0.5, 1.0, -0.5), (0.5, -1.0, 0.3, -0.5)


def _explored(d: Path, *, closed: bool = True, account: str = ACC) -> None:
    """One exploration order in aux.db: by design its close never reaches the closed-trade record."""
    rec = ExplorationRecord(client_order_id=f"x-{account}", account_id=account, arm_id="a", family="f", tf="15m",
                            side=1, lots=0.01, signal_utc=NOW, sent_utc=NOW, atr_usd=5.0, stop_usd=5.0,
                            target_usd=5.0, hold_s=3600, position_id=7, fill_price=2000.0,
                            exit_utc=NOW if closed else None)
    with Database.open(d, "aux").write() as conn:
        EXPLORATION.upsert(conn, rec)


def _reconciled(d: Path, records: int | None, *, account: str = ACC, diffs: list[TradeDiff] | None = None) -> None:
    """A broker-ledger report that saw `records` closed-trade records of the account."""
    rep = LedgerReport(account_id=account, ts_utc=NOW, window_from=NOW, currency="GBP", positions_checked=0, matched=0,
                       pending=0, diffs=diffs or [], status="ok", records=records)
    with Database.open(d, "aux").write() as conn:
        REPORTS.upsert(conn, rep)


def _gap(d: Path, account: str = ACC) -> str | None:
    from goldbot.ops.closed_evidence import record_gap
    gap = record_gap(d, load_closed_trades(d)[0], account)
    return gap.state if gap is not None else None


def _absent(sink: _Sink) -> list[str]:
    return [d for c, d in sink.events if c == ABSENT]


# ------------------------------------------------------------------------------------------------ the states
def test_an_account_with_no_close_in_any_record_has_no_close_yet_and_nothing_is_created(tmp_path):
    assert _gap(tmp_path) == "no_close_yet"
    assert list(tmp_path.iterdir()) == []                              # asking never creates aux.db
    _explored(tmp_path, closed=False)                                 # an open trade is no close
    _explored(tmp_path, account="vantage-demo")                       # another account's close is not this one's
    _reconciled(tmp_path, 0)
    assert _gap(tmp_path) == "no_close_yet"


def test_closes_that_only_another_record_holds_are_told_apart_from_no_close(tmp_path):
    _explored(tmp_path)
    assert _gap(tmp_path) == "elsewhere"


def test_a_cost_probe_or_a_broker_close_without_a_record_counts_as_a_close_elsewhere(tmp_path):
    (tmp_path / "probe").mkdir()
    (tmp_path / "broker").mkdir()
    with Database.open(tmp_path / "probe", "aux").write() as conn:
        PROBES.upsert(conn, ProbeRecord(client_order_id="p", account_id=ACC, agent_id="cost_probe:a", version="v",
                                        side=1, lots=0.01, sent_utc=NOW, requested_price=2000.0, exit_utc=NOW))
    _reconciled(tmp_path / "broker", 0, diffs=[TradeDiff(position_id=9, kind="missing", where="closed")])
    assert _gap(tmp_path / "probe") == _gap(tmp_path / "broker") == "elsewhere"


@pytest.mark.parametrize("left", [0, 1])
def test_a_record_that_held_more_trades_at_an_earlier_reconciliation_is_lost(tmp_path, left):
    """`left` 1: the next close starts a new file, which must not hide that the older trades are gone."""
    _reconciled(tmp_path, 3)
    for _ in range(left):
        append_closed_trade(tmp_path, _closed(NOW, 1.0))
    assert _gap(tmp_path) == "lost"


def test_a_report_from_before_the_count_still_shows_that_a_record_existed(tmp_path):
    _reconciled(tmp_path, None, diffs=[TradeDiff(position_id=9, kind="extra", where="closed")])
    assert _gap(tmp_path) == "lost"


def test_a_record_with_all_its_trades_has_no_gap(tmp_path):
    append_closed_trade(tmp_path, _closed(NOW, 1.0))
    _explored(tmp_path)
    _reconciled(tmp_path, 1)
    assert _gap(tmp_path) is None


def test_an_unreadable_aux_db_is_unknown_never_read_as_no_close(tmp_path):
    (tmp_path / "aux.db").write_bytes(b"not a database" * 100)
    assert _gap(tmp_path) == "unknown"


# ------------------------------------------------------------------------------------------------ the limits controller
def test_the_controller_holds_and_raises_one_event_when_the_closes_are_in_another_record(tmp_path, phase_file):  # noqa: F811
    _engine_file(tmp_path)
    _explored(tmp_path)
    _save(tmp_path, FLOOR.model_copy(update={"daily_cap": 0.04, "weekly_cap": 0.08}), DAY - timedelta(days=1))
    sink = _Sink()
    out = _decide(tmp_path, sink=sink, volatility=CALM)
    assert len(_absent(sink)) == 1 and ACC in _absent(sink)[0]
    assert out["problems"] == [f"{ABSENT}:elsewhere"] and out["demo_trades"] == 0
    assert out["limits"] == FLOOR.model_dump()


def test_a_new_account_without_a_close_raises_no_absence_event(tmp_path, phase_file):  # noqa: F811
    _engine_file(tmp_path)
    sink = _Sink()
    out = _decide(tmp_path, sink=sink, volatility=CALM)
    assert out["problems"] == [] and _absent(sink) == []


def test_an_unreadable_record_keeps_its_own_problem_and_raises_no_absence_event(tmp_path, phase_file):  # noqa: F811
    _engine_file(tmp_path)
    _reconciled(tmp_path, 3)
    closed_trade_file(tmp_path, ACC).write_text("torn\n")
    sink = _Sink()
    out = _decide(tmp_path, sink=sink, volatility=CALM)
    assert out["problems"] == ["closed_trades_unreadable"] and _absent(sink) == []


@pytest.mark.parametrize("r, risk", [(GOOD, 0.0025), (BAD, 0.0025)])
def test_the_trades_left_of_a_lost_record_can_cut_a_strategy_but_never_raise_one(tmp_path, phase_file, r, risk):  # noqa: F811
    """v1 was cut to 0.25% and has its 3 qualifying days: a full record would now raise it, a truncated one must not
    (the missing trades may be the losses). Losing trades still cut from the base."""
    def night(d: Path, lost: bool) -> float:
        _night(d, r, CALM)                                            # writes 80 fills and decides DAY
        for i in range(8):                                            # over the 20 since EVIDENCE_START_UTC it needs
            append_closed_trade(d, _closed(pd.Timestamp("2026-10-20 14:00", tz="UTC") + pd.Timedelta(days=i), r[i % 4]))
        if lost:
            _reconciled(d, 500)
        start = risk if r is GOOD else S.risk.risk_per_trade
        AdaptiveStore(d).save(AdaptiveState(account_id=ACC, day=DAY - timedelta(days=1), decided_ns=1,
                                            limits=FLOOR.model_copy(update={"strategy_risk": {"v1": start}}),
                                            risk_up_streak={"v1": 3}), [])
        a = _acc().model_copy(update={"dynamic_limits": True})
        return float(_decide(d, a, volatility=CALM)["limits"]["strategy_risk"]["v1"])
    assert night(tmp_path / "lost", True) == risk
    if r is GOOD:
        assert night(tmp_path / "whole", False) > risk                # the control: the full record does raise it


def test_the_nightly_job_stores_one_absence_event_per_decision(tmp_path, phase_file):  # noqa: F811
    _engine_file(tmp_path)
    _explored(tmp_path)
    stored: list[pd.DataFrame] = []
    ctx: Any = SimpleNamespace(settings=S, accounts=[_acc()], state_dir=tmp_path, models=MODELS, clock=None,
                               store=SimpleNamespace(read=lambda *a, **k: pd.DataFrame(),
                                                     append=lambda table, df, **k: stored.append(df)))
    limits_job(ctx, SLOT)
    assert list(pd.concat(stored)["check"]).count(ABSENT) == 1


def test_a_replay_on_closes_it_cannot_see_says_so_on_every_day(tmp_path, phase_file):  # noqa: F811
    from goldbot.ops.limits_replay import replay
    a = _acc()
    kw: dict[str, Any] = dict(state_dir=tmp_path, models=MODELS, start=DAY, end=DAY)
    assert replay(S, a, [a], **kw)[0].problems == ()
    _explored(tmp_path)
    day = replay(S, a, [a], **kw)[0]
    assert day.problems == (f"{ABSENT}:elsewhere",) and day.limits == FLOOR


# ------------------------------------------------------------------------------------------------ the engine
def _starts(d: Path) -> tuple[Any, list[Any]]:
    eng, _ = ct._engine(d, ct.TREND)
    return eng, [e for e in eng._dq_pending if e.check == ABSENT]


def test_an_engine_start_on_a_lost_record_stores_one_event_and_blocks_nothing(tmp_path):
    _reconciled(tmp_path, 3)
    eng, events = _starts(tmp_path)
    assert len(events) == 1 and events[0].severity == "warning"
    assert not eng._dq_errors() and not eng._dq_blocking()
    stored: list[str] = []
    eng.store = SimpleNamespace(append=lambda table, df, **k: stored.extend(df["check"]) if table == "dq_events" else 0,
                                read=lambda *a, **k: pd.DataFrame())
    for minutes in (15, 30, 45):
        eng.bars_1m = pd.DataFrame({"visible_at": pd.Series([], dtype="datetime64[ns, UTC]")})
        try:
            bar_close.run(eng, ct.T0 + pd.Timedelta(minutes=minutes), ct._tick(minutes, 2000.0))
        except Exception:                                             # noqa: BLE001 - this stub has no bars to decide on
            pass
    assert stored.count(ABSENT) == 1


def test_an_engine_start_without_a_close_or_on_an_exploring_account_raises_no_event(tmp_path):
    (tmp_path / "new").mkdir()
    (tmp_path / "exploring").mkdir()
    _explored(tmp_path / "exploring")                                 # not in the record by design: no standing alarm
    assert _starts(tmp_path / "new")[1] == [] and _starts(tmp_path / "exploring")[1] == []


# ------------------------------------------------------------------------------------------------ the reports
def test_the_broker_ledger_counts_the_records_and_warns_when_they_are_gone(tmp_path):
    bl._baseline(tmp_path)
    bl._record(tmp_path, 7)
    deals = bl._trade(7, 1, 0.1, 2400.0, 2410.0, "2026-10-07 10:00", "2026-10-07 15:00", ticket=100)
    broker = bl.FakeBroker(1000.0 + bl._net(deals), deals)
    rep = bl._run(tmp_path, broker)
    assert rep.status == "ok" and rep.model_dump()["records"] == 1
    closed_trade_file(tmp_path, ACC).unlink()
    later = bl._run(tmp_path, broker, bl.DAY2 + pd.Timedelta(days=5))  # the close itself has left the window
    assert later.diffs == [] and later.status == "warn" and "closed-trade record lost" in later.note


def _reports(d: Path) -> dict[str, str]:
    from goldbot.ops.checks.risk import check_stop_rule
    from goldbot.ops.fill_count import collect
    from goldbot.ops.monthly_report import build_monthly_report
    from goldbot.ops.perf_report import build_performance_report
    from goldbot.telegram.digest import trades_line
    ctx = HealthContext(settings=S, now=NOW, state_dir=d, accounts=[AccountRef(account_id=ACC)],
                        get_secret=lambda k: None)
    stop = check_stop_rule(ctx)
    return {"stop_rule": f"{stop.status}: {stop.reason}",
            "gates": " ".join(evaluate_gates(d, S, NOW).errors),
            "monthly": " ".join(build_monthly_report(d, month="2026-10", now=NOW).errors),
            "perf": " ".join(build_performance_report(d, start="2026-10-20", end="2026-10-27", now=NOW).errors),
            "fill_count": " ".join(collect(d, [ACC])[1]),
            "digest": trades_line(d, NOW - pd.Timedelta(days=1), NOW)[0]}


def test_every_report_names_a_lost_record_instead_of_an_empty_one(tmp_path):
    _reconciled(tmp_path, 3)
    out = _reports(tmp_path)
    assert out["stop_rule"].startswith("warn: ")
    assert {k: "record lost" in v for k, v in out.items()} == dict.fromkeys(out, True)


def test_no_report_calls_a_new_or_an_exploring_account_lost(tmp_path):
    (tmp_path / "new").mkdir()
    (tmp_path / "exploring").mkdir()
    _explored(tmp_path / "exploring")
    for d in ("new", "exploring"):
        out = _reports(tmp_path / d)
        assert out["stop_rule"].startswith("ok: ") and not any("lost" in v for v in out.values())
