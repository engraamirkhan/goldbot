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
import yaml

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
DEC02 = {"v3": ROOT / "config" / "cost_of_record_cor-2026-11-15.6.yaml",      # the newest tables of 2026-12-02
         "v1": ROOT / "config" / "cost_of_record_cor-2026-12-02.1.yaml"}
ATR = {"1m": 1.0, "5m": 2.0, "15m": 4.0}
SLOT = pd.Timestamp("2026-12-02 00:05", tz="UTC")       # Wednesday: Tuesday's day is the last one complete
NOW = SLOT + pd.Timedelta(hours=1)
LEGACY = {"v3": ROOT / "config" / "cost_of_record_v3.yaml", "v1": ROOT / "config" / "cost_of_record.yaml"}


@pytest.fixture(autouse=True)
def _legacy_tables(request, monkeypatch):
    """The mechanics below were written against cor-2026-11-15.5 and cor-2026-10-31.2 (windows ending 11-06 and
    10-30, so a 2026-12-02 slot judges a later window); the default `in_force` (the newest versions) has its own tests
    (named `*in_force*`)."""
    if "in_force" not in request.node.name:
        monkeypatch.setattr(CR, "in_force", lambda config_dir=None: dict(LEGACY))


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
    sch.run_job(CR.JOB, SLOT, force_rerun=True)


def _check(tmp: Path) -> Any:
    return health.check_cost_refresh_due(make_ctx(tmp, now=NOW))


def _result(v3: dict[str, Any], v1: dict[str, Any] | None = None) -> dict[str, Any]:
    v1 = v1 or {"version": "cor-2026-10-31.2", "due": [], "round_trip_usd": {"icm/all": 0.17},
                "charge_usd": {"icm/all": 0.23}, "n_fills": {"icm": 900}, "thin": []}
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


def _v1_costs() -> Any:
    """The v1 table in force with the frozen round trip it is charged with (arm_costs.yaml), as screens read it."""
    return CR.v1_costs(ROOT / "config" / "cost_of_record.yaml")


def _cell(rt: float, n: int, *, over: float = 0.0, n_stops: int = 0, days: int = 10,
          stop_days: int = 10) -> dict[str, Any]:
    return {"round_trip_usd": rt, "n_fills": n, "overshoot_usd": over, "n_stop_exits": n_stops, "n_days": days,
            "n_stop_days": stop_days}


def test_v1_icm_trailing_round_trip_between_ci90_hi_and_the_frozen_floor_is_not_due(tmp_path):
    """quant C2 on dd029008: v1 is charged max(frozen 0.23, round_trip_ci90[1] 0.188) (charged_round_trip_usd), so a
    trailing 0.20 is inside the charge; 0.25 is above it. The pooled cell needs 30 fills."""
    costs = _v1_costs()
    assert costs.charged_round_trip_usd("icm", "all") == pytest.approx(0.23)
    inside = CR.v1_check(costs, {"cells": {"icm": {"all": _cell(0.20, 812)}}})
    assert inside["due"] == [] and inside["charge_usd"]["icm/all"] == pytest.approx(0.23)
    above = CR.v1_check(costs, {"cells": {"icm": {"all": _cell(0.25, 812)}}})
    assert above["due"] == ["icm/all"] and above["n_fills"] == {"icm": 812}
    thin = CR.v1_check(costs, {"cells": {"icm": {"all": _cell(0.90, 29)}}})
    assert thin["due"] == [] and thin["thin"] == ["icm/all thin (29, 10)"]
    v3 = CR.v3_check(_v3_table(), _icm())
    _record(tmp_path, _result(v3, above))
    c = _check(tmp_path)
    assert c.status == "warn" and "v1 cor-2026-10-31.2" in c.reason and "icm/all (realised 0.25 > charge 0.23)" in \
        c.reason, c.reason


def test_v1_session_cells_and_the_trusted_overshoot_are_checked_against_their_own_charges():
    """quant C6: each session cell with n >= 30 against charged_round_trip_usd(broker, session); the stop overshoot
    against overshoot_of_record_usd where the table trusts it (never Vantage's, whose demo stops fill at the level)."""
    costs = _v1_costs()
    trailing = {"cells": {"icm": {"all": _cell(0.17, 900, over=0.20, n_stops=50),
                                  "london": _cell(0.30, 40), "asia": _cell(0.90, 10)},
                          "vantage": {"all": _cell(0.10, 200, over=5.0, n_stops=80)}}}
    got = CR.v1_check(costs, trailing)
    assert got["due"] == ["icm/all/overshoot", "icm/london"], got
    assert "icm/asia thin (10, 10)" in got["thin"]
    assert got["charge_usd"]["icm/all/overshoot"] == pytest.approx(costs.overshoot_of_record_usd("icm", "all"))
    assert costs.overshoot_of_record_usd("vantage", "all") is None and "vantage/all/overshoot" not in got["charge_usd"]


def test_v1_a_window_of_32_fills_on_3_days_is_thin_not_due_for_the_round_trip_and_the_overshoot():
    """COST-TRIGGER-SELF-CLEARS (quant ruling 2026-12-26 s.4): the v1 half judges a cell on FTB_MIN_FILLS fills over
    FTB_MIN_DAYS session days, as ADR 0084's amendment and the v3 half do."""
    costs = _v1_costs()
    got = CR.v1_check(costs, {"cells": {"icm": {"all": _cell(0.9, 32, over=5.0, n_stops=32, days=3, stop_days=3)}}})
    assert got["due"] == [] and got["thin"] == ["icm/all thin (32, 3)", "icm/all/overshoot thin (32, 3)"], got
    # each is judged on its own sample: enough fill days never carry a 3-day overshoot, nor the other way round
    rt = CR.v1_check(costs, {"cells": {"icm": {"all": _cell(0.9, 32, over=5.0, n_stops=32, days=5, stop_days=3)}}})
    assert rt["due"] == ["icm/all"] and rt["thin"] == ["icm/all/overshoot thin (32, 3)"], rt
    ov = CR.v1_check(costs, {"cells": {"icm": {"all": _cell(0.9, 32, over=5.0, n_stops=32, days=3, stop_days=5)}}})
    assert ov["due"] == ["icm/all/overshoot"] and ov["thin"] == ["icm/all thin (32, 3)"], ov
    # a cell that states no day count is thin, never judged on fills alone
    bare = {k: v for k, v in _cell(0.9, 32).items() if k != "n_days"}
    assert CR.v1_check(costs, {"cells": {"icm": {"all": bare}}})["due"] == []


@pytest.mark.parametrize(("days", "due"), [(3, []), (5, ["icm/all", "icm/all/overshoot", "icm/london",
                                                          "icm/london/overshoot"])])
def test_v1_the_job_counts_the_session_days_of_the_fills_and_of_the_stop_exits(tmp_path, days, due):
    """End to end from aux.db: 35 dear stopped fills on 3 session days are thin; the same fills on 5 are due."""
    state = tmp_path / "state"
    state.mkdir()
    db = Database.open(state, "aux")
    with db.write() as conn:
        for i in range(35):
            at = pd.Timestamp("2026-11-23 09:00", tz="UTC") + pd.Timedelta(days=i % days, minutes=i)
            LEDGER.upsert(conn, _fill(f"k{i}", at, exit_px=BASE - 4.0, reason="stop", acct="acct-icm",
                                      comm_gbp=0.6))
    out = CR.run([SimpleNamespace(account_id="acct-icm", broker="icm")], state, Store(tmp_path / "data"), SLOT,
                 bars_path=None)
    assert out["v1"]["due"] == due, out["v1"]
    if days == 3:
        assert out["v1"]["thin"] == ["icm/london thin (35, 3)", "icm/london/overshoot thin (35, 3)",
                                     "icm/all thin (35, 3)", "icm/all/overshoot thin (35, 3)"]


# ---------------------------------------------------------------- the latch (COST-TRIGGER-SELF-CLEARS)
def _tables(folder: Path, *versions: tuple[str, str, bool]) -> dict[str, Path]:
    """(version, measured until, v3?) -> table files and the newest per basis, as `in_force` names them."""
    from goldbot.research import cost_versions as CV
    folder.mkdir(exist_ok=True)
    src = {b: yaml.safe_load(LEGACY[b].read_text()) for b in ("v1", "v3")}
    for version, until, v3 in versions:
        doc = {**src["v3" if v3 else "v1"], "version": version}
        doc["window_utc"] = ["2026-10-25T22:00:00+00:00", until]
        doc["source"] = "test; threshold 20 s"         # read as the v1 builder builds
        (folder / f"cost_of_record_{version}.yaml").write_text(yaml.safe_dump(doc))
    (folder / "arm_costs.yaml").write_text((ROOT / "config" / "arm_costs.yaml").read_text())
    return {b: CV.newest(b, folder).path for b in ("v3", "v1")}


V1_OLD, V3_OLD = ("cor-t1.1", "2026-10-30T22:00:00+00:00", False), ("cor-t3.1", "2026-10-30T22:00:00+00:00", True)
ACC = [SimpleNamespace(account_id="acct-icm", broker="icm")]


def _latched(tmp: Path) -> tuple[Path, dict[str, Any]]:
    """A state dir whose recorded run found v1 cells due (35 dear stopped fills on 5 days, 11-23 .. 11-27)."""
    state = tmp / "state"
    state.mkdir()
    with Database.open(state, "aux").write() as conn:
        for i in range(35):
            at = pd.Timestamp("2026-11-23 09:00", tz="UTC") + pd.Timedelta(days=i % 5, minutes=i)
            LEDGER.upsert(conn, _fill(f"k{i}", at, exit_px=BASE - 4.0, reason="stop", acct="acct-icm", comm_gbp=0.6))
    out = CR.run(ACC, state, Store(tmp / "data"), SLOT, bars_path=None, tables=_tables(tmp / "cfg", V1_OLD, V3_OLD))
    _record(state, out)
    return state, out


LATER = pd.Timestamp("2026-12-22 00:05", tz="UTC")       # 12-08 .. 12-21: every fill has aged out of the window


def test_a_due_cell_stays_due_after_its_fills_age_out_of_the_window(tmp_path):
    state, first = _latched(tmp_path)
    assert "v1 icm/all" in first["due"]
    tables = _tables(tmp_path / "cfg", V1_OLD, V3_OLD)
    later = CR.run(ACC, state, Store(tmp_path / "data"), LATER, bars_path=None, tables=tables)
    assert "no exploration fill" in later["v1"]["skipped"]          # nothing left to judge
    assert "v1 icm/all" in later["due"] and "v1 icm/all/overshoot" in later["due"], later["due"]
    held = later["latched"]["v1"]["cor-t1.1"]["cells"]["icm/all"]
    assert held["window"] == {"from_day": "2026-11-18", "to_day": "2026-12-01"}      # the window that fired
    _record(state, later)
    c = _check(state)
    assert c.status == "warn" and "icm/all" in c.reason and "2026-11-18..2026-12-01" in c.reason, c.reason
    assert "held until a newer version" in c.reason
    # and the night after, from the carried record, not the one that fired
    again = CR.run(ACC, state, Store(tmp_path / "data"), LATER + pd.Timedelta(days=1), bars_path=None, tables=tables)
    assert again["latched"] == later["latched"]


def test_the_latch_clears_when_a_newer_version_is_loaded_and_only_then(tmp_path):
    state, _ = _latched(tmp_path)
    store = Store(tmp_path / "data")
    # a newer table of the OTHER basis clears nothing; an older-measured v1 file neither
    other = _tables(tmp_path / "cfg", V1_OLD, V3_OLD, ("cor-t3.2", "2026-11-27T22:00:00+00:00", True),
                    ("cor-t0.9", "2026-10-20T22:00:00+00:00", False))
    assert "v1 icm/all" in CR.run(ACC, state, store, LATER, bars_path=None, tables=other)["due"]
    newer = _tables(tmp_path / "cfg", ("cor-t1.2", "2026-12-04T22:00:00+00:00", False))
    out = CR.run(ACC, state, store, LATER, bars_path=None, tables=newer)
    assert out["due"] == [] and "v1" not in out["latched"], out


def test_an_unreadable_table_or_a_not_applicable_half_keeps_the_latch(tmp_path):
    """Quant ruling 2026-12-26 s.4 (i): "`not applicable` stops the nightly v3 read, not the fired trigger"."""
    state, first = _latched(tmp_path)
    tables = _tables(tmp_path / "cfg", V1_OLD, V3_OLD)
    fired = {"cor-t3.1": {"measured_until": "2026-10-30T22:00:00+00:00", "cells": {"icm/all/all": {
        "window": {"from_day": "2026-11-18", "to_day": "2026-12-01"}}}}}
    _record(state, {**first, "latched": {**first["latched"], "v3": fired}})
    out = CR.run(ACC, state, Store(tmp_path / "data"), LATER, bars_path=None, tables=tables)
    assert "not_applicable" in out["v3"] and "v3 icm/all/all" in out["due"]
    tables["v1"].write_text("version: [")
    broken = CR.run(ACC, state, Store(tmp_path / "data"), LATER, bars_path=None, tables=tables)
    assert "unreadable" in broken["v1"]["skipped"] and broken["latched"]["v1"] == first["latched"]["v1"]


def test_a_record_from_before_the_latch_seeds_its_v3_cells_and_no_v1_cell(tmp_path):
    """The stored v3 verdicts carried the 5-day floor, so they count as fired; a v1 verdict of that code did not
    (32 fills on 3 days), so it is not latched (quant ruling 2026-12-26: "not admissible")."""
    state = tmp_path / "state"
    state.mkdir()
    Database.open(state, "aux")
    old = _result({"version": "cor-t3.1", "due": ["icm/all/all"], "thin": [],
                   "window": {"from_day": "2026-11-16", "to_day": "2026-11-27"}},
                  {"version": "cor-t1.1", "due": ["icm/all"], "round_trip_usd": {"icm/all": 0.4},
                   "charge_usd": {"icm/all": 0.23}, "n_fills": {"icm": 32}, "thin": []})
    _record(state, old)
    out = CR.run(ACC, state, Store(tmp_path / "data"), LATER, bars_path=None,
                 tables=_tables(tmp_path / "cfg", V1_OLD, V3_OLD))
    assert out["due"] == ["v3 icm/all/all"], out
    assert out["latched"]["v3"]["cor-t3.1"]["cells"]["icm/all/all"]["window"]["to_day"] == "2026-11-27"


def test_a_previous_record_that_cannot_be_read_fails_the_job_instead_of_dropping_the_latch(tmp_path):
    """The scheduler keeps the last good result of a job that raises, so the latch survives the failure."""
    state, _ = _latched(tmp_path)
    import sqlite3
    conn = sqlite3.connect(state / "aux.db")
    conn.execute("DROP TABLE scheduler_jobs")
    conn.commit()
    conn.close()
    with pytest.raises(sqlite3.Error):
        CR.run(ACC, state, Store(tmp_path / "data"), LATER, bars_path=None,
               tables=_tables(tmp_path / "cfg", V1_OLD, V3_OLD))


def test_health_names_a_latched_cell_when_the_last_run_failed_or_is_old(tmp_path):
    state, _ = _latched(tmp_path)
    old = health.check_cost_refresh_due(make_ctx(state, now=SLOT + pd.Timedelta(days=9)))
    assert "can't check" in old.reason and "icm/all" in old.reason, old.reason
    _record(state, None, ok=False)
    failed = _check(state)
    assert "run failed" in failed.reason and "icm/all" in failed.reason, failed.reason


def test_health_the_length_limit_never_hides_that_cells_are_held(tmp_path):
    """Code review 2026-12-27: the line is cut at 600 characters; held cells come first, with their count, and never
    push the cells due now off the line."""
    many = {f"icm/{s}/{e}": {"window": {"from_day": f"2026-11-{d:02d}", "to_day": f"2026-12-{d:02d}"}}
            for d, (s, e) in enumerate(((s, e) for s in ("asia", "london", "newyork", "all")
                                        for e in ("stop", "target", "time", "all")), start=1)}
    now = {"version": "cor-test.1", "due": [f"icm/s{i}/all" for i in range(20)], "n_due": {}, "thin": [], "n_fills": {}}
    res = {**_result(now), "latched": {"v1": {"cor-old.1": {"measured_until": None, "cells": many}}}}
    _record(tmp_path, res)
    c = _check(tmp_path)
    assert len(c.reason) <= 600 and "held until a newer version is loaded (16 cells)" in c.reason, c.reason
    assert c.reason.index("held until") < c.reason.index("refresh due over") and "icm/asia/stop" in c.reason
    assert "refresh due over" in c.reason and "icm/s0/all" in c.reason
    _record(tmp_path, None, ok=False)
    failed = _check(tmp_path)
    assert "run failed" in failed.reason and "(16 cells)" in failed.reason and len(failed.reason) <= 600


def test_v3_a_table_built_with_the_stale_quote_rule_is_skipped_and_its_latch_kept(tmp_path, monkeypatch):
    """Code review 2026-12-27: the v3 half replays fills without option (b), so a table built with it (`.7` on) is not
    judged on other definitions; what already fired on it stays due."""
    state = tmp_path / "state"
    state.mkdir()
    _seed(state, pd.Timestamp("2026-11-25 09:00", tz="UTC"))
    monkeypatch.setattr(C, "load_research_bars", lambda *a: pytest.fail("judged a table on other definitions"))
    tables = _tables(tmp_path / "cfg", V1_OLD, V3_OLD)          # its source states "threshold 20 s"
    win = {"from_day": "2026-11-16", "to_day": "2026-11-27"}
    _record(state, {**_result({"version": "cor-t3.1", "due": []}), "latched": {"v3": {"cor-t3.1": {
        "measured_until": "2026-10-30T22:00:00+00:00", "cells": {"icm/all/all": {"window": win}}}}}})
    out = CR.run(ACC, state, Store(tmp_path / "data"), SLOT, bars_path=str(tmp_path / "bars.parquet"), tables=tables)
    assert out["v3"]["skipped"] == ("table built with a 20 s stale-quote rule this check does not apply to v3: not "
                                    "like-for-like"), out["v3"]
    assert out["due"] == ["v3 icm/all/all"]
    _record(state, out)
    c = _check(state)
    assert c.status == "warn" and "icm/all/all" in c.reason and "not like-for-like" in c.reason, c.reason


def test_a_result_older_than_four_days_is_cant_check(tmp_path):
    _record(tmp_path, _result(CR.v3_check(_v3_table(), _icm())))
    fresh = health.check_cost_refresh_due(make_ctx(tmp_path, now=SLOT + pd.Timedelta(days=3)))
    assert fresh.status == "ok", fresh
    stale = health.check_cost_refresh_due(make_ctx(tmp_path, now=SLOT + pd.Timedelta(days=5)))
    assert stale.status == "warn" and "can't check: last run 2026-12-02" in stale.reason, stale.reason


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


def _seed(tmp: Path, *sent: pd.Timestamp) -> None:
    db = Database.open(tmp, "aux")
    with db.write() as conn:
        for i, at in enumerate(sent):
            LEDGER.upsert(conn, _fill(f"k{i + 1}", at, exit_px=BASE - 3.05, reason="stop", acct="acct-icm"))


def test_the_job_replays_the_window_and_writes_nothing_under_config(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    sent = pd.Timestamp("2026-11-25 09:00", tz="UTC")                 # London, inside the window
    _seed(state, sent)
    bars = tmp_path / "bars.parquet"
    _bars(sent, 7 * 24 * 60, {5: (BASE, BASE + 0.5, BASE - 3.4, BASE - 3)}).to_parquet(bars)    # past the window
    config_before = _tree(ROOT / "config")
    # the seeding writer's WAL side files are not the job's writes either (both sides filtered alike; on macOS the
    # seeding connection leaves aux.db-wal / -shm behind, so a one-sided filter failed on main a313c83f too)
    state_before = {k: v for k, v in _tree(state).items() if not k.endswith(("-wal", "-shm"))}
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


def test_v3_moves_back_to_the_latest_whole_days_the_bars_cover_and_reports_the_span(tmp_path):
    """quant C8: bars ending before a fill of the default window closed move the v3 window back to the latest 10
    whole session days whose fills all closed FTB_TAIL_MIN before the bars end; the span it used is reported."""
    state = tmp_path / "state"
    state.mkdir()
    early, late = pd.Timestamp("2026-11-23 09:00", tz="UTC"), pd.Timestamp("2026-11-25 09:00", tz="UTC")
    _seed(state, early, late)
    bars = tmp_path / "bars.parquet"
    _bars(early - pd.Timedelta(hours=1), 47 * 60).to_parquet(bars)    # to 2026-11-25 07:00, before `late` was sent
    out = CR.run([SimpleNamespace(account_id="acct-icm", broker="icm")], state, Store(tmp_path / "data"), SLOT,
                 bars_path=str(bars))
    assert out["v3"]["window"] == {"from_day": "2026-11-11", "to_day": "2026-11-24"}, out["v3"]
    assert out["v3"]["n_fills"] == {"icm": 1}
    assert out["v1"]["window"] == {"from_day": "2026-11-18", "to_day": "2026-12-01"} and out["v1"]["n_fills"] == \
        {"icm": 2}
    gone = tmp_path / "old.parquet"
    _bars(pd.Timestamp("2026-11-09 09:00", tz="UTC"), 60).to_parquet(gone)     # no whole window within reach
    old = CR.run([SimpleNamespace(account_id="acct-icm", broker="icm")], state, Store(tmp_path / "data"), SLOT,
                 bars_path=str(gone))
    assert "research 1m bars end" in old["v3"]["skipped"] and "due" not in old["v3"]
    none = CR.run([SimpleNamespace(account_id="acct-icm", broker="icm")], state, Store(tmp_path / "data"), SLOT,
                  bars_path=None)
    assert "ruling-2026-12-18" in none["v3"]["not_applicable"] and "skipped" not in none["v3"]


def test_the_job_judges_no_v3_table_from_the_discovery_bars_and_health_says_not_applicable(tmp_path, monkeypatch):
    """DUKASCOPY-S3-SOURCE pass criterion 1: with costs.refresh_bars_path unset the scheduled job reads no research bar
    for a v3 table, though the brain sets research.discovery.bars_path; its line is no "can't check"."""
    from goldbot.config import load_settings
    from goldbot.ops import jobs
    state = tmp_path / "state"
    state.mkdir()
    _seed(state, pd.Timestamp("2026-12-09 09:00", tz="UTC"))
    monkeypatch.setattr(C, "load_research_bars", lambda *a: pytest.fail("read research bars"))
    s = load_settings()
    disc = s.research.discovery.model_copy(update={"bars_path": str(tmp_path / "bars")})
    s = s.model_copy(update={"research": s.research.model_copy(update={"discovery": disc})})
    ctx = SimpleNamespace(settings=s, accounts=[SimpleNamespace(account_id="acct-icm", broker="icm")], state_dir=state,
                          store=Store(tmp_path / "data"))
    out = jobs.cost_refresh_check(ctx, pd.Timestamp("2026-12-25 00:05", tz="UTC"))  # type: ignore[arg-type]
    v3 = {k: v for k, v in out.items() if k.split("@")[0] == "v3"}
    assert v3 and all("not_applicable" in v and "due" not in v for v in v3.values()), out
    v1 = {"version": "cor-test.1", "due": [], "n_fills": {"icm": 40}}
    _record(tmp_path, _result(next(iter(v3.values())), v1))
    c = _check(tmp_path)
    assert c.status == "ok" and "not applicable" in c.reason and "can't check" not in c.reason, c.reason


def test_a_window_overlapping_the_tables_measurement_window_is_skipped(tmp_path):
    """quant C5 (ADR 0084 point 6: "a later window"): the v3 table measured to 2026-11-06, v1 to 2026-10-30; a
    Saturday 2026-11-14 slot's window starts 2026-11-02, inside v3's and after v1's."""
    state = tmp_path / "state"
    state.mkdir()
    _seed(state, pd.Timestamp("2026-11-04 09:00", tz="UTC"))
    out = CR.run([SimpleNamespace(account_id="acct-icm", broker="icm")], state, Store(tmp_path / "data"),
                 pd.Timestamp("2026-11-14 00:05", tz="UTC"), bars_path=None)
    assert out["v3"]["skipped"] == "window overlaps the table's measurement window (ADR 0084 point 6: a later window)"
    assert "skipped" not in out["v1"] and out["v1"]["n_fills"] == {"icm": 1}


def test_a_key_error_in_the_v3_check_propagates_out_of_run(tmp_path, monkeypatch):
    """quant C4: only the expected I/O and data errors are a `skipped`; a programming error fails the job."""
    state = tmp_path / "state"
    state.mkdir()
    sent = pd.Timestamp("2026-11-25 09:00", tz="UTC")
    _seed(state, sent)
    bars = tmp_path / "bars.parquet"
    _bars(sent, 7 * 24 * 60).to_parquet(bars)

    def boom(*a: Any, **k: Any) -> Any:
        raise KeyError("cells")
    monkeypatch.setattr(CR, "v3_check", boom)
    with pytest.raises(KeyError):
        CR.run([SimpleNamespace(account_id="acct-icm", broker="icm")], state, Store(tmp_path / "data"), SLOT,
               bars_path=str(bars))


def test_v1_trailing_exit_slip_includes_stop_legs_like_the_table_it_checks(tmp_path, monkeypatch):
    """quant C3: cor-2026-10-31.2 put stop legs in the exit slip; the trailing read asks read_frames for them
    explicitly (stop_legs=True), so a later change of read_frames' default cannot shift this check unseen."""
    import sqlite3
    state = tmp_path / "state"
    state.mkdir()
    sent = pd.Timestamp("2026-11-25 09:00", tz="UTC")
    _seed(state, sent)
    legs = pd.DataFrame({"ts_utc": [sent + pd.Timedelta(minutes=2)] * 2, "client_order_id": ["k1", "k1"],
                         "agent_id": ["explore:S0"] * 2, "side": [1, 1], "requested": [2397.0, 2403.0],
                         "filled": [2396.9, 2403.0], "kind": ["stop", "target"]})
    conn = sqlite3.connect(f"file:{state / 'aux.db'}?mode=ro", uri=True)
    try:
        lo, hi = CR.window(SLOT)[2:]
        hosts = {"acct-icm": "icm"}
        assert len(C.read_frames(conn, {"acct-icm": legs}, hosts, lo, hi).legs) == 1          # default: stop leg kept
    finally:
        conn.close()
    seen: list[Any] = []
    real = C.read_frames

    def spy(*a: Any, **k: Any) -> Any:
        seen.append((k.get("stop_legs"), k.get("stale_quote_s"), k.get("close_attempts")))
        return real(*a, **k)
    monkeypatch.setattr(C, "read_frames", spy)
    out = CR.run([SimpleNamespace(account_id="acct-icm", broker="icm")], state, Store(tmp_path / "data"), SLOT,
                 bars_path=None)
    assert seen == [(True, None, None)]      # the old definition: stop legs in, no stale-quote rule (#602)
    assert out["v1"]["definitions"] == "read_frames as at cor-2026-10-31.2 (stop legs in exit slip)"


def test_a_fill_at_lo_is_in_the_window_and_fills_at_lo_less_1ns_and_at_hi_are_not(tmp_path):
    """quant C9: the window is [lo, hi) on the send time, for both halves."""
    state = tmp_path / "state"
    state.mkdir()
    lo, hi = CR.window(SLOT)[2:]
    db = Database.open(state, "aux")
    with db.write() as conn:
        for cid, at in (("before", lo - pd.Timedelta(1, "ns")), ("first", lo), ("after", hi)):
            LEDGER.upsert(conn, _fill(cid, at, exit_px=BASE - 3.05, reason="stop", acct="acct-icm"))
    bars = tmp_path / "bars.parquet"
    _bars(lo - pd.Timedelta(hours=1), int((hi - lo).total_seconds() // 60) + 240).to_parquet(bars)
    out = CR.run([SimpleNamespace(account_id="acct-icm", broker="icm")], state, Store(tmp_path / "data"), SLOT,
                 bars_path=str(bars))
    assert out["v1"]["n_fills"] == {"icm": 1}, out["v1"]
    assert out["v3"]["n_fills"] == {"icm": 1}, out["v3"]


def test_the_window_skips_cme_full_closures():
    """quant C9: Christmas 2026 (a CME metals full closure) is no session day; early halts still count."""
    first, last, _, _ = CR.window(pd.Timestamp("2026-12-29 00:05", tz="UTC"))
    assert (first, last) == ("2026-12-14", "2026-12-28")
    assert CR.window(pd.Timestamp("2026-12-26 00:05", tz="UTC"))[1] == "2026-12-24"


def test_no_aux_db_skips_both_halves(tmp_path):
    out = CR.run([SimpleNamespace(account_id="a", broker="icm")], tmp_path, Store(tmp_path / "data"), SLOT,
                 bars_path=None)
    assert out["v3"]["skipped"] == out["v1"]["skipped"] == "no aux.db" and out["due"] == []
    assert not (tmp_path / "aux.db").exists()


# ---------------------------------------------------------------- the tables in force (COST-OF-RECORD-STALE)
def test_in_force_judges_the_newest_version_of_each_basis_not_the_pinned_defaults():
    """Health 2026-12-07: the job judged cor-2026-10-31.2 (superseded by cor-2026-12-02.1) and cor-2026-11-15.5
    (superseded by .6). Point 6's refresh of a superseded table is the newer version itself."""
    got = CR.in_force()
    assert got == {"v3": ROOT / "config" / "cost_of_record_cor-2026-11-15.6.yaml",
                   "v1": ROOT / "config" / "cost_of_record_cor-2026-12-27.1.yaml"}


def test_in_force_a_window_inside_the_newest_tables_is_skipped_until_a_later_one_exists(tmp_path):
    """A 2026-12-08 slot's window (11-24 .. 12-07) overlaps both newest tables (measured to 11-27T22:00): both halves
    say so (health: ok, naming the first later window; 2026-12-08) until the 2026-12-12 slot, whose window
    (11-30 .. 12-11) is later."""
    state = tmp_path / "state"
    state.mkdir()
    _seed(state, pd.Timestamp("2026-12-01 09:00", tz="UTC"))
    acc = [SimpleNamespace(account_id="acct-icm", broker="icm")]
    out = CR.run(acc, state, Store(tmp_path / "data"), pd.Timestamp("2026-12-08 00:05", tz="UTC"), bars_path=None,
                 stale_quote_s=20.0, tables=DEC02)
    assert out["v1"]["version"] == "cor-2026-12-02.1" and out["v1"]["skipped"] == CR.LATER_WINDOW
    assert out["v3"]["version"] == "cor-2026-11-15.6" and out["v3"]["skipped"] == CR.LATER_WINDOW
    later = CR.run(acc, state, Store(tmp_path / "data"), pd.Timestamp("2026-12-12 00:05", tz="UTC"), bars_path=None,
                   stale_quote_s=20.0, tables=DEC02)
    assert later["v1"]["window"] == {"from_day": "2026-11-30", "to_day": "2026-12-11"}
    assert "skipped" not in later["v1"] and later["v1"]["n_fills"] == {"icm": 1}


def test_in_force_a_v1_version_after_the_first_is_read_as_its_builder_built_it(tmp_path, monkeypatch):
    """quant C3, like-for-like: cor-2026-12-02.1 was built with initial-stop legs charged once (stop_legs=False) and
    the stale decision-quote rule (option (b)) against the accounts' decision rows; the trailing read asks for both."""
    state = tmp_path / "state"
    state.mkdir()
    _seed(state, pd.Timestamp("2026-12-01 09:00", tz="UTC"))
    seen: list[Any] = []
    real = C.read_frames

    def spy(*a: Any, **k: Any) -> Any:
        seen.append((k.get("stop_legs"), k.get("stale_quote_s"), sorted(k.get("close_attempts") or {})))
        return real(*a, **k)
    monkeypatch.setattr(C, "read_frames", spy)
    out = CR.run([SimpleNamespace(account_id="acct-icm", broker="icm")], state, Store(tmp_path / "data"),
                 pd.Timestamp("2026-12-12 00:05", tz="UTC"), bars_path=None, stale_quote_s=20.0,
                 tables={**DEC02, "v1@cor-2026-10-31.2": LEGACY["v1"]})
    # the newest v1 (builder definitions) and the consumers' cor-2026-10-31.2 (stop legs in the exit slip, quant C3)
    assert sorted(seen, key=str) == sorted([(False, 20.0, ["acct-icm"]), (True, None, [])], key=str)
    assert out["v1"]["definitions"] == CR.V1_DEFINITIONS_BUILDER.format(s=20.0)


def test_in_force_a_v1_table_built_at_another_stale_quote_threshold_is_skipped_not_misread(tmp_path):
    """Quant F3 (2026-12-07): cor-2026-12-02.1 states "threshold 20 s"; a job reading at today's 30 s would judge
    the table on other definitions, so that half is skipped with the reason."""
    state = tmp_path / "state"
    state.mkdir()
    _seed(state, pd.Timestamp("2026-12-01 09:00", tz="UTC"))
    out = CR.run([SimpleNamespace(account_id="acct-icm", broker="icm")], state, Store(tmp_path / "data"),
                 pd.Timestamp("2026-12-12 00:05", tz="UTC"), bars_path=None, stale_quote_s=30.0, tables=DEC02)
    assert out["v1"]["version"] == "cor-2026-12-02.1"
    assert out["v1"]["skipped"] == ("table built with a 20 s stale-quote threshold, the job's is 30 s "
                                    "(risk.stale_tick_seconds): not like-for-like")


def test_the_stale_quote_threshold_comes_from_the_tables_metadata_when_present():
    assert CR.table_stale_quote_s({"stale_quote_s": 15}, 30.0) == (15.0, None)
    assert CR.table_stale_quote_s({"source": "...; threshold 20 s from the leg's quote stamp"}, 20.0) == (20.0, None)
    got, why = CR.table_stale_quote_s({"source": "no rule stated"}, 20.0)
    assert got is None and why == "table states no stale-quote threshold: not like-for-like"


def test_in_force_judges_every_consumer_table_beside_the_newest():
    """Quant NO-GO F1 option (a): arm_costs.yaml, research.discovery, research.position and weekly_review still charge
    cor-2026-10-31.2 and cor-2026-11-15.5, so the job judges them under "<basis>@<version>" beside the newest."""
    got = CR.judged()
    assert got == {"v3": ROOT / "config" / "cost_of_record_cor-2026-11-15.6.yaml",
                   "v1": ROOT / "config" / "cost_of_record_cor-2026-12-27.1.yaml",
                   "v3@cor-2026-11-15.5": ROOT / "config" / "cost_of_record_v3.yaml",
                   "v1@cor-2026-10-31.2": ROOT / "config" / "cost_of_record.yaml"}


def test_health_names_a_due_cell_of_a_consumer_table(tmp_path):
    res = _result({"version": "cor-test.1", "due": [], "thin": [], "n_fills": {"icm": 30}})
    res["v1@cor-2026-10-31.2"] = {"version": "cor-2026-10-31.2", "due": ["icm/all"], "round_trip_usd": {"icm/all": 0.4},
                                  "charge_usd": {"icm/all": 0.23}, "n_fills": {"icm": 900}, "thin": []}
    _record(tmp_path, res)
    c = _check(tmp_path)
    assert c.status == "warn" and "v1@cor-2026-10-31.2 cor-2026-10-31.2" in c.reason
    assert "icm/all (realised 0.4 > charge 0.23)" in c.reason


def test_in_force_two_files_of_one_version_skip_both_halves_without_failing(tmp_path, monkeypatch):
    from goldbot.ops.checks import feeds
    for name in ("cost_of_record.yaml", "cost_of_record_cor-x.1.yaml"):
        (tmp_path / name).write_text('version: cor-x.1\nwindow_utc: ["a", "2026-11-27T22:00:00+00:00"]\ncells: {}\n')
    monkeypatch.setattr(feeds, "COST_OF_RECORD_DIR", tmp_path)
    out = CR.run([SimpleNamespace(account_id="a", broker="icm")], tmp_path, Store(tmp_path / "data"), SLOT,
                 bars_path=None)
    assert out["v1"]["skipped"] == out["v3"]["skipped"] == "cost of record unreadable: ValueError"
    assert out["due"] == []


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


# ---------------------------------------------------------------- a table younger than the window (2026-12-08)
def test_in_force_a_table_younger_than_the_window_names_its_first_later_window():
    """A table measured to 2026-11-27T22:00 is first judgeable over 11-30 .. 12-11 (the 2026-12-12 slot); one measured
    to 2026-11-06T21:57 (cor-2026-11-15.5) over 11-09 .. 11-20, since the window must start at or after its end."""
    assert CR.first_later_window(pd.Timestamp("2026-11-27 22:00", tz="UTC")) == ("2026-11-30", "2026-12-11")
    assert CR.first_later_window(pd.Timestamp("2026-11-06 21:57", tz="UTC")) == ("2026-11-09", "2026-11-20")
    lo = C._day_bounds("2026-11-09", "2026-11-20")[0]
    assert lo >= pd.Timestamp("2026-11-06 21:57", tz="UTC")


def test_in_force_an_overlapping_window_records_when_the_table_is_first_judged(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    _seed(state, pd.Timestamp("2026-12-01 09:00", tz="UTC"))
    out = CR.run([SimpleNamespace(account_id="acct-icm", broker="icm")], state, Store(tmp_path / "data"),
                 pd.Timestamp("2026-12-08 00:05", tz="UTC"), bars_path=None, stale_quote_s=20.0, tables=DEC02)
    for key in ("v1", "v3"):
        assert out[key]["skipped"] == CR.LATER_WINDOW
        assert out[key]["first_later_window"] == {"from_day": "2026-11-30", "to_day": "2026-12-11"}, out[key]


def test_health_a_table_younger_than_the_window_is_not_a_cant_check(tmp_path):
    """Health 2026-12-08: the newest tables (measured to 11-27) overlap every window before the 12-12 slot. That is
    not a failure to check (ADR 0084 point 6 judges a LATER window; costs:of_record ages the table): the line stays ok,
    names the first later window, and a real skip beside it still says can't check."""
    young = {"version": "cor-2026-12-02.1", "window": {"from_day": "2026-11-24", "to_day": "2026-12-07"},
             "skipped": CR.LATER_WINDOW, "first_later_window": {"from_day": "2026-11-30", "to_day": "2026-12-11"}}
    _record(tmp_path, _result(CR.v3_check(_v3_table(), _icm()), young))
    c = _check(tmp_path)
    assert c.status == "ok", c.reason
    assert "v1 cor-2026-12-02.1: younger than the window, first judged over 2026-11-30..2026-12-11" in c.reason
    res = _result({"version": "cor-test.1", "skipped": "research 1m bars end 2026-12-01 23:59 UTC"}, young)
    other = tmp_path / "other"
    other.mkdir()
    _record(other, res)
    c = _check(other)
    assert c.status == "warn" and "can't check v3 cor-test.1: research 1m bars end" in c.reason, c.reason
    assert "v1 cor-2026-12-02.1" not in c.reason.split("can't check", 1)[1], c.reason


def test_health_a_table_dated_after_the_slot_is_cant_check(tmp_path):
    """Quant 2-A 2026-12-08: "not yet judged" has an upper bound. A table whose first later window starts after the
    run's slot (the run window's to_day + 1 day) was measured past the slot: its window_utc is wrong, so the line says
    can't check instead of ok."""
    future = {"version": "cor-2026-12-02.1", "window": {"from_day": "2026-11-24", "to_day": "2026-12-07"},
              "skipped": CR.LATER_WINDOW, "first_later_window": {"from_day": "2027-01-04", "to_day": "2027-01-15"}}
    res = _result(CR.v3_check(_v3_table(), _icm()), future)
    res["window"] = {"from_day": "2026-11-24", "to_day": "2026-12-07", "session_days": 10}
    _record(tmp_path, res)
    c = _check(tmp_path)
    assert c.status == "warn", c.reason
    assert "v1 cor-2026-12-02.1: measured_until after the run slot; table window_utc wrong" in c.reason, c.reason


def test_health_every_half_younger_than_the_window_reads_not_yet_judged(tmp_path):
    """Quant 2-B 2026-12-08: when no half was judged (every table younger than the window) the ok line must not say
    "no cell due": it starts "not yet judged:"."""
    later = {"from_day": "2026-11-30", "to_day": "2026-12-11"}
    young = {"version": "cor-2026-12-02.1", "skipped": CR.LATER_WINDOW, "first_later_window": later}
    _record(tmp_path, _result({"version": "cor-2026-11-15.6", "skipped": CR.LATER_WINDOW,
                               "first_later_window": later}, young))
    c = _check(tmp_path)
    assert c.status == "ok" and c.reason.startswith("not yet judged:"), c.reason
