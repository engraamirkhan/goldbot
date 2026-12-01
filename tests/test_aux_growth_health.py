"""Health `aux_growth` (goldbot/ops/checks/aux_growth.py, BACKLOG 288 (1)): aux.db size and the growth of the
append-only `exploration_feature_vectors` (no trim; since quant F4 the engine's shadow scorer writes to it too).

WARN above AUX_WARN_BYTES or above VECTORS_DAY_WARN rows in the last 24 h; ok otherwise, with the size, the 24 h and
7-day counts. Absent without an aux.db or before the table has a row. Never FAIL (the `disk` check owns a full disk)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import exploration
from goldbot.ops.checks import aux_growth as A

NOW = pd.Timestamp("2026-12-03 12:00", tz="UTC")


def _db(tmp_path: Path) -> Any:
    return exploration.ledger_db(str(tmp_path))


def _vectors(db: Any, n: int, at: pd.Timestamp, start: int = 0) -> None:
    """`n` vectors recorded at `at` (one second apart), as feature_snapshots.store_vector writes them."""
    with db.write() as conn:
        for i in range(n):
            conn.execute("INSERT INTO exploration_feature_vectors (sha256, feature_version, n_columns, features, "
                         "recorded_ns) VALUES (?, 'fv1', 1, ?, ?)",
                         (f"{start + i:064d}", json.dumps({"x": start + i}), int(at.value) + i * 1_000_000_000))


def _ctx(tmp_path: Path) -> Any:
    return SimpleNamespace(state_dir=tmp_path, now=NOW)


def test_absent_without_an_aux_db_or_before_the_first_vector(tmp_path):
    assert not A.vectors_stored(_ctx(tmp_path))
    _db(tmp_path)
    assert not A.vectors_stored(_ctx(tmp_path))


def test_ok_with_size_and_the_24h_and_7_day_counts(tmp_path):
    db = _db(tmp_path)
    _vectors(db, 30, NOW - pd.Timedelta(days=5))
    _vectors(db, 12, NOW - pd.Timedelta(hours=3), start=100)
    ctx = _ctx(tmp_path)
    assert A.vectors_stored(ctx)
    c = A.check_aux_growth(ctx)
    assert c.name == "aux_growth" and c.status == "ok", c
    assert "42 rows" in c.reason and "12 in 24 h" in c.reason and "6/day over 7 days" in c.reason
    assert "MB" in c.reason


def test_rows_since_counts_exactly_at_the_boundary(tmp_path):
    db = _db(tmp_path)
    _vectors(db, 10, NOW - pd.Timedelta(hours=30))
    _vectors(db, 7, NOW - pd.Timedelta(hours=24), start=50)        # the first one exactly 24 h old
    con = sqlite3.connect(f"file:{tmp_path / 'aux.db'}?mode=ro", uri=True)
    try:
        assert A.rows_since(con, int((NOW - pd.Timedelta(hours=24)).value)) == 7
        assert A.rows_since(con, int((NOW - pd.Timedelta(hours=31)).value)) == 17
        assert A.rows_since(con, int(NOW.value)) == 0
    finally:
        con.close()


def test_warn_above_the_daily_row_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "VECTORS_DAY_WARN", 5)
    db = _db(tmp_path)
    _vectors(db, 6, NOW - pd.Timedelta(hours=2))
    c = A.check_aux_growth(_ctx(tmp_path))
    assert c.status == "warn" and "6 in 24 h" in c.reason and "budget 5/day" in c.reason
    assert "RUNBOOK" in c.reason


def test_warn_above_the_size_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "AUX_WARN_BYTES", 1000)
    db = _db(tmp_path)
    _vectors(db, 1, NOW - pd.Timedelta(days=2))
    c = A.check_aux_growth(_ctx(tmp_path))
    assert c.status == "warn" and "budget" in c.reason


@pytest.mark.parametrize("budget", ["VECTORS_DAY_WARN", "AUX_WARN_BYTES"])
def test_never_fails(tmp_path, monkeypatch, budget):
    monkeypatch.setattr(A, budget, 0)
    db = _db(tmp_path)
    _vectors(db, 3, NOW - pd.Timedelta(hours=1))
    assert A.check_aux_growth(_ctx(tmp_path)).status != "fail"


def test_the_budgets_are_the_measured_ones():
    """Brain, 2026-12-01 (read-only): aux.db 78 MB on a 48 GB disk with 33 GB free; the nightly snapshot job wrote
    354-600 vectors a day (about 8 KB each), the engine's scorer at most one per distinct (timeframe, decision), measured
    at <= 365 a day on gold. Budgets: 2,000 rows a day (2x the measured worst case of ~1,000) and 1 GB."""
    assert A.VECTORS_DAY_WARN == 2_000 and A.AUX_WARN_BYTES == 1_000_000_000


def test_the_check_is_registered_and_does_not_page():
    from goldbot.ops import health
    assert "check_aux_growth" in health.__all__
    assert not health._alerting("aux_growth", "warn")       # weeks of headroom: a dashboard line, not a page
