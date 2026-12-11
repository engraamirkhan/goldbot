"""MFE / MAE on every replay-labelled exploration candidate (learning lane 1, 2026-12-11; geo-v1 auxiliary targets,
~/tmp/learn-1211/plan.md lane 1). aux migration 55 adds nullable columns to `exploration_obs` only (ADD COLUMN, safe
on the live WAL file); the values follow the r2 label's own path (`exploration_replay` r2 row: same entry minute,
entry price, exit minute and barrier) under labels/excursion.py's convention (exit-side prices, stop first on the exit
minute), written once, for taken and skipped candidates alike. A recomputed path that disagrees with its r2 row (the
bars changed since it was labelled) is counted and never written."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.db.migrations import AUX, compat_back_to, migrate
from goldbot.research import exploration_data as ex
from tests.test_eval2_replay_v2 import T0, _cand, _fixed, _m1, _v2

pytestmark = pytest.mark.usefixtures("unknown_arms_are_gold")

COLS = ("label_mfe_r", "label_mae_r", "label_mfe_price", "label_mae_price", "label_excursion_version",
        "label_excursion_ns")


def _exc(db: Database) -> pd.DataFrame:
    with db.connection() as conn:
        return pd.read_sql_query(f"SELECT candidate_id, taken, label_sim_r, {', '.join(COLS)} FROM exploration_obs",
                                 conn).set_index("candidate_id")


def test_migration_55_only_adds_nullable_excursion_columns_to_exploration_obs(tmp_path: Path) -> None:
    m = next(x for x in AUX if x.version == 55)
    assert m.name == "exploration_obs_excursion" and m.additive and m.statements == ()
    assert {t for t, _, _ in m.add_columns} == {"exploration_obs"}
    assert {c for _, c, _ in m.add_columns} == set(COLS)
    assert all("NOT NULL" not in d and "DEFAULT" not in d for _, _, d in m.add_columns)
    assert compat_back_to(AUX, 55) == compat_back_to(AUX, 54)          # a rollback still opens the file
    with sqlite3.connect(tmp_path / "aux.db") as conn:
        migrate(conn, "aux")
        have = {r[1] for r in conn.execute("PRAGMA table_info(exploration_obs)")}
        assert set(COLS) <= have


def test_a_target_exit_reads_mfe_at_the_target_and_mae_from_the_bid_lows_before_it() -> None:
    # long, spread 0.2: entry at the ask open 2000.1; minute 1 dips (bid low 1999.0), minute 2 reaches the target
    bars = _m1(T0, [(2000.0, 2000.2, 1999.8), (2000.0, 2000.5, 1999.1), (2001.0, 2002.5, 2000.5)]
               + [(2001.0, 2001.0, 2001.0)] * 10)
    e = ex.replay_excursion(bars, side=1, decision_utc=T0, stop_dist=2.0, target_dist=2.0, max_hold_s=600, tf="15m")
    assert e is not None and e.barrier == "target"
    assert e.entry_price == pytest.approx(2000.1)
    assert e.mfe_price == pytest.approx(2002.1) and e.mfe_r == pytest.approx(1.0)       # the target, never beyond
    assert e.mae_price == pytest.approx(1999.0) and e.mae_r == pytest.approx(-0.55)


def test_a_stop_exit_reads_mae_at_minus_one_r_and_a_short_reads_the_ask_side() -> None:
    bars = _m1(T0, [(2000.0, 2000.0, 2000.0), (2000.0, 2001.0, 1999.5), (2001.0, 2003.0, 2000.8)]
               + [(2001.0, 2001.0, 2001.0)] * 10)
    e = ex.replay_excursion(bars, side=-1, decision_utc=T0, stop_dist=2.0, target_dist=3.0, max_hold_s=600, tf="15m")
    assert e is not None and e.barrier == "stop"
    assert e.entry_price == pytest.approx(1999.9)                     # a short enters at the bid
    assert e.mae_r == pytest.approx(-1.0)                             # the stop, by the labels' convention
    assert e.mfe_price == pytest.approx(1999.6) and e.mfe_r == pytest.approx(0.15)    # ask low of minute 1


def test_excursions_are_written_once_for_every_r2_labelled_candidate_taken_or_skipped(tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    _cand(db, "taken", taken=True)
    _cand(db, "skipped", taken=False)
    _cand(db, "unlabelled", decision=T0 + pd.Timedelta(hours=5))
    bars = _m1(T0, [(2000.0, 2000.0, 2000.0), (2000.0, 2003.0, 1999.5)] + [(2000.0, 2000.0, 2000.0)] * 20)
    cutoff = T0 + pd.Timedelta(minutes=30)
    assert ex.label_candidates_v2(db, bars, _fixed(_v2()), broker="icm", cutoff=cutoff) == 2
    rep = ex.label_excursions(db, bars, broker="icm", cutoff=cutoff)
    assert rep == {"written": 2, "mismatch": 0, "no_path": 0}
    got = _exc(db)
    for cid in ("taken", "skipped"):
        assert got.loc[cid, "label_mfe_r"] == pytest.approx(1.0) and got["label_mae_r"].astype(float)[cid] <= 0
        assert got.loc[cid, "label_excursion_version"] == ex.EXCURSION_VERSION
    assert got.loc["unlabelled", list(COLS)].isna().all()
    assert ex.label_excursions(db, bars, broker="icm", cutoff=cutoff)["written"] == 0    # write-once


def test_a_path_that_disagrees_with_its_r2_row_is_counted_and_never_written(tmp_path: Path) -> None:
    db = Database.open(tmp_path, "aux")
    _cand(db, "a")
    labelled_on = _m1(T0, [(2000.0, 2000.0, 2000.0), (2000.0, 2003.0, 2000.0)] + [(2000.0, 2000.0, 2000.0)] * 20)
    cutoff = T0 + pd.Timedelta(minutes=30)
    assert ex.label_candidates_v2(db, labelled_on, _fixed(_v2()), broker="icm", cutoff=cutoff) == 1
    revised = _m1(T0, [(2000.0, 2000.0, 2000.0), (2000.0, 2000.5, 1997.0)] + [(2000.0, 2000.0, 2000.0)] * 20)
    rep = ex.label_excursions(db, revised, broker="icm", cutoff=cutoff)
    assert rep == {"written": 0, "mismatch": 1, "no_path": 0}
    assert _exc(db).loc["a", list(COLS)].isna().all()


def test_the_nightly_labeller_writes_excursions_after_r2_and_a_failure_is_never_an_r2_error(tmp_path, monkeypatch):
    from goldbot.ops import jobs
    from goldbot.research import arms as A
    from tests.test_exploration_broker import _acc, _ctx
    monkeypatch.setattr(A, "arm_instruments", lambda path=None: {"S1a": "XAUUSD"})
    db = Database.open(tmp_path, "aux")
    _cand(db, "g")
    bars = {"icm-probe": _m1(T0, [(2000.0, 2000.0, 2000.0)] * 120)}
    rep = jobs.exploration_learn(_ctx(tmp_path, [_acc("icm-probe", "icm")], bars), T0 + pd.Timedelta(hours=1))
    assert rep["replay_v2"]["excursions"] == {"icm-probe": {"written": 1, "mismatch": 0, "no_path": 0}}
    assert _exc(db).loc["g", "label_excursion_version"] == ex.EXCURSION_VERSION

    def boom(*a: object, **k: object) -> object:
        raise RuntimeError("x")
    monkeypatch.setattr(jobs, "label_excursions", boom)
    _cand(db, "h", decision=T0 + pd.Timedelta(minutes=1))
    rep = jobs.exploration_learn(_ctx(tmp_path, [_acc("icm-probe", "icm")], bars), T0 + pd.Timedelta(hours=1))
    assert rep["replay_v2"]["excursions"] == {"icm-probe": {"error": "RuntimeError"}}
    assert rep["replay_v2"]["error"] is None and rep["replay_v2"]["labelled"] == {"icm-probe": 1}


def test_the_bars_are_sorted_once_per_call_not_once_per_candidate(tmp_path: Path, monkeypatch) -> None:
    """Code review LOW on lane 1: label_excursions sorts the account's bar frame once; each candidate reads it as is."""
    db = Database.open(tmp_path, "aux")
    for k in range(4):
        _cand(db, f"c{k}", decision=T0 + pd.Timedelta(minutes=k))
    bars = _m1(T0, [(2000.0, 2000.0, 2000.0), (2000.0, 2003.0, 1999.5)] + [(2000.0, 2000.0, 2000.0)] * 30)
    cutoff = T0 + pd.Timedelta(minutes=40)
    ex.label_candidates_v2(db, bars, _fixed(_v2()), broker="icm", cutoff=cutoff)
    calls: list[object] = []
    real = pd.DataFrame.sort_values

    def spy(self: pd.DataFrame, *a: object, **k: object) -> object:
        calls.append(a[0] if a else k.get("by"))
        return real(self, *a, **k)  # type: ignore[call-overload]
    monkeypatch.setattr(pd.DataFrame, "sort_values", spy)
    assert ex.label_excursions(db, bars, broker="icm", cutoff=cutoff)["written"] == 4
    assert calls.count("ts_utc") == 1
