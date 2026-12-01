"""tick_record pulls the account furthest behind first (vantage-demo 2026-11-26..12-01: health ticks:vantage-demo WARN,
newest day 11-26 for five days).

The job is bounded (`ticks.job_budget_s`, 600 s in the one winter break slot). It walked `ctx.accounts` in config
order, so after a backlog (the Thanksgiving early closes 11-26/11-27 are pulled again only once the next session has
opened, plus the weekend) icm-demo and icm-probe, listed first, spent ~8 of the 10 minutes on their two days each and
vantage-demo, listed last, got 401 pages: one day written, the next deferred, behind 2. The account whose newest
recorded day is oldest now goes first (an account with no record at all before every other); ties keep config order,
so on a normal night nothing changes."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from goldbot.data import ticks as tk
from goldbot.ops.jobs import tick_record
from tests.test_tick_recorder import ACC, NOW, TZ, _bounds, _job_ctx, synthetic_day

ICM2 = ACC.model_copy(update={"account_id": "icm-probe"})
VANTAGE = ACC.model_copy(update={"account_id": "vantage-demo", "broker": "vantage"})


def _seed(tmp_path: Path, account: str, day: str) -> None:
    s, e = _bounds(day)
    tk.write_day(tmp_path, account, pd.Timestamp(day).date(), synthetic_day(s, e, 10), symbol="XAUUSD",
                 server_tz=TZ, pulled_utc=NOW, instrument=None)


def _order(tmp_path: Path, monkeypatch: Any, accounts: list[Any]) -> list[str]:
    seen: list[str] = []

    def record(broker: Any, state_dir: Any, account: str, *a: Any, **kw: Any) -> dict[str, Any]:
        seen.append(account)
        return {"written": [], "behind": 0}
    monkeypatch.setattr(tk, "record_ticks", record)
    monkeypatch.setattr(tk, "market_quiet", lambda now: True)
    ctx = _job_ctx(tmp_path, lambda acc: object())
    ctx.accounts = accounts
    tick_record(ctx, NOW)
    return seen


def test_the_account_furthest_behind_is_pulled_first(tmp_path, monkeypatch):
    _seed(tmp_path, "icm-demo", "2026-10-15")
    _seed(tmp_path, "icm-probe", "2026-10-15")
    _seed(tmp_path, "vantage-demo", "2026-10-13")
    assert _order(tmp_path, monkeypatch, [ACC, ICM2, VANTAGE]) == ["vantage-demo", "icm-demo", "icm-probe"]


def test_an_account_with_no_record_goes_first_and_ties_keep_config_order(tmp_path, monkeypatch):
    _seed(tmp_path, "icm-demo", "2026-10-15")
    _seed(tmp_path, "vantage-demo", "2026-10-15")
    assert _order(tmp_path, monkeypatch, [ACC, VANTAGE, ICM2]) == ["icm-probe", "icm-demo", "vantage-demo"]


def _run(tmp_path: Path, monkeypatch: Any, vantage_needs_s: float | None, *, quiet: Any = None
         ) -> tuple[dict[str, Any], list[tuple[str, float]], float, list[pd.Timestamp]]:
    """One job run on a fake clock: vantage-demo (furthest behind) needs `vantage_needs_s` of bridge time for its day
    (None: it never finishes one; a deferred pull is discarded, ticks.py), the ICM accounts 30 s each. Returns the
    result, the (account, seconds given) of every call in order, the job budget and the clock at the end."""
    t = [NOW]
    calls: list[tuple[str, float]] = []

    def record(broker: Any, state_dir: Any, account: str, *a: Any, deadline: Any = None, **kw: Any) -> dict[str, Any]:
        given = (deadline - t[0]).total_seconds()
        calls.append((account, given))
        need = (vantage_needs_s if account == "vantage-demo" else 30.0)
        if need is None or need > given:
            t[0] = deadline                               # pages until its deadline; the unfinished day is discarded
            return {"written": [], "deferred": "2026-10-12: run budget spent", "behind": 3}
        t[0] += pd.Timedelta(seconds=need)
        return {"written": ["2026-10-16"], "behind": 0}
    monkeypatch.setattr(tk, "record_ticks", record)
    monkeypatch.setattr(tk, "market_quiet", quiet or (lambda now: True))
    ctx = _job_ctx(tmp_path, lambda acc: object(), now=NOW)
    ctx.clock = lambda: t[0]
    ctx.accounts = [ACC, ICM2, VANTAGE]
    out = tick_record(ctx, NOW)
    return out, calls, ctx.settings.ticks.job_budget_s, t


def test_an_account_that_never_finishes_a_day_cannot_starve_the_others(tmp_path, monkeypatch):
    """Review L1 of 90c6dd47: vantage-demo, furthest behind, spends every second it is given and writes nothing (it
    sorts first again next run). Its first share is a third of the 600 s budget, so icm-demo and icm-probe are still
    pulled in the same run, never 'job budget spent'; only what they leave goes back to vantage-demo (second pass),
    and the run still ends at the job deadline."""
    _seed(tmp_path, "icm-demo", "2026-10-15")
    _seed(tmp_path, "icm-probe", "2026-10-15")
    _seed(tmp_path, "vantage-demo", "2026-10-09")
    out, calls, budget, t = _run(tmp_path, monkeypatch, None)
    assert [a for a, _ in calls] == ["vantage-demo", "icm-demo", "icm-probe", "vantage-demo"]
    assert calls[0][1] == budget / 3
    assert out["icm-demo"]["written"] == ["2026-10-16"] and out["icm-probe"]["written"] == ["2026-10-16"]
    assert calls[2][1] > calls[1][1] - 1                  # icm-demo's unused share rolled on
    assert calls[3][1] == budget - budget / 3 - 60        # the second pass: what is left of the run, no more
    assert t[0] == NOW + pd.Timedelta(seconds=budget) and out["vantage-demo"]["deferred"]


def test_an_account_needing_more_than_its_share_writes_its_day_in_the_same_run(tmp_path, monkeypatch):
    """Review N1 of eaca0513: vantage-demo needs ~300 s for a whole day (about 500 pages at ~0.6 s) but its first share
    is 200 s; a deferred day is discarded, so with no second pass it would never catch up. The others are up to date
    (30 s each): the time they leave goes back to it, and its day is written in this run."""
    _seed(tmp_path, "icm-demo", "2026-10-15")
    _seed(tmp_path, "icm-probe", "2026-10-15")
    _seed(tmp_path, "vantage-demo", "2026-10-09")
    out, calls, budget, t = _run(tmp_path, monkeypatch, 1.5 * 600.0 / 3)   # 1.5x its first share
    assert calls[0][1] == budget / 3 == 200.0
    assert [a for a, _ in calls] == ["vantage-demo", "icm-demo", "icm-probe", "vantage-demo"]
    assert out["vantage-demo"]["written"] == ["2026-10-16"] and "deferred" not in out["vantage-demo"]
    assert out["vantage-demo"]["second_pass"] is True
    assert t[0] <= NOW + pd.Timedelta(seconds=budget)


def test_no_second_pass_once_the_market_is_no_longer_quiet(tmp_path, monkeypatch):
    """The second pass is bounded like the first: the daily break over (market_quiet false), nothing more is paged."""
    _seed(tmp_path, "icm-demo", "2026-10-15")
    _seed(tmp_path, "icm-probe", "2026-10-15")
    _seed(tmp_path, "vantage-demo", "2026-10-09")
    seen: list[pd.Timestamp] = []

    def quiet(now: pd.Timestamp) -> bool:
        seen.append(now)
        return len(seen) == 1                             # quiet at the start only
    out, calls, _, _ = _run(tmp_path, monkeypatch, 300.0, quiet=quiet)
    assert [a for a, _ in calls] == ["vantage-demo", "icm-demo", "icm-probe"]
    assert out["vantage-demo"]["deferred"]


def test_an_unreadable_index_counts_as_furthest_behind_never_a_crash(tmp_path, monkeypatch):
    _seed(tmp_path, "icm-demo", "2026-10-15")
    (tk.account_dir(tmp_path, "vantage-demo")).mkdir(parents=True, exist_ok=True)
    (tk.account_dir(tmp_path, "vantage-demo") / tk.INDEX_FILE).write_text("{not json")
    assert _order(tmp_path, monkeypatch, [ACC, VANTAGE]) == ["vantage-demo", "icm-demo"]
