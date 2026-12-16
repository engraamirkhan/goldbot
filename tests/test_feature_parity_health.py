"""Health `parity:<model_version>` (goldbot/ops/checks/feature_parity.py; G7 red-team 2026-12-07 F7): per served
self-retrain model, the share of its scored candidates whose engine vector equals the nightly snapshot's on the
model's own inputs. aux.db built by the real migrations; vectors written through `feature_snapshots.store_vector`."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import exploration, shadow_scoring
from goldbot.ops.checks import feature_parity as fp
from goldbot.research import feature_snapshots as fs

NOW = pd.Timestamp("2026-12-07 12:00", tz="UTC")
INPUTS = ["ret_4", "d1_slope_ema20", "side"]


@pytest.fixture(autouse=True)
def _no_cache() -> None:
    fp._CACHE.clear()


@pytest.fixture(autouse=True)
def _sr_v2_open(request, monkeypatch) -> None:
    """These tests read the parity machinery on an sr-v2 model; the focus ruling 2026-12-15 closed sr-v2, so they
    run with it reopened (the closed case is pinned by test_a_closed_specs_model_has_no_parity_line)."""
    if request.node.name != "test_a_closed_specs_model_has_no_parity_line":
        from goldbot.ops import learning_contract
        monkeypatch.setattr(learning_contract, "CLOSED_SPECS",
                            {k: v for k, v in learning_contract.CLOSED_SPECS.items() if k != "sr-v2"})


def _model(tmp_path: Path, version: str = "sr-v2-icm-1", status: str = "shadow", inputs: list[str] | None = None,
           recorded_ns: int = 0) -> str:
    body = json.dumps({"inputs": inputs if inputs is not None else INPUTS, "coef": [0.0, 0.0, 0.0]})
    with exploration.ledger_db(str(tmp_path)).write() as conn:
        conn.execute(
            "INSERT INTO self_retrain_models (model_version, run_id, broker, arm_id, spec_version, status, "
            "status_reason, gate_pass, cutoff_ns, activation_ns, n_train, n_features, n_weights, model, oos, "
            "recorded_ns, status_ns, model_sha256, feature_versions) "
            "VALUES (?, 'run', 'icm', 'RBR15', 'sr-v2', ?, 't', 0, 0, 1, 300, 2, 3, ?, '{}', ?, 0, 'x', '[\"fv\"]')",
            (version, status, body, recorded_ns))
    return version


def _snap(**features: float | None) -> fs.Snapshot:
    base: dict[str, float | None] = {"ret_4": 0.001, "d1_slope_ema20": -0.5, "h4_adx14": 20.0}
    return fs.Snapshot(features={**base, **features}, feature_version="fv", available_utc_max=NOW)


def _candidate(tmp_path: Path, cid: str, served: fs.Snapshot, trained: fs.Snapshot | None, *,
               version: str = "sr-v2-icm-1", at: pd.Timestamp = NOW - pd.Timedelta(days=1),
               read_rule: str | None = fs.READ_RULE) -> None:
    with exploration.ledger_db(str(tmp_path)).write() as conn:
        ssha = fs.store_vector(conn, served)
        conn.execute("INSERT INTO exploration_model_scores (candidate_id, model_version, model_sha256, spec_version, "
                     "feature_version, vector_sha256, score, is_primary, decision_ns, scored_ns) "
                     "VALUES (?, ?, 'x', 'sr-v2', 'fv', ?, 0.5, 1, ?, ?)", (cid, version, ssha, int(at.value),
                                                                          int(at.value)))
        if trained is not None:
            tsha = fs.store_vector(conn, trained)
            conn.execute("INSERT INTO exploration_feature_snapshots (candidate_id, status, vector_sha256, decision_ns, "
                         "available_utc_max_ns, bars_as_of_ns, pit, nominal_minutes, detail, recorded_ns, read_rule) "
                         "VALUES (?, 'ok', ?, ?, ?, ?, 'written', 0, NULL, 0, ?)",
                         (cid, tsha, int(at.value), int(at.value), int(NOW.value), read_rule))


def _check(tmp_path: Path) -> list[Any]:
    return fp.check_feature_parity(SimpleNamespace(state_dir=tmp_path, now=NOW))  # type: ignore[arg-type]


def test_every_joined_candidate_equal_on_the_models_inputs_is_ok_with_the_counts(tmp_path):
    _model(tmp_path)
    for i in range(100):
        _candidate(tmp_path, f"c{i}", _snap(ret_4=0.001 * i), _snap(ret_4=0.001 * i))
    [row] = _check(tmp_path)
    assert row.name == "parity:sr-v2-icm-1" and row.status == "ok"
    assert "100 of 100" in row.reason and "its 2 inputs" in row.reason and "100 on all columns" in row.reason


def test_below_99_percent_on_the_inputs_warns_and_names_the_worst_columns(tmp_path):
    """The live failure mode: the engine vector misses the decision bar's last minute (ret_4) or reads another
    feed's old minutes (d1 context): 2 of 100 differ, so 98 % < 99 %."""
    _model(tmp_path)
    for i in range(98):
        _candidate(tmp_path, f"c{i}", _snap(ret_4=0.001 * i), _snap(ret_4=0.001 * i))
    _candidate(tmp_path, "x1", _snap(ret_4=0.002), _snap(ret_4=0.0025))
    _candidate(tmp_path, "x2", _snap(ret_4=0.002, d1_slope_ema20=-0.501), _snap(ret_4=0.0025))
    [row] = _check(tmp_path)
    assert row.status == "warn" and "98 of 100" in row.reason and "(98.0%" in row.reason
    assert "worst: ret_4 2, d1_slope_ema20 1" in row.reason


def test_a_column_the_model_does_not_read_never_fails_its_parity_but_shows_in_the_full_count(tmp_path):
    _model(tmp_path)
    for i in range(10):
        _candidate(tmp_path, f"c{i}", _snap(h4_adx14=21.0), _snap())
    [row] = _check(tmp_path)
    assert row.status == "ok" and "10 of 10" in row.reason and "0 on all columns" in row.reason


def test_differences_inside_the_tolerance_match_and_a_missing_value_matches_only_a_missing_value():
    assert fp.same(1.0, 1.0 + 5e-7) and not fp.same(1.0, 1.0 + 5e-6)
    assert fp.same(1e-9, 2e-9)                       # scaled by max(1, |a|, |b|): tiny values are absolute
    assert fp.same(None, None) and fp.same(float("nan"), None)
    assert not fp.same(None, 0.0) and not fp.same(0.0, None)


def test_no_joined_candidate_is_ok_and_demoted_or_superseded_models_get_no_row(tmp_path):
    _model(tmp_path, "sr-v2-icm-new", recorded_ns=2)
    _model(tmp_path, "sr-v2-icm-old", status="demoted", recorded_ns=1)
    _candidate(tmp_path, "c0", _snap(), None, version="sr-v2-icm-new")          # snapshot not built yet
    _candidate(tmp_path, "c1", _snap(ret_4=9.0), _snap(), version="sr-v2-icm-old")
    [row] = _check(tmp_path)
    assert row.name == "parity:sr-v2-icm-new" and row.status == "ok" and "no scored candidate" in row.reason


def test_candidates_outside_the_window_are_not_counted(tmp_path):
    _model(tmp_path)
    _candidate(tmp_path, "old", _snap(ret_4=9.0), _snap(), at=NOW - pd.Timedelta(days=fp.WINDOW_D + 1))
    _candidate(tmp_path, "new", _snap(), _snap())
    [row] = _check(tmp_path)
    assert row.status == "ok" and "1 of 1" in row.reason


def test_a_model_without_stored_inputs_is_judged_on_every_column(tmp_path):
    _model(tmp_path, inputs=[])
    _candidate(tmp_path, "c0", _snap(h4_adx14=21.0), _snap())
    [row] = _check(tmp_path)
    assert row.status == "warn" and "every column" in row.reason and "h4_adx14 1" in row.reason


def test_an_unreadable_aux_db_warns_and_never_raises(tmp_path):
    rows = _check(tmp_path / "missing")
    assert [(r.name, r.status) for r in rows] == [("parity", "warn")]


def test_the_served_statuses_are_the_scorers():
    assert fp.SERVED == shadow_scoring.SERVED_STATUSES


def test_the_row_reports_the_newest_days_share_beside_the_window_so_a_fix_shows_before_the_window_clears(tmp_path):
    """ENG-FEATURE-PARITY passes on a trading day (docs/data/feature-parity-rc3.md): the 7-day share still counts
    the days before a fix and keeps the status, while the newest day with joined candidates shows the day's own share."""
    _model(tmp_path)
    for i in range(3):
        _candidate(tmp_path, f"old{i}", _snap(d1_slope_ema20=-0.6), _snap(), at=NOW - pd.Timedelta(days=3, hours=i))
    for i in range(5):
        _candidate(tmp_path, f"new{i}", _snap(), _snap(), at=NOW - pd.Timedelta(days=1, hours=i))
    [row] = _check(tmp_path)
    assert row.status == "warn" and "5 of 8" in row.reason
    assert f"newest day 2026-12-06 ({fs.READ_RULE} snapshots): 5 of 5 (100.0%)" in row.reason


def test_one_day_of_joins_needs_no_separate_day_figure(tmp_path):
    _model(tmp_path)
    for i in range(3):
        _candidate(tmp_path, f"c{i}", _snap(), _snap())
    [row] = _check(tmp_path)
    assert row.status == "ok" and "newest day" not in row.reason


def test_the_newest_day_counts_only_current_read_rule_rows(tmp_path):
    """Quant C3 (review of RC3): the newest-day figure is the pass read, so it counts only snapshots built under the
    current read rule (feature_snapshots.READ_RULE); the 7-day window keeps every row and the status."""
    _model(tmp_path)
    _candidate(tmp_path, "early", _snap(), _snap(), at=NOW - pd.Timedelta(days=3))
    for i in range(2):
        _candidate(tmp_path, f"r1-{i}", _snap(d1_slope_ema20=-0.6), _snap(), at=NOW - pd.Timedelta(days=1, hours=i),
                   read_rule="engine_read-1")
    for i in range(3):
        _candidate(tmp_path, f"r2-{i}", _snap(), _snap(), at=NOW - pd.Timedelta(days=1, hours=i + 2))
    [row] = _check(tmp_path)
    assert row.status == "warn" and "4 of 6" in row.reason
    assert f"newest day 2026-12-06 ({fs.READ_RULE} snapshots): 3 of 3 (100.0%)" in row.reason


def test_a_closed_specs_model_has_no_parity_line(tmp_path):
    """Focus ruling 2026-12-15: sr-v2 is closed, so its model is watched by nobody and has no parity line."""
    from goldbot.ops import learning_contract
    assert "sr-v2" in learning_contract.CLOSED_SPECS
    _model(tmp_path)
    for i in range(5):
        _candidate(tmp_path, f"c{i}", _snap(), _snap())
    assert [r for r in _check(tmp_path) if r.name.startswith("parity:sr-v2")] == []
