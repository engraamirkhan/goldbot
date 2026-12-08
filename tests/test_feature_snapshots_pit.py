"""Quant review of a8c3a6d7 (ML1 feature snapshots): point in time by WRITE time, per-decision feed resolution, the
engine's own frame, fair batches across accounts, and bounded retries (goldbot/research/feature_snapshots.py)."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.data.resample import resample_bars
from goldbot.data.store import Store
from goldbot.db.connection import Database
from goldbot.research import exploration_data as ex
from goldbot.research import feature_snapshots as fs
from tests.test_feature_snapshots import DAYS, DECISIONS, START, _minutes

pytestmark = pytest.mark.usefixtures("unknown_arms_are_gold")
AT = DECISIONS[0]
SLOT = START + pd.Timedelta(days=DAYS)
ACC: dict[str, Any] = {"broker_of": {"icm-probe": "icm"}, "symbol_of": {"icm-probe": "XAUUSD"}}
PRICES = [f"{s}_{c}" for s in ("bid", "ask") for c in ("open", "high", "low", "close")]


@pytest.fixture(scope="module")
def minutes() -> pd.DataFrame:
    return _minutes()


def _cand(db: Database, cid: str, at: pd.Timestamp, *, account: str = "icm-probe", tf: str = "1h",
          arm: str = "I1") -> None:
    ex.record_candidate(db, candidate_id=cid, account_id=account, broker="icm", arm_id=arm, family="box",
                        style="intraday", tf=tf, side=1, decision_utc=at, stop_dist=2.0, target_dist=2.0,
                        max_hold_s=3600, taken=False, mu=0.0, branch="blocked", u=0.9, blocked_reason="cap")


def _written(m: pd.DataFrame) -> pd.DataFrame:
    """Minutes as the writers store them now: stamped with their write time, here one second after the close (inside
    account_bars.LIVE_WRITE_GRACE: built live, so known at the close as the engine knew it)."""
    return m.drop(columns=["visible_at"]).assign(available_utc=m["ts_utc"] + pd.Timedelta(minutes=1, seconds=1))


def _same(a: fs.Snapshot | None, b: fs.Snapshot | None) -> bool:
    assert a is not None and b is not None
    return a.features.keys() == b.features.keys() and all(
        (x is None and b.features[k] is None)
        or (x is not None and b.features[k] is not None
            and bool(np.isclose(x, float(b.features[k] or 0.0), rtol=1e-9, atol=1e-12)))
        for k, x in a.features.items())


def _stored(db: Database, cid: str) -> fs.Snapshot:
    row = fs.read_snapshots(db).loc[cid].to_dict()
    return fs.Snapshot(features={str(k): None if pd.isna(v) else float(v) for k, v in row.items()}, feature_version="x",
                       available_utc_max=AT)


def _spiked(m: pd.DataFrame, ts: pd.Timestamp, by: float = 25.0) -> pd.DataFrame:
    out = m.copy()
    i = out["ts_utc"] == ts
    out.loc[i, PRICES] = out.loc[i, PRICES] + by
    return out


LATE = AT - pd.Timedelta(minutes=5)              # a minute inside the decision's own 1h bar


# ---------------------------------------------------------------------------------------------- the writers
def test_the_engines_minute_writer_stamps_each_batch_with_its_write_time(tmp_path, minutes):
    from goldbot.data.resample import BAR_COLUMNS
    from goldbot.engine.history import LIVE_TABLE, BarWriter
    store = Store(tmp_path / "data")
    before = pd.Timestamp.now("UTC")
    w = BarWriter(store, "icm", "XAUUSD")
    w.put(minutes.head(30)[BAR_COLUMNS])
    assert w.join(30)
    got = store.read(LIVE_TABLE, source="icm")
    assert "available_utc" in got.columns and (pd.to_datetime(got["available_utc"], utc=True) >= before).all()


def test_the_broker_m1_reconcile_stamps_its_minutes_with_their_write_time(tmp_path):
    from goldbot.data import crossfeed as cf
    from goldbot.data.resample import ticks_to_1m
    from tests.test_crossfeed import NOW, FakeBroker, as_broker_m1, day_ticks
    ticks = day_ticks()
    store = Store(tmp_path / "data")
    store.append("ticks", ticks, source="icm-demo", dedupe=False)
    before = pd.Timestamp.now("UTC")
    cf.reconcile_account(store, FakeBroker(as_broker_m1(ticks_to_1m(ticks))), "icm-demo", "XAUUSD", NOW)
    got = store.read(cf.BROKER_TABLE, source="icm-demo")
    assert len(got) and (pd.to_datetime(got["available_utc"], utc=True) >= before).all()


# ---------------------------------------------------------------------------------------------- point in time
def test_a_minute_written_after_the_decision_is_not_read_at_it(tmp_path, minutes):
    """A back-filled minute carries visible_at = its close; its write time decides when it was known."""
    store = Store(tmp_path / "data")
    stored = _written(_spiked(minutes, LATE))
    stored.loc[stored["ts_utc"] == LATE, "available_utc"] = AT + pd.Timedelta(hours=2)
    store.append("bars_1m_live", stored, source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    assert fs.snapshot_pending(db, store, as_of=SLOT, **ACC)["status"] == {"ok": 1}
    without = fs.decision_features(minutes[minutes["ts_utc"] != LATE], "1h", AT)
    assert _same(_stored(db, "c"), without)
    assert not _same(_stored(db, "c"), fs.decision_features(_spiked(minutes, LATE), "1h", AT))      # power
    assert fs.snapshot_pit(db, "c") == ("written", 0)


def test_a_minute_revised_after_the_decision_reads_the_version_known_then_from_the_next_feed(tmp_path, minutes):
    """The engine's minute was rewritten after the decision (a re-pull with new prices); the terminal's M1 had the
    minute before it. Each decision resolves feeds as of itself: the live table's revision is not visible yet, so the
    broker M1 version is read."""
    store = Store(tmp_path / "data")
    live = _written(_spiked(minutes, LATE))
    live.loc[live["ts_utc"] == LATE, "available_utc"] = AT + pd.Timedelta(hours=3)
    store.append("bars_1m_live", live, source="icm", symbol="XAUUSD")
    store.append("bars_1m_broker", _written(minutes[minutes["ts_utc"] == LATE]), source="icm-probe", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    fs.snapshot_pending(db, store, as_of=SLOT, **ACC)
    assert _same(_stored(db, "c"), fs.decision_features(minutes, "1h", AT))


def test_a_quarantined_minute_is_read_by_no_snapshot(tmp_path, minutes):
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", _written(_spiked(minutes, LATE)), source="icm", symbol="XAUUSD")
    store.append("bars_quarantine", _written(minutes[minutes["ts_utc"] == LATE]), source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    fs.snapshot_pending(db, store, as_of=SLOT, **ACC)
    assert _same(_stored(db, "c"), fs.decision_features(minutes[minutes["ts_utc"] != LATE], "1h", AT))


def test_a_quarantined_version_still_in_its_table_after_a_crash_is_read_by_no_snapshot(tmp_path, minutes):
    """`quarantine.move_rows` writes the quarantine copy before it rewrites the table, so a crash leaves the row in
    both: the version-precise rule still drops it (same minute, same visible_at and write time as the copy)."""
    store = Store(tmp_path / "data")
    bad = _stamped(_spiked(minutes, LATE))
    store.append("bars_1m_live", bad, source="icm", symbol="XAUUSD")
    store.append("bars_quarantine", bad[bad["ts_utc"] == LATE].assign(from_table="bars_1m_live",
                                                                        quarantine_reason="tz_mislabel"),
                 source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    fs.snapshot_pending(db, store, as_of=SLOT, **ACC)
    assert _same(_stored(db, "c"), fs.decision_features(minutes[minutes["ts_utc"] != LATE], "1h", AT))


FIXED_AT = LATE + pd.Timedelta(minutes=3)        # the honest correction's write time: after the close, before AT


def _corrected_store(tmp_path, minutes: pd.DataFrame, *, fix: dict[str, Any] | None = None,
                     fix_source: str = "icm") -> Store:
    """The 2026-10-26 incident on one minute (docs/data/feature-parity-rc3.md): the broker's live key held a wrong copy
    of LATE (spiked); it was moved to quarantine (`quarantine.move_rows`), and an honest correction was written to the
    same table with visible_at = available_utc = its write time (never backdated). The terminal's M1 replays the
    spike."""
    from goldbot.data import quarantine as qr
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", _stamped(_spiked(minutes, LATE)), source="icm", symbol="XAUUSD")
    qr.move_rows(store, "bars_1m_live", source="icm", symbol="XAUUSD", reason=qr.TZ_MISLABEL,
                 select=lambda _, r: pd.to_datetime(r["ts_utc"], utc=True) == LATE, now=FIXED_AT, apply=True)
    row = minutes[minutes["ts_utc"] == LATE].assign(visible_at=FIXED_AT, available_utc=FIXED_AT)
    for col, value in (fix or {}).items():
        row = row.drop(columns=[col]) if value is None else row.assign(**{col: value})
    store.append("bars_1m_live", row, source=fix_source, symbol="XAUUSD")
    spike = _spiked(minutes, LATE)
    store.append("bars_1m_broker", _written(spike[spike["ts_utc"] == LATE]), source="icm-probe", symbol="XAUUSD")
    return store


def test_an_honest_correction_of_a_quarantined_minute_is_read_once_written_as_the_engine_holds_it(tmp_path, minutes):
    """RC3 of feature parity (docs/data/feature-parity-rc3.md): the quarantine dropped every version of a quarantined
    minute, the honest correction the engine reads included, so every icm vector's d1/h4 context differed from the
    engine's (23 of 23 after the 2026-12-08 deploy; 0 with the correction read). The snapshot now drops only the
    quarantined version: the correction counts from its write time, as the engine holds it."""
    store = _corrected_store(tmp_path, minutes)
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    assert fs.snapshot_pending(db, store, as_of=SLOT, **ACC)["status"] == {"ok": 1}
    assert _same(_stored(db, "c"), fs.decision_features(minutes, "1h", AT))
    assert not _same(_stored(db, "c"), fs.decision_features(minutes[minutes["ts_utc"] != LATE], "1h", AT))  # power


def test_a_quarantined_minute_is_never_back_filled_from_another_feed_and_the_arm_read_keeps_the_minute_rule(tmp_path,
                                                                                                          minutes):
    """Version-precise quarantine is the snapshot's read only (`minute_versions(quarantine="version")`): before the
    correction is written the minute has no version at all (the terminal's M1 replays the spike: quant 2026-10-27),
    from its write time the correction's prices; the default (the arm read, research/arm_integrity.py, and every
    other caller) still leaves the minute out of every feed."""
    from goldbot.data.account_bars import as_of_minutes, minute_versions
    store = _corrected_store(tmp_path, minutes)
    kw: dict[str, Any] = {"account_id": "icm-probe", "broker": "icm", "symbol": "XAUUSD",
                          "start": LATE - pd.Timedelta(hours=1), "end": LATE + pd.Timedelta(hours=1), "as_of": SLOT,
                          "legacy_before": None, "reference": None}
    exact = minute_versions(store, quarantine="version", **kw)
    before = as_of_minutes(exact, FIXED_AT - pd.Timedelta(seconds=1))
    assert LATE not in set(before["ts_utc"])
    after = as_of_minutes(exact, FIXED_AT)
    got = after[after["ts_utc"] == LATE]
    want = minutes[minutes["ts_utc"] == LATE]
    assert len(got) == 1 and got["bid_close"].iloc[0] == want["bid_close"].iloc[0] and got["rank"].iloc[0] == 0
    default = minute_versions(store, **kw)
    assert LATE not in set(default["ts_utc"]) and len(default) == len(exact) - 1


def _versions_at(store: Store, *at: pd.Timestamp) -> list[set[pd.Timestamp]]:
    from goldbot.data.account_bars import as_of_minutes, minute_versions
    v = minute_versions(store, account_id="icm-probe", broker="icm", symbol="XAUUSD",
                        start=LATE - pd.Timedelta(hours=1), end=LATE + pd.Timedelta(hours=1), as_of=SLOT,
                        legacy_before=None, reference=None, quarantine="version")
    return [set(as_of_minutes(v, t)["ts_utc"]) for t in at]


AS_OFS = (LATE + pd.Timedelta(minutes=1), LATE + pd.Timedelta(minutes=2), FIXED_AT, AT, SLOT)


@pytest.mark.parametrize("fix", [
    {"available_utc": None},                                                      # (a) no write stamp
    {"visible_at": LATE + pd.Timedelta(minutes=1), "available_utc": LATE + pd.Timedelta(minutes=1, seconds=30)},  # (b)
], ids=["unstamped", "live-built"])
def test_an_unstamped_or_live_built_version_of_a_quarantined_minute_is_read_by_no_snapshot(tmp_path, minutes, fix):
    """Quant C1 (review of RC3): at a quarantined minute only a version in the correction form of data/quarantine.py
    (available_utc stamped, visible_at >= available_utc) is read. A same-feed version no quarantine row names but
    without a write stamp (a), or stamped as built live at the close (b), is read at no as_of; the honest correction
    still is."""
    store = _corrected_store(tmp_path / "bad", minutes, fix=fix)
    assert all(LATE not in got for got in _versions_at(store, *AS_OFS))
    honest = _versions_at(_corrected_store(tmp_path / "ok", minutes), FIXED_AT - pd.Timedelta(seconds=1), FIXED_AT)
    assert LATE not in honest[0] and LATE in honest[1]


def test_a_quarantine_on_the_legacy_live_key_never_releases_an_own_key_copy_no_quarantine_row_judged(tmp_path, minutes):
    """Code review LOW of RC3: the live feed's two keys are two feeds for the quarantine. A correction-form copy on
    the account's own key (source icm-probe) of a minute quarantined only from the broker's legacy key (source icm)
    was never judged by any quarantine row, so the minute stays out of every feed."""
    store = _corrected_store(tmp_path, minutes, fix_source="icm-probe")
    assert all(LATE not in got for got in _versions_at(store, *AS_OFS))


def test_minutes_without_a_write_time_mark_the_snapshot_pit_nominal(tmp_path, minutes):
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", minutes.drop(columns=["visible_at"]), source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    fs.snapshot_pending(db, store, as_of=SLOT, **ACC)
    pit, nominal = fs.snapshot_pit(db, "c")
    assert pit == "nominal" and nominal is not None and nominal > 0


# ---------------------------------------------------------------------------------------------- the engine's frame
def _engine_row(minutes: pd.DataFrame, tf: str, at: pd.Timestamp) -> dict[str, Any]:
    """engine.frames.frame on the engine's memory at `at`, through Engine._context (no Engine is started)."""
    from goldbot.engine import frames
    from goldbot.engine.runner import Engine
    primary = object()
    eng: Any = SimpleNamespace(book=primary, primary=primary, cfg=SimpleNamespace(feature_window=fs.FEATURE_WINDOW),
                               _ctx_cache={}, _resample=resample_bars)
    eng._context = lambda complete, ctf, ts: Engine._context(eng, complete, ctf, ts)
    complete = minutes[minutes["visible_at"] <= at].tail(fs.ENGINE_MINUTES).reset_index(drop=True)
    fr = frames.frame(eng, complete, tf, at)
    assert fr is not None
    row = fr.X.drop(columns=[c for c in ("ts_utc", "visible_at") if c in fr.X.columns]).iloc[-1]
    return {str(k): (None if pd.isna(v) else float(v)) for k, v in row.items()}


@pytest.mark.parametrize("tf", ["15m", "1h"])
def test_a_snapshot_is_exactly_the_engines_frame_row_on_the_same_minutes(minutes, tf):
    for at in (DECISIONS[0], DECISIONS[5] + pd.Timedelta(minutes=15)):
        snap = fs.decision_features(minutes, tf, at)
        assert snap is not None
        engine = fs.Snapshot(features=_engine_row(minutes, tf, at), feature_version="x", available_utc_max=at)
        assert _same(snap, engine)


# ---------------------------------------------------------------------------------------------- batches
def test_a_stuck_account_never_starves_a_healthy_one_and_waits_for_its_retry_date(tmp_path, minutes):
    """Quant HIGH: 700 pending bars of an account with no bars ahead of a healthy account's backlog."""
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", _written(minutes), source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    for i in range(700):
        _cand(db, f"dead-{i}", AT + pd.Timedelta(days=3, minutes=i), account="dead-acc", tf="1m")
    for i in range(3):
        _cand(db, f"lost-{i}", AT + pd.Timedelta(days=2, minutes=i), account="gone-acc", tf="1m")
    for i, at in enumerate(DECISIONS[:4]):
        _cand(db, f"ok-{i}", at)
    brokers = {"icm-probe": "icm", "dead-acc": "vantage"}
    rep = fs.snapshot_pending(db, store, broker_of=brokers, symbol_of={}, as_of=SLOT, max_decisions=600)
    assert {f"ok-{i}" for i in range(4)} <= set(fs.read_snapshots(db).index)
    assert rep["no_bars"] == ["dead-acc"] and rep["unknown_account"] == ["gone-acc"]
    again = fs.snapshot_pending(db, store, broker_of=brokers, symbol_of={}, as_of=SLOT + pd.Timedelta(hours=1))
    assert again["deferred"] == ["dead-acc", "gone-acc"] and again["no_bars"] == []
    later = fs.snapshot_pending(db, store, broker_of=brokers, symbol_of={},
                                as_of=SLOT + fs.ACCOUNT_RETRY_AFTER + pd.Timedelta(minutes=1))
    assert later["no_bars"] == ["dead-acc"]                     # tried again once its date passed


def test_the_nightly_batch_is_shared_fairly_between_accounts(tmp_path, minutes):
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", _written(minutes), source="icm", symbol="XAUUSD")
    store.append("bars_1m_live", _written(minutes), source="icm2", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    for i, at in enumerate(DECISIONS[:5]):
        _cand(db, f"a{i}", at)
        _cand(db, f"b{i}", at, account="icm-two")
    rep = fs.snapshot_pending(db, store, broker_of={"icm-probe": "icm", "icm-two": "icm2"}, symbol_of={},
                              as_of=SLOT, max_decisions=4)
    got = set(fs.read_snapshots(db).index)
    assert rep["decisions"] == 4 and len({c for c in got if c[0] == "a"}) == 2 == len({c for c in got if c[0] == "b"})


# ---------------------------------------------------------------------------------------------- retries
def test_too_little_history_is_retried_a_bounded_number_of_nights_then_recorded(tmp_path, minutes):
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", _written(minutes), source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "early", START + pd.Timedelta(days=1))
    for night in range(fs.MAX_ATTEMPTS):
        rep = fs.snapshot_pending(db, store, as_of=SLOT + night * pd.Timedelta(days=1), **ACC)
        assert rep["status"] == {"insufficient_bars": 1}
        assert rep["written"] == (1 if night == fs.MAX_ATTEMPTS - 1 else 0)
    assert fs.snapshot_pending(db, store, as_of=SLOT + 9 * pd.Timedelta(days=1), **ACC)["decisions"] == 0
    with db.connection() as conn:
        assert conn.execute("SELECT status FROM exploration_feature_snapshots").fetchone()[0] == "insufficient_bars"


def test_a_retry_the_same_night_is_not_attempted(tmp_path, minutes):
    store = Store(tmp_path / "data")
    store.append("bars_1m_live", _written(minutes), source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "early", START + pd.Timedelta(days=1))
    fs.snapshot_pending(db, store, as_of=SLOT, **ACC)
    assert fs.snapshot_pending(db, store, as_of=SLOT + pd.Timedelta(hours=1), **ACC)["decisions"] == 0


def test_the_reference_minutes_the_engine_loads_after_a_restart_fill_an_early_history(tmp_path, minutes):
    """Its own broker minutes start after the decision's history window; the release (dukascopy) minutes the engine
    warm-starts on fill it, so the retry succeeds once they are in the store."""
    store = Store(tmp_path / "data")
    own_from = START + pd.Timedelta(days=30)
    store.append("bars_1m_live", _written(minutes[minutes["ts_utc"] >= own_from]), source="icm", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    at = own_from + pd.Timedelta(hours=2)
    _cand(db, "c", at)
    assert fs.snapshot_pending(db, store, as_of=SLOT, **ACC)["status"] == {"insufficient_bars": 1}
    store.append("bars_1m", minutes[minutes["ts_utc"] < own_from].drop(columns=["visible_at"]), source="dukascopy",
                 symbol="XAUUSD")
    rep = fs.snapshot_pending(db, store, as_of=SLOT + pd.Timedelta(days=1), **ACC)
    assert rep["status"] == {"ok": 1}
    assert _same(_stored(db, "c"), fs.decision_features(minutes, "1h", at))
    assert fs.snapshot_pit(db, "c")[0] == "nominal"            # the release minutes carry no write time


def test_a_snapshot_reads_only_the_minutes_the_engines_warm_start_and_live_feed_hold(tmp_path, minutes):
    """Feature parity 2026-12-07 (G7 red-team F7; docs/data/feature-parity-2026-12-07.md). The engine holds the
    release minutes before its live cut-over and its own live minutes from it on (engine/history.py `warm_start`),
    never the broker-M1 reconcile's copy (bars_1m_broker): not before the cut-over, and not where its live feed has no
    minute (vantage's DST-gap hour, which its bar table closes). The snapshot read the reconcile's minutes there, so
    every brain vector's long context (d1/h4 EMAs, ATRs) and, on vantage, the decision frame itself differed from the
    engine's (0 of 447 equal; reading as the engine does reproduced them exactly)."""
    store = Store(tmp_path / "data")
    own_from = START + pd.Timedelta(days=20)
    hole = (minutes["ts_utc"] >= AT - pd.Timedelta(hours=3)) & (minutes["ts_utc"] < AT - pd.Timedelta(hours=2, minutes=30))
    live = minutes[(minutes["ts_utc"] >= own_from) & ~hole]
    store.append("bars_1m_live", _written(live), source="icm", symbol="XAUUSD")
    store.append("bars_1m", minutes[minutes["ts_utc"] < own_from].drop(columns=["visible_at"]), source="dukascopy",
                 symbol="XAUUSD")
    other = minutes.copy()
    other[PRICES] = other[PRICES] + 0.7                  # the broker's own M1: another feed, other prices
    store.append("bars_1m_broker", _written(other[(other["ts_utc"] < own_from) | hole.to_numpy()]),
                 source="icm-probe", symbol="XAUUSD")
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    assert fs.snapshot_pending(db, store, as_of=SLOT, **ACC)["status"] == {"ok": 1}
    engine = pd.concat([minutes[minutes["ts_utc"] < own_from], live], ignore_index=True)
    assert _same(_stored(db, "c"), fs.decision_features(engine, "1h", AT))
    assert not _same(_stored(db, "c"), fs.decision_features(
        pd.concat([other[other["ts_utc"] < own_from], live, other[hole.to_numpy()]]).sort_values("ts_utc"), "1h", AT))


def test_the_reconcile_still_stands_in_for_a_live_minute_revised_after_the_decision_but_never_fills_a_hole():
    """The engine read rule (`engine_read`): ranks 1/2 only for a minute the live feed holds (its version known at the
    decision may be gone: a revision), release only before the cut-over, live always."""
    ts = pd.to_datetime(["2026-11-01 10:00", "2026-11-01 10:00", "2026-11-02 10:00", "2026-11-02 10:00",
                         "2026-11-02 10:01", "2026-11-02 10:02", "2026-11-02 10:03"], utc=True)
    versions = pd.DataFrame({"ts_utc": ts, "rank": [1, 3, 0, 1, 1, 3, 2]})
    keep = fs.engine_read(versions, pd.Timestamp("2026-11-02", tz="UTC"))
    assert keep.tolist() == [False, True, True, True, False, False, False]
    assert fs.engine_read(versions, None).tolist() == [True] * 7          # no cut-over known: every feed, as before


def _stamped(m: pd.DataFrame) -> pd.DataFrame:
    """`_written` keeping `visible_at`, as the engine's minute writer stores it (the engine's `_clean` reads it)."""
    return _written(m).assign(visible_at=m["ts_utc"] + pd.Timedelta(minutes=1))


def _engine_store(tmp_path, minutes: pd.DataFrame) -> tuple[Store, pd.Timestamp, pd.DataFrame]:
    """One account's store as the feeds write it: the release over the whole span, the broker's legacy live key
    before the own key (overlapping it by an hour, other prices), the own key with a hole, and the broker-M1
    reconcile (other prices) everywhere. Returns (store, own_from, the hole's minutes)."""
    store = Store(tmp_path / "data")
    legacy_from, own_from = START + pd.Timedelta(days=15), START + pd.Timedelta(days=20)
    hole = (minutes["ts_utc"] >= AT - pd.Timedelta(hours=3)) & (minutes["ts_utc"] < AT - pd.Timedelta(hours=2, minutes=30))
    store.append("bars_1m", minutes, source="dukascopy", symbol="XAUUSD")
    legacy = minutes[(minutes["ts_utc"] >= legacy_from) & (minutes["ts_utc"] < own_from + pd.Timedelta(hours=1))].copy()
    legacy[PRICES] = legacy[PRICES] + 0.3
    store.append("bars_1m_live", _stamped(legacy), source="icm", symbol="XAUUSD")
    store.append("bars_1m_live", _stamped(minutes[(minutes["ts_utc"] >= own_from) & ~hole]), source="icm-probe",
                 symbol="XAUUSD")
    other = minutes.copy()
    other[PRICES] = other[PRICES] + 0.7
    store.append("bars_1m_broker", _stamped(other), source="icm-probe", symbol="XAUUSD")
    return store, own_from, minutes[hole.to_numpy()]


def test_the_snapshot_reader_and_the_engines_store_reader_resolve_the_same_minute_versions(tmp_path, minutes,
                                                                                         monkeypatch):
    """ADR 0120 quant condition (b), one source of truth: on one store the snapshot's read (`minute_versions` with
    the legacy key unbound, `engine_read` at its `live_cutover`, `as_of_minutes`) and the engine's own warm-start read
    (engine/history.py `_store_reader`, the release cut at the first own minute) hold the same minutes, version for
    version. A change to either rule that the other does not follow fails here."""
    from goldbot.data.account_bars import as_of_minutes, minute_versions
    from goldbot.engine import books, history
    store, _, hole = _engine_store(tmp_path, minutes)
    monkeypatch.setattr(books, "live_key", lambda eng: ("icm-probe", "XAUUSD"))
    monkeypatch.setattr(books, "legacy_live_key", lambda eng: ("icm", "XAUUSD"))
    lo, now = START, SLOT
    eng: Any = SimpleNamespace(store=store, cfg=SimpleNamespace(release_symbol="XAUUSD"))
    rel, own = history._store_reader(eng, lo, now)()
    cut = pd.Timestamp(own["ts_utc"].iloc[0])
    engine = pd.concat([rel[rel["ts_utc"] < cut], own], ignore_index=True).sort_values("ts_utc").reset_index(drop=True)
    versions = minute_versions(store, account_id="icm-probe", broker="icm", symbol="XAUUSD", start=lo, end=now,
                               as_of=now, legacy_before=None)
    assert fs.live_cutover(versions) == cut
    snap = as_of_minutes(versions[fs.engine_read(versions, cut)], now)
    assert snap["ts_utc"].tolist() == engine["ts_utc"].tolist()
    assert not set(hole["ts_utc"]) & set(snap["ts_utc"])                     # the hole stays a hole in both
    pd.testing.assert_frame_equal(snap[PRICES].reset_index(drop=True), engine[PRICES].reset_index(drop=True),
                                  check_dtype=False)


def test_snapshot_on_store_truncated_at_decision_equals_full_store(tmp_path, minutes):
    """ADR 0120 Consequences, residual RC4 (quant F4): the snapshot is rebuilt nightly from the whole store, not the
    store as it stood at the decision. Equal in every case but one: a live hole back-filled AFTER the decision makes
    the minute "held" by the live feed, so `engine_read` lets the broker-M1 copy written BEFORE the decision stand in
    for it at the decision, while the engine then held no minute there. The documented difference is exactly that
    minute (about 1e-3 relative on context columns)."""
    store, _, hole = _engine_store(tmp_path, minutes)
    db = Database.open(tmp_path, "aux")
    _cand(db, "c", AT)
    fs.snapshot_pending(db, store, as_of=SLOT, **ACC)
    full = _stored(db, "c")
    from goldbot.data.account_bars import minute_versions
    held = minute_versions(store, account_id="icm-probe", broker="icm", symbol="XAUUSD",
                           start=AT - pd.Timedelta(days=fs.READ_DAYS), end=AT, as_of=AT, legacy_before=None)
    cut = fs.live_cutover(held)
    assert _same(fs.decision_features(held, "1h", AT, cutover=cut), full)
    # the same store with only the rows written by the decision is the same store here (nothing written after it)
    truncated, _, _ = _engine_store(tmp_path / "t", minutes)
    db_t = Database.open(tmp_path / "t", "aux")
    _cand(db_t, "c", AT)
    fs.snapshot_pending(db_t, truncated, as_of=AT, **ACC)
    assert _same(_stored(db_t, "c"), full)
    # RC4: the live hole is back-filled two hours after the decision; the full store now reads the reconcile's copy
    store.append("bars_1m_live", _stamped(hole).assign(available_utc=AT + pd.Timedelta(hours=2)), source="icm-probe",
                 symbol="XAUUSD")
    db2 = Database.open(tmp_path / "late", "aux")
    _cand(db2, "c", AT)
    fs.snapshot_pending(db2, store, as_of=SLOT, **ACC)
    late = _stored(db2, "c")
    assert not _same(late, full)                                             # the documented difference ...
    other = hole.copy()
    other[PRICES] = other[PRICES] + 0.7                                      # the reconcile's copy of the hole
    from goldbot.data.account_bars import as_of_minutes
    engine_then = as_of_minutes(held[fs.engine_read(held, cut)], AT)        # what the engine held at the decision
    assert not set(hole["ts_utc"]) & set(engine_then["ts_utc"])
    cols = [c for c in other.columns if c in engine_then.columns]
    with_copy = pd.concat([engine_then[cols], other[cols]], ignore_index=True).sort_values("ts_utc", kind="stable").reset_index(drop=True)
    assert _same(late, fs.decision_features(with_copy, "1h", AT))           # ... is exactly the hole's minutes


# ---------------------------------------------------------------------------------------------- coverage
def test_coverage_counts_gold_candidates_only(tmp_path):
    db = Database.open(tmp_path, "aux")
    _cand(db, "g", AT)
    _cand(db, "fx", AT, arm="FX1")
    cov = fs.coverage(db, since=START, instruments={"I1": "XAUUSD", "FX1": "EURUSD"})
    assert cov["candidates"] == 1
