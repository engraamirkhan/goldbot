"""The cost-of-record refresh trigger, run nightly (job `cost_refresh_check`; ADR 0084 point 6, quant MED-2 2026-12-02).

ADR 0084 point 6: "Trigger: any cell whose realised mean over a later 10-session-day window exceeds its charge forces
`.N+1` (`cost_of_record.refresh_due`)." `refresh_due` existed and was tested, but nothing called it. This job calls it
after nightly_costs, over the REFRESH_SESSION_DAYS Monday-Friday opportunity days (22:00 UTC) before the slot:

* v3 (the table in force for new pre-registrations, `checks.feeds.COST_OF_RECORD_PATHS["v3"]`): the window's closed
  gold exploration fills and scheduled probes, replayed on the research 1m bars (`cost_of_record.fill_to_bar_rows`,
  the v3 definitions), against each cell's `charged_usd`. Skipped, and said so, when no research bars are configured
  or they end before a fill of the window closed: a replay on part of the window would only see its early fills;
* v1 (`cor-2026-10-31.2`, still pinned by running lines): each broker's pooled (all-session) round trip over the
  same window (`cost_of_record.build_table`, the v1 definitions) against v1's `round_trip_ci90[1]`.

Read-only: aux.db is opened `mode=ro`, the bars file through `cost_of_record.load_research_bars` (it refuses the
holdout), the tables are only read. It writes nothing: no file under config/ (a refresh is a new version in a new file,
published via PR: `checks.feeds.COST_OF_RECORD_REMEDY`), no state file. Its result, stored by the scheduler in the job
record, holds cell names, counts and aggregate USD only (no trade row, account or host); health `costs:refresh_due`
reads it and only ever WARNs. Expected gaps (no aux.db, no bars, a table unreadable) are a `skipped` reason inside the
result, never an `error`, so they reach that WARN and not the jobs line's FAIL.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from goldbot.ops.report_days import day_before, day_bounds
from goldbot.research import cost_of_record as COR

REFRESH_SESSION_DAYS = 10      # ADR 0084 point 6: "a later 10-session-day window"
V1_RESAMPLES = 200             # only the point round trip is compared with v1's bound; the interval is not read
JOB = "cost_refresh_check"


def window(slot: pd.Timestamp) -> tuple[str, str, pd.Timestamp, pd.Timestamp]:
    """(first day, last day, lo, hi): the REFRESH_SESSION_DAYS Monday-Friday opportunity days ending with the last one
    completed before `slot` ([D-1 22:00, D 22:00) UTC is day D), and their UTC bounds [lo, hi)."""
    last = date.fromisoformat(day_before(slot))
    while last.weekday() > 4:
        last -= timedelta(days=1)
    first = np.busday_offset(np.datetime64(last), -(REFRESH_SESSION_DAYS - 1), roll="backward")
    a, z = str(first), last.isoformat()
    return a, z, day_bounds(a)[0], day_bounds(z)[1]


def v3_check(table: Mapping[str, Any], rows: pd.DataFrame) -> dict[str, Any]:
    """`refresh_due` on the window's replayed fills, with the fills per broker and per due cell."""
    due = COR.refresh_due(table, rows)
    n_due: dict[str, int] = {}
    for cell in due:
        broker, session, ex = cell.split("/")
        x = rows[rows["broker"] == broker]
        x = x if session == COR.ALL else x[x["session"] == session]
        n_due[cell] = int(len(x if ex == COR.ALL else x[x["exit"] == ex]))
    return {"version": str(table.get("version")), "due": due, "n_due": n_due,
            "n_fills": {str(b): int(n) for b, n in rows["broker"].value_counts().sort_index().items()}}


def v1_check(table: Mapping[str, Any], trailing: Mapping[str, Any]) -> dict[str, Any]:
    """Each broker of `table` (v1) whose pooled round trip over the window (`trailing`, a `build_table` of it) exceeds
    v1's `round_trip_ci90[1]`; named "<broker>/all"."""
    due: list[str] = []
    rt: dict[str, float] = {}
    bound: dict[str, float] = {}
    n: dict[str, int] = {}
    for broker, sessions in table["cells"].items():
        now = (trailing.get("cells") or {}).get(broker, {}).get(COR.ALL)
        if now is None:
            continue
        rt[broker] = round(float(now["round_trip_usd"]), 3)
        bound[broker] = float(sessions[COR.ALL]["round_trip_ci90"][1])
        n[broker] = int(now["n_fills"])
        if float(now["round_trip_usd"]) > bound[broker]:
            due.append(f"{broker}/{COR.ALL}")
    return {"version": str(table.get("version")), "due": due, "round_trip_usd": rt, "of_record_ci90_hi": bound,
            "n_fills": n}


def _table(path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("cells"), dict):
        raise ValueError(f"{path.name}: no cells")
    return raw


def _v3(conn: sqlite3.Connection, table: Mapping[str, Any], hosts: Mapping[str, str], bars_path: str | None,
        lo: pd.Timestamp, hi: pd.Timestamp) -> dict[str, Any]:
    version = str(table.get("version"))
    if not bars_path:
        return {"version": version, "skipped": "no research 1m bars configured (costs.refresh_bars_path or "
                                               "research.discovery.bars_path)"}
    fills, probes = COR.read_fill_to_bar(conn, hosts, lo, hi)
    if not fills and not probes:
        return {"version": version, "skipped": "no closed gold exploration fill or probe in the window"}
    b = COR.mid_bars(COR.load_research_bars(bars_path, lo, hi))
    last_exit = max(pd.Timestamp(x.exit_utc) for x in (*fills, *probes))
    if not len(b.ts) or b.ts[-1] - pd.Timedelta(minutes=COR.FTB_TAIL_MIN) <= last_exit:
        end = f"{b.ts[-1]:%Y-%m-%d %H:%M} UTC" if len(b.ts) else "before the window"
        return {"version": version, "skipped": f"research 1m bars end {end}, before the window's last fill closed "
                                               f"({last_exit:%Y-%m-%d %H:%M} UTC): refresh the research bars"}
    return v3_check(table, COR.fill_to_bar_rows(fills, probes, b, hosts))


def _v1(conn: sqlite3.Connection, table: Mapping[str, Any], hosts: Mapping[str, str], store: Any,
        lo: pd.Timestamp, hi: pd.Timestamp) -> dict[str, Any]:
    legs: dict[str, pd.DataFrame] = {}
    for host in hosts:
        df = store.read("exit_fills", source=host, symbol=None, start=lo, end=hi)
        legs[host] = df if df is not None else pd.DataFrame()
    fr = COR.read_frames(conn, legs, hosts, lo, hi)
    if fr.entries.empty:
        return {"version": str(table.get("version")), "skipped": "no exploration fill in the window"}
    trailing = COR.build_table(fr, version="trailing", window_utc=(lo.isoformat(), hi.isoformat()),
                               resamples=V1_RESAMPLES)
    return v1_check(table, trailing)


_EXPECTED = (OSError, ValueError, KeyError, TypeError, IndexError, sqlite3.Error, yaml.YAMLError)


def run(accounts: Sequence[Any], state_dir: Path, store: Any, slot: pd.Timestamp, *, bars_path: str | None,
        tables: Mapping[str, Path] | None = None) -> dict[str, Any]:
    """The job's result (module docstring): {"window", "v3", "v1", "due"}; `due` lists "<version key> <cell>"."""
    from goldbot.ops.checks.feeds import COST_OF_RECORD_PATHS
    paths = dict(tables or COST_OF_RECORD_PATHS)
    first, last, lo, hi = window(slot)
    out: dict[str, Any] = {"window": {"from_day": first, "to_day": last, "session_days": REFRESH_SESSION_DAYS}}
    hosts_all = {str(a.account_id): str(a.broker) for a in accounts}
    aux = Path(state_dir) / "aux.db"
    conn = sqlite3.connect(f"file:{aux}?mode=ro", uri=True) if aux.exists() else None
    try:
        for key in ("v3", "v1"):
            try:
                table = _table(paths[key])
            except _EXPECTED as exc:
                out[key] = {"skipped": f"cost of record {key} unreadable: {type(exc).__name__}"}
                continue
            hosts = {a: b for a, b in hosts_all.items() if b in table["cells"]}
            if conn is None or not hosts:
                why = "no aux.db" if conn is None else "no enabled account of a broker in the table"
                out[key] = {"version": str(table.get("version")), "skipped": why}
                continue
            try:
                out[key] = _v3(conn, table, hosts, bars_path, lo, hi) if key == "v3" else \
                    _v1(conn, table, hosts, store, lo, hi)
            except _EXPECTED as exc:
                out[key] = {"version": str(table.get("version")), "skipped": f"not computed: {type(exc).__name__}"}
    finally:
        if conn is not None:
            conn.close()
    out["due"] = [f"{k} {c}" for k in ("v3", "v1") for c in out[k].get("due", [])]
    return out


__all__ = ["JOB", "REFRESH_SESSION_DAYS", "run", "v1_check", "v3_check", "window"]
