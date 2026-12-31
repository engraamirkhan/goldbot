"""A month without a broker box in the monthly review (docs/finance/ruling-2026-12-31-reclaimed-accounts.md, section 5):
"box gone" excuses a flag only when every condition holds, and no month without broker reads ever reads reconciled."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.db import Database
from goldbot.ops import ledger, monthly_reclaim, reclaim
from goldbot.ops import monthly_review as mr
from goldbot.ops.learning_ledger import LearningClose, LearningCloses
from tests.test_monthly_review import ACC, SETTINGS, UTC, FakeTrials, _deposit, _snap, _trade

ACCS = ["icm-demo", "icm-probe", "vantage-demo"]
MARK = "2026-12-21 11:10"
LAST = "2026-12-20 23:25"
GONE = ("not tied out: broker box gone (recorded 2026-12-21), last balance read 2026-12-20, not verified since")


def _ts(s: str) -> pd.Timestamp:
    return pd.Timestamp(s, tz=UTC)


def _mark(state: Path, account: str = ACC, at: str = MARK) -> None:
    reclaim.mark(state, account, "provider-stopped", now=_ts(at))


def _orders(state: Path, account: str = ACC, **kw: Any) -> None:
    (state / f"orders_{account}.json").write_text(
        json.dumps({"sent": {}, "open": {}, "closing": [], "records_lost": [], **kw}), encoding="utf-8")


def _lost(state: Path, *accounts: str) -> None:
    """Each account read to 20 December, flat; its box recorded as gone on the 21st."""
    for a in accounts or (ACC,):
        _snap(state, a, "2026-11-30 23:25", 1000.0)
        _snap(state, a, LAST, 1000.0)
        _mark(state, a)
        _orders(state, a)


def _review(state: Path, month: str = "2027-01", accounts: list[str] | None = None,
            rebuild_of: mr.MonthlyReview | None = None) -> mr.MonthlyReview:
    now = mr.month_window(month)[1] + pd.Timedelta("6h30min")
    return mr.build_monthly_review(settings=SETTINGS, state_dir=state, month=month, now=now,
                                   account_ids=accounts or [ACC], trials=FakeTrials(0), rebuild_of=rebuild_of)


def _raw_snap(state: Path, ts: str, *, equity: float = 1000.0, margin: float = 0.0, currency: str = "GBP") -> None:
    t = _ts(ts)
    with Database.open(state, "aux").write() as conn:
        ledger.SNAPSHOTS.upsert(conn, ledger.BalanceSnapshot(
            account_id=ACC, ts_utc=t, balance=1000.0, equity=equity, margin=margin, margin_free=1000.0,
            currency=currency, deals_through_utc=t, slot_utc=t, identity="fp-a"))


def _open_row(monkeypatch: pytest.MonkeyPatch, sent: str, account: str = ACC) -> None:
    monkeypatch.setattr(monthly_reclaim, "read_open_rows",
                        lambda _: [monthly_reclaim.OpenRow(account_id=account, sent_utc=_ts(sent))])


# ------------------------------------------------------------------------------------------------ the two months
def test_the_month_of_the_reclaim_stays_unreconciled_and_names_the_record(tmp_path):
    _lost(tmp_path)
    rev = _review(tmp_path, "2026-12")
    t = rev.accounts[0].tie_out
    assert t.status == "unreconciled" and t.box_gone is None and rev.status == "flagged"
    assert t.reasons == ["the balance snapshots do not cover 2026-12-21 to 2026-12-31 (8 trading days); broker box "
                         "recorded as gone on 2026-12-21"]
    assert len(rev.flags) == 1


def test_a_later_month_without_the_box_is_not_tied_out_and_raises_no_flag(tmp_path):
    _lost(tmp_path)
    rev = _review(tmp_path)
    t = rev.accounts[0].tie_out
    assert t.status == "no_data" and t.box_gone is not None and t.reasons == [] and rev.flags == []
    title, issue = mr.format_issue(rev, "review-monthly")
    message = mr.format_message(rev)
    assert title == "Monthly review 2027-01: ok, 0 of 1 accounts tied out"
    assert "ok, 0 of 1 accounts tied out" in issue and "OK, 0 of 1 accounts tied out" in message
    assert GONE in message and "1,000" in message                 # the owner's Telegram adds the last balance
    [row] = [x for x in issue.splitlines() if x.startswith("| icm-demo")]
    assert row == f"| icm-demo | no closed trades | {GONE} |"      # dates only: no amount, no share
    assert "1,000" not in issue and "1000" not in issue
    for text in (row, next(x for x in message.splitlines() if "Balance" in x)):
        assert "reconciled" not in text.lower()


# ------------------------------------------------------------------------------------------------ each condition alone
def _live(state: Path, mp: pytest.MonkeyPatch) -> None:
    mp.setattr(mr, "_account_modes", lambda: {ACC: "live"})


def _no_mode(state: Path, mp: pytest.MonkeyPatch) -> None:
    mp.setattr(mr, "_account_modes", dict)


def _torn_record(state: Path, mp: pytest.MonkeyPatch) -> None:
    (state / reclaim.RECLAIM_FILE).write_bytes(b"not a database, but long enough to be read as a torn one" * 40)


def _unknown_cause(state: Path, mp: pytest.MonkeyPatch) -> None:
    with sqlite3.connect(state / reclaim.RECLAIM_FILE) as con:
        con.execute("UPDATE host_reclaim SET cause = 'something-new'")


def _report(state: Path, mp: pytest.MonkeyPatch) -> None:
    t = _ts("2027-01-05 23:25")
    rep = ledger.LedgerReport(account_id=ACC, ts_utc=t, slot_utc=t, window_from=t - pd.Timedelta("1D"), status="ok",
                              currency="GBP", positions_checked=0, matched=0, pending=0)
    with Database.open(state, "aux").write() as conn:
        ledger.REPORTS.upsert(conn, rep)


def _learning(exit_utc: str, *, unpriced: bool = False) -> Any:
    def go(state: Path, mp: pytest.MonkeyPatch) -> None:
        c = LearningClose(account=ACC, kind="exploration", family="x", opened_utc=_ts("2026-12-20 10:00"),
                          exit_utc=_ts(exit_utc), side="long", pnl=1.0, currency="GBP", net=not unpriced)
        if unpriced:
            mp.setattr(mr, "unpriced_closes", lambda *a, **k: [c])
        else:
            mp.setattr(mr, "closed_learning_trades", lambda *a, **k: LearningCloses(rows=[c], unreadable=[]))
    return go


def _torn_learning(state: Path, mp: pytest.MonkeyPatch) -> None:
    mp.setattr(mr, "closed_learning_trades", lambda *a, **k: LearningCloses(rows=[], unreadable=["exploration"]))


def _credit(state: Path, mp: pytest.MonkeyPatch) -> None:
    d = ledger.BalanceDeal(account_id=ACC, ticket=11, ts_utc=_ts("2026-12-29 08:00"), kind="credit", deal_type=3, amount=5.0)
    with Database.open(state, "aux").write() as conn:
        ledger.DEALS.upsert(conn, d)


def _sent(state: Path, sent: str, **kw: Any) -> None:
    """One exploration row as the engine stores it, sent at `sent`."""
    from goldbot.engine import exploration
    from tests.test_learning_reports import _arm
    _arm(state, "lost", account=ACC)
    db = Database.open(state, "aux")
    with db.write() as conn:
        [row] = [r for r in exploration.LEDGER.select(conn) if r.client_order_id == "lost"]
        exploration.LEDGER.upsert(conn, row.model_copy(update={
            "account_id": ACC, "sent_utc": _ts(sent), "exit_utc": None, "fill_price": None, "position_id": None,
            "resolution": None, **kw}))


@pytest.mark.parametrize("breaks, why", [
    (_live, "not known to be a demo account"),
    (_no_mode, "not known to be a demo account"),
    (_torn_record, "the reclaim record cannot be read"),
    (lambda s, m: reclaim.clear(s, ACC), "no broker box is recorded as gone"),
    (_unknown_cause, "no broker box is recorded as gone"),
    (lambda s, m: _mark(s, at="2027-01-01 00:00:01"), "only after the month began"),
    (lambda s, m: _raw_snap(s, "2027-02-01 05:00"), "a balance was read after"),
    (_report, "a daily ledger report is dated in the month"),
    (lambda s, m: _raw_snap(s, "2026-12-20 23:40", equity=990.0), "a position was open at the last balance read"),
    (lambda s, m: _raw_snap(s, "2026-12-20 23:40", margin=5.0), "a position was open at the last balance read"),
    (lambda s, m: _trade(s, ACC, "2026-12-21 08:00", 3.0, 7), "recorded after the last balance read"),
    (lambda s, m: _deposit(s, ACC, "2026-12-29 08:00", 5.0, 8), "recorded after the last balance read"),
    (_learning("2026-12-21 08:00"), "recorded after the last balance read"),
    (_learning("2026-12-21 08:00", unpriced=True), "recorded after the last balance read"),
    (lambda s, m: (s / f"orders_{ACC}.json").unlink(), "orders file is missing"),
    (lambda s, m: (s / f"orders_{ACC}.json").write_text("{", encoding="utf-8"), "orders file cannot be read"),
    (lambda s, m: (s / f"orders_{ACC}.json").write_text("{}", encoding="utf-8"), "orders file cannot be read"),
    (lambda s, m: _orders(s, open={"5": {}}), "still holds a trade (open)"),
    (lambda s, m: _orders(s, closing=[{}]), "still holds a trade (closing)"),
    (lambda s, m: _orders(s, records_lost=[5]), "still holds a trade (records_lost)"),
    (lambda s, m: _orders(s, sent={"a": {"status": "ambiguous"}}), "never confirmed or refused"),
    (lambda s, m: _orders(s, sent={"a": {"status": "sending"}}), "never confirmed or refused"),
    (lambda s, m: _orders(s, sent={"a": {"status": "unknown"}}), "never confirmed or refused"),
    (_credit, "recorded after the last balance read"),
    (lambda s, m: _sent(s, "2026-12-21 08:46", retcode=-1), "no exit or no answer"),
    (lambda s, m: _sent(s, "2026-12-21 08:46", retcode=10009, position_id=5), "no exit or no answer"),
    (lambda s, m: _open_row(m, "2026-12-21 08:00"), "a trade sent after the last balance read has no exit"),
    (lambda s, m: m.setattr(monthly_reclaim, "read_open_rows", lambda _: None), "cannot all be read"),
    (_torn_learning, "cannot all be read"),
])
def test_one_broken_condition_flags_and_is_named(tmp_path, monkeypatch, breaks, why):
    _lost(tmp_path)
    assert _review(tmp_path).flags == []
    breaks(tmp_path, monkeypatch)
    rev = _review(tmp_path)
    t = rev.accounts[0].tie_out
    assert t.box_gone is None and t.status != "reconciled" and rev.status == "flagged"
    assert any(why in x for x in t.reasons), t.reasons
    assert GONE not in mr.format_message(rev)


def test_a_box_recorded_as_gone_exactly_when_the_month_began_counts(tmp_path):
    _lost(tmp_path)
    _mark(tmp_path, at="2027-01-01 00:00:00")
    assert _review(tmp_path).accounts[0].tie_out.box_gone is not None


def test_an_account_never_read_flags(tmp_path):
    _mark(tmp_path)
    _orders(tmp_path)
    rev = _review(tmp_path)
    assert rev.status == "flagged" and "no balance was ever read" in rev.accounts[0].tie_out.reasons


def test_an_open_row_older_than_a_flat_read_is_a_note_not_a_flag(tmp_path, monkeypatch):
    _lost(tmp_path)
    _open_row(monkeypatch, "2026-11-04 09:00")
    rev = _review(tmp_path)
    t = rev.accounts[0].tie_out
    assert rev.flags == [] and t.box_gone is not None
    assert t.notes == ["1 older trade without a recorded exit; the account was flat at the last balance read"]


def test_open_rows_are_read_from_the_learning_tables(tmp_path):
    from tests.test_monthly_tieout_learning import _exploration_month
    assert monthly_reclaim.read_open_rows(tmp_path) == []
    _exploration_month(tmp_path)
    assert monthly_reclaim.read_open_rows(tmp_path) == []          # every one closed
    with sqlite3.connect(tmp_path / "aux.db") as con:
        con.execute("DROP TABLE exploration_trades")
    assert monthly_reclaim.read_open_rows(tmp_path) is None        # never "none open"


# ------------------------------------------------------------------------------------------------ records and rebuilds
def test_an_unreadable_record_leaves_an_account_that_ties_out_alone(tmp_path):
    _lost(tmp_path, ACC)
    _snap(tmp_path, "icm-probe", "2026-12-31 23:25", 500.0)
    _snap(tmp_path, "icm-probe", "2027-01-29 23:25", 500.0)
    _torn_record(tmp_path, None)                                   # type: ignore[arg-type]
    by = {a.account_id: a.tie_out for a in _review(tmp_path, accounts=[ACC, "icm-probe"]).accounts}
    assert by["icm-probe"].status == "reconciled" and by["icm-probe"].reasons == []
    assert monthly_reclaim.UNREADABLE in by[ACC].reasons


def test_an_old_record_never_excuses_a_second_loss(tmp_path):
    _lost(tmp_path)
    _snap(tmp_path, ACC, "2027-01-04 23:25", 1000.0)               # rebuilt, the record never cleared
    _snap(tmp_path, ACC, "2027-01-29 23:25", 1000.0)
    january = _review(tmp_path)
    assert monthly_reclaim.STILL_STANDING in january.accounts[0].tie_out.notes
    assert monthly_reclaim.STILL_STANDING in mr.format_message(january)
    assert monthly_reclaim.STILL_STANDING not in _review(tmp_path, "2026-11").accounts[0].tie_out.notes
    rev = _review(tmp_path, "2027-02")
    assert rev.accounts[0].tie_out.box_gone is None and rev.status == "flagged"


def _rebuilt(state: Path, balance: float = 1000.0, **kw: Any) -> mr.MonthTieOut:
    _lost(state)
    _snap(state, ACC, "2027-01-29 23:25", balance, **kw)
    return _review(state).accounts[0].tie_out


def test_a_rebuilt_box_ties_from_the_last_read_before_the_loss_and_says_so(tmp_path):
    t = _rebuilt(tmp_path)
    assert t.status == "reconciled" and t.opening == 1000.0
    rev = _review(tmp_path)
    want = "reconciled from 2026-12-20 (no broker reads in between)"
    assert want in mr.format_message(rev) and want in mr.format_issue(rev, "x")[1]
    assert mr.format_issue(rev, "x")[0] == "Monthly review 2027-01: ok"


def test_the_public_issue_gives_an_account_that_is_not_demo_the_status_word_only(tmp_path, monkeypatch):
    assert _rebuilt(tmp_path).gap_from is not None
    _live(tmp_path, monkeypatch)
    [row] = [x for x in mr.format_issue(_review(tmp_path), "x")[1].splitlines() if x.startswith("| icm-demo")]
    assert row == "| icm-demo | not published (not a demo account) | reconciled |"


def test_a_rebuilt_box_that_does_not_tie_flags(tmp_path):
    assert _rebuilt(tmp_path, 1100.0).status == "unreconciled"


@pytest.mark.parametrize("change", [{"identity": "fp-b"}, {"currency": "USD"}])
def test_a_rebuilt_box_with_another_login_or_currency_flags(tmp_path, change):
    assert _rebuilt(tmp_path, **change).status == "unreconciled"


def test_a_baseline_deal_across_the_gap_flags(tmp_path):
    _lost(tmp_path)
    d = ledger.BalanceDeal(account_id=ACC, ticket=9, ts_utc=_ts("2027-01-10 10:00"), kind="deposit", deal_type=2,
                           amount=0.0, baseline=True)
    with Database.open(tmp_path, "aux").write() as conn:
        ledger.DEALS.upsert(conn, d)
    _snap(tmp_path, ACC, "2027-01-29 23:25", 1000.0)
    t = _review(tmp_path).accounts[0].tie_out
    assert t.status == "unreconciled" and any("baseline" in r for r in t.reasons)


def test_a_rebuilt_box_lost_again_in_the_month_flags_the_days(tmp_path):
    _lost(tmp_path)
    _snap(tmp_path, ACC, "2027-01-12 23:25", 1000.0)
    _mark(tmp_path, at="2027-01-14 09:00")
    t = _review(tmp_path).accounts[0].tie_out
    assert t.status == "unreconciled"
    assert t.reasons == ["the balance snapshots do not cover 2027-01-13 to 2027-01-29 (13 trading days); broker box "
                         "recorded as gone on 2027-01-14"]


@pytest.mark.parametrize("change", ["cleared", "read"])
def test_an_operators_rebuild_judges_the_record_as_it_stands_that_day(tmp_path, change):
    _lost(tmp_path)
    first = _review(tmp_path)
    assert first.flags == []
    if change == "cleared":
        reclaim.clear(tmp_path, ACC)
    else:
        _snap(tmp_path, ACC, "2027-02-10 23:25", 1000.0)
    again = _review(tmp_path, rebuild_of=first)
    assert again.accounts[0].tie_out.box_gone is None and again.status == "flagged"


@pytest.mark.parametrize("kw", [{"retcode": 10016}, {"retcode": -1, "resolution": "unfilled"}])
def test_a_send_that_was_refused_or_never_filled_is_no_open_trade(tmp_path, kw):
    _lost(tmp_path)
    _sent(tmp_path, "2026-12-21 08:46", **kw)
    assert monthly_reclaim.read_open_rows(tmp_path) == [] and _review(tmp_path).flags == []


# ------------------------------------------------------------------------------------------------ the reminder
@pytest.mark.parametrize("month, flags", [
    ("2027-01", []), ("2027-02", []),
    ("2027-03", ["last balance not verified since 2026-12-20: icm-demo, icm-probe, vantage-demo; rebuild, verify or "
                 "retire them"])])
def test_the_quarter_end_raises_one_flag_for_every_account_without_a_box(tmp_path, month, flags):
    _lost(tmp_path, *ACCS)
    rev = _review(tmp_path, month, ACCS)
    assert rev.flags == flags
    word = "FLAGGED" if flags else "ok"
    assert mr.format_issue(rev, "x")[0] == f"Monthly review {month}: {word}, 0 of 3 accounts tied out"


def test_the_quarter_end_without_a_lost_box_raises_no_reminder(tmp_path):
    _snap(tmp_path, ACC, "2027-02-28 23:25", 1000.0)
    _snap(tmp_path, ACC, "2027-03-31 23:25", 1000.0)
    assert _review(tmp_path, "2027-03").flags == []


def test_a_new_fault_still_flags_beside_accounts_without_a_box(tmp_path):
    _lost(tmp_path, *ACCS)
    reclaim.clear(tmp_path, "icm-probe")
    rev = _review(tmp_path, accounts=ACCS)
    assert rev.status == "flagged" and len(rev.flags) == 1 and rev.flags[0].startswith("icm-probe: balance no data")


def test_a_row_stored_before_the_field_loads_and_its_rebuild_finds_nothing_new(tmp_path):
    _snap(tmp_path, ACC, "2026-10-31 23:25", 1000.0)
    _snap(tmp_path, ACC, "2026-11-30 23:25", 1000.0)
    first = _review(tmp_path, "2026-11")
    body = json.loads(first.model_dump_json())
    for a in body["accounts"]:
        del a["tie_out"]["box_gone"], a["tie_out"]["gap_from"]
    old = mr.MonthlyReview.model_validate(body)
    assert old.accounts[0].tie_out == first.accounts[0].tie_out
    assert _review(tmp_path, "2026-11", rebuild_of=old).accounts[0].tie_out == old.accounts[0].tie_out
