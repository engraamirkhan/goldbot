"""Health `bars:dukascopy`: the research bars' freshness (2026-12-02: the store ended 2026-11-06 for 26 days and
nothing said so). WARN when the newest Dukascopy 1m bar is more than BARS_DUKASCOPY_WARN_DAYS old; never FAIL (nothing
trades on these bars). None where the store keeps no Dukascopy bars and the inbox is empty (a dev tree, CI)."""
import pandas as pd

from goldbot.data.resample import BAR_COLUMNS
from goldbot.data.store import Store
from goldbot.ops import health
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


def test_warns_when_the_newest_bar_is_more_than_8_days_old(tmp_path):
    _store_with_last_bar(tmp_path, NOW - pd.Timedelta(days=8, hours=1))
    c = health.check_bars_dukascopy(_ctx(tmp_path))
    assert c is not None and c.name == "bars:dukascopy" and c.status == "warn"
    assert "8.0 d" in c.reason and "goldbot-dukascopy-pull" in c.reason


def test_ok_within_8_days(tmp_path):
    _store_with_last_bar(tmp_path, NOW - pd.Timedelta(days=6))
    c = health.check_bars_dukascopy(_ctx(tmp_path))
    assert c is not None and c.status == "ok" and "6.0 d" in c.reason


def test_reads_the_newest_month_even_when_it_is_a_new_year(tmp_path):
    store = _store_with_last_bar(tmp_path, NOW - pd.Timedelta(days=40))
    ts = pd.date_range(end=NOW - pd.Timedelta(days=1), periods=5, freq="1min")
    df = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1)})
    for c in BAR_COLUMNS[2:]:
        df[c] = 1.0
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
