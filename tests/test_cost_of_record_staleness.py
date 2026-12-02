"""Quant ruling 2026-11-06 Q9: the health check warns when the cost of record's ICM (or any broker's) cells were last
measured more than 30 days ago (goldbot/ops/checks/feeds.py `check_cost_of_record`)."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from goldbot.ops.checks import feeds
from tests.test_health import make_ctx


def _record(tmp_path: Path, end: str) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    f = tmp_path / "cost_of_record.yaml"
    f.write_text(f'version: v\nwindow_utc: ["2026-09-01T22:00:00+00:00", "{end}"]\ncells:\n  icm: {{}}\n  vantage: {{}}\n')
    return f


def _paths(monkeypatch, v1: Path, v3: Path) -> None:
    monkeypatch.setattr(feeds, "COST_OF_RECORD_PATHS", {"v1": v1, "v3": v3})


def test_icm_cells_older_than_thirty_days_warn_and_fresh_ones_pass(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path)
    fresh = _record(tmp_path / "v3", (ctx.now - pd.Timedelta(days=29)).isoformat())
    _paths(monkeypatch, _record(tmp_path, (ctx.now - pd.Timedelta(days=31)).isoformat()), fresh)
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "warn" and "v1 cells of icm, vantage last measured 31 d ago" in c.reason
    _paths(monkeypatch, _record(tmp_path, (ctx.now - pd.Timedelta(days=29)).isoformat()), fresh)
    assert feeds.check_cost_of_record(ctx).status == "ok"


def test_a_stale_v3_table_the_research_default_warns_even_when_v1_is_fresh(tmp_path, monkeypatch):
    """Diagnostics 2026-12-02: the check watched v1 only, while research charges v3 (research.cost_of_record)."""
    ctx = make_ctx(tmp_path)
    _paths(monkeypatch, _record(tmp_path, (ctx.now - pd.Timedelta(days=2)).isoformat()),
           _record(tmp_path / "v3", (ctx.now - pd.Timedelta(days=40)).isoformat()))
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "warn" and "v3 cells of icm, vantage last measured 40 d ago" in c.reason
    assert "v1" not in c.reason


def test_the_stale_message_points_at_a_pr_never_at_a_command_that_overwrites_config(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path)
    old = (ctx.now - pd.Timedelta(days=60)).isoformat()
    _paths(monkeypatch, _record(tmp_path, old), _record(tmp_path / "v3", old))
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "warn" and c.reason.endswith(
        "publish a new version (.N+1, a new file; an existing version is never rewritten) via PR (ADR 0064, ADR 0084 "
        "point 6); lines pinned to an older version keep charging it until re-pinned")
    assert "python -m" not in c.reason and "rebuild" not in c.reason


def test_an_unreadable_cost_of_record_warns(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path)
    _paths(monkeypatch, _record(tmp_path, (ctx.now - pd.Timedelta(days=2)).isoformat()), tmp_path / "missing.yaml")
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "warn" and "v3 unreadable" in c.reason


def test_the_repositorys_cost_of_record_tables_are_readable_and_v3_is_the_research_default():
    from goldbot.config import ROOT, load_settings
    assert all(p.exists() for p in feeds.COST_OF_RECORD_PATHS.values())
    assert feeds.COST_OF_RECORD_PATHS["v3"] == (ROOT / load_settings().research.discovery.cost_of_record).resolve()
