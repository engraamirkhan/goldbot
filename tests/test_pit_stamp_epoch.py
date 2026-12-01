"""BACKLOG 289, quant ruling (c): the stamping-epoch bound (goldbot/data/account_bars.py STAMP_EPOCH,
`stamp_epoch_violations`, `certified_written(..., epoch_ranks=)`; goldbot/research/feature_snapshots.py; health
`pit_stamp_epoch`; card prereg-2026-11-29-sr-v4-history-replay-filters.md rev 9 implementation note 4).

A broker-feed minute (ranks 0-2) without a write time counts as written for a decision at or after STAMP_EPOCH, the
deploy after which every writer of those feeds stamps `available_utc` (P1). The rule is off for an account and feed
holding an unstamped row with ts_utc >= STAMP_EPOCH (P3, fail closed). The minutes read and the vector never change."""
from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.data import account_bars as ab
from goldbot.data.account_bars import STAMP_EPOCH, minute_versions, stamp_epoch_violations
from goldbot.data.store import Store
from goldbot.db.connection import Database
from goldbot.research import exploration_data as ex
from goldbot.research import feature_snapshots as fs
from tests.test_feature_snapshots import _minutes

pytestmark = pytest.mark.usefixtures("unknown_arms_are_gold")
SHIFT = pd.Timedelta(days=15)                    # _minutes() covers 2026-10-20 .. 11-29 once shifted
AFTER = pd.Timestamp("2026-11-20 12:00", tz="UTC")
SLOT = pd.Timestamp("2026-11-30 12:00", tz="UTC")
ACC: dict[str, Any] = {"broker_of": {"icm-probe": "icm"}, "symbol_of": {"icm-probe": "XAUUSD"}}
ALL = (0, 1, 2)
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def minutes() -> pd.DataFrame:
    m = _minutes().drop(columns=["visible_at"])
    return m.assign(ts_utc=m["ts_utc"] + SHIFT)


def _unstamped_store(tmp_path: Path, minutes: pd.DataFrame, upto: pd.Timestamp = STAMP_EPOCH) -> Store:
    """rank 0 (bars_1m_live, legacy key): minutes before `upto` carry no write time; later ones are stamped live."""
    store = Store(tmp_path / "data")
    old, new = minutes[minutes["ts_utc"] < upto], minutes[minutes["ts_utc"] >= upto]
    store.append("bars_1m_live", old, source="icm", symbol="XAUUSD")
    store.append("bars_1m_live", new.assign(available_utc=new["ts_utc"] + pd.Timedelta(minutes=1, seconds=1)),
                 source="icm", symbol="XAUUSD")
    return store


def _versions(store: Store, at: pd.Timestamp = AFTER) -> pd.DataFrame:
    return minute_versions(store, account_id="icm-probe", broker="icm", symbol="XAUUSD",
                           start=at - pd.Timedelta(days=100), end=at, as_of=SLOT, legacy_before=None)


def _cand(db: Database, cid: str, at: pd.Timestamp) -> None:
    ex.record_candidate(db, candidate_id=cid, account_id="icm-probe", broker="icm", arm_id="I1", family="box",
                        style="intraday", tf="1h", side=1, decision_utc=at, stop_dist=2.0, target_dist=2.0,
                        max_hold_s=3600, taken=False, mu=0.0, branch="blocked", u=0.9, blocked_reason="cap")


# ---------------------------------------------------------------------------------------------- 1-3: the rule
@pytest.mark.parametrize("at", [STAMP_EPOCH, AFTER])
def test_an_unstamped_broker_minute_decided_at_or_after_the_epoch_is_written_and_the_vector_is_unchanged(
        tmp_path, minutes, at):
    v = _versions(_unstamped_store(tmp_path, minutes), at)
    before = fs.decision_features(v, "1h", at)                        # the note 3 count: no epoch rule
    snap = fs.decision_features(v, "1h", at, epoch_ranks=ALL)
    assert before is not None and before.pit == "nominal" and before.nominal_minutes > 0
    assert snap is not None and snap.pit == "written" and snap.nominal_minutes == 0
    assert fs.vector_sha256(snap) == fs.vector_sha256(before) and snap.features == before.features
    assert snap.available_utc_max == before.available_utc_max


def test_the_same_minute_decided_one_ns_before_the_epoch_stays_nominal(tmp_path, minutes):
    at = STAMP_EPOCH - pd.Timedelta(1, "ns")
    v = _versions(_unstamped_store(tmp_path, minutes), at)
    snap = fs.decision_features(v, "1h", at, epoch_ranks=ALL)
    base = fs.decision_features(v, "1h", at)
    assert snap is not None and base is not None
    assert snap.pit == "nominal" and snap.nominal_minutes == base.nominal_minutes > 0


@pytest.mark.parametrize("at", [STAMP_EPOCH, AFTER, SLOT - pd.Timedelta(days=1)])
def test_an_unstamped_release_minute_rank_3_stays_nominal_for_any_decision(tmp_path, minutes, at):
    gap = minutes["ts_utc"].between(at - pd.Timedelta(hours=30), at - pd.Timedelta(hours=29), inclusive="left")
    store = _unstamped_store(tmp_path, minutes[~gap])
    store.append("bars_1m", minutes[gap], source="dukascopy", symbol="XAUUSD")      # the release copy only
    snap = fs.decision_features(_versions(store, at), "1h", at, epoch_ranks=ALL)
    assert snap is not None and snap.pit == "nominal" and snap.nominal_minutes == int(gap.sum()) == 60


# ---------------------------------------------------------------------------------------------- 4: P3, fail closed
@pytest.mark.parametrize(("table", "source", "rank"), [("bars_1m_live", "icm-probe", 0), ("bars_1m_live", "icm", 0),
                                                       ("bars_1m_broker", "icm-probe", 1), ("bars_1m", "icm-probe", 2)])
def test_an_unstamped_row_at_or_after_the_epoch_voids_the_rule_for_that_account_and_feed(tmp_path, minutes, table,
                                                                                          source, rank):
    store = _unstamped_store(tmp_path, minutes)
    late = minutes[minutes["ts_utc"] >= STAMP_EPOCH].head(1)          # written unstamped after the epoch
    store.append(table, late, source=source, symbol="XAUUSD")
    got = stamp_epoch_violations(store, account_id="icm-probe", broker="icm", symbol="XAUUSD")
    assert got == {r: (1 if r == rank else 0) for r in ALL}
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AFTER)
    out = fs.snapshot_pending(db, store, as_of=SLOT, **ACC)
    assert out["stamp_epoch"]["icm-probe"] == {str(r): (1 if r == rank else 0) for r in ALL}
    v = _versions(store)
    want = fs.decision_features(v, "1h", AFTER, epoch_ranks=tuple(r for r in ALL if r != rank))
    pit, nominal = fs.snapshot_pit(db, "c")
    assert want is not None and (pit, nominal) == (want.pit, want.nominal_minutes)
    if rank == 0:                                     # the read feed is off: back to the note 3 (a) count
        base = fs.decision_features(v, "1h", AFTER)
        assert base is not None and nominal == base.nominal_minutes > 0 and pit == "nominal"


def test_a_clean_store_reports_no_violation_and_the_night_writes_written(tmp_path, minutes):
    store = _unstamped_store(tmp_path, minutes)
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AFTER)
    out = fs.snapshot_pending(db, store, as_of=SLOT, **ACC)
    assert out["stamp_epoch"]["icm-probe"] == {"0": 0, "1": 0, "2": 0}
    assert fs.snapshot_pit(db, "c") == ("written", 0)


def test_an_unreadable_feed_turns_the_rule_off_for_the_account(tmp_path, minutes, monkeypatch):
    store = _unstamped_store(tmp_path, minutes)

    def broken(*a: Any, **k: Any) -> dict[int, int]:
        raise OSError("disk")
    monkeypatch.setattr(fs, "stamp_epoch_violations", broken)
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AFTER)
    out = fs.snapshot_pending(db, store, as_of=SLOT, **ACC)
    assert out["stamp_epoch"]["icm-probe"] == {"error": "OSError"}
    assert fs.snapshot_pit(db, "c")[0] == "nominal"


def _health(tmp_path: Path, result: dict[str, Any] | None) -> Any:
    from goldbot.ops.checks import pit_stamp_epoch as P
    jobs = {} if result is None else {"nightly_costs": {"last_result": {"feature_snapshots": result}}}
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=SLOT, settings=object())
    return P.evaluate(ctx, jobs)


def test_health_shows_the_epoch_rule_per_account_and_feed(tmp_path):
    assert _health(tmp_path, None) is None                                         # no night with it yet
    ok = _health(tmp_path, {"stamp_epoch": {"icm-probe": {"0": 0, "1": 0, "2": 0}}})
    assert ok.status == "ok" and ok.name == "pit_stamp_epoch"
    off = _health(tmp_path, {"stamp_epoch": {"icm-probe": {"0": 0, "1": 3, "2": 0},
                                             "vantage-demo": {"error": "OSError"}}})
    assert off.status == "warn" and "icm-probe rank 1 (3 unstamped" in off.reason and "vantage-demo" in off.reason


# ---------------------------------------------------------------------------------------------- 5: P1 writers
def _engine_write(store: Store, bars: pd.DataFrame, tmp: Path) -> None:
    from goldbot.engine import history
    w = history.BarWriter(store, "icm-probe", "XAUUSD")
    eng: Any = SimpleNamespace(store=store, history=SimpleNamespace(writer=w))
    history._write(eng, bars.assign(**{history.FILLED_COL: True}))     # the gap fill and book backfill path
    assert w.join(30)


def _live_write(store: Store, bars: pd.DataFrame, tmp: Path) -> None:
    from goldbot.engine import history
    w = history.BarWriter(store, "icm-probe", "XAUUSD")
    w.put(bars)                                                         # the engine's live minute write
    assert w.join(30)


def _broker_m1(store: Store, bars: pd.DataFrame, tmp: Path) -> None:
    from goldbot.data import crossfeed
    crossfeed.store_new_m1(store, bars.drop(columns=["visible_at"]), "icm-probe", "XAUUSD")


def _bars_1m(store: Store, bars: pd.DataFrame, tmp: Path) -> None:
    from goldbot.data import release
    f = tmp / "m.parquet"
    bars.drop(columns=["visible_at"]).to_parquet(f)
    release.load_into_store(store, [f], source="icm-probe")


WRITERS: dict[str, tuple[str, Callable[[Store, pd.DataFrame, Path], None]]] = {"engine live minute": ("bars_1m_live", _live_write), "engine gap/book backfill": ("bars_1m_live",
           _engine_write), "broker-M1 puller": ("bars_1m_broker", _broker_m1), "bars_1m writer": ("bars_1m", _bars_1m)}


@pytest.mark.parametrize("name", list(WRITERS))
def test_every_broker_feed_writer_persists_a_write_time_on_every_row(tmp_path, name):
    table, write = WRITERS[name]
    bars = _minutes(days=1)
    store = Store(tmp_path / "data")
    write(store, bars, tmp_path)
    got = store.read(table, source="icm-probe", symbol="XAUUSD")
    assert len(got) == len(bars) and "available_utc" in got.columns
    assert pd.to_datetime(got["available_utc"], utc=True).notna().all()


def test_the_release_feed_stays_unstamped(tmp_path):
    """The reference release minutes (rank 3) are never covered and keep no write time: their visibility stays the
    nominal one, so a release loaded today does not move every old minute's visibility to today."""
    from goldbot.data import release
    bars = _minutes(days=1)
    f = tmp_path / "m.parquet"
    bars.drop(columns=["visible_at"]).to_parquet(f)
    store = Store(tmp_path / "data")
    release.load_into_store(store, [f])
    got = store.read("bars_1m", source="dukascopy", symbol="XAUUSD")
    assert len(got) == len(bars)
    assert "available_utc" not in got.columns or pd.to_datetime(got["available_utc"], utc=True).isna().all()


APPEND = re.compile(r"\.append\(\s*(LIVE_TABLE|BROKER_TABLE|\"bars_1m_live\"|\"bars_1m_broker\"|\"bars_1m\")\s*,")


def test_the_writers_above_are_every_append_to_a_broker_feed():
    sites = sorted(f"{p.relative_to(ROOT)}" for p in (ROOT / "goldbot").rglob("*.py") if APPEND.search(p.read_text()))
    assert sites == ["goldbot/data/crossfeed.py", "goldbot/data/release.py", "goldbot/engine/history.py"]
    assert len(APPEND.findall((ROOT / "goldbot/engine/history.py").read_text())) == 1          # BarWriter._run
    assert len(APPEND.findall((ROOT / "goldbot/data/crossfeed.py").read_text())) == 1          # store_new_m1


# ---------------------------------------------------------------------------------------------- 6: pinned value
@pytest.mark.parametrize("card", ["docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md",
                                  "docs/research/prereg-2026-11-24-self-retrain.md"])
def test_stamp_epoch_is_the_value_pinned_in_note_4(card):
    line = next(ln for ln in (ROOT / card).read_text().splitlines() if "Rev 9 implementation note 4" in ln
                and "STAMP_EPOCH` =" in ln)
    m = re.search(r"`STAMP_EPOCH` = (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)", line)
    assert m is not None and pd.Timestamp(m.group(1)) == STAMP_EPOCH == ab.STAMP_EPOCH
