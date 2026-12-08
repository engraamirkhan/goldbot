"""Quant ruling 2026-11-06 Q9: the health check warns when the cost of record's ICM (or any broker's) cells were last
measured more than 30 days ago (goldbot/ops/checks/feeds.py `check_cost_of_record`)."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from goldbot.ops.checks import feeds
from tests.test_health import make_ctx


def _record(folder: Path, end: str, *, version: str = "cor-a.1", v3: bool = False, default: bool = True,
            cells: str = "cells:\n  icm: {}\n  vantage: {}\n  icm:EURUSD: {}\n") -> Path:
    """One published table in `folder`: the basis default file (cost_of_record.yaml / _v3.yaml) or a versioned one."""
    folder.mkdir(parents=True, exist_ok=True)
    name = ("cost_of_record_v3.yaml" if v3 else "cost_of_record.yaml") if default else f"cost_of_record_{version}.yaml"
    basis = "basis: fill_to_research_bar\n" if v3 else ""
    f = folder / name
    f.write_text(f'version: {version}\n{basis}window_utc: ["2026-09-01T22:00:00+00:00", "{end}"]\n' + cells)
    return f


def _v1_cells(london: float, asia: float) -> str:
    """v1 cells: a screen charges round_trip_ci90[1]; asia is sparse (unpriceable, never counted)."""
    return ("cells:\n  icm:\n"
            f"    london: {{round_trip_ci90: [0.1, {london}], sparse: false}}\n"
            f"    asia: {{round_trip_ci90: [0.1, {asia}], sparse: true}}\n")


def _v3_cells(stop: float, target: float) -> str:
    """v3 cells: a screen charges charged_usd per (session, exit)."""
    return ("basis_note: test\ncells:\n  icm:\n    london:\n"
            f"      stop: {{charged_usd: {stop}, sparse: false}}\n"
            f"      target: {{charged_usd: {target}, sparse: false}}\n")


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


def test_a_newer_version_beside_the_pinned_one_is_judged_and_the_consumers_still_on_the_old_one_warn(tmp_path,
                                                                                                      monkeypatch):
    """Finding COST-OF-RECORD-STALE: the table in force for new pre-registrations is the newest of each basis; quant
    NO-GO F1 (2026-12-07): a default consumer still charging the pinned table keeps the line WARN."""
    ctx = make_ctx(tmp_path)
    _record(tmp_path, _ago(ctx, 38), version="cor-2026-10-31.2")
    _record(tmp_path, _ago(ctx, 31), version="cor-2026-11-15.5", v3=True)
    _dir(monkeypatch, tmp_path)
    assert feeds.check_cost_of_record(ctx).status == "warn"
    _record(tmp_path, _ago(ctx, 10), version="cor-2026-12-02.1", default=False)
    _record(tmp_path, _ago(ctx, 10), version="cor-2026-11-15.6", v3=True, default=False)
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "warn", c.reason
    assert "research.discovery.cost_of_record charges cor-2026-11-15.5, superseded by cor-2026-11-15.6" in c.reason
    assert "research.position COST_OF_RECORD" in c.reason and "superseded by cor-2026-12-02.1" in c.reason
    # the consumers' tables are aged too (age WARN applies to them)
    assert "v1 cor-2026-10-31.2 cells of icm, vantage last measured 38 d ago" in c.reason
    assert "v3 cor-2026-11-15.5 cells of icm, vantage last measured 31 d ago" in c.reason


def test_ok_requires_every_consumer_default_fresh(tmp_path, monkeypatch):
    """Quant NO-GO F1 option (a): judge the newest table of each basis AND every table a configured consumer
    resolves (arm_costs.yaml, research.discovery.cost_of_record, research.position, weekly_review). A superseded
    consumer table WARNs and counts its non-sparse cells charging less than the newest; nothing is re-pinned here."""
    ctx = make_ctx(tmp_path)
    (tmp_path / "arm_costs.yaml").write_text("round_trip_usd: 0.23\ncost_of_record: cost_of_record.yaml\n")
    _record(tmp_path, _ago(ctx, 20), version="cor-2026-10-31.2", cells=_v1_cells(london=0.20, asia=0.25))
    _record(tmp_path, _ago(ctx, 20), version="cor-2026-11-15.5", v3=True, cells=_v3_cells(stop=0.30, target=1.0))
    _dir(monkeypatch, tmp_path)
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "ok", c.reason       # every consumer charges the newest of its basis, all fresh
    newer = [_record(tmp_path, _ago(ctx, 5), version="cor-2026-12-02.1", default=False,
                     cells=_v1_cells(london=0.30, asia=0.40)),
             _record(tmp_path, _ago(ctx, 5), version="cor-2026-11-15.6", v3=True, default=False,
                     cells=_v3_cells(stop=0.25, target=1.5))]
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "warn"
    assert ("consumer arm_costs.yaml cost_of_record, research.position COST_OF_RECORD, weekly_review COST_OF_RECORD "
            "charges cor-2026-10-31.2, superseded by cor-2026-12-02.1; 1 non-sparse cells charge less than the newest"
            ) in c.reason, c.reason
    assert ("consumer arm_costs.yaml fill_to_bar_cost, research.discovery.cost_of_record charges cor-2026-11-15.5, "
            "superseded by cor-2026-11-15.6; 1 non-sparse cells charge less than the newest") in c.reason, c.reason
    assert "last measured" not in c.reason      # every table is within 30 d: the WARN is the supersession alone
    for f in newer:
        f.unlink()
    assert feeds.check_cost_of_record(ctx).status == "ok"


def test_a_consumer_resolving_no_published_table_warns(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path)
    (tmp_path / "arm_costs.yaml").write_text("cost_of_record: cost_of_record_gone.yaml\n")
    _record(tmp_path, _ago(ctx, 2), version="cor-a.1")
    _record(tmp_path, _ago(ctx, 2), version="cor-b.5", v3=True)
    _dir(monkeypatch, tmp_path)
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "warn" and "consumer arm_costs.yaml cost_of_record reads cost_of_record_gone.yaml" in c.reason


def test_a_version_tie_breaks_numerically_in_the_health_check(tmp_path, monkeypatch):
    """Quant F2: two tables of one basis with the same window: .10 is newer than .9."""
    ctx = make_ctx(tmp_path)
    _record(tmp_path, _ago(ctx, 2), version="cor-x.9")
    _record(tmp_path, _ago(ctx, 2), version="cor-x.10", default=False)
    _record(tmp_path, _ago(ctx, 2), version="cor-b.5", v3=True)
    _dir(monkeypatch, tmp_path)
    c = feeds.check_cost_of_record(ctx)
    assert "charges cor-x.9, superseded by cor-x.10" in c.reason, c.reason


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


def test_a_table_measured_after_now_warns_as_future_dated(tmp_path, monkeypatch):
    """Quant 2-A 2026-12-08: a table whose measured_until is after now (a wrong window_utc) is no fresh table: WARN."""
    ctx = make_ctx(tmp_path)
    _record(tmp_path / "a", (ctx.now + pd.Timedelta(days=27)).isoformat(), version="cor-a.1")
    _record(tmp_path / "a", _ago(ctx, 5), version="cor-b.5", v3=True)
    _dir(monkeypatch, tmp_path / "a")
    c = feeds.check_cost_of_record(ctx)
    assert c.status == "warn" and "v1 cor-a.1 measured_until" in c.reason and "after now" in c.reason, c.reason
