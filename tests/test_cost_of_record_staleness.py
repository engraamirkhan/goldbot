"""Quant ruling 2026-11-06 Q9: the health check warns when the cost of record's ICM (or any broker's) cells were last
measured more than 30 days ago (goldbot/ops/checks/feeds.py `check_cost_of_record`)."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from goldbot.ops.checks import feeds
from tests.test_health import make_ctx


def _record(folder: Path, end: str, *, version: str = "cor-a.1", v3: bool = False, default: bool = True) -> Path:
    """One published table in `folder`: the basis default file (cost_of_record.yaml / _v3.yaml) or a versioned one."""
    folder.mkdir(parents=True, exist_ok=True)
    name = ("cost_of_record_v3.yaml" if v3 else "cost_of_record.yaml") if default else f"cost_of_record_{version}.yaml"
    basis = "basis: fill_to_research_bar\n" if v3 else ""
    f = folder / name
    f.write_text(f'version: {version}\n{basis}window_utc: ["2026-09-01T22:00:00+00:00", "{end}"]\n'
                 "cells:\n  icm: {}\n  vantage: {}\n  icm:EURUSD: {}\n")
    return f


def _dir(monkeypatch, folder: Path) -> None:
    monkeypatch.setattr(feeds, "COST_OF_RECORD_DIR", folder)


def _ago(ctx, days: float) -> str:
    return (ctx.now - pd.Timedelta(days=days)).isoformat()


def test_icm_cells_older_than_thirty_days_warn_and_fresh_ones_pass(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path)
    _record(tmp_path / "a", _ago(ctx, 31), version="cor-a.1")
    _record(tmp_path / "a", _ago(ctx, 29), version="cor-b.5", v3=True)
    _dir(monkeypatch, tmp_path / "a")
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "warn" and "v1 cor-a.1 cells of icm, vantage last measured 31 d ago" in c.reason
    _record(tmp_path / "b", _ago(ctx, 29), version="cor-a.1")
    _record(tmp_path / "b", _ago(ctx, 29), version="cor-b.5", v3=True)
    _dir(monkeypatch, tmp_path / "b")
    assert feeds.check_cost_of_record(ctx).status == "ok"


def test_a_newer_version_beside_the_pinned_one_clears_the_warning_and_names_both(tmp_path, monkeypatch):
    """Finding COST-OF-RECORD-STALE: the pinned defaults may age; the table in force for new pre-registrations is
    the newest of each basis, and a newer version published beside the pinned one is what clears the line."""
    ctx = make_ctx(tmp_path)
    _record(tmp_path, _ago(ctx, 38), version="cor-2026-10-31.2")
    _record(tmp_path, _ago(ctx, 31), version="cor-2026-11-15.5", v3=True)
    _dir(monkeypatch, tmp_path)
    assert feeds.check_cost_of_record(ctx).status == "warn"
    _record(tmp_path, _ago(ctx, 10), version="cor-2026-12-02.1", default=False)
    _record(tmp_path, _ago(ctx, 10), version="cor-2026-11-15.6", v3=True, default=False)
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "ok", c.reason
    assert "v1 cor-2026-12-02.1 10 d" in c.reason and "v3 cor-2026-11-15.6 10 d" in c.reason
    assert "cor-2026-10-31.2" in c.reason and "cor-2026-11-15.5" in c.reason      # still loadable for their pins


def test_a_stale_v3_table_the_research_default_warns_even_when_v1_is_fresh(tmp_path, monkeypatch):
    """Diagnostics 2026-12-02: the check watched v1 only, while research charges v3 (research.cost_of_record)."""
    ctx = make_ctx(tmp_path)
    _record(tmp_path, _ago(ctx, 2), version="cor-a.1")
    _record(tmp_path, _ago(ctx, 40), version="cor-b.5", v3=True)
    _dir(monkeypatch, tmp_path)
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "warn" and "v3 cor-b.5 cells of icm, vantage last measured 40 d ago" in c.reason
    assert "v1 cor-a.1 cells" not in c.reason


def test_the_stale_message_points_at_a_pr_never_at_a_command_that_overwrites_config(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path)
    _record(tmp_path, _ago(ctx, 60), version="cor-a.1")
    _record(tmp_path, _ago(ctx, 60), version="cor-b.5", v3=True)
    _dir(monkeypatch, tmp_path)
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "warn" and c.reason.endswith(
        "publish a new version (.N+1, a new file; an existing version is never rewritten) via PR (ADR 0064, ADR 0084 "
        "point 6); lines pinned to an older version keep charging it until re-pinned")
    assert "python -m" not in c.reason and "rebuild" not in c.reason


def test_an_unreadable_or_missing_cost_of_record_warns(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path)
    _record(tmp_path, _ago(ctx, 2), version="cor-a.1")
    _dir(monkeypatch, tmp_path)
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "warn" and "v3: none published" in c.reason
    (tmp_path / "cost_of_record_v3.yaml").write_text("version: [")
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "warn" and "cost_of_record_v3.yaml unreadable" in c.reason


def test_the_repositorys_cost_of_record_tables_are_readable_and_v3_is_the_research_default():
    from goldbot.config import ROOT, load_settings
    assert all(p.exists() for p in feeds.COST_OF_RECORD_PATHS.values())
    assert feeds.COST_OF_RECORD_PATHS["v3"] == (ROOT / load_settings().research.discovery.cost_of_record).resolve()
    assert feeds.COST_OF_RECORD_DIR == (ROOT / "config").resolve()
