"""`host_idle`: is the free brain host under the provider's limits for an idle instance (finding BRAIN-IDLE-RECLAIM)?

The provider may reclaim an Always Free instance that is idle. Its rule, read 2026-12-28 at
https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm: over a 7-day period ALL of
"CPU utilization for the 95th percentile is less than 20%", "Network utilization is less than 20%" and "Memory
utilization is less than 20% (applies to A1 shapes only)". The brain is an A1 shape, so the three count. The page names
a percentile for the CPU only and defines neither the network nor the memory measure; this check takes the 95th
percentile of each and reads the undefined ones the low way, so it warns early rather than late:

  cpu      user, nice, system and interrupt time
  memory   sysstat's %memused: page cache and all slab left out. The provider's agent on the host is built with a
           library that leaves out the cache and reclaimable slab only, so its reading should be a few points higher
  network  the busier direction of the busiest interface, against 1 Gbps per OCPU (the A1 shape's bandwidth)

The history is the host's own sysstat (one sample per 10 min, 7 days kept): nothing new is sampled. These are
10-minute averages, not the provider's own metrics, which the brain has no credentials to read.

  warn  every metric's 95th percentile is under LIMIT_PCT, or the history is missing, stale or short ("can't check")
  ok    at least one is at or above it: the instance is not idle by the rule

The three values are kept once a week, so the trend can be read (goldbot/ops/host_use.py); a week that could not be
stored is said in the line and never changes its status.

Absent off the provider's hosts. Never FAIL and not in health.NOTIFY_ON_WARN: it is a standing risk, not an outage, and
no action on the brain clears it (never make load up). Losing the host is told by the outside dead-man alert.
"""
from __future__ import annotations

import json
import math
import sqlite3
import subprocess
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Sequence

import pandas as pd

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.ops import host_use
from goldbot.ops.checks._base import Check, _age
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "host_idle"
LIMIT_PCT = 20.0
WINDOW = timedelta(days=7)
SAMPLE_S = 600.0                  # Ubuntu's sysstat-collect.timer
MIN_COVERAGE = 0.9                # share of the window's samples needed (sysstat itself misses one at each midnight)
STALE_S = 3600.0                  # the newest sample may be this old
GBPS_PER_OCPU = 1.0               # VM.Standard.A1.Flex; one CPU of it is one OCPU
SYSSTAT_DIR = Path("/var/log/sysstat")
ASSET_TAG = Path("/sys/class/dmi/id/chassis_asset_tag")
PROVIDER_TAG = "OracleCloud.com"
HOW = "RUNBOOK 'Idle host (host_idle)'"


class UsageSample(FrozenRecord):
    """One sysstat interval, each value in percent of what the host has."""

    ts: UtcTimestamp
    cpu: float
    memory: float
    network: float


def on_provider(tag: Path = ASSET_TAG) -> bool:
    """This host is one of the provider's instances (the firmware's asset tag)."""
    try:
        return tag.read_text(encoding="utf-8").strip() == PROVIDER_TAG
    except (OSError, ValueError):
        return False


def _sample(row: dict[str, Any], cpus: int) -> UsageSample:
    t, cpu = row["timestamp"], row["cpu-load"][0]
    kib_s = max((max(float(i["rxkB"]), float(i["txkB"])) for i in row["network"]["net-dev"] if i["iface"] != "lo"),
                default=0.0)
    return UsageSample(ts=pd.Timestamp(f"{t['date']}T{t['time']}", tz="UTC"),
                       cpu=sum(float(cpu[k]) for k in ("usr", "nice", "sys", "irq", "soft")),
                       memory=float(row["memory"]["memused-percent"]),
                       network=100.0 * kib_s * 1024 * 8 / (GBPS_PER_OCPU * 1e9 * cpus))


def read_usage(now: pd.Timestamp, sa_dir: Path = SYSSTAT_DIR,
               run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> list[UsageSample]:
    """The sysstat samples of the 7 days to `now`, oldest first. A day without a file is a gap for the check to judge;
    raises OSError, ValueError, KeyError or subprocess.SubprocessError when sysstat or a file cannot be read."""
    out: list[UsageSample] = []
    for back in range(WINDOW.days, -1, -1):
        f = sa_dir / f"sa{now - timedelta(days=back):%d}"
        if not f.exists():
            continue
        p = run(["sadf", "-j", str(f), "--", "-u", "ALL", "-r", "-n", "DEV"], capture_output=True, text=True,
                timeout=10, check=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
        for host in json.loads(p.stdout)["sysstat"]["hosts"]:
            out += [_sample(row, int(host["number-of-cpus"])) for row in host["statistics"]]
    return sorted((s for s in out if now - WINDOW < s.ts <= now), key=lambda s: s.ts)


def p95(values: Sequence[float]) -> float:
    """The 95th percentile by nearest rank."""
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


@register_check("global", block=BLOCK_TAIL, pos=189, when=lambda ctx: ctx.usage_reader is not None)
def check_host_idle(ctx: HealthContext) -> Check | None:
    """See the module docstring."""
    if ctx.usage_reader is None:
        return None
    try:
        got = ctx.usage_reader(ctx.now)
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError) as exc:
        return Check(name=NAME, status="warn", reason=f"can't check: the host's sysstat history is unreadable "
                                                      f"({type(exc).__name__}); {HOW}")
    want = WINDOW.total_seconds() / SAMPLE_S
    if len(got) < MIN_COVERAGE * want:
        return Check(name=NAME, status="warn", reason=f"can't check: {len(got)} of {want:.0f} sysstat samples in the "
                                                      f"last 7 days; {HOW}")
    age_s = (ctx.now - got[-1].ts).total_seconds()
    if age_s > STALE_S:
        return Check(name=NAME, status="warn", reason=f"can't check: the newest sysstat sample is {_age(age_s)} old; {HOW}")
    use = {"cpu": p95([s.cpu for s in got]), "memory": p95([s.memory for s in got]),
           "network": p95([s.network for s in got])}
    msg = "7-day 95th percentile: " + ", ".join(f"{k} {v:.1f}%" for k, v in use.items())
    try:
        host_use.store(ctx.state_dir, ctx.now, len(got), use)
    except (sqlite3.Error, OSError) as exc:
        msg += f" (weekly value not stored: {type(exc).__name__})"
    if all(v < LIMIT_PCT for v in use.values()):
        return Check(name=NAME, status="warn", reason=f"{msg}: all under the provider's {LIMIT_PCT:.0f}% idle limit, so "
                                                      f"it may reclaim this free host; {HOW}")
    return Check(name=NAME, status="ok", reason=f"{msg}: not idle by the provider's rule (all under {LIMIT_PCT:.0f}%)")
