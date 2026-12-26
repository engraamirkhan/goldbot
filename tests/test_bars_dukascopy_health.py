"""Health `bars:dukascopy`: the research bars' freshness (2026-12-02: the store ended 2026-11-06 for 26 days and
nothing said so). WARN when the newest Dukascopy 1m bar is more than BARS_DUKASCOPY_WARN_DAYS old; never FAIL (nothing
trades on these bars). None where the store keeps no Dukascopy bars and the inbox is empty (a dev tree, CI)."""
import json

import pandas as pd

from goldbot.data.resample import BAR_COLUMNS
from goldbot.data.store import Store
from goldbot.ops import health
from goldbot.ops.checks import feeds
from tests.test_dukascopy_pull_probe import dp
from tests.test_health import NOW, SETTINGS, make_ctx


def _store_with_last_bar(tmp_path, last: pd.Timestamp) -> Store:
    store = Store(tmp_path / "data")
    ts = pd.date_range(end=last, periods=30, freq="1min")
    df = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1)})
    for c in BAR_COLUMNS[2:]:
        df[c] = 1.0
    store.append("bars_1m", df, source="dukascopy")
    return store


def _ctx(tmp_path):
    return make_ctx(tmp_path, settings=SETTINGS.model_copy(update={"data_root": str(tmp_path / "data")}))


def test_warns_when_the_newest_bar_is_more_than_8_and_a_half_days_old(tmp_path):
    _store_with_last_bar(tmp_path, NOW - pd.Timedelta(days=8, hours=13))
    c = health.check_bars_dukascopy(_ctx(tmp_path))
    assert c is not None and c.name == "bars:dukascopy" and c.status == "warn"
    assert "8.5 d" in c.reason and "goldbot-dukascopy-pull" in c.reason


def test_ok_within_8_days(tmp_path):
    _store_with_last_bar(tmp_path, NOW - pd.Timedelta(days=6))
    c = health.check_bars_dukascopy(_ctx(tmp_path))
    assert c is not None and c.status == "ok" and "6.0 d" in c.reason


def test_reads_the_newest_month_even_when_it_is_a_new_year(tmp_path):
    store = _store_with_last_bar(tmp_path, NOW - pd.Timedelta(days=40))
    ts = pd.date_range(end=NOW - pd.Timedelta(days=1), periods=5, freq="1min")
    df = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1)})
    for col in BAR_COLUMNS[2:]:
        df[col] = 1.0
    store.append("bars_1m", df, source="dukascopy")
    c = health.check_bars_dukascopy(_ctx(tmp_path))
    assert c is not None and c.status == "ok" and "1.0 d" in c.reason


def test_none_without_dukascopy_bars_and_an_empty_inbox(tmp_path):
    assert health.check_bars_dukascopy(_ctx(tmp_path)) is None


def test_warns_when_the_inbox_holds_files_but_the_store_has_no_bars(tmp_path):
    inbox = tmp_path / "data" / "_inbox" / "bars"
    inbox.mkdir(parents=True)
    (inbox / "xauusd_1m_dukascopy_2026.parquet").write_bytes(b"x")
    c = health.check_bars_dukascopy(_ctx(tmp_path))
    assert c is not None and c.status == "warn" and "no Dukascopy 1m bars" in c.reason


def _research_file(folder, last: pd.Timestamp):
    folder.mkdir(parents=True, exist_ok=True)
    ts = pd.date_range(end=last, periods=10, freq="1min")
    pd.DataFrame({"ts_utc": ts, "bid_close": 1.0}).to_parquet(folder / f"xauusd_1m_dukascopy_{last.year}.parquet")
    pd.DataFrame({"ts_utc": ts - pd.Timedelta(days=400), "bid_close": 1.0}).to_parquet(
        folder / f"xauusd_1m_dukascopy_{last.year - 1}.parquet")


def _ctx_with_bars_path(tmp_path, path):
    s = SETTINGS.model_copy(update={"data_root": str(tmp_path / "data")})
    disc = s.research.discovery.model_copy(update={"bars_path": str(path)})
    s = s.model_copy(update={"research": s.research.model_copy(update={"discovery": disc})})
    return make_ctx(tmp_path, settings=s)


def test_warns_when_the_research_bars_path_is_stale_though_the_store_is_fresh(tmp_path):
    """Coordinator 2026-12-02: research.discovery.bars_path (_raw/bars on the brain) ended 2026-10-18 while the store
    moved on; discovery and the cost-of-record refresh read it, so the line covers it too."""
    _store_with_last_bar(tmp_path, NOW - pd.Timedelta(days=1))
    raw = tmp_path / "data" / "_raw" / "bars"
    _research_file(raw, NOW - pd.Timedelta(days=45))
    c = health.check_bars_dukascopy(_ctx_with_bars_path(tmp_path, raw))
    assert c is not None and c.status == "warn" and "research.discovery.bars_path" in c.reason
    assert "45.0 d" in c.reason


def test_ok_when_store_and_research_bars_path_are_both_fresh(tmp_path):
    _store_with_last_bar(tmp_path, NOW - pd.Timedelta(days=1))
    raw = tmp_path / "data" / "_raw" / "bars"
    _research_file(raw, NOW - pd.Timedelta(days=2))
    c = health.check_bars_dukascopy(_ctx_with_bars_path(tmp_path, raw))
    assert c is not None and c.status == "ok" and "research bars 2.0 d" in c.reason


def test_a_holiday_friday_does_not_trip_the_warning(tmp_path):
    """Code review LOW 4: Christmas 2026 and New Year 2027 are Fridays. Before the 2027-01-02 06:00 load the newest bar
    is Thursday 2026-12-24's early close, 8 d 12 h old: one closure day in the window adds a day of slack."""
    now = pd.Timestamp("2027-01-02 05:59", tz="UTC")
    _store_with_last_bar(tmp_path, pd.Timestamp("2026-12-24 17:45", tz="UTC"))
    c = health.check_bars_dukascopy(make_ctx(tmp_path, now=now, settings=SETTINGS.model_copy(
        update={"data_root": str(tmp_path / "data")})))
    assert c is not None and c.status == "ok", c


def test_a_missed_week_still_warns_after_8_and_a_half_days(tmp_path):
    _store_with_last_bar(tmp_path, NOW - pd.Timedelta(days=8, hours=13))
    c = health.check_bars_dukascopy(_ctx(tmp_path))
    assert c is not None and c.status == "warn"


def test_a_stale_store_names_the_weekly_probe_and_the_ruling_and_no_consumer_that_is_gone(tmp_path):
    """DUKASCOPY-S3-SOURCE pass criterion 3: the line reads the weekly probe's result and cites the quant ruling."""
    _store_with_last_bar(tmp_path, NOW - pd.Timedelta(days=25))
    c = health.check_bars_dukascopy(_ctx(tmp_path))
    assert c is not None and c.status == "warn" and "no weekly probe result recorded" in c.reason
    probe = tmp_path / "data" / dp.PROBE_FILE
    assert probe == tmp_path / "data" / feeds.PROBE_FILE                    # the writer's path is the reader's
    probe.parent.mkdir(parents=True)
    probe.write_text(json.dumps({"asked_utc": "2026-12-26T04:20:01+00:00",
                                 "refused": "HTTP 429 Too Many Requests for https://x.example/a.bi5"}))
    c = health.check_bars_dukascopy(_ctx(tmp_path))
    assert c is not None and c.status == "warn"
    assert "weekly probe 2026-12-26T04:20 UTC: refused (HTTP 429 Too Many Requests)" in c.reason
    assert "ruling-2026-12-18-bars-and-twin-parity.md" in c.reason and "goldbot-dukascopy-pull" in c.reason
    assert "history replay" not in c.reason
    probe.write_text(json.dumps({"asked_utc": "2026-12-26T04:20:01+00:00", "refused": ""}))
    c = health.check_bars_dukascopy(_ctx(tmp_path))
    assert c is not None and "UTC: served" in c.reason
