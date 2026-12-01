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


def test_an_unreadable_index_counts_as_furthest_behind_never_a_crash(tmp_path, monkeypatch):
    _seed(tmp_path, "icm-demo", "2026-10-15")
    (tk.account_dir(tmp_path, "vantage-demo")).mkdir(parents=True, exist_ok=True)
    (tk.account_dir(tmp_path, "vantage-demo") / tk.INDEX_FILE).write_text("{not json")
    assert _order(tmp_path, monkeypatch, [ACC, VANTAGE]) == ["vantage-demo", "icm-demo"]
