"""geo-v1 candidate rate, reported only (quant S7 ruling on the 42/day rate): the rate tripwire is retired as a hold. The
kill and revert reads cap the harm stream at HARM_CAP rows a session day instead, so a high rate no longer widens their
false-alarm rate. geo_label still reports `geo_rate` (the mean over the first 20 session days of GEO decisions) and
writes no hold; aux 60 `geo_holds` stays and nothing writes it, and serving keeps reading it fail-closed (`held`)."""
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


def _hold_row(db: Database) -> None:
    """A hold row as an older release could have written it (nothing in this release writes one)."""
    with db.write() as conn:
        conn.execute("INSERT INTO geo_holds (action, rule, detail, written_ns) VALUES ('hold', 'rate_tripwire', 't', 1)")


def test_the_rate_is_the_mean_over_the_first_20_session_days_of_geo_decisions(db):
    _decisions(db, [30] * 20 + [1] * 10)
    assert D.geo_rate(db) == (20, 30.0)


def test_no_rate_before_20_session_days(db):
    _decisions(db, [40] * 19)
    assert D.geo_rate(db) is None


def test_the_label_job_reports_a_high_rate_and_writes_no_hold(tmp_path):
    from goldbot.ops import geo_jobs
    from tests.test_geo_jobs import _ctx
    ctx = _ctx(tmp_path)
    _decisions(Database.open(tmp_path, "aux"), [100] * 20)
    out = geo_jobs.geo_label(ctx, NOW)
    aux = Database.open(tmp_path, "aux")
    assert out["geo_rate"]["mean"] == pytest.approx(100.0) and not gs.held(aux)
    assert not any("rate_hold" in r for r in out["not_started"])
    with aux.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM geo_holds").fetchone()[0] == 0


def test_the_tripwire_writers_are_gone():
    assert not any(hasattr(gs, n) for n in ("hold", "release", "hold_written", "RATE_TRIPWIRE"))
    assert not any(hasattr(D.LOOP, n) for n in ("rate_days", "rate_max"))


def test_an_unreadable_hold_table_is_held(db):
    with db.write() as conn:
        conn.execute("ALTER TABLE geo_holds RENAME TO geo_holds_gone")
    assert gs.held(db)


def test_the_store_still_hands_a_hold_row_to_serving_fail_closed(db):
    from goldbot.engine import geo_wiring
    from tests.test_geo_wiring import _served
    _served(db)
    _hold_row(db)
    p = geo_wiring.AuxGeoStore(db, gate=lambda: (True, "t"), psi_capped=lambda: False).serving()
    assert p is not None and p.held
