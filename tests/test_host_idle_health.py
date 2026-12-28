"""host_idle: the brain says when its 7-day use is under the provider's limits for an idle free host
(BRAIN-IDLE-RECLAIM)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.ops import health
from goldbot.ops.checks import host_idle as HI
from tests.test_health import NOW, make_ctx

WEEK = 1008                                               # 10-minute samples in 7 days


def _week(cpu: float = 4.0, memory: float = 12.0, network: float = 0.01, n: int = WEEK,
          end: pd.Timestamp = NOW) -> list[HI.UsageSample]:
    return [HI.UsageSample(ts=end - pd.Timedelta(minutes=10 * i), cpu=cpu, memory=memory, network=network)
            for i in range(n)][::-1]


def _check(tmp_path: Path, samples: list[HI.UsageSample]) -> health.Check:
    c = health.check_host_idle(make_ctx(tmp_path, usage_reader=lambda now: samples))
    assert c is not None
    return c


def test_every_metric_under_the_limit_warns_with_its_numbers(tmp_path):
    c = _check(tmp_path, _week())
    assert (c.name, c.status) == ("host_idle", "warn")
    assert "cpu 4.0%, memory 12.0%, network 0.0%" in c.reason and "RUNBOOK" in c.reason


@pytest.mark.parametrize("busy", [{"cpu": 20.0}, {"memory": 20.0}, {"network": 20.0}])
def test_one_metric_at_the_limit_is_enough_to_not_be_idle(tmp_path, busy):
    assert _check(tmp_path, _week(**busy)).status == "ok"


def test_it_is_the_95th_percentile_not_the_peak_or_the_mean(tmp_path):
    peaks = _week(cpu=90.0, n=40) + _week(n=WEEK - 40)            # 4% of the week busy
    assert _check(tmp_path, sorted(peaks, key=lambda s: s.ts)).status == "warn"
    more = _week(cpu=90.0, n=60) + _week(n=WEEK - 60)             # 6%: the mean is still 9%
    assert _check(tmp_path, sorted(more, key=lambda s: s.ts)).status == "ok"
    assert HI.p95([float(i) for i in range(1, 101)]) == 95.0


@pytest.mark.parametrize("samples, why", [
    ([], "0 of 1008"),
    (_week(cpu=50.0, n=900), "900 of 1008"),                      # busy, but too short to say
    (_week(cpu=50.0, n=960, end=NOW - pd.Timedelta(hours=2)), "newest"),
])
def test_missing_short_or_stale_history_is_cant_check_never_a_pass(tmp_path, samples, why):
    c = _check(tmp_path, samples)
    assert c.status == "warn" and c.reason.startswith("can't check") and why in c.reason


@pytest.mark.parametrize("exc", [FileNotFoundError("sadf"), subprocess.TimeoutExpired("sadf", 10),
                                 subprocess.CalledProcessError(2, "sadf"), json.JSONDecodeError("x", "", 0),
                                 KeyError("memory")])
def test_an_unreadable_history_is_cant_check(tmp_path, exc):
    def broken(now: pd.Timestamp) -> list[HI.UsageSample]:
        raise exc
    c = health.check_host_idle(make_ctx(tmp_path, usage_reader=broken))
    assert c is not None and c.status == "warn" and c.reason.startswith("can't check")


def _row(ts: pd.Timestamp) -> dict[str, Any]:
    """One interval as sadf 12.6.1 printed it on the brain, with rounder numbers."""
    return {"timestamp": {"date": f"{ts:%Y-%m-%d}", "time": f"{ts:%H:%M:%S}", "utc": 1, "interval": 600},
            "cpu-load": [{"cpu": "all", "usr": 3.0, "nice": 0.5, "sys": 1.0, "iowait": 9.0, "steal": 8.0, "irq": 0.25,
                          "soft": 0.25, "guest": 0.0, "gnice": 0.0, "idle": 78.0}],
            "memory": {"memfree": 1, "avail": 1, "memused": 1, "memused-percent": 11.56},
            "network": {"net-dev": [{"iface": "lo", "rxkB": 9e9, "txkB": 9e9},
                                    {"iface": "enp0s6", "rxkB": 1000.0, "txkB": 48828.125}]}}


def test_the_reader_takes_the_last_seven_days_from_the_day_files(tmp_path):
    for back in range(0, 9):
        (tmp_path / f"sa{NOW - pd.Timedelta(days=back):%d}").write_text("")
    (tmp_path / f"sa{NOW - pd.Timedelta(days=3):%d}").unlink()    # a day without a file is a gap, not an error
    seen: list[str] = []

    def run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        seen.append(Path(cmd[2]).name)
        day = next(NOW - pd.Timedelta(days=b) for b in range(9) if f"sa{NOW - pd.Timedelta(days=b):%d}" == seen[-1])
        rows = [_row(day.normalize() + pd.Timedelta(hours=h)) for h in (13, 14, 15)]
        doc = {"sysstat": {"hosts": [{"number-of-cpus": 2, "statistics": rows}]}}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(doc), stderr="")
    got = HI.read_usage(NOW, tmp_path, run)
    assert len(seen) == 7 and seen[-1] == f"sa{NOW:%d}"
    assert got[0].ts == NOW - pd.Timedelta(days=7) + pd.Timedelta(hours=1) and got[-1].ts == NOW   # NOW is 14:00
    assert got[0].cpu == 5.0 and got[0].memory == 11.56                       # no iowait, no steal
    assert got[0].network == pytest.approx(20.0)                              # 400 Mbps out, of 2 x 1 Gbps; lo ignored


def test_only_a_provider_host_gets_the_line(tmp_path, monkeypatch):
    assert health.check_host_idle(make_ctx(tmp_path)) is None
    tag = tmp_path / "tag"
    assert not HI.on_provider(tag)
    tag.write_text("OracleCloud.com\n")
    assert HI.on_provider(tag)
    for here in (True, False):
        monkeypatch.setattr(health, "on_provider", lambda here=here: here)
        assert (health.HealthContext.from_runtime(tmp_path).usage_reader is not None) is here


def test_it_never_pages(tmp_path):
    assert not "host_idle".startswith(health.NOTIFY_ON_WARN)
