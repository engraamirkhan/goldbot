"""The weekly pull asks the datafeed once before building (ADR 0118 amendment 2026-12-09).

Evidence: on 2026-12-09 datafeed.dukascopy.com answered every request from the brain AND the Mac with an instant HTTP 429
and a JSON pointer to the requester-pays S3 bucket (`wiki.dukascopy.com/en/development/data-export/`). The builder's
backoff (5+15+45+120 s per request) would spend the unit's whole 3 h on a refused host and end `build_failed`, which
says nothing about why. The probe asks for one closed weekday's file; when the host still refuses after one wait, the
run records `throttled` for every due year, builds nothing, leaves the inbox as it is and exits 1."""
import datetime as dt
import importlib.util
import io
import json
import urllib.error
from pathlib import Path

import pandas as pd
import pytest

_spec = importlib.util.spec_from_file_location("dukascopy_pull",
                                               Path(__file__).resolve().parents[1] / "scripts" / "dukascopy_pull.py")
assert _spec is not None and _spec.loader is not None
dp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dp)


def _http(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://datafeed.dukascopy.com/x", code, "nope", None,  # type: ignore[arg-type]
                                  io.BytesIO(b'{"error": "Too Many Requests"}'))


def test_probe_url_is_a_closed_wednesday_at_least_two_days_back_with_dukascopys_zero_based_month():
    # Wednesday 2026-12-09: the Wednesday before (12-02) is the newest one at least 2 days old
    assert dp.probe_url(dt.date(2026, 12, 9)) == (
        "https://datafeed.dukascopy.com/datafeed/XAUUSD/2026/11/02/BID_candles_min_1.bi5")
    # Saturday 2027-01-02 -> Wednesday 2026-12-30 (December is month 11)
    assert dp.probe_url(dt.date(2027, 1, 2)).endswith("/XAUUSD/2026/11/30/BID_candles_min_1.bi5")
    # Friday 2026-12-04 -> Wednesday 2026-12-02 (exactly 2 days old)
    assert dp.probe_url(dt.date(2026, 12, 4)).endswith("/2026/11/02/BID_candles_min_1.bi5")


def test_probe_ok_when_the_datafeed_answers():
    asked: list[str] = []

    def get(url: str) -> bytes:
        asked.append(url)
        return b"x"

    assert dp.probe_datafeed(dt.date(2026, 12, 9), get=get, sleep=lambda s: None) == ""
    assert len(asked) == 1


def test_probe_waits_once_then_reports_the_refusal():
    waits: list[float] = []

    def get(url: str) -> bytes:
        raise _http(429)

    got = dp.probe_datafeed(dt.date(2026, 12, 9), get=get, sleep=waits.append)
    assert got.startswith("HTTP 429")
    assert waits == [dp.PROBE_RETRY_WAIT_S]


def test_probe_passes_when_the_second_ask_is_answered():
    n = [0]

    def get(url: str) -> bytes:
        n[0] += 1
        if n[0] == 1:
            raise _http(503)
        return b"ok"

    assert dp.probe_datafeed(dt.date(2026, 12, 9), get=get, sleep=lambda s: None) == ""


def test_probe_reports_a_network_error_after_one_retry():
    calls: list[str] = []
    waits: list[float] = []

    def get(url: str) -> bytes:
        calls.append(url)
        raise OSError("no route to host")

    assert "OSError" in dp.probe_datafeed(dt.date(2026, 12, 9), get=get, sleep=waits.append)
    assert len(calls) == 2 and waits == [dp.PROBE_RETRY_WAIT_S]


def test_a_slow_first_answer_is_asked_again():
    """The datafeed throttles by answering slowly (code review 12-09 MEDIUM): one timeout gets the second ask."""
    n = [0]

    def get(url: str) -> bytes:
        n[0] += 1
        if n[0] == 1:
            raise TimeoutError("timed out")
        return b"ok"

    assert dp.probe_datafeed(dt.date(2026, 12, 9), get=get, sleep=lambda s: None) == ""


def test_an_incomplete_read_is_a_refusal_not_a_traceback():
    import http.client

    def get(url: str) -> bytes:
        raise http.client.IncompleteRead(b"")

    assert "IncompleteRead" in dp.probe_datafeed(dt.date(2026, 12, 9), get=get, sleep=lambda s: None)


def test_a_redirect_is_a_refusal():
    """security review 12-09 LOW: a 3xx would send the build into its 3 h backoff; the probe names it instead."""
    def get(url: str) -> bytes:
        raise urllib.error.HTTPError(url, 302, "Found", {"Location": "https://example.invalid/x"}, None)  # type: ignore[arg-type]

    got = dp.probe_datafeed(dt.date(2026, 12, 9), get=get, sleep=lambda s: None)
    assert got.startswith("HTTP 302") and "redirected to https://example.invalid/x" in got


def test_an_http_404_is_not_a_refusal():
    """A closed weekday with no file (a closure) answers 404: the host serves, the probe passes."""
    def get(url: str) -> bytes:
        raise _http(404)

    assert dp.probe_datafeed(dt.date(2026, 12, 9), get=get, sleep=lambda s: None) == ""


def test_throttled_fails_the_run():
    assert dp.run_failed(dp.Delivery(2026, "throttled", detail="HTTP 429"))


def test_a_refused_probe_builds_nothing_and_leaves_the_inbox(tmp_path, monkeypatch, capsys):
    inbox = tmp_path / "_inbox" / "bars"
    inbox.mkdir(parents=True)
    (inbox / "xauusd_1m_dukascopy_2026.parquet").write_bytes(b"old")
    monkeypatch.setattr(dp, "probe_datafeed", lambda today, **kw: "HTTP 429 Too Many Requests")

    def no_build(*a, **k):
        raise AssertionError("built despite a refused probe")

    monkeypatch.setattr(dp, "run_year", no_build)
    assert dp.main(["--data-root", str(tmp_path), "--years", "2026"]) == 1
    lines = [json.loads(x)["dukascopy_pull"] for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    assert [(r["year"], r["action"]) for r in lines] == [(2026, "throttled")]
    assert "HTTP 429" in lines[0]["detail"] and "ADR 0118" in lines[0]["detail"]
    assert (inbox / "xauusd_1m_dukascopy_2026.parquet").read_bytes() == b"old"
    assert not (inbox / "MANIFEST.jsonl").exists()
    rec = json.loads((tmp_path / dp.PROBE_FILE).read_text())
    assert rec["refused"] == "HTTP 429 Too Many Requests" and pd.Timestamp(rec["asked_utc"]).tz is not None


def test_no_probe_skips_the_probe(tmp_path, monkeypatch):
    def probe(today, **kw):
        raise AssertionError("probed despite --no-probe")

    monkeypatch.setattr(dp, "probe_datafeed", probe)
    monkeypatch.setattr(dp, "run_year", lambda y, **kw: dp.Delivery(y, "unchanged"))
    assert dp.main(["--data-root", str(tmp_path), "--years", "2026", "--no-probe"]) == 0
    assert not (tmp_path / dp.PROBE_FILE).exists()              # nothing was asked: the last answer stands


def test_a_passing_probe_runs_the_build(tmp_path, monkeypatch):
    monkeypatch.setattr(dp, "probe_datafeed", lambda today, **kw: "")
    seen: list[int] = []
    def run_year(y: int, **kw: object) -> object:
        seen.append(y)
        return dp.Delivery(y, "unchanged")

    monkeypatch.setattr(dp, "run_year", run_year)
    assert dp.main(["--data-root", str(tmp_path), "--years", "2026"]) == 0
    assert seen == [2026] and json.loads((tmp_path / dp.PROBE_FILE).read_text())["refused"] == ""


@pytest.mark.parametrize("today", [dt.date(2026, 12, d) for d in range(1, 15)])
def test_probe_day_is_always_a_wednesday_two_to_eight_days_back(today):
    url = dp.probe_url(today)
    y, m0, d = (int(x) for x in url.split("/XAUUSD/")[1].split("/")[:3])
    day = dt.date(y, m0 + 1, d)
    assert day.weekday() == 2 and 2 <= (today - day).days <= 8
