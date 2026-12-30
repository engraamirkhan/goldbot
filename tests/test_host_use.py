"""host_use: one stored row a week of the brain's 7-day 95th percentiles (BRAIN-IDLE-RECLAIM), so the trend can be read."""
from __future__ import annotations

import sqlite3
import stat
from pathlib import Path

import pandas as pd

from goldbot.ops import health, host_use
from goldbot.ops.checks import host_idle as HI
from tests.test_health import make_ctx
from tests.test_host_idle_health import _week

MON = pd.Timestamp("2026-12-28T00:05:00Z")


def _pass(tmp_path: Path, now: pd.Timestamp, cpu: float = 5.0, n: int = 1008) -> health.Check:
    c = health.check_host_idle(make_ctx(tmp_path, now=now, usage_reader=lambda t: _week(cpu=cpu, n=n, end=now)))
    assert c is not None
    return c


def test_the_first_measured_pass_of_a_week_is_kept_and_the_rest_are_not(tmp_path):
    _pass(tmp_path, MON, cpu=5.0)
    _pass(tmp_path, MON + pd.Timedelta(days=6, hours=23), cpu=9.0)
    _pass(tmp_path, MON + pd.Timedelta(days=7), cpu=7.0)
    rows = host_use.weeks(tmp_path)
    assert [(f"{r.week}", r.cpu, r.memory, r.network, r.samples) for r in rows] == [
        ("2026-12-28", 5.0, 12.0, 0.01, 1008), ("2027-01-04", 7.0, 12.0, 0.01, 1008)]
    assert rows[0].measured == MON
    assert stat.S_IMODE((tmp_path / "health_outages.db").stat().st_mode) == 0o600


def test_a_week_without_a_full_history_waits_for_one(tmp_path):
    assert _pass(tmp_path, MON, n=500).reason.startswith("can't check")
    assert host_use.weeks(tmp_path) == [] and not (tmp_path / "health_outages.db").exists()
    _pass(tmp_path, MON + pd.Timedelta(days=2))
    assert [r.measured for r in host_use.weeks(tmp_path)] == [MON + pd.Timedelta(days=2)]


def test_a_row_that_cannot_be_stored_is_said_and_never_changes_the_verdict(tmp_path):
    assert "not stored" not in _pass(tmp_path, MON).reason
    (tmp_path / "health_outages.db").write_text("not a database, but long enough to be read as one" * 20)
    c = _pass(tmp_path, MON, cpu=50.0)
    assert c.status == "ok" and "weekly value not stored" in c.reason
    assert _pass(tmp_path, MON).status == "warn"


def test_the_trend_can_be_read(tmp_path, capsys):
    assert host_use.main(["--state-dir", str(tmp_path)]) == 0
    assert "no week stored" in capsys.readouterr().out
    _pass(tmp_path, MON)
    assert host_use.main(["--state-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "2026-12-28" in out and "5.0" in out and f"{HI.LIMIT_PCT:.0f}%" in out


def test_other_tables_of_the_store_are_kept(tmp_path):
    from goldbot.ops import reclaim
    reclaim.mark(tmp_path, "icm-demo", "provider-stopped", now=MON)
    _pass(tmp_path, MON)
    assert list(reclaim.marked(tmp_path)) == ["icm-demo"]
    con = sqlite3.connect(tmp_path / "health_outages.db")
    assert con.execute("SELECT COUNT(*) FROM host_use_weekly").fetchone() == (1,)
