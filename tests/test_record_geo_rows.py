"""scripts/research/record_geo_rows.py (research-director review 2026-12-11 item 2): the five geo-v1 serving rows are
NOT_TRIAL rows whose config_hash is each GEO row's k_id, written only once the card's K row is booked, a dry run by
default, linked to the K row and idempotent; once written, the five GEO rows enter at the load."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pandas as pd
import pytest

from goldbot.engine import exploration
from goldbot.research import arms, geo_v1
from goldbot.research import registry as R
from tests.test_geo_rows_enter import GEO_ROWS
from tests.test_geo_rows_enter import k_row as _any_k_row

_spec = importlib.util.spec_from_file_location("record_geo_rows", Path(__file__).resolve().parents[1] / "scripts"
                                               / "research" / "record_geo_rows.py")
assert _spec is not None and _spec.loader is not None
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


def k_row(loop: str | None = None) -> dict:
    """The K row as booked from this checkout: spec_sha and this checkout's loop_sha (or `loop`)."""
    from goldbot.research import geo_loop
    row = _any_k_row()
    cfg = {**row["config"], "loop_sha": geo_loop.loop_sha() if loop is None else loop}
    return {**row, "config": cfg, "config_hash": R.config_hash(cfg)}


def _registry(tmp_path: Path, *rows: dict) -> Path:
    reg = tmp_path / "research_registry.jsonl"
    reg.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return reg


def _rows(reg: Path) -> list[dict]:
    return [json.loads(x) for x in reg.read_text().splitlines() if x.strip()]


def test_without_the_k_row_the_script_refuses_and_writes_nothing(tmp_path):
    reg = _registry(tmp_path)
    for apply in (False, True):
        with pytest.raises(script.Refused, match="no geo-v1 K row"):
            script.record(reg, apply=apply)
    assert reg.read_text() == "" and not list(tmp_path.glob("*.lock"))
    assert script.main(["--registry", str(reg), "--apply"]) == 2


def test_a_dry_run_lists_the_five_rows_and_writes_nothing(tmp_path):
    reg = _registry(tmp_path, k_row())
    before = reg.read_text()
    assert script.record(reg) == sorted(GEO_ROWS)
    assert reg.read_text() == before


def test_apply_writes_five_not_trial_rows_linked_to_the_k_row_that_let_the_geo_rows_enter(tmp_path, monkeypatch):
    k = k_row()
    reg = _registry(tmp_path, k)
    assert script.record(reg, apply=True) == sorted(GEO_ROWS)
    written = _rows(reg)[1:]
    by_arm = {r["results"]["arm"]: r for r in written}
    assert sorted(by_arm) == sorted(GEO_ROWS)
    spec_rows = {a.id: a for a in arms.load_arms(exploration.SPEC_PATH, check_hash=False) if a.geo_policy}
    for arm, row in by_arm.items():
        assert row["status"] == R.NOT_TRIAL and row["trial"] is None and not R.is_trial(row)
        assert row["config_hash"] == spec_rows[arm].learning["k_id"]
        assert row["family"] == geo_v1.FAMILY and row["agent_id"] == "evaluator"
        assert row["feature_version"] == "n/a" and row["rationale"] == script.RATIONALE
        assert row["results"] == {"kind": "geo_row", "arm": arm, "k_parent": k["config_hash"],
                                  "spec_sha": geo_v1.spec_sha(geo_v1.SPEC), "loop_sha": k["config"]["loop_sha"]}
    assert R.TrialRegistry(reg).n_trials == 1                       # 0 K: the K row is the only trial
    monkeypatch.setattr(arms, "_now", lambda: pd.Timestamp("2026-12-15", tz="UTC"))
    loaded = {a.id: a.entry_refused for a in arms.load_arms(exploration.SPEC_PATH, registry=reg) if a.geo_policy}
    assert loaded == dict.fromkeys(GEO_ROWS, "")


def test_a_second_apply_writes_nothing(tmp_path):
    reg = _registry(tmp_path, k_row())
    script.record(reg, apply=True)
    before = reg.read_text()
    assert script.record(reg, apply=True) == []
    assert reg.read_text() == before


def test_a_k_row_of_another_spec_sha_is_refused(tmp_path):
    other = k_row()
    other["config"] = {**other["config"], "spec_sha": "0" * 64}
    with pytest.raises(script.Refused):
        script.record(_registry(tmp_path, other), apply=True)


def test_a_k_row_booked_with_another_loop_sha_is_refused_and_nothing_is_written(tmp_path):
    """Quant S6 ruling Q2: the serving rows are written only for a K row whose loop_sha is this checkout's loop."""
    reg = _registry(tmp_path, k_row(loop="l" * 64))
    before = reg.read_text()
    for apply in (False, True):
        with pytest.raises(script.Refused, match="loop_sha"):
            script.record(reg, apply=apply)
    assert reg.read_text() == before
    assert script.main(["--registry", str(reg), "--apply"]) == 2
