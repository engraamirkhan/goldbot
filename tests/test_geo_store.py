"""geo-v1 store (aux migration 56; geo-v1 architecture section 2, slice S2): append-only artifacts with a verified
sha, a serving pointer that only ever re-points, and a rebuild that reproduces the logged artifact."""
from __future__ import annotations

import json
import sqlite3

import lightgbm as lgb
import numpy as np
import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.research import geo_store as gs

NOW = pd.Timestamp("2026-12-11 23:40", tz="UTC")
COLS = ("x0", "x1", "tpl")


def _heads(seed: int = 7, rounds: int = 5) -> dict[str, str]:
    rng = np.random.default_rng(seed)
    X = rng.normal(size=(300, len(COLS)))
    y = X[:, 0] * 0.5 + rng.normal(scale=0.1, size=300)
    params = {"objective": "regression", "num_leaves": 4, "min_data_in_leaf": 10, "learning_rate": 0.1,
              "verbose": -1, "seed": seed, "deterministic": True, "num_threads": 1}
    b = lgb.train(params, lgb.Dataset(X, y, feature_name=list(COLS)), num_boost_round=rounds)
    return {"mean": b.model_to_string()}


def _model(parent: str | None = None, *, kind: gs.Kind = "refit", cutoff_ns: int = 1, seed: int = 7,
           columns: tuple[str, ...] = COLS) -> gs.GeoModel:
    return gs.build(heads=_heads(seed), columns=columns, parent_sha=parent, kind=kind, spec_version="geo-v1",
                    feature_version="f1", data_cutoff_ns=cutoff_ns, rows_sha="r" * 64, seed=seed, code_sha="c" * 40,
                    report={"note": "test"})


@pytest.fixture
def db(tmp_path) -> Database:
    return Database(tmp_path / "aux.db", "aux")


def test_put_then_load_round_trips_the_artifact(db):
    m = _model()
    sha = gs.put(db, m, now=NOW)
    assert sha == m.model_sha == gs.body_sha(m.body)
    got = gs.load(db, sha)
    assert got == m


def test_load_refuses_sha_mismatch(db):
    m = _model()
    gs.put(db, m, now=NOW)
    # a body edited behind the store's back (the append-only trigger stops UPDATE, so plant it in a fresh row)
    forged = m.body.replace('"f1"', '"f2"')
    with db.write() as c:
        c.execute("INSERT INTO geo_models (model_sha, parent_sha, kind, spec_version, feature_version, columns_json, "
                  "data_cutoff_ns, rows_sha, seed, code_sha, body, report_json, written_ns) "
                  "SELECT 'f' || substr(model_sha, 2), parent_sha, kind, spec_version, feature_version, columns_json, "
                  "data_cutoff_ns + 1, rows_sha, seed, code_sha, ?, report_json, written_ns FROM geo_models", (forged,))
        bad = c.execute("SELECT model_sha FROM geo_models WHERE body = ?", (forged,)).fetchone()[0]
    with pytest.raises(gs.GeoArtifactError, match="sha"):
        gs.load(db, bad)


def test_load_refuses_a_missing_artifact(db):
    with pytest.raises(gs.GeoArtifactError, match="missing"):
        gs.load(db, "0" * 64)


def test_build_refuses_more_than_40_columns():
    with pytest.raises(ValueError, match="40"):
        _model(columns=tuple(f"c{i}" for i in range(41)))


def test_load_refuses_a_stored_body_over_the_column_cap(db):
    m = _model()
    wide = m.body.replace('"columns":["x0","x1","tpl"]',
                          '"columns":[' + ",".join(f'"c{i}"' for i in range(41)) + "]")
    sha = gs.body_sha(wide)
    with db.write() as c:
        c.execute("INSERT INTO geo_models (model_sha, parent_sha, kind, spec_version, feature_version, columns_json, "
                  "data_cutoff_ns, rows_sha, seed, code_sha, body, report_json, written_ns) "
                  "VALUES (?, NULL, 'refit', 'geo-v1', 'f1', '[]', 9, 'r', 1, 'c', ?, '{}', 1)", (sha, wide))
    with pytest.raises(gs.GeoArtifactError, match="40"):
        gs.load(db, sha)


@pytest.mark.parametrize("table", ["geo_models", "geo_serving", "geo_decisions", "geo_suspended"])
def test_tables_refuse_update_and_delete(db, table):
    m = _model()
    gs.put(db, m, now=NOW)
    gs.promote(db, m.model_sha, reason="first", now=NOW)
    gs.suspend(db, m.model_sha, rule="kill_e", detail="e=21", now=NOW)
    with db.write() as c:
        c.execute("INSERT INTO geo_decisions (candidate_id, account_id, arm_id, model_sha, role, template, size_scale, "
                  "propensity, written_ns, body) VALUES ('c1', 'icm-demo', 'A', ?, 'model', 1, 1.0, 0.72, 1, '{}')",
                  (m.model_sha,))
    for stmt in (f"UPDATE {table} SET written_ns = 0", f"DELETE FROM {table}"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"), db.write() as c:
            c.execute(stmt)


def test_put_twice_writes_one_artifact(db):
    m = _model()
    gs.put(db, m, now=NOW)
    gs.put(db, m, now=NOW + pd.Timedelta(minutes=1))
    with db.connection() as c:
        assert c.execute("SELECT COUNT(*) FROM geo_models").fetchone()[0] == 1


def test_one_artifact_per_slot_kind_parent_and_cutoff(db):
    a = _model(seed=1)
    gs.put(db, a, now=NOW)
    assert gs.slot_artifact(db, kind="refit", parent_sha=None, data_cutoff_ns=1) == a.model_sha
    with pytest.raises(gs.GeoArtifactError, match="slot"):
        gs.put(db, _model(seed=2), now=NOW)


def test_missing_pointer_serves_nothing(db):
    gs.put(db, _model(), now=NOW)
    assert gs.serving(db) is None


def test_unreadable_store_serves_nothing(tmp_path):
    db = Database(tmp_path / "aux.db", "aux")
    with db.connection() as c:
        c.execute("DROP TABLE geo_serving")
    assert gs.serving(db) is None


def test_promote_points_serving_at_the_model(db):
    m = _model()
    gs.put(db, m, now=NOW)
    gs.promote(db, m.model_sha, reason="gate", now=NOW)
    p = gs.serving(db)
    assert p is not None and p.model_sha == m.model_sha and p.action == "promote" and not p.weekly_only


def test_promote_refuses_an_artifact_not_in_the_store(db):
    with pytest.raises(gs.GeoArtifactError, match="missing"):
        gs.promote(db, "a" * 64, reason="x", now=NOW)


def test_rollback_repoints_to_parent_sha(db):
    parent = _model()
    gs.put(db, parent, now=NOW)
    gs.promote(db, parent.model_sha, reason="gate", now=NOW)
    child = _model(parent.model_sha, kind="finetune", cutoff_ns=2, seed=8)
    gs.put(db, child, now=NOW)
    gs.promote(db, child.model_sha, reason="beat parent", now=NOW)
    to = gs.revert(db, reason="harm e>20", now=NOW + pd.Timedelta(hours=1))
    p = gs.serving(db)
    assert to == parent.model_sha and p is not None and p.model_sha == parent.model_sha and p.action == "revert"


def test_revert_without_a_parent_closes_serving(db):
    m = _model()
    gs.put(db, m, now=NOW)
    gs.promote(db, m.model_sha, reason="gate", now=NOW)
    assert gs.revert(db, reason="harm", now=NOW) is None
    assert gs.serving(db) is None


def test_reverts_are_counted_in_a_7_day_window(db):
    parent = _model()
    gs.put(db, parent, now=NOW)
    gs.promote(db, parent.model_sha, reason="gate", now=NOW - pd.Timedelta(days=9))
    for i, at in enumerate((NOW - pd.Timedelta(days=8), NOW - pd.Timedelta(days=1))):
        child = _model(parent.model_sha, kind="finetune", cutoff_ns=10 + i, seed=20 + i)
        gs.put(db, child, now=at)
        gs.promote(db, child.model_sha, reason="x", now=at)
        gs.revert(db, reason="harm", now=at + pd.Timedelta(minutes=1))
    assert gs.reverts_since(db, NOW - pd.Timedelta(days=7)) == 1


def test_freeze_is_weekly_only_until_a_later_refit_is_promoted(db):
    m = _model()
    gs.put(db, m, now=NOW)
    gs.promote(db, m.model_sha, reason="gate", now=NOW)
    gs.freeze(db, reason="2 reverts in 7 days", now=NOW + pd.Timedelta(minutes=1))
    p = gs.serving(db)
    assert p is not None and p.weekly_only and p.model_sha == m.model_sha
    r = _model(m.model_sha, kind="refit", cutoff_ns=3, seed=9)
    gs.put(db, r, now=NOW)
    gs.promote(db, r.model_sha, reason="weekly refit", now=NOW + pd.Timedelta(days=3))
    p2 = gs.serving(db)
    assert p2 is not None and not p2.weekly_only


def test_a_weekly_only_pointer_always_carries_its_freeze_time(db):
    """SRE re-verify S7 N5: `weekly_only` without `frozen_ns` would give a bare `weekly_only` reason, which the
    learning contract cannot date (GEO_FINETUNE_DATED) and judges as normal at once. The pointer refuses it."""
    from pydantic import ValidationError
    with pytest.raises(ValidationError, match="frozen_ns"):
        gs.Pointer(model_sha="s" * 64, seq=1, action="promote", weekly_only=True)
    m = _model()
    gs.put(db, m, now=NOW)
    gs.promote(db, m.model_sha, reason="gate", now=NOW)
    gs.freeze(db, reason="2 reverts in 7 days", now=NOW + pd.Timedelta(minutes=1))
    p = gs.serving(db)
    assert p is not None and p.frozen_ns == int((NOW + pd.Timedelta(minutes=1)).value)


def test_suspension_state_reads_clear_suspended_and_unread(tmp_path):
    db = Database(tmp_path / "aux.db", "aux")
    assert gs.suspension_state(db) == "clear"
    gs.suspend(db, "a" * 64, rule="kill_e", detail="e=21", now=NOW)
    assert gs.suspension_state(db) == "suspended"
    with db.connection() as c:
        c.execute("DROP TABLE geo_suspended")
    assert gs.suspension_state(db) == "unread"


def test_rebuild_from_logged_rows_seed_and_settings_is_identical(db):
    rng = np.random.default_rng(0)
    rows = pd.DataFrame({"x0": rng.normal(size=200), "x1": rng.normal(size=200), "tpl": rng.integers(0, 8, 200)})

    def fit(rows: pd.DataFrame, seed: int) -> dict[str, str]:
        params = {"objective": "regression", "num_leaves": 4, "min_data_in_leaf": 10, "verbose": -1, "seed": seed,
                  "deterministic": True, "num_threads": 1}
        y = rows["x0"].to_numpy() * 0.3
        return {"mean": lgb.train(params, lgb.Dataset(rows[list(COLS)], y), num_boost_round=4).model_to_string()}

    m = gs.build(heads=fit(rows, 11), columns=COLS, parent_sha=None, kind="refit", spec_version="geo-v1",
                 feature_version="f1", data_cutoff_ns=5, rows_sha=gs.rows_sha(rows), seed=11, code_sha="c" * 40,
                 report={})
    gs.put(db, m, now=NOW)
    stored = gs.load(db, m.model_sha)
    assert gs.rows_sha(rows) == stored.rows_sha
    rebuilt = gs.build(heads=fit(rows, stored.seed), columns=stored.columns, parent_sha=None, kind="refit",
                       spec_version=stored.spec_version, feature_version=stored.feature_version,
                       data_cutoff_ns=stored.data_cutoff_ns, rows_sha=stored.rows_sha, seed=stored.seed,
                       code_sha=stored.code_sha, report={})
    assert rebuilt.model_sha == stored.model_sha


def test_rows_sha_changes_when_a_value_changes():
    a = pd.DataFrame({"x": [1.0, 2.0]})
    b = pd.DataFrame({"x": [1.0, 2.5]})
    assert gs.rows_sha(a) != gs.rows_sha(b) and gs.rows_sha(a) == gs.rows_sha(a.copy())


def test_body_is_json_and_never_a_pickle():
    m = _model()
    assert m.body.startswith("{") and "tree" in m.body.lower()


def test_a_body_a_newer_release_wrote_with_an_extra_field_still_loads(db):
    m = _model()
    newer = m.body[:-1] + ',"future_field":{"from":"a newer release"}}'
    sha = gs.body_sha(newer)
    with db.write() as c:
        c.execute("INSERT INTO geo_models (model_sha, parent_sha, kind, spec_version, feature_version, columns_json, "
                  "data_cutoff_ns, rows_sha, seed, code_sha, body, report_json, written_ns) "
                  "VALUES (?, NULL, 'refit', 'geo-v1', 'f1', ?, 1, 'r', 7, 'c', ?, '{}', 1)",
                  (sha, '["x0", "x1", "tpl"]', newer))
    got = gs.load(db, sha)
    assert got.columns == COLS and got.heads() == m.heads()


def test_a_completion_row_a_newer_release_wrote_with_an_extra_field_still_reads(tmp_path):
    ledger = tmp_path / "window_reads.jsonl"
    ledger.write_text(json.dumps({"family": "geo-v1", "window": "learn", "status": "done", "read_key": "k",
                                  "spec_sha": "s", "verdict": "PASS", "gate_sha": "g", "written_ns": 1,
                                  "future_field": {"from": "a newer release"}}) + "\n")
    assert gs.history_read_passed(ledger, read_key="k", spec_sha="s") == (True, "history read PASS")


def test_an_unreadable_ledger_refuses(tmp_path):
    ledger = tmp_path / "window_reads.jsonl"
    ledger.write_text("{not json\n{}\n")
    ok, why = gs.history_read_passed(ledger, read_key="k", spec_sha="s")
    assert not ok and "unreadable" in why
