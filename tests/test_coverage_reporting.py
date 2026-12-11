"""Coverage reporting (quant on learning lane 1, 2026-12-11): every coverage read states both ratios,
with_features/admissible and admissible/labels (labels decided before NOMINAL_FROM can never get a point-in-time
snapshot, so one ratio alone misleads). The snapshot backlog order is newest first by decision time only: it never
depends on a label or on taken vs skipped, and untaken candidates are in it."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.research import exploration_data as ex
from goldbot.research import feature_snapshots as fs
from goldbot.research import self_retrain as sr
from tests.test_self_retrain import _feats, _write

pytestmark = pytest.mark.usefixtures("unknown_arms_are_gold")


def test_load_rows_states_features_of_admissible_and_admissible_of_labels(tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    late = sr.NOMINAL_FROM + pd.Timedelta(days=1)
    _write(db, arm="A", day=0, k=0, r=1.0, x=_feats(np.random.default_rng(0)), start=late)        # with features
    _write(db, arm="A", day=0, k=1, r=1.0, x={}, start=late, snapshot="none")                     # admissible, none
    _write(db, arm="A", day=0, k=2, r=1.0, x={}, start=sr.NOMINAL_FROM - pd.Timedelta(days=3),
           snapshot="none")                                                                       # pre NOMINAL_FROM
    _, c = sr.load_rows(db, broker="icm", cutoff=late + pd.Timedelta(days=2), holdout=None)
    assert (c["labels"], c["admissible"], c["with_features"]) == (3, 2, 1)
    assert c["features_of_admissible"] == pytest.approx(0.5)
    assert c["admissible_of_labels"] == pytest.approx(2 / 3)


def test_health_states_both_coverage_ratios_per_broker() -> None:
    now = pd.Timestamp("2026-12-13 16:00", tz="UTC")
    counts = {"labels": 11623, "admissible": 4516, "with_features": 3396}
    run = {"broker": "icm", "status": "ok", "run_ns": int((now - pd.Timedelta(hours=1)).value), "n_labels": 11623,
           "n_with_features": 3396, "n_weights": 82, "n_active": 0, "n_arms": 12,
           "detail": json.dumps({"counts": counts})}
    status, reason = sr.health([run], now, enabled=True)
    assert "icm with_features/admissible 3396/4516 (75%)" in reason
    assert "admissible/labels 4516/11623 (39%)" in reason


def test_the_nightly_coverage_read_states_both_ratios(tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    _cand(db, "early", sr.NOMINAL_FROM - pd.Timedelta(days=1), taken=False)
    _cand(db, "late", sr.NOMINAL_FROM + pd.Timedelta(days=1), taken=True)
    cov = fs.coverage(db, since=sr.NOMINAL_FROM - pd.Timedelta(days=2), instruments={"I1": "XAUUSD"})
    assert (cov["candidates"], cov["admissible"], cov["with_features"]) == (2, 1, 0)
    assert cov["features_of_admissible"] == 0.0 and cov["admissible_of_labels"] is None   # no label in this read
    assert cov["admissible_of_candidates"] == pytest.approx(0.5)


def _cand(db: Database, cid: str, at: pd.Timestamp, *, taken: bool) -> None:
    ex.record_candidate(db, candidate_id=cid, account_id="icm-probe", broker="icm", arm_id="I1", family="box",
                        style="intraday", tf="1h", side=1, decision_utc=at, stop_dist=2.0, target_dist=2.0,
                        max_hold_s=3600, taken=taken, mu=0.5 if taken else 0.0, branch="random" if taken else "blocked",
                        u=0.9, blocked_reason=None if taken else "cap")


def test_the_backlog_order_is_newest_first_and_never_depends_on_labels_or_taken(tmp_path: Path) -> None:
    t0 = pd.Timestamp("2026-12-01 08:00", tz="UTC")
    orders = []
    for flip in (False, True):
        db = Database.open(tmp_path / str(flip), "aux")
        for i in range(6):
            _cand(db, f"c{i}", t0 + pd.Timedelta(hours=i), taken=(i % 2 == 0) != flip)
        with db.write() as conn:                                  # labels on some rows only (they must not matter)
            conn.execute("UPDATE exploration_obs SET label_sim_r = 1.0, label_exit_ns = decision_ns "
                         "WHERE candidate_id IN (?, ?)", ("c1", "c4") if flip else ("c0", "c3"))
        got = fs._pending(db, t0 + pd.Timedelta(days=1), {"I1": "XAUUSD"})
        orders.append(list(got["candidate_id"]))
        assert len(got) == 6                                      # untaken candidates included
    assert orders[0] == orders[1] == [f"c{i}" for i in range(5, -1, -1)]
