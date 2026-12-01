"""The rl-v1 fill-gap watch (goldbot/ops/checks/rl_gap.py; R201 Phase B gate, quant G4 and the E5 ruling): WARN when
the gap of a (broker, arm) has been unreadable (the engine's rl_gate:stale) for more than 24 h, when more than 5 % of
its RL fills are unresolvable, when |gap| > 0.25 R, or when one fill carries more than half of the weight. Monitoring,
not a rule: no cap on the gap."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pandas as pd

from goldbot.db.connection import Database, db_path
from goldbot.ops.checks import rl_gap as H
from tests.test_rl_gap import BASE, CUTOFF, _decided, _fill, _mark, _rl_fill, _target

NOW = CUTOFF + pd.Timedelta(hours=1)


def _aux(tmp_path: Path) -> Database:
    return Database.open(tmp_path, "aux")


def _judge(tmp_path: Path, now: pd.Timestamp = NOW) -> Any:
    con = sqlite3.connect(f"file:{db_path(tmp_path, 'aux')}?mode=ro", uri=True)
    try:
        return H.judge(con, now)
    finally:
        con.close()


def test_rl_gap_health_absent_without_rl_takes_and_ok_on_a_small_gap(tmp_path):
    """No served RL take: no check (the golden stays as it was); a readable small gap over several fills: ok."""
    db = _aux(tmp_path)
    assert _judge(tmp_path) is None
    _mark(db)
    for k in range(4):
        _rl_fill(db, f"f{k}", f=1.0, p_take=1.0, fill_net=0.1, r2_net=0.0, at=CUTOFF - pd.Timedelta(days=1, hours=k))
    c = _judge(tmp_path)
    assert c is not None and c.status == "ok" and f"icm/{BASE}" in c.reason


def test_rl_gap_health_warns_when_the_gap_is_stale_for_more_than_24h(tmp_path):
    """A NULL fill label (with its replay target) closed two days ago: unreadable now and 24 h ago -> WARN; the same
    row closed 3 h ago is unreadable only now -> not yet a WARN (reported)."""
    db = _aux(tmp_path)
    _mark(db)
    _mark(db, CUTOFF - pd.Timedelta(days=1))
    at = CUTOFF - pd.Timedelta(days=2)
    _decided(db, "null", f=1.0, p_take=1.0, at=at)
    _fill(db, "null", net_r=0.1, exit_utc=at + pd.Timedelta(hours=1), commission=None)
    _target(db, "null", net_r=0.0, at=at, written=CUTOFF - pd.Timedelta(days=1))
    c = _judge(tmp_path)
    assert c is not None and c.status == "warn" and "stale for more than 24 h" in c.reason
    db2 = _aux(tmp_path / "b")
    _mark(db2)
    _mark(db2, CUTOFF - pd.Timedelta(days=1))
    at2 = CUTOFF - pd.Timedelta(hours=3)
    _decided(db2, "null", f=1.0, p_take=1.0, at=at2)
    _fill(db2, "null", net_r=0.1, exit_utc=at2 + pd.Timedelta(hours=1), commission=None)
    _target(db2, "null", net_r=0.0, at=at2, written=CUTOFF - pd.Timedelta(hours=1))
    c2 = _judge(tmp_path / "b")
    assert c2 is not None and c2.status == "ok" and "unreadable" in c2.reason


def test_rl_gap_health_warns_on_an_unresolvable_share_above_5pct(tmp_path):
    """One unresolvable fill (closed 9 days before the cutoff, no target) among 10: 10 % > 5 % -> WARN."""
    db = _aux(tmp_path)
    _mark(db)
    for k in range(9):
        _rl_fill(db, f"f{k}", f=1.0, p_take=1.0, fill_net=0.1, r2_net=0.0, at=CUTOFF - pd.Timedelta(days=1, hours=k))
    at = CUTOFF - pd.Timedelta(days=9)
    _decided(db, "old", f=1.0, p_take=1.0, at=at)
    _fill(db, "old", net_r=0.1, exit_utc=at + pd.Timedelta(hours=1))
    c = _judge(tmp_path)
    assert c is not None and c.status == "warn" and "unresolvable" in c.reason


def test_rl_gap_health_warns_when_the_gap_is_above_a_quarter_r(tmp_path):
    """Forty fills at a +3 R gap: |gap| > 0.25 R -> WARN (monitoring; the engine still uses the value)."""
    db = _aux(tmp_path)
    _mark(db)
    for k in range(40):
        _rl_fill(db, f"f{k}", f=1.0, p_take=1.0, fill_net=3.0, r2_net=0.0,
                 at=CUTOFF - pd.Timedelta(days=1, minutes=10 * k))
    c = _judge(tmp_path)
    assert c is not None and c.status == "warn" and "> 0.25 R" in c.reason


def test_gap_dominance_warn_needs_five_fills(tmp_path):
    """Quant (b): the "one fill carries more than half of the weight" WARN applies from 5 fills. An explore fill
    (w 30) beside three exploitation fills (4 fills): ok, with the shrink factor sum w/(sum w + 30) and max_w shown;
    a fourth exploitation fill (5 fills): WARN."""
    db = _aux(tmp_path)
    _mark(db)
    for k in range(3):
        _rl_fill(db, f"f{k}", f=1.0, p_take=1.0, fill_net=0.0, r2_net=0.0, at=CUTOFF - pd.Timedelta(days=1, hours=k))
    _rl_fill(db, "x", f=0.25, p_take=0.0, fill_net=0.0, r2_net=0.0, at=CUTOFF - pd.Timedelta(days=2), explore=True)
    c = _judge(tmp_path)
    assert c is not None and c.status == "ok" and "shrink" in c.reason and "max_w 30.0" in c.reason
    _rl_fill(db, "f3", f=1.0, p_take=1.0, fill_net=0.0, r2_net=0.0, at=CUTOFF - pd.Timedelta(days=1, hours=5))
    c = _judge(tmp_path)
    assert c is not None and c.status == "warn" and "half of the weight" in c.reason


def test_rl_gap_health_check_runs_through_the_registry_entry(tmp_path):
    """check_rl_gap reads the state dir's aux.db read-only and returns judge's verdict (three equal fills: no one
    fill carries over half of the weight; a single fill always would)."""
    db = _aux(tmp_path)
    _mark(db)
    for k in range(3):
        _rl_fill(db, f"f{k}", f=1.0, p_take=1.0, fill_net=0.1, r2_net=0.0, at=CUTOFF - pd.Timedelta(days=1, hours=k))
    c = H.check_rl_gap(cast(Any, SimpleNamespace(state_dir=str(tmp_path), now=NOW)))
    assert c is not None and c.name == "rl_gap" and c.status == "ok"


def test_dominance_warn_floor_counts_distinct_events(tmp_path):
    """Quant ruling on #588: the dominance floor is a sample-size floor, so it counts distinct events (n_events),
    never fills. Six fills on three events (variants A and B on each signal), one an explore take carrying most of
    the weight: no dominance WARN (3 events < 5)."""
    db = _aux(tmp_path)
    _mark(db)
    for k in range(3):
        at = CUTOFF - pd.Timedelta(days=1, hours=k)
        explore = k == 0
        _rl_fill(db, f"a{k}", f=0.25 if explore else 1.0, p_take=0.0 if explore else 1.0, fill_net=0.0, r2_net=0.0,
                 at=at, explore=explore)
        _decided(db, f"b{k}", f=1.0, p_take=1.0, at=at, variant="B")
        _fill(db, f"b{k}", net_r=0.0, exit_utc=at + pd.Timedelta(hours=1))
        _target(db, f"b{k}", net_r=0.0, at=at, written=CUTOFF + pd.Timedelta(minutes=5), variant="B")
    c = _judge(tmp_path)
    assert c is not None and "half of the weight" not in c.reason and c.status == "ok"
