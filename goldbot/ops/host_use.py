"""BRAIN-IDLE-RECLAIM: the brain's 7-day 95th percentiles of cpu, memory and network, one stored row a week.

health's `host_idle` measures them on every pass from the host's own sysstat, which keeps 7 days, so no trend survived.
The first pass of an ISO week (from Monday 00:00 UTC) that could measure stores its values under that Monday, in
state/health_outages.db `host_use_weekly`: the row describes the 7 days before `measured`. A week in which nothing could
be measured has no row. Reading only what the host did: nothing here makes load.

  python -m goldbot.ops.host_use [--state-dir state]      # the stored weeks, oldest first
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from goldbot.base import FrozenRecord, UtcTimestamp
from goldbot.ops import health_store

TABLE = "host_use_weekly"
_DDL = (f"CREATE TABLE IF NOT EXISTS {TABLE} (week TEXT PRIMARY KEY, measured_ns INTEGER NOT NULL, "
        "samples INTEGER NOT NULL, cpu REAL NOT NULL, memory REAL NOT NULL, network REAL NOT NULL)")


class WeekUse(FrozenRecord):
    """One week's row; the three metrics are 95th percentiles in percent of what the host has."""

    week: date
    measured: UtcTimestamp
    samples: int
    cpu: float
    memory: float
    network: float


def store(state_dir: str | Path, now: pd.Timestamp, samples: int, use: dict[str, float]) -> None:
    """Keep `use` as the row of `now`'s week unless the week has one. Raises sqlite3.Error or OSError."""
    week = str(now.date() - timedelta(days=now.weekday()))
    if health_store.rows(state_dir, TABLE, f"SELECT 1 FROM {TABLE} WHERE week = ?", (week,)):
        return
    with health_store.writing(state_dir, _DDL) as con:
        con.execute(f"INSERT OR IGNORE INTO {TABLE} VALUES (?, ?, ?, ?, ?, ?)",
                    (week, int(now.value), samples, use["cpu"], use["memory"], use["network"]))


def weeks(state_dir: str | Path) -> list[WeekUse]:
    """The stored weeks, oldest first. Raises sqlite3.Error."""
    got = health_store.rows(state_dir, TABLE,
                            f"SELECT week, measured_ns, samples, cpu, memory, network FROM {TABLE} ORDER BY week")
    return [WeekUse(week=date.fromisoformat(w), measured=pd.Timestamp(ns, unit="ns", tz="UTC"), samples=n, cpu=c,
                    memory=m, network=x) for w, ns, n, c, m, x in got]


def main(argv: list[str]) -> int:
    from goldbot.ops.checks.host_idle import LIMIT_PCT
    ap = argparse.ArgumentParser(prog="python -m goldbot.ops.host_use")
    ap.add_argument("--state-dir", default="state")
    got = weeks(ap.parse_args(argv).state_dir)
    if not got:
        print("no week stored yet")
        return 0
    print(f"7-day 95th percentiles; idle by the provider's rule when all three are under {LIMIT_PCT:.0f}%")
    print(f"{'week of':<12}{'measured (UTC)':<18}{'cpu %':>8}{'memory %':>10}{'network %':>11}{'samples':>9}")
    for r in got:
        print(f"{r.week!s:<12}{r.measured:%Y-%m-%d %H:%M}  {r.cpu:>8.1f}{r.memory:>10.1f}{r.network:>11.2f}{r.samples:>9}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
