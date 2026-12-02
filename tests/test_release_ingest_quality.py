"""Quality checks on every bar ingest (design: Data quality): the weekly inbox load runs check_bars on the minutes it
adds, keeps error rows out of the bar tables (bars_quarantine) and records the events in dq_events. A re-load of the
same files adds no rows, no quarantine and no events (idempotent)."""
from pathlib import Path

import pandas as pd

from goldbot.data import release
from goldbot.data.resample import BAR_COLUMNS
from goldbot.data.store import Store


def _bars(start: str, n: int, price: float = 4000.0) -> pd.DataFrame:
    ts = pd.date_range(start, periods=n, freq="1min", tz="UTC")
    df = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1),
                       "bid_open": price, "bid_high": price + 0.5, "bid_low": price - 0.5, "bid_close": price,
                       "ask_open": price + 0.3, "ask_high": price + 0.8, "ask_low": price - 0.2,
                       "ask_close": price + 0.3, "tick_count": 5.0, "spread_mean": 0.3, "spread_max": 1.3})
    df["tick_count_ask"] = 4.0
    df["dq_flag"] = ""
    df["source"] = "dukascopy"
    return df


def _file(tmp: Path, df: pd.DataFrame) -> Path:
    p = tmp / "_inbox" / "bars" / "xauusd_1m_dukascopy_2026.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(p, index=False)
    return p


def test_inbox_load_quarantines_error_rows_and_records_dq_events_once(tmp_path):
    store = Store(tmp_path)
    old = _bars("2026-11-03 10:00", 60)                        # Tuesday, market open
    store.append("bars_1m", old[BAR_COLUMNS], source="dukascopy")
    new = pd.concat([old, _bars("2026-11-03 11:00", 60)], ignore_index=True)
    bad = new.index[-10]
    new.loc[bad, ["ask_close"]] = new.loc[bad, "bid_close"] - 1.0      # bid > ask: an error row
    new.loc[bad, "spread_mean"] = -1.0
    f = _file(tmp_path, new)

    release.load_into_store(store, [f])
    m1 = store.read("bars_1m", source="dukascopy")
    assert len(m1) == 119 and new.loc[bad, "ts_utc"] not in set(m1["ts_utc"])
    q = store.read("bars_quarantine", source="dukascopy")
    assert len(q) == 1 and q["from_table"].iloc[0] == "bars_1m" and "bid_gt_ask" in q["quarantine_reason"].iloc[0]
    ev = store.read("dq_events", source="dukascopy")
    assert "bid_gt_ask" in set(ev["check"])
    ingest = ev[ev["check"] == "ingest"]
    assert len(ingest) == 1 and ingest["severity"].iloc[0] == "info"
    assert "60 new 1m bars" in ingest["detail"].iloc[0] and "1 quarantined" in ingest["detail"].iloc[0]

    # the weekly load runs again on the same inbox: nothing new, nothing recorded twice
    release.load_into_store(store, [f])
    assert len(store.read("dq_events", source="dukascopy")) == len(ev)
    assert len(store.read("bars_quarantine", source="dukascopy")) == 1
    assert len(store.read("bars_1m", source="dukascopy")) == 119


def test_inbox_load_flags_an_in_session_gap_as_a_warning_and_keeps_the_rows(tmp_path):
    store = Store(tmp_path)
    store.append("bars_1m", _bars("2026-11-03 10:00", 30)[BAR_COLUMNS], source="dukascopy")
    new = pd.concat([_bars("2026-11-03 10:00", 30), _bars("2026-11-03 10:30", 10), _bars("2026-11-03 11:00", 10)],
                    ignore_index=True)                        # 10:40..10:59 missing on an open Tuesday
    release.load_into_store(store, [_file(tmp_path, new)])
    assert len(store.read("bars_1m", source="dukascopy")) == 50
    ev = store.read("dq_events", source="dukascopy")
    gaps = ev[ev["check"] == "gap_in_session"]
    assert len(gaps) == 1 and gaps["severity"].iloc[0] == "warning"
    assert store.read("bars_quarantine", source="dukascopy").empty


def test_the_boundary_with_the_stored_bars_is_checked_too(tmp_path):
    """A week the pull never delivered shows as a gap event at the first load after it, not as silence."""
    store = Store(tmp_path)
    store.append("bars_1m", _bars("2026-11-03 10:00", 30)[BAR_COLUMNS], source="dukascopy")
    later = _bars("2026-11-03 12:00", 30)                     # 10:30..11:59 missing, open market
    release.load_into_store(store, [_file(tmp_path, pd.concat([_bars("2026-11-03 10:00", 30), later]))])
    gaps = store.read("dq_events", source="dukascopy").query("check == 'gap_in_session'")
    assert len(gaps) == 1 and pd.Timestamp(gaps["ts_utc"].iloc[0]) == pd.Timestamp("2026-11-03 10:29", tz="UTC")


def test_a_repaired_interior_day_is_checked_and_recorded_too(tmp_path):
    """A targeted refetch adds minutes before the newest stored bar (a lost Sunday open): they are new to the store and
    go through the same checks, with an ingest row, though they are not after the last bar."""
    store = Store(tmp_path)
    mon = _bars("2026-11-09 00:00", 60)
    store.append("bars_1m", mon[BAR_COLUMNS], source="dukascopy")
    sun = _bars("2026-11-08 23:00", 60)
    sun.loc[sun.index[5], "ask_close"] = sun.loc[sun.index[5], "bid_close"] - 1.0
    release.load_into_store(store, [_file(tmp_path, pd.concat([sun, mon], ignore_index=True))])
    assert len(store.read("bars_1m", source="dukascopy")) == 119
    assert len(store.read("bars_quarantine", source="dukascopy")) == 1
    ev = store.read("dq_events", source="dukascopy")
    assert "bid_gt_ask" in set(ev["check"]) and "60 new 1m bars" in ev.loc[ev["check"] == "ingest", "detail"].iloc[0]
    release.load_into_store(store, [_file(tmp_path, pd.concat([sun, mon], ignore_index=True))])
    assert len(store.read("dq_events", source="dukascopy")) == len(ev)


def test_a_refetched_minute_that_passes_the_checks_repairs_its_quarantined_copy(tmp_path):
    """Code review LOW 3 of afda82e0: a quarantined minute is not blocked for ever. A later delivery with different
    values for it goes through the checks again and, clean, reaches bars_1m; the quarantine row stays as lineage
    (quarantine.py: never edited, never deleted) but no longer hides the minute. The same bad values stay out."""
    store = Store(tmp_path)
    rows = _bars("2026-11-03 10:00", 60)
    bad_ts = rows.loc[30, "ts_utc"]
    broken = rows.copy()
    broken["ask_close"] = broken["ask_close"].where(broken.index != 30, broken["bid_close"] - 1.0)
    broken.loc[30, "spread_mean"] = -1.0
    release.load_into_store(store, [_file(tmp_path, broken)])
    assert bad_ts not in set(store.read("bars_1m", source="dukascopy")["ts_utc"])
    release.load_into_store(store, [_file(tmp_path, broken)])          # same bad copy again: still out
    assert bad_ts not in set(store.read("bars_1m", source="dukascopy")["ts_utc"])
    release.load_into_store(store, [_file(tmp_path, rows)])            # a clean refetch: repaired
    m1 = store.read("bars_1m", source="dukascopy")
    assert bad_ts in set(m1["ts_utc"]) and len(m1) == 60
    assert len(store.read("bars_quarantine", source="dukascopy")) == 1
    ev = store.read("dq_events", source="dukascopy")
    assert ev.loc[ev["check"] == "ingest", "detail"].str.startswith("1 new 1m bars").sum() == 1
    release.load_into_store(store, [_file(tmp_path, rows)])            # idempotent after the repair
    assert len(store.read("dq_events", source="dukascopy")) == len(ev)
