"""geo-v1 rate tripwire (quant S6 ruling Q1; card section 10a): "over the first 20 session days of GEO decisions, if
the mean candidates per session day exceeds 22, GEO serves G0 (no sends) until geo_kill_sim.py is rerun at the
measured rate, label-blind, and every cell passes". geo_label computes the rate and writes the hold (aux 60
`geo_holds`); serving then sends nothing on GEO rows while held."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.research import geo_demo as D
from goldbot.research import geo_store as gs

DAY0 = pd.Timestamp("2026-12-14 09:00", tz="UTC")       # a Monday
NOW = pd.Timestamp("2027-02-01 23:35", tz="UTC")


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database.open(tmp_path, "aux")


def _decisions(db: Database, per_day: list[int]) -> None:
    """per_day[i] GEO decisions on the i-th weekday from DAY0."""
    k, day = 0, DAY0
    with db.write() as conn:
        for n in per_day:
            while day.dayofweek >= 5:
                day += pd.Timedelta(days=1)
            for j in range(n):
                t = int((day + pd.Timedelta(minutes=j)).value)
                body = {"candidate_id": f"c{k}", "decision_ns": t}
                conn.execute("INSERT INTO geo_decisions (candidate_id, account_id, arm_id, model_sha, role, template, "
                             "size_scale, propensity, written_ns, body) VALUES (?, 'icm-probe', 'Z9DGEO', 'm', 'shadow',"
                             " 1, 1.0, 1.0, 1, ?)", (f"c{k}", json.dumps(body)))
                k += 1
            day += pd.Timedelta(days=1)


def test_the_rate_is_the_mean_over_the_first_20_session_days_of_geo_decisions(db):
    _decisions(db, [30] * 20 + [1] * 10)
    assert D.geo_rate(db) == (20, 30.0)


def test_no_rate_before_20_session_days(db):
    _decisions(db, [40] * 19)
    assert D.geo_rate(db) is None


@pytest.mark.parametrize(("per_day", "held"), [([23] * 20, True), ([22] * 20, False)])
def test_the_label_job_writes_the_hold_only_above_22_a_day(tmp_path, monkeypatch, per_day, held):
    from goldbot.ops import geo_jobs
    from tests.test_geo_jobs import _ctx
    ctx = _ctx(tmp_path)
    _decisions(Database.open(tmp_path, "aux"), per_day)
    out = geo_jobs.geo_label(ctx, NOW)
    aux = Database.open(tmp_path, "aux")
    assert gs.held(aux) is held and out["geo_rate"]["mean"] == pytest.approx(per_day[0])
    assert ("geo:rate_hold" in out["not_started"]) is held
    geo_jobs.geo_label(ctx, NOW + pd.Timedelta(days=1))                 # written once
    with aux.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM geo_holds").fetchone()[0] == int(held)


def test_a_release_after_the_rerun_lifts_the_hold_and_the_hold_is_not_rewritten(db):
    gs.hold(db, rule=gs.RATE_TRIPWIRE, detail="mean 30.0", now=DAY0)
    assert gs.held(db)
    gs.release(db, rule=gs.RATE_TRIPWIRE, detail="geo_kill_sim rerun at 30/day, log sha256 " + "a" * 64, now=NOW)
    assert not gs.held(db) and gs.hold_written(db, gs.RATE_TRIPWIRE)


def test_an_unreadable_hold_table_is_held(db):
    with db.write() as conn:
        conn.execute("ALTER TABLE geo_holds RENAME TO geo_holds_gone")
    assert gs.held(db)


def test_the_store_hands_the_hold_to_serving(db):
    from goldbot.engine import geo_wiring
    from tests.test_geo_wiring import NOW as WNOW
    from tests.test_geo_wiring import _served
    _served(db)
    gs.hold(db, rule=gs.RATE_TRIPWIRE, detail="t", now=WNOW)
    p = geo_wiring.AuxGeoStore(db, gate=lambda: (True, "t"), psi_capped=lambda: False).serving()
    assert p is not None and p.held
