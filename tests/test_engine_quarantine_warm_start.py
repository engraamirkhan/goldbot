"""The engine's history reads skip a quarantined version still in its table (finding ENGINE-QUARANTINE-WARMSTART).

Design rule (goldbot/data/quarantine.py): `move_rows` writes the quarantine copy first and rewrites the table after it,
so a crash between the two leaves the bad version in both. The engine must then read what it would read after the
finished move: the named version is gone, every other version of the minute (an honest later copy) stays."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pandas as pd
import pytest

from goldbot.data import quarantine as qr
from goldbot.data.account_bars import minute_versions
from goldbot.data.release import load_into_store
from goldbot.data.resample import ticks_to_1m
from goldbot.data.store import Store
from goldbot.engine import Engine, history
from goldbot.engine.history import LIVE_TABLE
from goldbot.ops import health
from tests.test_engine_history_read import LIVE_FROM, TICKS, TickHistory, _engine, _feed
from tests.test_health import make_ctx
from tests.test_store_quarantine import _script

OWN_FROM = pd.Timestamp("2025-03-11", tz="UTC")
LEGACY_FROM = pd.Timestamp("2025-03-07", tz="UTC")
SPIKE = 500.0
# the three keys a gold warm start reads, and a minute range each one alone serves
RELEASE = ("bars_1m", "dukascopy", pd.Timestamp("2025-03-05 10:00", tz="UTC"))
LEGACY = (LIVE_TABLE, "icm", pd.Timestamp("2025-03-10 10:00", tz="UTC"))
OWN = (LIVE_TABLE, "icm-demo", pd.Timestamp("2025-03-12 10:00", tz="UTC"))
FIVE = pd.Timedelta(minutes=5)


class Crash(BaseException):
    """The process died here."""


def _minutes(lo: pd.Timestamp | None, hi: pd.Timestamp) -> pd.DataFrame:
    return ticks_to_1m(TICKS[(TICKS["ts_utc"] < hi) & ((TICKS["ts_utc"] >= lo) if lo is not None else True)])


def _spiked(b: pd.DataFrame, at: pd.Timestamp) -> pd.DataFrame:
    """`b` with the five minutes from `at` wrong by SPIKE."""
    bad = (b["ts_utc"] >= at) & (b["ts_utc"] < at + FIVE)
    assert bad.sum() == 5
    cols = [c for c in b.columns if c.startswith(("bid_", "ask_"))]
    return b.assign(**{c: b[c].where(~bad, b[c] + SPIKE) for c in cols})


def _seed(tmp_path: Path, bad_at: pd.Timestamp) -> Store:
    store = Store(tmp_path / "data")
    store.append("bars_1m", _spiked(_minutes(None, LEGACY_FROM), bad_at) if bad_at < LEGACY_FROM
                 else _minutes(None, LEGACY_FROM), source="dukascopy")
    for source, lo, hi in (("icm", LEGACY_FROM, OWN_FROM), ("icm-demo", OWN_FROM, LIVE_FROM)):
        b = _minutes(lo, hi)
        b = _spiked(b, bad_at) if lo <= bad_at < hi else b
        store.append(LIVE_TABLE, b.assign(available_utc=b["visible_at"]), source=source, symbol="XAUUSD")
    return store


def _move(store: Store, table: str, source: str, at: pd.Timestamp) -> int:
    return qr.move_rows(store, table, source=source, symbol="XAUUSD", reason=qr.BACKDATED_CORRECTION, now=LIVE_FROM,
                        select=lambda _f, r: (r["ts_utc"] >= at) & (r["ts_utc"] < at + FIVE), apply=True)


def _crashed_move(monkeypatch: pytest.MonkeyPatch, store: Store, table: str, source: str, at: pd.Timestamp,
                  after_rewrite: bool = False) -> None:
    """`_move` killed between the quarantine copy and the table rewrite, or (`after_rewrite`) between the rewrite and
    the removal of the old parts: both leave the bad version in both tables."""
    real = Store._write_atomic

    def write(pdir: Path, *a: Any, **kw: Any) -> None:
        if store.table_dir(table) in pdir.parents:
            if after_rewrite:
                real(pdir, *a, **kw)
            raise Crash
        real(pdir, *a, **kw)
    with monkeypatch.context() as m:
        m.setattr(Store, "_write_atomic", staticmethod(write))
        with pytest.raises(Crash):
            _move(store, table, source, at)
    for t in (table, "bars_quarantine"):
        assert len(store.read(t, source=source, symbol="XAUUSD", start=at, end=at + FIVE)) == 5, t


def _corrupt(store: Store) -> tuple[Path, bytes]:
    """The one quarantine part, broken; its path and its good bytes."""
    part, = store.table_dir("bars_quarantine").rglob("*.parquet")
    whole = part.read_bytes()
    part.write_bytes(b"not a parquet file")
    return part, whole


def _warm(tmp_path: Path) -> Engine:
    eng = _engine(tmp_path)
    eng.warm_start(LIVE_FROM)
    return eng


def _at(eng: Engine, at: pd.Timestamp) -> pd.DataFrame:
    b = eng.bars_1m
    return b[(b["ts_utc"] >= at) & (b["ts_utc"] < at + FIVE)]


# ------------------------------------------------------------------------------------------- the crash
@pytest.mark.parametrize("after_rewrite", [False, True], ids=["before_the_rewrite", "before_the_old_parts_go"])
@pytest.mark.parametrize("key", [RELEASE, LEGACY, OWN], ids=["release", "legacy_live", "own_live"])
def test_a_warm_start_after_a_crashed_move_holds_what_it_holds_after_the_finished_move(tmp_path, monkeypatch, key,
                                                                                       after_rewrite):
    table, source, at = key
    _move(_seed(tmp_path / "done", at), table, source, at)
    done = _warm(tmp_path / "done")
    _crashed_move(monkeypatch, _seed(tmp_path / "crashed", at), table, source, at, after_rewrite)
    crashed = _warm(tmp_path / "crashed")
    assert _at(crashed, at).empty                              # the quarantined version is never read
    pd.testing.assert_frame_equal(crashed.bars_1m, done.bars_1m)
    assert crashed.history.cutover == done.history.cutover and not crashed._dq_blocking()


def test_a_crashed_move_of_minutes_with_nanosecond_write_times_is_named(tmp_path, monkeypatch):
    table, source, at = OWN
    store = Store(tmp_path / "data")
    written = pd.Timestamp("2025-03-12 11:00:00.123456789", tz="UTC")
    store.append(table, _minutes(OWN_FROM, LIVE_FROM).assign(available_utc=written), source=source, symbol="XAUUSD")
    _crashed_move(monkeypatch, store, table, source, at)
    eng = _warm(tmp_path)
    assert _at(eng, at).empty and len(eng.bars_1m) > 2000


def test_a_release_reload_never_heals_a_hole_with_a_quarantined_version(tmp_path, monkeypatch):
    table, source, at = RELEASE
    store = _seed(tmp_path, at)
    _crashed_move(monkeypatch, store, table, source, at)
    eng = _warm(tmp_path)
    b = eng.bars_1m
    lo, hi = at - pd.Timedelta(hours=1), at + pd.Timedelta(hours=1)
    eng.bars_1m = b[(b["ts_utc"] < lo) | (b["ts_utc"] >= hi)].reset_index(drop=True)
    assert history.reload_release(eng, LIVE_FROM) == 115       # the two hours but the five quarantined minutes
    assert _at(eng, at).empty


# ------------------------------------------------------------------------------------------- the honest later copy
def test_a_corrected_copy_written_after_the_crash_is_read(tmp_path, monkeypatch):
    table, source, at = OWN
    store = _seed(tmp_path, at)
    _crashed_move(monkeypatch, store, table, source, at)
    good = _minutes(at, at + FIVE)
    store.append(table, good.assign(available_utc=LIVE_FROM - FIVE), source=source, symbol="XAUUSD")
    got = _at(_warm(tmp_path), at)
    assert got["bid_close"].tolist() == good["bid_close"].tolist()


def test_a_corrected_copy_beside_the_quarantined_version_is_read_whatever_their_order(tmp_path, monkeypatch):
    """Both versions in the table (an append that died before its old parts went): the filter runs before the
    one-copy-per-minute rule, so the bad version never shadows the honest one."""
    table, source, at = OWN
    store = _seed(tmp_path, at)
    _crashed_move(monkeypatch, store, table, source, at)
    good = _minutes(at, at + FIVE)                             # lower prices: read before the spiked version
    store.append(table, good.assign(available_utc=LIVE_FROM - FIVE), source=source, symbol="XAUUSD", dedupe=False)
    assert _at(_warm(tmp_path), at)["bid_close"].tolist() == good["bid_close"].tolist()


def test_a_corrected_copy_with_the_same_closes_is_told_apart_by_its_write_time(tmp_path, monkeypatch):
    """A bad high corrected alone: bid and ask close equal the quarantined version's, the write time does not."""
    table, source, at = OWN
    store = _seed(tmp_path, at)
    _crashed_move(monkeypatch, store, table, source, at)
    bad = store.read(table, source=source, symbol="XAUUSD", start=at, end=at + FIVE)
    fixed = bad.drop(columns=["source", "symbol", "year", "month"], errors="ignore").assign(
        bid_high=bad["bid_high"] + 1.0, available_utc=LIVE_FROM - FIVE)
    store.append(table, fixed, source=source, symbol="XAUUSD")
    assert _at(_warm(tmp_path), at)["bid_high"].tolist() == fixed["bid_high"].tolist()


def test_a_repaired_release_minute_with_the_same_stamps_is_read(tmp_path, monkeypatch):
    """The release keeps no write time: a re-pulled minute differs from the quarantined one by its prices only."""
    table, source, at = RELEASE
    store = _seed(tmp_path, at)
    _crashed_move(monkeypatch, store, table, source, at)
    good = _minutes(at, at + FIVE)
    store.append(table, good, source=source)
    assert _at(_warm(tmp_path), at)["bid_close"].tolist() == good["bid_close"].tolist()


def test_a_quarantine_row_of_another_table_or_account_removes_nothing(tmp_path):
    store = _seed(tmp_path, OWN[2])
    before = _warm(tmp_path).bars_1m
    bad = store.read(LIVE_TABLE, source="icm-demo", symbol="XAUUSD", start=OWN[2], end=OWN[2] + FIVE)
    bad = bad.drop(columns=["source", "symbol", "year", "month"], errors="ignore").assign(quarantine_reason="x")
    store.append("bars_quarantine", bad.assign(from_table="bars_1m"), source="icm-demo")
    store.append("bars_quarantine", bad.assign(from_table=LIVE_TABLE), source="icm-probe")
    pd.testing.assert_frame_equal(_warm(tmp_path).bars_1m, before)


def test_minutes_repaired_by_their_visible_at_alone_are_held_and_match_the_snapshot(tmp_path):
    """The reviewed 2026-10-26 repair moves a correction with a backdated visible_at to the quarantine and writes it
    back with the same prices and write time: only visible_at tells the honest copy from the quarantined one."""
    repair, at = _script(), LEGACY[2]
    store = _seed(tmp_path, OWN[2])
    applied = at + pd.Timedelta(hours=6)
    good = _minutes(at, at + FIVE)
    good = good.assign(bid_close=good["bid_close"] + 1.0, available_utc=applied, correction_of=repair.REASON)
    store.append(LIVE_TABLE, good, source="icm", symbol="XAUUSD")
    assert repair.repair_visible_at(store, now=applied + pd.Timedelta(hours=1), apply=True) == 5
    assert len(store.read("bars_quarantine", source="icm")) == 5
    eng = _warm(tmp_path)
    assert _at(eng, at)["bid_close"].tolist() == good["bid_close"].tolist()
    snap = minute_versions(store, account_id="icm-demo", broker="icm", symbol="XAUUSD", start=LEGACY_FROM,
                           end=LIVE_FROM, as_of=LIVE_FROM, reference=None, quarantine="version")
    live = eng.bars_1m[eng.bars_1m["ts_utc"] >= LEGACY_FROM]
    assert set(pd.to_datetime(snap["ts_utc"], utc=True)) == set(live["ts_utc"])


def test_a_re_load_of_an_account_s_file_never_writes_a_moved_minute_back(tmp_path):
    """`load_into_store` stamps an account's minutes after the check: the file's copy has no write time, the moved row
    has one, and it is still the same copy."""
    store, f = Store(tmp_path / "data"), tmp_path / "m1.parquet"
    at = RELEASE[2]
    _spiked(_minutes(None, LEGACY_FROM), at).to_parquet(f)
    load_into_store(store, [f], source="icm-demo")
    assert _move(store, "bars_1m", "icm-demo", at) == 5
    load_into_store(store, [f], source="icm-demo")
    assert store.read("bars_1m", source="icm-demo", start=at, end=at + FIVE).empty


# ------------------------------------------------------------------------------------------- missing or unreadable
def test_a_store_without_a_quarantine_table_warm_starts_whole_and_refuses_nothing(tmp_path):
    store = _seed(tmp_path, OWN[2])
    assert not store.table_dir("bars_quarantine").exists()
    eng = _warm(tmp_path)
    assert len(_at(eng, OWN[2])) == 5 and not eng._dq_blocking() and eng.history.read_error is None


def test_an_unreadable_quarantine_starts_the_engine_refuses_entries_and_heals_when_it_reads_again(tmp_path,
                                                                                                  monkeypatch):
    """Unknown is never "nothing quarantined" (QuarantineReadError): the fail-closed path of any failed history read.
    The engine starts on the bars as stored, so its exits lose nothing (an orphan's ATR stop reads them); health names
    the quarantine; the re-read that lifts the refusal takes the quarantined version out before any entry."""
    table, source, at = OWN
    store = _seed(tmp_path, at)
    _crashed_move(monkeypatch, store, table, source, at)
    part, whole = _corrupt(store)
    eng = _warm(tmp_path)                                      # no crash
    assert eng._dq_blocking() == {"history_read"} and len(eng.bars_1m) > 10_000 and eng._atr_now() is not None
    _feed(eng, LIVE_FROM, LIVE_FROM + pd.Timedelta(minutes=20))
    c = health.check_engine(make_ctx(tmp_path), "icm-demo")
    assert c.status == "fail" and "QuarantineReadError" in c.reason and "exits run" in c.reason
    part.write_bytes(whole)
    _feed(eng, LIVE_FROM + pd.Timedelta(minutes=20), LIVE_FROM + pd.Timedelta(hours=2))
    assert not eng._dq_blocking() and len(eng.bars_1m) > 10_000 and _at(eng, at).empty
    assert eng.bars_1m["ts_utc"].is_unique and eng.bars_1m["ts_utc"].is_monotonic_increasing
    assert eng.bars_1m["ts_utc"].iloc[-1] > LIVE_FROM          # the live minutes since the start are kept


def test_a_broken_quarantine_file_of_another_account_refuses_entries_and_the_log_names_the_file(tmp_path, caplog):
    store = _seed(tmp_path, OWN[2])
    bad = _minutes(OWN[2], OWN[2] + FIVE).assign(from_table=LIVE_TABLE, quarantine_reason="x")
    store.append("bars_quarantine", bad, source="vantage-demo", symbol="XAUUSD")
    part, _ = _corrupt(store)
    assert _warm(tmp_path)._dq_blocking() == {"history_read"}
    assert any(part.name in r.getMessage() for r in caplog.records)


def test_a_re_read_that_returns_no_bars_keeps_the_window_and_the_refusal(tmp_path, monkeypatch):
    """A missing data root reads as empty frames: no proof that every stored minute is bad."""
    table, source, at = OWN
    store = _seed(tmp_path, at)
    _crashed_move(monkeypatch, store, table, source, at)
    part, whole = _corrupt(store)
    eng = _warm(tmp_path)
    before = eng.bars_1m
    (tmp_path / "data").rename(tmp_path / "gone")
    history.reread(eng, LIVE_FROM + pd.Timedelta(minutes=31))
    pd.testing.assert_frame_equal(eng.bars_1m, before)
    assert eng._dq_blocking() == {"history_read"} and eng._atr_now() is not None
    (tmp_path / "gone").rename(tmp_path / "data")
    part.write_bytes(whole)
    history.reread(eng, LIVE_FROM + pd.Timedelta(minutes=62))
    assert not eng._dq_blocking() and len(eng.bars_1m) == len(before) - 5 and _at(eng, at).empty


class DownBroker:
    def copy_ticks(self, *_a: Any, **_kw: Any) -> pd.DataFrame:
        raise RuntimeError("broker down")


def test_the_healing_re_read_keeps_the_minutes_only_a_broker_fill_had(tmp_path, monkeypatch):
    """The engine was down nine hours and the quarantine did not read at the start. The first fill fails; 30 minutes
    later the re-read and the second fill start at the same close and the fill merges first: its minutes are not in the
    read's result, and only the minutes the unfiltered warm start loaded may go."""
    table, source, at = OWN
    store = _seed(tmp_path, at)
    _crashed_move(monkeypatch, store, table, source, at)
    part, whole = _corrupt(store)
    now = LIVE_FROM + pd.Timedelta(hours=9)
    eng = _engine(tmp_path, backfill_page_ticks=2000)
    h = eng.history
    reads: list[Callable[[], None]] = []
    h.spawn = reads.append                                     # the read's thread, run when the test says so
    eng.warm_start(now, DownBroker())
    assert h.fill is not None and h.fill.done.wait(60)
    history.absorb(eng)
    part.write_bytes(whole)
    h.broker, h.gaps = TickHistory(TICKS[TICKS["ts_utc"] < now]), {"15m": {}}
    close = now + pd.Timedelta(minutes=30)
    history.after_close(eng, close)
    assert len(reads) == 1 and h.fill is not None
    reads[0]()
    assert h.fill.done.wait(60)
    history.after_close(eng, close + pd.Timedelta(minutes=15))
    ts = eng.bars_1m["ts_utc"]
    assert ((ts >= LIVE_FROM) & (ts < now)).sum() == len(_minutes(LIVE_FROM, now)) > 500
    assert not eng._dq_blocking() and _at(eng, at).empty and h.unfiltered is None


def test_the_healing_re_read_keeps_the_minutes_a_rebase_replaced_with_the_brokers(tmp_path, monkeypatch):
    table, source, at = OWN
    store = _seed(tmp_path, at)
    _crashed_move(monkeypatch, store, table, source, at)
    part, whole = _corrupt(store)
    eng = _warm(tmp_path)
    part.write_bytes(whole)
    rel, own = history._store_reader(eng, LIVE_FROM - pd.Timedelta(days=30), LIVE_FROM)()   # read before the rebase
    hole, b = LEGACY_FROM - pd.Timedelta(hours=12), eng.bars_1m
    eng.bars_1m = b[(b["ts_utc"] < hole) | (b["ts_utc"] >= hole + pd.Timedelta(hours=2))].reset_index(drop=True)
    broker = _minutes(hole, LEGACY_FROM)
    broker = broker.assign(bid_close=broker["bid_close"] + 1.0)
    fill: Any = SimpleNamespace(rebase=(hole, eng.history.cutover), rebase_bars=broker, covered=[])
    assert history._rebase(eng, fill)
    history._merge_read(eng, rel, own)
    got = eng.bars_1m[(eng.bars_1m["ts_utc"] >= hole) & (eng.bars_1m["ts_utc"] < LEGACY_FROM)]
    assert got["bid_close"].tolist() == broker["bid_close"].tolist() and _at(eng, at).empty


def test_a_store_that_reads_nothing_still_starts_the_engine_when_the_quarantine_failed_first(tmp_path, monkeypatch):
    _seed(tmp_path, OWN[2])
    calls: list[str] = []

    def read(_store: Store, table: str, **_kw: Any) -> pd.DataFrame:
        calls.append(table)
        if len(calls) == 1:
            return _minutes(OWN[2], OWN[2] + FIVE)             # the bars read once; the quarantine and the rest raise
        raise RuntimeError("store broken")
    monkeypatch.setattr(Store, "read", read)
    eng = _engine(tmp_path)
    assert eng.warm_start(LIVE_FROM) == 0 and calls[1] == "bars_quarantine"
    assert eng._dq_blocking() == {"history_read"} and eng.history.unfiltered is None


# ------------------------------------------------------------------------------------------- the cost
def test_the_quarantine_is_read_only_over_the_window_being_loaded(tmp_path, monkeypatch):
    _seed(tmp_path, OWN[2])
    asked: list[dict[str, Any]] = []
    real = Store.read

    def read(store: Store, table: str, **kw: Any) -> pd.DataFrame:
        if table == "bars_quarantine":
            asked.append(kw)
        return real(store, table, **kw)
    monkeypatch.setattr(Store, "read", read)
    eng = _warm(tmp_path)
    lo = LIVE_FROM - pd.Timedelta(days=history._window_days(eng))
    assert {(a["source"], a["symbol"]) for a in asked} == {(s, "XAUUSD") for s in ("dukascopy", "icm", "icm-demo")}
    assert len(asked) == 3 and all(a["start"] == lo and a["end"] == LIVE_FROM for a in asked)
