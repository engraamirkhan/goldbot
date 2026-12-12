"""One-off re-snapshot of the old-rule feature snapshots (learning lane 1, quant ruling 2026-12-11;
goldbot/research/resnapshot.py, aux migration 57). Each quant condition has its test here:

1. only minutes whose write time is at or before the decision are read; a minute revised later is never read at its
   later value;
2. every new row records read_rule = the current rule and computed_at;
3. a new append-only, write-once table; the old snapshot rows are never updated or deleted;
4. readers (`self_retrain._snapshots`, the snapshot audit) prefer the current rule by a fixed rule;
5. the job refuses to run once a scored read (an ok self-retrain run) may have read its rows.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.data.store import Store
from goldbot.db.connection import Database
from goldbot.research import feature_snapshots as fs
from goldbot.research import resnapshot as rs
from goldbot.research import self_retrain as sr
from goldbot.research import snapshot_audit as sa
from tests.test_feature_snapshots import DAYS, DECISIONS, START, _cand, _minutes

pytestmark = pytest.mark.usefixtures("unknown_arms_are_gold")
AT = DECISIONS[0]
SINCE = AT - pd.Timedelta(days=1)            # the tests' "decided on/after" floor (production: 2026-11-15)
SLOT = START + pd.Timedelta(days=DAYS)
LATE = AT - pd.Timedelta(minutes=5)          # a minute inside the decision's own 1h bar
ACC: dict[str, Any] = {"broker_of": {"icm-probe": "icm"}, "symbol_of": {"icm-probe": "XAUUSD"}}
PRICES = [f"{s}_{c}" for s in ("bid", "ask") for c in ("open", "high", "low", "close")]


@pytest.fixture(scope="module")
def minutes() -> pd.DataFrame:
    return _minutes()


def _written(m: pd.DataFrame) -> pd.DataFrame:
    return m.drop(columns=["visible_at"]).assign(available_utc=m["ts_utc"] + pd.Timedelta(minutes=1, seconds=1))


def _spiked(m: pd.DataFrame, ts: pd.Timestamp, by: float = 25.0) -> pd.DataFrame:
    out = m.copy()
    i = out["ts_utc"] == ts
    out.loc[i, PRICES] = out.loc[i, PRICES] + by
    return out


def _old_row(db: Database, cid: str, at: pd.Timestamp, *, rule: str | None = None, pit: str = "nominal") -> str:
    """An ok snapshot row as an older release wrote it (read_rule NULL, or an older engine_read-N), with its own
    vector."""
    body = json.dumps({"old": float(len(cid))}, sort_keys=True)
    sha = f"old-{cid}"
    with db.write() as conn:
        conn.execute("INSERT INTO exploration_feature_vectors (sha256, feature_version, n_columns, features, "
                     "recorded_ns) VALUES (?, 'f-old', 1, ?, 0)", (sha, body))
        conn.execute("INSERT INTO exploration_feature_snapshots (candidate_id, status, vector_sha256, decision_ns, "
                     "available_utc_max_ns, bars_as_of_ns, pit, nominal_minutes, recorded_ns, read_rule) VALUES "
                     "(?, 'ok', ?, ?, ?, ?, ?, 5, 1, ?)",
                     (cid, sha, int(at.value), int(at.value), int(at.value), pit, rule))
    return sha


def _old_table(db: Database) -> list[tuple[Any, ...]]:
    with db.connection() as conn:
        return conn.execute("SELECT * FROM exploration_feature_snapshots ORDER BY candidate_id").fetchall()


def _new(db: Database, cid: str) -> dict[str, Any]:
    with db.connection() as conn:
        conn.row_factory = sqlite3.Row
        r = conn.execute("SELECT * FROM exploration_feature_resnapshots WHERE candidate_id = ?", (cid,)).fetchone()
    assert r is not None, cid
    return dict(r)


def _vector(db: Database, sha: str) -> dict[str, float | None]:
    with db.connection() as conn:
        return dict(json.loads(conn.execute("SELECT features FROM exploration_feature_vectors WHERE sha256 = ?",
                                            (sha,)).fetchone()[0]))


def _close(a: dict[str, float | None], b: fs.Snapshot | None) -> bool:
    assert b is not None
    return a.keys() == b.features.keys() and all(
        (x is None and b.features[k] is None)
        or (x is not None and b.features[k] is not None and bool(np.isclose(x, float(b.features[k] or 0.0),
                                                                           rtol=1e-9, atol=1e-12)))
        for k, x in a.items())


def _run(db: Database, store: Store, excluded: set[str], *, as_of: pd.Timestamp = SLOT, **kw: Any) -> dict[str, Any]:
    """The job as of `as_of`, its rows computed then (production: the wall clock)."""
    return rs.resnapshot_old_rule(db, store, as_of=as_of, computed_at=as_of, excluded=excluded, since=SINCE, **ACC,
                                  **kw)


# ---------------------------------------------------------------------------------------------- the table
def test_the_resnapshot_table_is_additive_append_only_and_write_once(tmp_path):
    from goldbot.db.migrations import AUX
    step = next(m for m in AUX if m.name == "exploration_feature_resnapshots")
    assert step.version == 57 and step.additive
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    _old_row(db, "c", AT)
    with db.write() as conn:
        conn.execute("INSERT INTO exploration_feature_resnapshots (candidate_id, status, decision_ns, bars_as_of_ns, "
                     "read_rule, computed_at_ns) VALUES ('c', 'error', ?, ?, ?, ?)",
                     (int(AT.value), int(SLOT.value), fs.READ_RULE, int(SLOT.value)))
    for sql in ("UPDATE exploration_feature_resnapshots SET detail = 'x'", "DELETE FROM exploration_feature_resnapshots",
                "INSERT INTO exploration_feature_resnapshots (candidate_id, status, decision_ns, bars_as_of_ns, "
                f"read_rule, computed_at_ns) VALUES ('c', 'error', 1, 2, '{fs.READ_RULE}', 3)"):
        with pytest.raises(sqlite3.DatabaseError), db.write() as conn:
            conn.execute(sql)


# ---------------------------------------------------------------------------------------------- the job
def test_only_old_rule_rows_decided_since_the_floor_that_fail_the_audit_are_resnapshotted(tmp_path, minutes):
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", _written(minutes), source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    cases = {"null": (AT, None), "one": (DECISIONS[1], "engine_read-1"), "cur": (DECISIONS[2], fs.READ_RULE),
             "clean": (DECISIONS[3], None), "early": (SINCE - pd.Timedelta(hours=1), None)}
    for cid, (at, rule) in cases.items():
        _cand(db, cid, at)
        _old_row(db, cid, at, rule=rule)
    before = _old_table(db)
    rep = _run(db, store, excluded={"null", "one", "cur", "early"})        # "clean" passed the audit
    assert rep["written"] == 2 and rep["affected"] == {"icm-probe": {"NULL": 1, "engine_read-1": 1}}
    with db.connection() as conn:
        got = {c for (c,) in conn.execute("SELECT candidate_id FROM exploration_feature_resnapshots")}
    assert got == {"null", "one"}
    for cid in got:                                                         # condition 2
        row = _new(db, cid)
        assert row["read_rule"] == fs.READ_RULE and row["status"] == "ok"
        assert row["computed_at_ns"] == int(SLOT.value) > row["decision_ns"]
        assert row["replaced_read_rule"] == cases[cid][1]
    assert _old_table(db) == before                                         # condition 3: old rows untouched
    assert _run(db, store, excluded={"null", "one"})["written"] == 0        # write-once: never redone


def test_a_dry_run_counts_and_writes_nothing(tmp_path, minutes):
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", _written(minutes), source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    _old_row(db, "c", AT)
    rep = _run(db, store, excluded={"c"}, apply=False)
    assert rep["affected"] == {"icm-probe": {"NULL": 1}} and rep["written"] == 0
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM exploration_feature_resnapshots").fetchone()[0] == 0


def test_a_minute_written_after_the_decision_is_never_read_at_its_later_value(tmp_path, minutes):
    """Condition 1: the live minute at LATE was rewritten after the decision and no feed held it then: it is left
    out, never back-filled with the later value."""
    store = Store(tmp_path / "data")
    stored = _written(_spiked(minutes, LATE))
    stored.loc[stored["ts_utc"] == LATE, "available_utc"] = AT + pd.Timedelta(hours=2)
    store.append("bars_1m_live", stored, source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    _old_row(db, "c", AT)
    assert _run(db, store, excluded={"c"})["status"] == {"ok": 1}
    got = _vector(db, _new(db, "c")["vector_sha256"])
    assert _close(got, fs.decision_features(minutes[minutes["ts_utc"] != LATE], "1h", AT))
    assert not _close(got, fs.decision_features(_spiked(minutes, LATE), "1h", AT))          # power
    assert _new(db, "c")["available_utc_max_ns"] <= int(AT.value)


def test_a_minute_revised_after_the_decision_reads_only_the_version_written_by_then(tmp_path, minutes):
    """Condition 1: the live minute was revised after the decision; the broker's M1 copy written before it is the
    version known then. The revision's value is never read."""
    store = Store(tmp_path / "data")
    live = _written(_spiked(minutes, LATE))
    live.loc[live["ts_utc"] == LATE, "available_utc"] = AT + pd.Timedelta(hours=3)
    store.append("bars_1m_live", live, source="icm", symbol="XAUUSD")
    store.append("bars_1m_broker", _written(minutes[minutes["ts_utc"] == LATE]), source="icm-probe", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    _old_row(db, "c", AT)
    _run(db, store, excluded={"c"})
    got = _vector(db, _new(db, "c")["vector_sha256"])
    assert _close(got, fs.decision_features(minutes, "1h", AT))
    assert not _close(got, fs.decision_features(_spiked(minutes, LATE), "1h", AT))


# ---------------------------------------------------------------------------------------------- the guard
def _scored_read(db: Database, run_ns: int, status: str = "ok") -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO self_retrain_runs (run_id, broker, spec_version, slot_ns, cutoff_ns, run_ns, status, "
                     "n_labels, n_with_features, n_features, n_weights, n_arms, n_active, n_shadow, n_demoted, detail) "
                     "VALUES (?, 'icm', 'sr-v2', ?, ?, ?, ?, 0, 0, 0, 0, 0, 0, 0, 0, '{}')",
                     (f"r{run_ns}", run_ns, run_ns, run_ns, status))


def test_the_job_refuses_once_a_scored_read_may_have_read_its_rows(tmp_path, minutes):
    """Condition 5: a self-retrain run before the re-snapshot never read its rows (the job runs); once an ok run is
    booked at or after the first re-snapshot row's computed_at, the job refuses and writes nothing more."""
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", _written(minutes), source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    for cid, at in (("a", AT), ("b", DECISIONS[1])):
        _cand(db, cid, at)
        _old_row(db, cid, at)
    _scored_read(db, int((SLOT - pd.Timedelta(days=1)).value))       # before the job: it read only old rows
    assert _run(db, store, excluded={"a"})["written"] == 1
    _scored_read(db, int((SLOT + pd.Timedelta(hours=1)).value), status="error")   # a failed run read nothing
    assert _run(db, store, excluded={"a", "b"}, as_of=SLOT + pd.Timedelta(hours=2))["written"] == 1
    _scored_read(db, int((SLOT + pd.Timedelta(hours=3)).value))
    with pytest.raises(rs.ScoredReadBooked):
        _run(db, store, excluded={"a", "b"})
    with pytest.raises(rs.ScoredReadBooked):
        _run(db, store, excluded={"a", "b"}, apply=False)


# ---------------------------------------------------------------------------------------------- the readers
def test_readers_prefer_the_current_rule_row_by_a_fixed_rule(tmp_path, minutes):
    """Condition 4: with both rows, every reader takes the re-snapshot (the current rule), whatever the vectors."""
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", _written(minutes), source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    _cand(db, "keep", DECISIONS[1])
    old = _old_row(db, "c", AT)
    _old_row(db, "keep", DECISIONS[1])
    _run(db, store, excluded={"c"})
    new = _new(db, "c")["vector_sha256"]
    assert new != old
    snaps = sr._snapshots(db, None).set_index("candidate_id")
    assert len(snaps) == 2 and "keep" in snaps.index
    assert snaps.loc["c", "_snap_decision_ns"] == int(AT.value)
    assert fs.read_snapshots(db, read_rule=fs.READ_RULE).index.tolist() == ["c"]
    assert set(fs.read_snapshots(db).loc["c"].dropna().index) == {k for k, v in _vector(db, new).items()
                                                                   if v is not None}
    assert "old" in set(fs.read_snapshots(db).loc["keep"].dropna().index)
    cands = sa.nominal_candidates(db, None).set_index("candidate_id")
    # the re-snapshot read only stamped minutes: pit written, so the old row's nominal pit no longer counts
    assert fs.snapshot_pit(db, "c") == ("written", 0) and fs.snapshot_pit(db, "keep") == ("nominal", 5)
    assert "c" not in cands.index and pd.isna(cands.loc["keep", "read_rule"])
    assert fs.coverage(db, since=SINCE)["with_features"] == 2


def test_the_audit_reads_a_current_rule_row_as_the_engine_held_its_minutes(tmp_path, minutes):
    """Brain 2026-12-11: all 645 audit-failed vantage rows read an unstamped release minute in their last day (live
    holes after the cut-over, which the old rule filled from the release). The engine never held those minutes, and
    an engine_read-2 snapshot never reads them: its audit checks the minutes it read, the old rows keep the old check."""
    store = Store(tmp_path / "data")
    own_from = START + pd.Timedelta(days=20)
    hole = (minutes["ts_utc"] >= AT - pd.Timedelta(hours=3)) & (minutes["ts_utc"] < AT - pd.Timedelta(hours=2))
    store.append("bars_1m_live", _written(minutes[(minutes["ts_utc"] >= own_from) & ~hole]), source="icm",
                 symbol="XAUUSD")
    store.append("bars_1m", minutes.drop(columns=["visible_at"]), source="dukascopy", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    for cid in ("old", "new"):
        _cand(db, cid, AT + pd.Timedelta(minutes=1 if cid == "new" else 0))
        _old_row(db, cid, AT + pd.Timedelta(minutes=1 if cid == "new" else 0))
    got = sa.audit(db, store, since=SINCE, symbol_of={"icm-probe": "XAUUSD"})
    assert got["excluded"] == {"old", "new"}                     # both old-rule rows read the release in the hole
    _run(db, store, excluded={"new"})
    assert _new(db, "new")["pit"] == "nominal"                   # release minutes before the cut-over
    cands = sa.nominal_candidates(db, None).set_index("candidate_id")
    assert cands.loc["new", "read_rule"] == fs.READ_RULE and pd.isna(cands.loc["old", "read_rule"])
    got = sa.audit(db, store, since=SINCE, symbol_of={"icm-probe": "XAUUSD"})
    assert got["clean"] == {"new"} and got["excluded"] == {"old"}


# ---------------------------------------------------------------------------------------------- quant review of fc35fd04
def test_an_unstamped_minute_closing_on_or_after_the_stamp_start_is_never_read(tmp_path, minutes):
    """Quant 1: a minute without a write time is admissible only when its nominal close is before STAMPS_FROM (every
    writer stamps after it: an unstamped one there is the old rule's live hole). Here the stamp start is moved before
    the decision: the unstamped minute after it is left out, the one before it is still read."""
    stamps_from = AT - pd.Timedelta(hours=1)
    early = stamps_from - pd.Timedelta(minutes=30)
    store = Store(tmp_path / "data")
    live = _written(_spiked(_spiked(minutes, LATE), early))
    live.loc[live["ts_utc"].isin([LATE, early]), "available_utc"] = pd.NaT
    store.append("bars_1m_live", live, source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    _old_row(db, "c", AT)
    _run(db, store, excluded={"c"}, stamps_from=stamps_from)
    got = _vector(db, _new(db, "c")["vector_sha256"])
    early_only = _spiked(minutes, early)
    assert _close(got, fs.decision_features(early_only[early_only["ts_utc"] != LATE], "1h", AT))
    assert not _close(got, fs.decision_features(_spiked(early_only, LATE), "1h", AT))      # power
    assert _new(db, "c")["pit"] == "nominal"                     # the early unstamped minute is read


def _geo_artifact(db: Database, kind: str, written_ns: int) -> None:
    """geo-v1 S2's `geo_models` (aux 56): a row with every column; the guard reads kind and written_ns."""
    with db.write() as conn:
        conn.execute("INSERT INTO geo_models (model_sha, parent_sha, kind, spec_version, feature_version, columns_json, "
                     "data_cutoff_ns, rows_sha, seed, code_sha, body, report_json, written_ns) "
                     "VALUES (?, NULL, ?, 'v1', 'f1', '[]', ?, 'r', 0, 'c', '{}', '{}', ?)",
                     (f"{kind}-{written_ns}", kind, written_ns, written_ns))


@pytest.mark.parametrize("kind", ["finetune", "refit"])
def test_the_job_refuses_once_a_geo_artifact_was_built_after_its_first_row(tmp_path, minutes, kind):
    """Quant 2: a geo-v1 fine-tune or refit also reads snapshot rows; built at or after the first re-snapshot row, it
    closes the job. No geo table (a release without aux 56), or an artifact before the first row: the job runs."""
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", _written(minutes), source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    for cid, at in (("a", AT), ("b", DECISIONS[1])):
        _cand(db, cid, at)
        _old_row(db, cid, at)
    assert _run(db, store, excluded={"a"})["written"] == 1                    # no geo_models row: no artifact
    _geo_artifact(db, kind, int((SLOT - pd.Timedelta(hours=1)).value))
    assert rs.scored_reads_after_first_row(db) == []
    _geo_artifact(db, kind, int(SLOT.value))
    with pytest.raises(rs.ScoredReadBooked, match="geo"):
        _run(db, store, excluded={"a", "b"})


def test_the_drift_reference_reads_the_current_rule_row(tmp_path, minutes):
    """Quant 3: drift's reference bins and PSI (they decide whether the geo fine-tune is skipped) read each candidate's
    CURRENT_SNAPSHOTS row, the re-snapshot over the nightly one."""
    from goldbot.research.drift import _sr_rows
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", _written(minutes), source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    _old_row(db, "c", AT)
    _run(db, store, excluded={"c"})
    new = _vector(db, _new(db, "c")["vector_sha256"])
    col = next(k for k, v in new.items() if v is not None)
    with db.connection() as conn:
        rows = _sr_rows(conn, "icm", "I1", int(SINCE.value), (col, "old"))
    assert len(rows) == 1 and rows.loc[0, col] == pytest.approx(new[col]) and pd.isna(rows.loc[0, "old"])
