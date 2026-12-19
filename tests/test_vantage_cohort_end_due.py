"""The vantage learning cohort's end rule, counted daily (docs/research/prereg-amendment-2026-12-01-vantage-learning-
cohort.md rule 7; goldbot/ops/checks/vantage_cohort.py): "cohort entries on vantage-demo since `since` (`evidence_class:
learning_cohort`) in the r2 entry cells `london:entry` and `newyork:entry` of `leg_slippage_table`. Older vantage legs
do not count, and no exit leg counts." Counts only: no label or reward is read."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd

from goldbot.ops.checks import vantage_cohort as vc

NOW = pd.Timestamp("2026-12-20 12:00", tz="UTC")
SINCE = "2026-12-02"
LONDON = pd.Timestamp("2026-12-08 09:00", tz="UTC")       # a london session minute
NEWYORK = pd.Timestamp("2026-12-08 15:00", tz="UTC")      # a newyork session minute


def _body(sent: pd.Timestamp, *, evidence: str | None = "learning_cohort", fill: float = 2400.10,
          exit_after: pd.Timedelta | None = pd.Timedelta(minutes=30), pnl: float = -0.2, **kw: Any) -> str:
    r: dict[str, Any] = {"sent_utc": sent.isoformat(), "side": 1, "requested_price": 2400.0, "fill_price": fill,
                         "exit_reason": "stop", "exit_price": 2395.0, "stop_usd": 5.0, "target_usd": 10.0}
    if evidence is not None:
        r["evidence_class"] = evidence
    if exit_after is not None:
        r |= {"exit_utc": (sent + exit_after).isoformat(), "pnl": pnl}
    return json.dumps({**r, **kw})


def _rows(n_london: int, n_newyork: int, *, account: str = "vantage-demo", fill: float = 2400.10,
          day: pd.Timedelta = pd.Timedelta(0)) -> list[tuple[str, str, str]]:
    out = []
    for i in range(n_london):
        out.append((f"{account}-l{i}-{day}", account, _body(LONDON + day + pd.Timedelta(minutes=i), fill=fill)))
    for i in range(n_newyork):
        out.append((f"{account}-n{i}-{day}", account, _body(NEWYORK + day + pd.Timedelta(minutes=i), fill=fill)))
    return out


def _due(rows: list[tuple[str, str, str]], **kw: Any) -> vc.EndDue:
    return vc.end_due(rows, account="vantage-demo", since=SINCE, week_cap=30.0, now=NOW, **kw)


def test_vantage_cohort_end_due_counts_only_cohort_entries_since_since():
    """Counted: vantage-demo's cohort entries sent on or after `since`, in london:entry and newyork:entry. Not counted:
    an older vantage cohort leg, a vantage fill of another evidence class, icm-probe's cohort fills of the same ids, a
    voided fill, an order the broker never held, an asia entry (another cell) and every exit leg."""
    rows = _rows(3, 2)
    rows += [("old", "vantage-demo", _body(pd.Timestamp("2026-12-01 09:00", tz="UTC"))),
             ("plain", "vantage-demo", _body(LONDON, evidence="learning")),
             ("icm", "icm-probe", _body(LONDON)),
             ("void", "vantage-demo", _body(LONDON)),
             ("never-held", "vantage-demo", _body(LONDON, void="rejected")),
             ("asia", "vantage-demo", _body(pd.Timestamp("2026-12-08 02:00", tz="UTC")))]
    got = _due(rows, void={"void"})
    assert got.cells == {"london:entry": 3, "newyork:entry": 2}
    assert got.entries == 6 and got.due == ()                   # the asia entry counts in all, never in a cell
    # the rule's first condition: both cells at 50
    assert _due(_rows(50, 49)).due == ()
    assert _due(_rows(50, 50)).due == (f"both entry cells reached {vc.CELL_ENTRIES}",)


def test_fifty_cohort_entries_at_the_quote_end_the_cohort():
    """Quant C7: 50 cohort entries with 95 % or more filled within $0.005 of the quote (the entry is then charged as
    ICM's). 49 such entries, or a share under 95 %, do not."""
    assert _due(_rows(30, 19, fill=2400.0)).due == ()
    at_quote = _due(_rows(30, 20, fill=2400.0))
    assert at_quote.at_quote_share == 1.0 and any("at the quote" in d for d in at_quote.due)
    mixed = _rows(30, 17, fill=2400.0) + _rows(0, 3, fill=2400.20, day=pd.Timedelta(days=1))
    assert _due(mixed).at_quote_share == 47 / 50 and _due(mixed).due == ()


def test_the_weekly_cap_bound_in_two_consecutive_iso_weeks_ends_the_cohort():
    """ADR 0095 / rule 7: realised cohort losses of at least the GBP 30 cap in two ISO weeks running; two bound weeks
    with a week between do not."""
    def week(monday: str, pnl: float) -> tuple[str, str, str]:
        t = pd.Timestamp(monday, tz="UTC") + pd.Timedelta(hours=10)
        return (f"w-{monday}", "vantage-demo", _body(t, pnl=pnl))
    one = _due([week("2026-12-07", -30.0)])
    assert one.bound_weeks == ("2026-W50",) and one.due == ()
    run = _due([week("2026-12-07", -30.0), week("2026-12-14", -31.0)])
    assert run.bound_weeks == ("2026-W50", "2026-W51") and run.due == ("weekly cap bound in 2 consecutive ISO weeks",)
    gap = vc.end_due([week("2026-12-07", -30.0), week("2026-12-21", -31.0)], account="vantage-demo", since=SINCE,
                     week_cap=30.0, now=pd.Timestamp("2026-12-28", tz="UTC"))
    assert gap.due == ()


def test_the_weekly_cap_counts_a_close_without_pnl_at_its_stop_and_ignores_cost_cell_voids():
    """Quant Q1: the week's P&L is `exploration_cohort.read`'s: a close without a P&L is charged at -(its stop loss,
    else the member's per-trade cap) - its cost; a fill void for the cost cells leaves the entry cells only, never the
    week's money."""
    w50 = pd.Timestamp("2026-12-07 10:00", tz="UTC")
    w51 = pd.Timestamp("2026-12-14 10:00", tz="UTC")
    rows = [("a", "vantage-demo", _body(w50, pnl=-18.0, arm_id="S1A")),
            ("b", "vantage-demo", _body(w50 + pd.Timedelta(hours=1), arm_id="S1A", stop_loss=12.0, cost=0.5)),
            ("c", "vantage-demo", _body(w51, arm_id="RBR15", cost=0.5)),
            ("d", "vantage-demo", _body(w51 + pd.Timedelta(hours=1), pnl=-15.0, arm_id="S1B"))]
    for cid in ("b", "c"):                                   # no P&L recorded on these closes
        r = json.loads(next(b for c, _, b in rows if c == cid))
        r.pop("pnl")
        rows = [(c, a, json.dumps(r) if c == cid else b) for c, a, b in rows]
    got = _due(rows, void={"d"}, caps={"S1A": 6.5, "S1B": 6.5, "RBR15": 15.0})
    # W50: -18 - (12 + 0.5) = -30.5; W51: -(15 + 0.5) (RBR15's cap, no stop recorded) - 15 (void d still counts) = -30.5
    assert got.bound_weeks == ("2026-W50", "2026-W51") and "weekly cap bound" in got.due[-1]
    assert got.entries == 3                                  # the void fill leaves the entry legs only


def _aux(tmp_path: Path, rows: list[tuple[str, str, str]]) -> sqlite3.Connection:
    con = sqlite3.connect(tmp_path / "aux.db")
    con.execute("CREATE TABLE exploration_trades (client_order_id TEXT, account_id TEXT, ts_ns INTEGER, body TEXT)")
    con.executemany("INSERT INTO exploration_trades VALUES (?, ?, 0, ?)", rows)
    return con


def _acc(account: str = "vantage-demo", broker: str = "vantage", until: str = "2027-01-15") -> Any:
    co = SimpleNamespace(since=SINCE, until=until, week_loss_cap_gbp=30.0, arms=())
    return SimpleNamespace(account_id=account, broker=broker, exploration=SimpleNamespace(cohort=co, arms={}))


def test_the_health_line_warns_only_when_an_end_condition_holds_and_is_absent_without_a_vantage_cohort(tmp_path):
    """vantage_cohort_end_due: ok with the counts while the cohort runs, WARN once a condition holds (the research
    director then sets `until`), ok "ended" past `until`; absent with only icm-probe's cohort."""
    con = _aux(tmp_path, _rows(50, 50))
    try:
        warn = vc.judge(con, [_acc()], NOW)
        assert warn is not None and warn.status == "warn" and warn.name == vc.NAME
        assert "london:entry 50/50" in warn.reason and "cohort end due" in warn.reason
        ended = vc.judge(con, [_acc(until="2026-12-19")], NOW)
        assert ended is not None and ended.status == "ok" and "ended" in ended.reason
        assert vc.judge(con, [_acc("icm-probe", "icm")], NOW) is None
    finally:
        con.close()
    (tmp_path / "running").mkdir()
    con = _aux(tmp_path / "running", _rows(4, 1))
    try:
        ok = vc.judge(con, [_acc()], NOW)
        assert ok is not None and ok.status == "ok" and "newyork:entry 1/50" in ok.reason
    finally:
        con.close()


def test_the_health_line_is_absent_since_the_focus_removed_the_shipped_vantage_cohort():
    """Focus 2026-12-19 (ADR 0125): the shipped config names no cohort, so the line reports nothing (no WARN, no FAIL).
    With the config as it was before (tests/pre_focus.py) it reported vantage-demo's (no rows yet: ok, zero counts)."""
    from goldbot.ops.accounts import load_accounts
    from tests.pre_focus import PRE_FOCUS_ACCOUNTS
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE exploration_trades (client_order_id TEXT, account_id TEXT, ts_ns INTEGER, body TEXT)")
    assert vc.judge(con, [a for a in load_accounts(logins=False).values() if a.enabled], NOW) is None
    accs = [a for a in load_accounts(PRE_FOCUS_ACCOUNTS, logins=False).values() if a.enabled]
    got = vc.judge(con, accs, NOW)
    assert got is not None and got.status == "ok" and got.reason.startswith("vantage-demo since 2026-12-02")
