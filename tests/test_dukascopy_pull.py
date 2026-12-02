"""The always-on weekly Dukascopy pull (scripts/dukascopy_pull.py, ADR 0118): it rebuilds the
current year next to the brain's inbox with the existing builder (scripts/dukascopy_year.py) and delivers the file into
<data_root>/_inbox/bars with a sha256 manifest, never shrinking what the inbox holds."""
import datetime as dt
import hashlib
import importlib.util
import json
from pathlib import Path

import pandas as pd
import pytest

_spec = importlib.util.spec_from_file_location("dukascopy_pull",
                                               Path(__file__).resolve().parents[1] / "scripts" / "dukascopy_pull.py")
assert _spec is not None and _spec.loader is not None
dp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dp)

NAME = "xauusd_1m_dukascopy_2026.parquet"


def _bars(start: str, n: int) -> pd.DataFrame:
    ts = pd.date_range(start, periods=n, freq="1min", tz="UTC")
    return pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1), "bid_close": 4000.0,
                         "ask_close": 4000.3, "dq_flag": ""})


def _write(path: Path, df: pd.DataFrame) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False)
    return path


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_years_due_is_the_current_year_and_last_year_in_januarys_first_week():
    assert dp.years_due(dt.date(2026, 12, 2)) == [2026]
    assert dp.years_due(dt.date(2027, 1, 3)) == [2026, 2027]
    assert dp.years_due(dt.date(2027, 1, 8)) == [2027]


def test_deliver_installs_the_file_with_a_sha256_sidecar_and_a_manifest_line(tmp_path):
    inbox = tmp_path / "_inbox" / "bars"
    built = _write(tmp_path / "work" / f"{NAME}.new", _bars("2026-11-30 23:00", 120))
    res = dp.deliver(built, inbox, NAME, now=pd.Timestamp("2026-12-05 04:30", tz="UTC"))
    dest = inbox / NAME
    assert res.action == "delivered" and dest.exists()
    assert res.sha256 == _sha(dest) == _sha(built)
    assert (inbox / f"{NAME}.sha256").read_text() == f"{res.sha256}  {NAME}\n"
    rows = [json.loads(x) for x in (inbox / dp.MANIFEST).read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["name"] == NAME and rows[0]["sha256"] == res.sha256
    assert rows[0]["rows"] == 120 and rows[0]["last_bar_utc"].startswith("2026-12-01T00:59")
    assert rows[0]["previous_sha256"] is None
    assert not list(inbox.glob(".*.part"))             # the loader's glob never sees a half-copied file


def test_deliver_is_idempotent_for_an_unchanged_file(tmp_path):
    inbox = tmp_path / "_inbox" / "bars"
    built = _write(tmp_path / "work" / f"{NAME}.new", _bars("2026-11-30 23:00", 120))
    now = pd.Timestamp("2026-12-05 04:30", tz="UTC")
    dp.deliver(built, inbox, NAME, now=now)
    again = dp.deliver(built, inbox, NAME, now=now)
    assert again.action == "unchanged"
    assert len((inbox / dp.MANIFEST).read_text().splitlines()) == 1


def test_deliver_refuses_a_file_that_would_shrink_the_inbox(tmp_path):
    """Never shrink: a throttled rebuild with fewer bars or an earlier last bar leaves the inbox file as it is."""
    inbox = tmp_path / "_inbox" / "bars"
    old = _write(inbox / NAME, _bars("2026-11-02 00:00", 500))
    before = _sha(old)
    fewer = _write(tmp_path / "work" / "fewer.parquet", _bars("2026-11-02 00:00", 400))
    with pytest.raises(dp.Refused, match="fewer"):
        dp.deliver(fewer, inbox, NAME, now=pd.Timestamp("2026-12-05", tz="UTC"))
    earlier = _write(tmp_path / "work" / "earlier.parquet", _bars("2026-11-01 00:00", 600))
    with pytest.raises(dp.Refused, match="earlier"):
        dp.deliver(earlier, inbox, NAME, now=pd.Timestamp("2026-12-05", tz="UTC"))
    assert _sha(inbox / NAME) == before and not (inbox / dp.MANIFEST).exists()


def test_deliver_records_the_previous_sha_when_it_replaces_a_file(tmp_path):
    inbox = tmp_path / "_inbox" / "bars"
    old = _write(inbox / NAME, _bars("2026-11-02 00:00", 500))
    before = _sha(old)
    grown = _write(tmp_path / "work" / "grown.parquet", _bars("2026-11-02 00:00", 900))
    res = dp.deliver(grown, inbox, NAME, now=pd.Timestamp("2026-12-05", tz="UTC"))
    assert res.action == "delivered" and res.previous_sha256 == before
    row = json.loads((inbox / dp.MANIFEST).read_text().splitlines()[-1])
    assert row["previous_sha256"] == before and row["rows"] == 900


def test_build_command_is_polite_archive_only_and_keeps_complete_months(tmp_path):
    cmd = dp.build_command(Path("/opt/goldbot/scripts"), 2026, existing=tmp_path / NAME, out=tmp_path / "o",
                           report=tmp_path / "r.md", tmp=tmp_path / "t", pause=1.5)
    assert cmd[1].endswith("scripts/dukascopy_year.py") and cmd[2] == "2026"
    assert "--no-node-fallback" in cmd                    # never downloads and runs npx code on the brain
    assert cmd[cmd.index("--pause") + 1] == "1.5"
    assert cmd[cmd.index("--existing") + 1] == str(tmp_path / NAME)
    assert "--refetch-all" not in cmd and "--retry-flagged" not in cmd


def test_run_year_keeps_the_inbox_when_the_build_fails(tmp_path, monkeypatch):
    inbox = tmp_path / "_inbox" / "bars"
    old = _write(inbox / NAME, _bars("2026-11-02 00:00", 500))
    before = _sha(old)
    monkeypatch.setattr(dp, "_build", lambda cmd: 3)
    res = dp.run_year(2026, data_root=tmp_path, scripts_dir=tmp_path, pause=1.0,
                      now=pd.Timestamp("2026-12-05 04:30", tz="UTC"))
    assert res.action == "build_failed" and _sha(inbox / NAME) == before


def test_run_year_mirrors_the_delivery_into_the_research_bars_path(tmp_path, monkeypatch):
    """The brain's research.discovery.bars_path (/opt/goldbot/data/_raw/bars) was the data-v1 download folder, frozen
    at 2026-10-18 since the inbox took over: the pull keeps it in step with the inbox (same guard, own manifest)."""
    mirror = tmp_path / "_raw" / "bars"
    _write(mirror / NAME, _bars("2026-10-01 00:00", 100))

    def build(cmd):
        _write(Path(cmd[cmd.index("--out") + 1]), _bars("2026-10-01 00:00", 300))
        return 0

    monkeypatch.setattr(dp, "_build", build)
    monkeypatch.setattr(dp, "_coverage", lambda *a: 0)
    res = dp.run_year(2026, data_root=tmp_path, scripts_dir=tmp_path, pause=1.0,
                      now=pd.Timestamp("2026-12-05 04:30", tz="UTC"), mirrors=[mirror])
    assert res.action == "delivered"
    assert _sha(mirror / NAME) == _sha(tmp_path / "_inbox" / "bars" / NAME)
    assert (mirror / dp.MANIFEST).exists() and (mirror / f"{NAME}.sha256").exists()
    assert res.mirrored == [str(mirror)]


def test_a_mirror_is_brought_up_to_date_even_when_the_inbox_was_already(tmp_path, monkeypatch):
    inbox, mirror = tmp_path / "_inbox" / "bars", tmp_path / "_raw" / "bars"
    built = _bars("2026-10-01 00:00", 300)
    _write(inbox / NAME, built)
    _write(mirror / NAME, _bars("2026-10-01 00:00", 100))
    monkeypatch.setattr(dp, "_build", lambda cmd: (_write(Path(cmd[cmd.index("--out") + 1]), built), 0)[1])
    monkeypatch.setattr(dp, "_coverage", lambda *a: 0)
    res = dp.run_year(2026, data_root=tmp_path, scripts_dir=tmp_path, pause=1.0,
                      now=pd.Timestamp("2026-12-05 04:30", tz="UTC"), mirrors=[mirror])
    assert res.action == "unchanged" and _sha(mirror / NAME) == _sha(inbox / NAME)


def test_build_command_passes_a_request_timeout_for_a_slow_datafeed(tmp_path):
    cmd = dp.build_command(Path("/s"), 2026, existing=tmp_path / NAME, out=tmp_path / "o", report=tmp_path / "r.md",
                           tmp=tmp_path / "t", pause=1.0, timeout=90.0)
    assert cmd[cmd.index("--timeout") + 1] == "90.0"


def test_the_manifest_stamps_the_delivery_time_not_the_run_start(tmp_path, monkeypatch):
    """A build runs for minutes to hours: delivered_utc is when the file landed (2026-12-02: the first backfill
    line said 09:09, the start of a 33-minute run)."""
    monkeypatch.setattr(dp, "_build", lambda cmd: (_write(Path(cmd[cmd.index("--out") + 1]),
                                                          _bars("2026-10-01 00:00", 30)), 0)[1])
    monkeypatch.setattr(dp, "_coverage", lambda *a: 0)
    start = pd.Timestamp("2026-01-03 04:20", tz="UTC")       # a run start well before the delivery
    dp.run_year(2026, data_root=tmp_path, scripts_dir=tmp_path, pause=1.0, now=start)
    row = json.loads((tmp_path / "_inbox" / "bars" / dp.MANIFEST).read_text().splitlines()[-1])
    assert pd.Timestamp(row["delivered_utc"]) > start + pd.Timedelta(days=1)
