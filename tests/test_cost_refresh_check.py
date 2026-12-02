"""ADR 0084 point 6 wired (quant MED-2, 2026-12-02): the nightly `cost_refresh_check` runs `cost_of_record.refresh_due`
over the trailing 10 session days against the v3 table in force, and v1's pooled round trip against its
round_trip_ci90[1]; health `costs:refresh_due` names the cells due and only ever WARNs."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.data.store import Store
from goldbot.db.connection import Database
from goldbot.engine.exploration import LEDGER
from goldbot.ops import cost_refresh as CR
from goldbot.ops import health
from goldbot.ops.scheduler import Schedule, Scheduler
from goldbot.research import cost_of_record as C
from tests.test_cost_of_record_v3 import BASE, _bars, _fill, _frame
from tests.test_health import make_ctx

ROOT = Path(__file__).resolve().parents[1]
ATR = {"1m": 1.0, "5m": 2.0, "15m": 4.0}
SLOT = pd.Timestamp("2026-12-02 00:05", tz="UTC")       # Wednesday: Tuesday's day is the last one complete
NOW = SLOT + pd.Timedelta(hours=1)


def _icm(cost_stop: float = 0.10, cost_target: float = 0.08, cost_time: float = 0.2) -> pd.DataFrame:
    return pd.concat([_frame(8, 10, cost_stop, "stop", broker="icm"), _frame(8, 10, cost_target, "target", broker="icm"),
                      _frame(8, 10, cost_time, "time", broker="icm")], ignore_index=True)


def _v3_table() -> dict[str, Any]:
    return C.build_fill_to_bar(_icm(), version="cor-test.1", window_utc=("a", "b"), atr14=ATR)


def _record(tmp: Path, result: Any, *, ok: bool = True) -> None:
    """The scheduler's job record of one cost_refresh_check run (aux.db scheduler_jobs, as the service writes it)."""
    sch = Scheduler(tmp / "scheduler.json", clock=lambda: NOW)

    def fn(slot: pd.Timestamp) -> Any:
        if not ok:
            raise RuntimeError("boom")
        return result
    sch.add(CR.JOB, Schedule(kind="daily", at="00:05"), fn)
    sch.run_job(CR.JOB, SLOT)


def _check(tmp: Path) -> Any:
    return health.check_cost_refresh_due(make_ctx(tmp, now=NOW))


def _result(v3: dict[str, Any], v1: dict[str, Any] | None = None) -> dict[str, Any]:
    v1 = v1 or {"version": "cor-2026-10-31.2", "due": [], "round_trip_usd": {"icm": 0.17},
                "of_record_ci90_hi": {"icm": 0.188}, "n_fills": {"icm": 900}}
    return json.loads(json.dumps({"window": {"from_day": "2026-11-18", "to_day": "2026-12-01", "session_days": 10},
                                  "v3": v3, "v1": v1,
                                  "due": [f"{k} {c}" for k, h in (("v3", v3), ("v1", v1)) for c in h.get("due", [])]}))


# ---------------------------------------------------------------- the window
def test_the_window_is_the_ten_weekday_session_days_before_the_slot():
    first, last, lo, hi = CR.window(SLOT)
    assert (first, last) == ("2026-11-18", "2026-12-01")
    assert lo == pd.Timestamp("2026-11-17 22:00", tz="UTC") and hi == pd.Timestamp("2026-12-01 22:00", tz="UTC")
    # a Saturday 00:05 slot ends on Friday; a Monday one also ends on Friday (the weekend has no session day)
    assert CR.window(pd.Timestamp("2026-12-05 00:05", tz="UTC"))[1] == "2026-12-04"
    assert CR.window(pd.Timestamp("2026-12-07 00:05", tz="UTC"))[1] == "2026-12-04"


# ---------------------------------------------------------------- v3: refresh_due
def test_dearer_trailing_fills_put_icm_all_all_on_the_refresh_list_and_health_warns_naming_it(tmp_path):
    table = _v3_table()
    dear = _icm(cost_time=0.9)                 # time exits cost far more than their charge
    v3 = CR.v3_check(table, dear)
    assert "icm/all/all" in v3["due"] and v3["n_due"]["icm/all/all"] == 240 and v3["n_fills"] == {"icm": 240}
    _record(tmp_path, _result(v3))
    c = _check(tmp_path)
    assert c.name == "costs:refresh_due" and c.status == "warn", c
    assert "icm/all/all" in c.reason and "cor-test.1" in c.reason and ".N+1" in c.reason, c.reason


def test_cheaper_trailing_fills_are_ok(tmp_path):
    table = _v3_table()
    cheap = _icm(cost_stop=0.0, cost_target=0.0, cost_time=0.0)
    v3 = CR.v3_check(table, cheap)
    assert v3["due"] == []
    _record(tmp_path, _result(v3))
    c = _check(tmp_path)
    assert c.status == "ok", c
    assert "2026-11-18" in c.reason and "2026-12-01" in c.reason


def test_a_v1_broker_whose_trailing_round_trip_exceeds_its_ci90_upper_bound_is_due(tmp_path):
    v1 = {"version": "cor-2026-10-31.2", "cells": {"icm": {"all": {"round_trip_ci90": [0.164, 0.188]}},
                                                   "vantage": {"all": {"round_trip_ci90": [0.158, 0.275]}}}}
    trailing = {"cells": {"icm": {"all": {"round_trip_usd": 0.214, "n_fills": 812}},
                          "vantage": {"all": {"round_trip_usd": 0.2, "n_fills": 40}}}}
    got = CR.v1_check(v1, trailing)
    assert got["due"] == ["icm/all"] and got["n_fills"] == {"icm": 812, "vantage": 40}
    assert CR.v1_check(v1, {"cells": {"icm": {"all": {"round_trip_usd": 0.188, "n_fills": 812}}}})["due"] == []
    v3 = CR.v3_check(_v3_table(), _icm())
    _record(tmp_path, _result(v3, {**got, "cells": None}))
    c = _check(tmp_path)
    assert c.status == "warn" and "v1 cor-2026-10-31.2" in c.reason and "icm/all" in c.reason, c.reason


@pytest.mark.parametrize("state", ["no_run", "job_failed", "garbage", "due", "skipped"])
def test_the_line_never_fails(tmp_path, state):
    """WARN-only (no entry depends on it): no run and a failed run are "can't check", a malformed result too."""
    if state == "job_failed":
        _record(tmp_path, None, ok=False)
    elif state == "garbage":
        _record(tmp_path, {"v3": "nonsense", "v1": [1, 2]})
    elif state == "due":
        _record(tmp_path, _result(CR.v3_check(_v3_table(), _icm(cost_time=5.0))))
    elif state == "skipped":
        _record(tmp_path, _result({"version": "cor-test.1", "skipped": "research 1m bars end 2026-10-18 23:59 UTC"}))
    c = _check(tmp_path)
    assert c.status == "warn", c
    if state in ("no_run", "job_failed", "garbage", "skipped"):
        assert "can't check" in c.reason, c.reason


# ---------------------------------------------------------------- the job end to end
def _tree(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def _seed(tmp: Path, sent: pd.Timestamp) -> None:
    db = Database.open(tmp, "aux")
    with db.write() as conn:
        LEDGER.upsert(conn, _fill("k1", sent, exit_px=BASE - 3.05, reason="stop", acct="acct-icm"))


def test_the_job_replays_the_window_and_writes_nothing_under_config(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    sent = pd.Timestamp("2026-11-25 09:00", tz="UTC")                 # London, inside the window
    _seed(state, sent)
    bars = tmp_path / "bars.parquet"
    _bars(sent, 120, {5: (BASE, BASE + 0.5, BASE - 3.4, BASE - 3)}).to_parquet(bars)
    config_before = _tree(ROOT / "config")
    state_before = _tree(state)
    from goldbot.config import load_settings
    from goldbot.ops import jobs
    settings = load_settings()
    settings = settings.model_copy(update={"costs": settings.costs.model_copy(update={"refresh_bars_path": str(bars)})})
    ctx = SimpleNamespace(settings=settings, accounts=[SimpleNamespace(account_id="acct-icm", broker="icm")],
                          state_dir=state, store=Store(tmp_path / "data"))
    out = jobs.cost_refresh_check(ctx, SLOT)  # type: ignore[arg-type]
    assert out["v3"]["n_fills"] == {"icm": 1} and out["v3"]["version"] == "cor-2026-11-15.5", out
    assert out["v1"]["n_fills"] == {"icm": 1} and out["v1"]["version"] == "cor-2026-10-31.2", out
    assert "error" not in out and "errors" not in out           # an expected gap never FAILs the jobs line
    assert _tree(ROOT / "config") == config_before               # nothing written under config/
    # aux.db opened read-only and no state file written (SQLite's WAL side files of a reader are not writes)
    assert {k: v for k, v in _tree(state).items() if not k.endswith(("-wal", "-shm"))} == state_before
    # aggregates only: no order id, account id or price level in the stored result
    text = json.dumps(out)
    assert "acct-icm" not in text and "k1" not in text and str(int(BASE)) not in text


def test_bars_that_end_before_the_windows_last_fill_skip_v3_with_the_reason(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    sent = pd.Timestamp("2026-11-25 09:00", tz="UTC")
    _seed(state, sent)
    bars = tmp_path / "bars.parquet"
    _bars(sent - pd.Timedelta(hours=2), 60).to_parquet(bars)        # end an hour before the fill was sent
    out = CR.run([SimpleNamespace(account_id="acct-icm", broker="icm")], state, Store(tmp_path / "data"), SLOT,
                 bars_path=str(bars))
    assert "research 1m bars end" in out["v3"]["skipped"] and "due" not in out["v3"]
    none = CR.run([SimpleNamespace(account_id="acct-icm", broker="icm")], state, Store(tmp_path / "data"), SLOT,
                  bars_path=None)
    assert "no research 1m bars configured" in none["v3"]["skipped"]
    assert none["v1"]["n_fills"] == {"icm": 1}                     # v1 needs no bars


def test_no_aux_db_skips_both_halves(tmp_path):
    out = CR.run([SimpleNamespace(account_id="a", broker="icm")], tmp_path, Store(tmp_path / "data"), SLOT,
                 bars_path=None)
    assert out["v3"]["skipped"] == out["v1"]["skipped"] == "no aux.db" and out["due"] == []
    assert not (tmp_path / "aux.db").exists()


# ---------------------------------------------------------------- registration
def test_cost_refresh_check_is_a_daily_job_after_nightly_costs_on_the_run_job_allowlist():
    from goldbot.config import load_settings
    from goldbot.ops import jobs, run_job
    assert jobs.JOBS["cost_refresh_check"] is jobs.cost_refresh_check
    s = load_settings().scheduler
    sch, nightly = s.cost_refresh_check, s.nightly_costs
    assert sch.kind == "daily" and sch.weekdays == [1, 2, 3, 4, 5] and nightly.weekdays == [0, 1, 2, 3, 4]
    assert sch.at > "00:00" and sch.at < "01:00" and sch.max_late_hours < 1     # never into the discovery window
    assert "cost_refresh_check" in run_job.ALLOWED and "cost_refresh_check" not in run_job.NO_FORCE
    assert np.isclose(CR.REFRESH_SESSION_DAYS, 10)
