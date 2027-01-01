"""Finding CLOSED-TRADES-ABSENT: an account whose closed-trade record holds nothing is one of two very different things.
"No trade closed yet" (a new account, a fresh install) is legitimate and silent; "the closes are known from another
record" is missing evidence: the limits controller holds and a dq_event says so, never a silent empty list."""
from __future__ import annotations

import sqlite3
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.db import Database
from goldbot.engine import bar_close, closed_record
from goldbot.engine.cost_probe import LEDGER as PROBES
from goldbot.engine.cost_probe import ProbeRecord
from goldbot.engine.exploration import LEDGER as EXPLORATION
from goldbot.engine.exploration import ExplorationRecord
from goldbot.ops import limits_job as limits_job_mod
from goldbot.ops.closed_evidence import lost_note, record_gap
from goldbot.ops.gates_phase import append_closed_trade, closed_trade_file, evaluate_gates, load_closed_trades
from goldbot.ops.health import AccountRef, HealthContext
from goldbot.ops.ledger import REPORTS, LedgerReport, TradeDiff
from goldbot.ops.limits_job import limits_job
from goldbot.risk.adaptive import AdaptiveState, AdaptiveStore, TradeEvidence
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
    _ns,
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
    gap = record_gap(d, load_closed_trades(d)[0], account)
    return gap.state if gap is not None else None


def _aux(d: Path) -> None:
    """An aux.db with its schema and no row: what a running install has before its first close."""
    with Database.open(d, "aux").write():
        pass


def _absent(sink: _Sink) -> list[str]:
    return [d for c, d in sink.events if c == ABSENT]


# ------------------------------------------------------------------------------------------------ the states
def test_an_account_with_no_close_in_any_record_has_no_close_yet(tmp_path):
    _aux(tmp_path)
    assert _gap(tmp_path) == "no_close_yet"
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


def test_new_closes_never_make_up_for_the_lost_ones_but_a_restored_file_does(tmp_path):
    """Q2: each report's count is held against the trades that had closed by that report."""
    old = [_closed(NOW - pd.Timedelta(hours=h), 1.0) for h in (2, 1, 0)]   # the last one exactly at the read
    _reconciled(tmp_path, 3)
    for i in range(4):
        append_closed_trade(tmp_path, _closed(NOW + pd.Timedelta(days=1, minutes=i), 1.0))
        assert _gap(tmp_path) == "lost"
    for t in old:
        append_closed_trade(tmp_path, t)
    assert _gap(tmp_path) is None


def test_a_close_recorded_after_the_report_that_missed_it_is_no_loss(tmp_path):
    _reconciled(tmp_path, 1)
    for h in (2, 1):                                                  # one of the two was not written yet at the read
        append_closed_trade(tmp_path, _closed(NOW - pd.Timedelta(hours=h), 1.0))
    assert _gap(tmp_path) is None


def test_a_broker_close_in_no_record_is_a_gap_though_the_record_holds_other_trades(tmp_path):
    """Q4: by position id, so it clears only when that close is recorded somewhere."""
    append_closed_trade(tmp_path, _closed(NOW, 1.0))
    _reconciled(tmp_path, 1, diffs=[TradeDiff(position_id=7, kind="missing", where="closed")])
    assert _gap(tmp_path) == "elsewhere"
    _explored(tmp_path)                                               # position 7, closed: the exploration ledger's
    assert _gap(tmp_path) is None


def test_a_missing_broker_close_recorded_late_is_no_gap(tmp_path):
    late = _closed(NOW, 1.0)
    assert late.position_id is not None
    append_closed_trade(tmp_path, late)
    _reconciled(tmp_path, 0, diffs=[TradeDiff(position_id=late.position_id, kind="missing", where="closed")])
    assert _gap(tmp_path) is None


def test_a_report_from_before_the_count_still_shows_that_a_record_existed(tmp_path):
    _reconciled(tmp_path, None, diffs=[TradeDiff(position_id=9, kind="extra", where="closed")])
    assert _gap(tmp_path) == "lost"


def test_a_record_with_all_its_trades_has_no_gap(tmp_path):
    append_closed_trade(tmp_path, _closed(NOW, 1.0))
    _explored(tmp_path)
    _reconciled(tmp_path, 1)
    assert _gap(tmp_path) is None


def test_without_aux_db_or_its_ledger_table_nothing_can_be_told_and_nothing_is_created(tmp_path):
    """Q3: Run 1's state snapshot had no aux.db, so an absent one must never read as "no trade yet"."""
    assert _gap(tmp_path) == "unknown"
    assert list(tmp_path.iterdir()) == []
    sqlite3.connect(tmp_path / "aux.db").close()
    (tmp_path / "aux.db").touch()
    assert _gap(tmp_path) == "unknown"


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


def test_the_controller_holds_the_floors_when_there_is_no_aux_db_to_ask(tmp_path, phase_file):  # noqa: F811
    _engine_file(tmp_path)
    for f in tmp_path.glob("aux.db*"):
        f.unlink()
    _save(tmp_path, FLOOR.model_copy(update={"daily_cap": 0.04, "weekly_cap": 0.08}), DAY - timedelta(days=1))
    sink = _Sink()
    out = _decide(tmp_path, sink=sink, volatility=CALM)
    assert out["problems"] == [f"{ABSENT}:unknown"] and len(_absent(sink)) == 1
    assert out["limits"] == FLOOR.model_dump()


def test_a_new_account_without_a_close_raises_no_absence_event(tmp_path, phase_file):  # noqa: F811
    _engine_file(tmp_path)
    _aux(tmp_path)
    sink = _Sink()
    out = _decide(tmp_path, sink=sink, volatility=CALM)
    assert out["problems"] == [] and _absent(sink) == []


@pytest.mark.parametrize("torn", [False, True])
def test_a_torn_line_does_not_switch_off_the_cut_of_a_losing_strategy(tmp_path, phase_file, torn):  # noqa: F811
    """N1: the trades that can be read still cut from the base, the floors hold and the unreadable event stays."""
    d, sink = tmp_path / "x", _Sink()
    _night(d, BAD, CALM)
    _reconciled(d, 0)
    if torn:
        with open(closed_trade_file(d, ACC), "a") as fh:
            fh.write('{"torn\n')
    AdaptiveStore(d).save(AdaptiveState(
        account_id=ACC, day=DAY - timedelta(days=1), decided_ns=1, limits=FLOOR.model_copy(update={
            "daily_cap": 0.04, "strategy_risk": {"v1": S.risk.risk_per_trade}})), [])
    out = _decide(d, _acc().model_copy(update={"dynamic_limits": True}), sink=sink, volatility=CALM)
    assert out["limits"]["strategy_risk"] == {"v1": 0.0025}
    assert out["problems"] == (["closed_trades_unreadable"] if torn else [])
    if torn:
        assert out["limits"]["daily_cap"] == FLOOR.daily_cap
        assert any(c == "adaptive_limits_evidence_missing" and "closed_trades_unreadable" in d for c, d in sink.events)


def test_a_torn_line_raises_nothing_on_good_fills(tmp_path, phase_file):  # noqa: F811
    d = tmp_path / "x"
    _night(d, GOOD, CALM)
    for i in range(8):
        append_closed_trade(d, _closed(pd.Timestamp("2026-10-20 14:00", tz="UTC") + pd.Timedelta(days=i), GOOD[i % 4]))
    _reconciled(d, 0)
    with open(closed_trade_file(d, ACC), "a") as fh:
        fh.write('{"torn\n')
    AdaptiveStore(d).save(AdaptiveState(account_id=ACC, day=DAY - timedelta(days=1), decided_ns=1,
                                        limits=FLOOR.model_copy(update={"strategy_risk": {"v1": 0.0025}}),
                                        risk_up_streak={"v1": 3}), [])
    out = _decide(d, _acc().model_copy(update={"dynamic_limits": True}), volatility=CALM)
    assert out["limits"]["strategy_risk"] == {"v1": 0.0025}


@pytest.mark.parametrize("r, risk", [(GOOD, 0.0025), (BAD, 0.0025)])
def test_the_trades_left_of_a_lost_record_can_cut_a_strategy_but_never_raise_one(tmp_path, phase_file, r, risk):  # noqa: F811
    """v1 was cut to 0.25% and has its 3 qualifying days: a full record would now raise it, a truncated one must not
    (the missing trades may be the losses). Losing trades still cut from the base."""
    def night(d: Path, lost: bool) -> float:
        _night(d, r, CALM)                                            # writes 80 fills and decides DAY
        for i in range(8):                                            # over the 20 since EVIDENCE_START_UTC it needs
            append_closed_trade(d, _closed(pd.Timestamp("2026-10-20 14:00", tz="UTC") + pd.Timedelta(days=i), r[i % 4]))
        _reconciled(d, 500 if lost else 0)
        start = risk if r is GOOD else S.risk.risk_per_trade
        AdaptiveStore(d).save(AdaptiveState(account_id=ACC, day=DAY - timedelta(days=1), decided_ns=1,
                                            limits=FLOOR.model_copy(update={"strategy_risk": {"v1": start}}),
                                            risk_up_streak={"v1": 3}), [])
        a = _acc().model_copy(update={"dynamic_limits": True})
        return float(_decide(d, a, volatility=CALM)["limits"]["strategy_risk"]["v1"])
    assert night(tmp_path / "lost", True) == risk
    if r is GOOD:
        assert night(tmp_path / "whole", False) > risk                # the control: the full record does raise it


@pytest.mark.parametrize("lost", [False, True])
def test_winning_shadow_trades_never_hide_losing_real_fills(tmp_path, phase_file, monkeypatch, lost):  # noqa: F811
    """Q1: a real fill stays a real fill on a lost record: its own statistic binds, not the pool's."""
    def at(i: int, hour: int) -> pd.Timestamp:
        return pd.Timestamp("2026-10-20", tz="UTC") + pd.Timedelta(days=i % 7, hours=hour, minutes=i)
    shadow = [TradeEvidence(id=f"shadow:v1:{i}", strategy="v1", source="shadow", exit_ns=_ns(at(i, 10)),
                            net_r=1.5 if i % 5 else 1.0) for i in range(70)]
    monkeypatch.setattr(limits_job_mod, "shadow_evidence", lambda *a, **k: shadow)
    _engine_file(tmp_path)
    for i in range(28):
        append_closed_trade(tmp_path, _closed(at(i, 14), -0.6 if i % 4 else 0.3))
    _reconciled(tmp_path, 500 if lost else 28)
    out = _decide(tmp_path, _acc().model_copy(update={"dynamic_limits": True}), volatility=CALM)
    assert out["limits"]["strategy_risk"] == {"v1": 0.0025}


@pytest.mark.parametrize("n, wins", [(24, 4), (12, 13)])           # -10R through some wins; 12 straight at -1R
@pytest.mark.parametrize("lost", [False, True])
def test_the_minimum_lot_trial_stop_latches_on_a_lost_record_too(tmp_path, phase_file, lost, n, wins):  # noqa: F811
    _engine_file(tmp_path)
    for i in range(n):
        at = pd.Timestamp("2026-10-20 14:00", tz="UTC") + pd.Timedelta(days=i % 7, minutes=i)
        append_closed_trade(tmp_path, _closed(at, 0.1 if (i + 1) % wins == 0 else -1.0, exc=True))
    _reconciled(tmp_path, 500 if lost else n)
    _decide(tmp_path, volatility=CALM)
    st = AdaptiveStore(tmp_path).load(ACC)
    assert st is not None and st.minlot_explore_stopped


def test_absent_evidence_starts_the_three_qualifying_days_again(tmp_path, phase_file):  # noqa: F811
    d = tmp_path / "x"
    _night(d, GOOD, CALM)
    _reconciled(d, 500)
    for day in (DAY - timedelta(days=1), DAY):                         # at the roll, and on a second run of the day
        AdaptiveStore(d).save(AdaptiveState(account_id=ACC, day=day, decided_ns=1, risk_up_streak={"v1": 2},
                                            limits=FLOOR.model_copy(update={"strategy_risk": {"v1": 0.0025}})), [])
        _decide(d, _acc().model_copy(update={"dynamic_limits": True}), volatility=CALM)
        st = AdaptiveStore(d).load(ACC)
        assert st is not None and st.risk_up_streak == {"v1": 0} and st.limits.strategy_risk == {"v1": 0.0025}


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
    two = replay(S, a, [a], **{**kw, "end": DAY + timedelta(days=1)})   # Run 1: a snapshot without aux.db
    assert [d.problems for d in two] == [(f"{ABSENT}:unknown",)] * 2
    _aux(tmp_path)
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


def test_an_engine_start_reports_both_a_torn_line_and_the_lost_trades(tmp_path):
    _reconciled(tmp_path, 3)
    closed_trade_file(tmp_path, ACC).write_text("torn\n")
    eng, events = _starts(tmp_path)
    assert len(events) == 1 and [w.check for w in eng._dq_warnings] == ["closed_trades_unreadable"]


def _read_at_start(d: Path) -> Any:
    eng: Any = SimpleNamespace(cfg=SimpleNamespace(state_dir=str(d), account_id=ACC), _dq_warnings=[], _dq_pending=[])
    assert closed_record.read_at_start(eng) == []
    return eng


def test_an_engine_start_that_cannot_ask_aux_db_warns_once_and_a_fresh_install_is_quiet(tmp_path):
    fresh = _read_at_start(tmp_path)
    assert fresh._dq_warnings == [] and fresh._dq_pending == []
    (tmp_path / "aux.db").write_bytes(b"not a database" * 100)
    eng = _read_at_start(tmp_path)
    assert [(w.check, w.severity) for w in eng._dq_warnings] == [(ABSENT, "warning")] and eng._dq_pending == []


def test_a_locked_aux_db_holds_an_engine_start_for_about_a_second_only(tmp_path):
    _reconciled(tmp_path, 3)
    lock = sqlite3.connect(tmp_path / "aux.db", isolation_level=None)
    try:
        lock.execute("PRAGMA locking_mode=EXCLUSIVE")
        lock.execute("BEGIN EXCLUSIVE")
        t0 = time.monotonic()
        eng = _read_at_start(tmp_path)
        assert time.monotonic() - t0 < 3.0                            # the default wait took 16 s here
        assert "cannot be told" in eng._dq_warnings[0].detail
    finally:
        lock.close()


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


def test_a_second_ledger_run_the_same_day_never_erases_the_count_of_the_first(tmp_path):
    """The day's report is replaced: the evidence that the record held more is carried over, with its own time."""
    bl._baseline(tmp_path)
    for pid in (7, 8):
        bl._record(tmp_path, pid)
    broker = bl.FakeBroker(1000.0, [])
    first = bl._run(tmp_path, broker)
    closed_trade_file(tmp_path, ACC).unlink()
    for hour, pid in ((1, 21), (2, 22), (3, 23)):                     # as many new closes as were lost, and more
        at = first.ts_utc + pd.Timedelta(minutes=5 * hour)
        bl._record(tmp_path, pid, exit_utc=str(at.tz_localize(None)))
        again = bl._run(tmp_path, broker, read_at=at + pd.Timedelta(minutes=1))
        assert (again.records, again.records_utc) == (2, first.ts_utc) and _gap(tmp_path) == "lost"
        assert "closed-trade record lost" in again.note
    for pid in (7, 8):
        bl._record(tmp_path, pid)                                     # restored: the next run counts afresh
    whole = bl._run(tmp_path, broker, read_at=first.ts_utc + pd.Timedelta(minutes=20))
    assert whole.records == 5 and _gap(tmp_path) != "lost"


def test_the_ledger_and_the_reports_name_both_a_torn_line_and_the_lost_trades(tmp_path):
    _reconciled(tmp_path, 3)
    closed_trade_file(tmp_path, ACC).write_text("torn\n")
    rep = bl._run(tmp_path, bl.FakeBroker(1000.0, []), bl.DAY1)
    assert "unreadable line" in rep.note and "record lost" in rep.note
    out = _reports(tmp_path)
    assert {k: ("unreadable" in v, "record lost" in v) for k, v in out.items()} == dict.fromkeys(out, (True, True))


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
    assert out["stop_rule"].startswith("fail: ")                      # GATE-LOST-RECORD: a breach may be what is gone
    assert {k: "record lost" in v for k, v in out.items()} == dict.fromkeys(out, True)


def test_a_malformed_ledger_report_is_named_as_cannot_be_told(tmp_path):
    _reconciled(tmp_path, 3)
    with Database.open(tmp_path, "aux").write() as conn:
        conn.execute("UPDATE ledger_reports SET body = '{\"diffs\": 5}'")
    assert "cannot be told" in str(lost_note(tmp_path, [])) and ACC in str(lost_note(tmp_path, []))
    (tmp_path / "fresh").mkdir()
    assert lost_note(tmp_path / "fresh", []) is None                  # no aux.db yet: silent
    _aux(tmp_path / "fresh")
    assert lost_note(tmp_path / "fresh", []) is None


def test_no_report_calls_a_new_or_an_exploring_account_lost(tmp_path):
    (tmp_path / "new").mkdir()
    (tmp_path / "exploring").mkdir()
    _explored(tmp_path / "exploring")
    for d in ("new", "exploring"):
        out = _reports(tmp_path / d)
        assert out["stop_rule"].startswith("ok: ") and not any("lost" in v for v in out.values())
