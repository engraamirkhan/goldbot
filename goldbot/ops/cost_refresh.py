"""The cost-of-record refresh trigger, run nightly (job `cost_refresh_check`; ADR 0084 point 6, quant MED-2 2026-12-02).

ADR 0084 point 6: "Trigger: any cell whose realised mean over a later 10-session-day window exceeds its charge forces
`.N+1` (`cost_of_record.refresh_due`)", amended 2026-12-02 (quant C1 on dd029008): "A cell is judged only on at least
FTB_MIN_FILLS fills over FTB_MIN_DAYS session days in the window, the table's sparse rule; a thinner cell is covered by
its broker's pooled cell of the same exit." This job runs it after nightly_costs, over the REFRESH_SESSION_DAYS
session days (Monday-Friday opportunity days from 22:00 UTC, CME metals full closures left out) before the slot, on
the send time, [lo, hi):

Both halves judge the table in force for NEW pre-registrations: the newest published version of the basis
(`in_force`, `research.cost_versions.newest`; finding COST-OF-RECORD-STALE 2026-12-07). Quant NO-GO F1 (2026-12-07,
option (a)): every table a configured consumer still charges (`cost_versions.consumers`: arm_costs.yaml,
research.discovery.cost_of_record, research.position, weekly_review) is judged too, under "<basis>@<version>"
(`judged`), since those defaults keep charging it until research re-pins them.

* v3 (basis fill_to_research_bar): the window's closed
  gold exploration fills and scheduled probes, replayed on the research 1m bars (`cost_of_record.fill_to_bar_rows`,
  the v3 definitions), against each cell's `charged_usd` (`refresh_review`: due, and thin cells listed apart). When
  the bars end before a fill of the window closed (FTB_TAIL_MIN before their end) or before its last day's close, the
  window moves back, up to MAX_SHIFT_SESSION_DAYS, to the latest whole session days they cover, and reports the span
  it used (quant C8); with none, it is skipped and says why. Not applicable, and no bar is read, unless
  costs.refresh_bars_path names the bars (V3_NOT_APPLICABLE);
* v1 (spread + floored slippage + commission): the window's frames as that table read them (quant C3: for
  cor-2026-10-31.2 `read_frames` with stop legs in the exit slip, asked explicitly; for every later version as
  `cost_of_record.main` builds, stop_legs=False and the stale decision-quote rule) through `build_table`; each broker x session cell with
  at least FTB_MIN_FILLS fills against what a screen charges for it, `ArmCosts.charged_round_trip_usd` (the larger of
  the frozen round trip and the cell's round_trip_ci90[1], quant C2), and the trusted stop overshoot against
  `overshoot_of_record_usd` (quant C6).

A window that starts before the table's own measurement window ended is skipped: point 6 judges a LATER window (quant
C5). Read-only: aux.db is opened `mode=ro`, the bars through `cost_of_record.load_research_bars` (it refuses the
holdout), the tables are only read. It writes nothing: no file under config/ (a refresh is a new version in a new file,
published via PR: `checks.feeds.COST_OF_RECORD_REMEDY`), no state file. Its result, stored by the scheduler in the job
record, holds cell names, counts and aggregate USD only (no trade row, account or host); health `costs:refresh_due`
reads it and only ever WARNs. A missing aux.db, missing bars or an unreadable table is a `skipped` reason inside the
result, never an `error`; any other exception (a bug) fails the job (quant C4).
"""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from goldbot.data.timeutil import ROLLOVER_UTC_H
from goldbot.ops.report_days import day_before, day_bounds
from goldbot.research import cost_of_record as COR

REFRESH_SESSION_DAYS = 10      # ADR 0084 point 6: "a later 10-session-day window"
MAX_SHIFT_SESSION_DAYS = 10    # how far back the v3 window may move to days the research bars cover (quant C8)
# a day is whole when the bars run to within this of its 22:00 UTC end: gold's daily break starts 21:00 UTC in US
# summer time (last bar 20:59) and 22:00 in winter
WHOLE_DAY_SLACK = pd.Timedelta(minutes=75)
V1_RESAMPLES = 200             # only the point estimates are compared with v1's charges; the interval is not read
V1_DEFINITIONS = "read_frames as at cor-2026-10-31.2 (stop legs in exit slip)"
# the v1-basis versions built with stop legs in the exit slip and no stale-quote rule (read like-for-like, quant C3);
# every later v1 version was built by `cost_of_record.main` (stop_legs=False, stale decision quote rule, option (b))
V1_STOP_LEG_VERSIONS = frozenset({"cor-2026-10-31.2"})
V1_DEFINITIONS_BUILDER = ("read_frames as cost_of_record.main builds (initial-stop legs charged as overshoot only; "
                          "stale decision quote over {s:g} s quarantined)")
DECISIONS_PAD = pd.Timedelta(days=1)   # a close attempt can follow its leg's (stale) stamp by hours (as the builder)
LATER_WINDOW = "window overlaps the table's measurement window (ADR 0084 point 6: a later window)"
JOB = "cost_refresh_check"
# DUKASCOPY-S3-SOURCE: the v3 half needs Dukascopy bars after 2026-12-01 and nothing kept charges a v3 table
V3_NOT_APPLICABLE = ("not applicable, no kept consumer charges it (docs/research/"
                     "ruling-2026-12-18-bars-and-twin-parity.md A1)")


@lru_cache(maxsize=16)
def _closures(year: int) -> tuple[date, ...]:
    """CME metals full closures of `year` (Christmas, New Year, Good Friday): no session day. Early halts count."""
    from goldbot.data.cme_holidays import cme_metals_holidays
    return tuple(d for d, c in cme_metals_holidays(year).items() if c.kind == "full")


def _holidays(d: date) -> list[date]:
    return [h for y in (d.year - 1, d.year, d.year + 1) for h in _closures(y)]


def _session_back(d: date, k: int) -> date:
    """The session day `k` session days before `d` (`d` itself rolled back to a session day first)."""
    out = np.busday_offset(np.datetime64(d), -k, roll="backward", holidays=_holidays(d))
    return date.fromisoformat(str(out))


def first_later_window(after: pd.Timestamp) -> tuple[str, str]:
    """(first day, last day) of the first REFRESH_SESSION_DAYS window a table measured to `after` is judged over: the
    first session day whose [D-1 22:00, D 22:00) UTC starts at or after `after` (point 6's "later window", quant C5),
    and the session day REFRESH_SESSION_DAYS - 1 after it. Health names it while the table is younger than the window."""
    t = pd.Timestamp(after)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    d = (t + pd.Timedelta(hours=24 - ROLLOVER_UTC_H) - pd.Timedelta(1)).date() + timedelta(days=1)
    a = np.busday_offset(np.datetime64(d), 0, roll="forward", holidays=_holidays(d))
    first = date.fromisoformat(str(a))
    z = np.busday_offset(np.datetime64(first), REFRESH_SESSION_DAYS - 1, roll="forward", holidays=_holidays(first))
    return first.isoformat(), str(z)


def _too_young(version: str, first: str, z: str, after: pd.Timestamp) -> dict[str, Any]:
    """The `skipped` half of a table younger than the window (LATER_WINDOW), with the first window that judges it."""
    return {"version": version, "window": _span(first, z), "skipped": LATER_WINDOW,
            "first_later_window": _span(*first_later_window(after))}


def window_ending(last: date) -> tuple[str, str, pd.Timestamp, pd.Timestamp]:
    """(first day, last day, lo, hi): the REFRESH_SESSION_DAYS session days ending with `last` (rolled back to a
    session day) and their UTC bounds [lo, hi) ([D-1 22:00, D 22:00) UTC is day D)."""
    z = _session_back(last, 0)
    a = _session_back(z, REFRESH_SESSION_DAYS - 1)
    return a.isoformat(), z.isoformat(), day_bounds(a.isoformat())[0], day_bounds(z.isoformat())[1]


def window(slot: pd.Timestamp) -> tuple[str, str, pd.Timestamp, pd.Timestamp]:
    """The window ending with the last session day completed before `slot`."""
    return window_ending(date.fromisoformat(day_before(slot)))


def v3_check(table: Mapping[str, Any], rows: pd.DataFrame) -> dict[str, Any]:
    """`refresh_review` on the window's replayed fills, with the fills per broker and per due cell."""
    due, thin = COR.refresh_review(table, rows)
    n_due: dict[str, int] = {}
    for cell in due:
        broker, session, ex = cell.split("/")
        x = rows[rows["broker"] == broker]
        x = x if session == COR.ALL else x[x["session"] == session]
        n_due[cell] = int(len(x if ex == COR.ALL else x[x["exit"] == ex]))
    return {"version": str(table.get("version")), "due": due, "thin": thin, "n_due": n_due,
            "n_fills": {str(b): int(n) for b, n in rows["broker"].value_counts().sort_index().items()}}


def v1_costs(path: Path) -> Any:
    """The v1 table at `path` as a screen charges it: `arms.ArmCosts` with the frozen round trip and overshoot
    scenarios of the cost model beside it (arm_costs.yaml) and the table as `of_record`."""
    from goldbot.base import load_record
    from goldbot.research.arms import ArmCosts, CostOfRecord
    raw = yaml.safe_load((Path(path).parent / "arm_costs.yaml").read_text(encoding="utf-8"))
    table = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return ArmCosts(round_trip_usd=float(raw["round_trip_usd"]),
                    overshoot_scenarios_usd=tuple(float(x) for x in raw["overshoot_scenarios_usd"]),
                    of_record=load_record(CostOfRecord, table, source="cost_of_record"))


def v1_check(costs: Any, trailing: Mapping[str, Any]) -> dict[str, Any]:
    """Each broker x session cell of the v1 table (`costs.of_record`) with at least FTB_MIN_FILLS fills over the window
    (`trailing`, a `build_table` of it): due when its round trip exceeds `charged_round_trip_usd(broker, session)`
    ("<broker>/<session>") or, where the table trusts the overshoot and the window has FTB_MIN_FILLS stop exits, its
    overshoot exceeds `overshoot_of_record_usd` ("<broker>/<session>/overshoot"). Thinner cells: `thin`."""
    due: list[str] = []
    thin: list[str] = []
    rt: dict[str, float] = {}
    over: dict[str, float] = {}
    charge: dict[str, float] = {}
    n: dict[str, int] = {}
    for broker, sessions in costs.of_record.cells.items():
        got = (trailing.get("cells") or {}).get(broker) or {}
        if COR.ALL in got:
            n[broker] = int(got[COR.ALL]["n_fills"])
        for session in sessions:
            now = got.get(session)
            if now is None:
                continue
            cell = f"{broker}/{session}"
            if int(now["n_fills"]) < COR.FTB_MIN_FILLS:
                thin.append(f"{cell} thin ({int(now['n_fills'])})")
                continue
            rt[cell] = round(float(now["round_trip_usd"]), 3)
            charge[cell] = round(float(costs.charged_round_trip_usd(broker, session)), 3)
            if float(now["round_trip_usd"]) > float(costs.charged_round_trip_usd(broker, session)):
                due.append(cell)
            ov = costs.overshoot_of_record_usd(broker, session)
            if ov is not None and int(now.get("n_stop_exits") or 0) >= COR.FTB_MIN_FILLS:
                key = f"{cell}/overshoot"
                over[key], charge[key] = round(float(now["overshoot_usd"]), 3), round(float(ov), 3)
                if float(now["overshoot_usd"]) > float(ov):
                    due.append(key)
    return {"version": str(costs.of_record.version), "due": sorted(due), "thin": thin, "round_trip_usd": rt,
            "overshoot_usd": over, "charge_usd": charge, "n_fills": n, "definitions": V1_DEFINITIONS}


def _span(first: str, last: str) -> dict[str, str]:
    return {"from_day": first, "to_day": last}


def _v3(conn: sqlite3.Connection, table: Mapping[str, Any], hosts: Mapping[str, str], bars_path: str | None,
        slot: pd.Timestamp, after: pd.Timestamp) -> dict[str, Any]:
    version = str(table.get("version"))
    last = date.fromisoformat(window(slot)[1])
    wins = [window_ending(_session_back(last, k)) for k in range(MAX_SHIFT_SESSION_DAYS + 1)]
    if wins[0][2] < after:
        return _too_young(version, *wins[0][:2], after)
    if not bars_path:
        return {"version": version, "not_applicable": V3_NOT_APPLICABLE}
    lo_min, hi_max = wins[-1][2], wins[0][3]
    fills, probes = COR.read_fill_to_bar(conn, hosts, lo_min, hi_max)
    b = COR.mid_bars(COR.load_research_bars(bars_path, lo_min, hi_max))
    end = b.ts[-1] if len(b.ts) else None
    for first, z, lo, hi in wins:
        if lo < after:          # moving back further would overlap the table's own window: the bars are the cause
            break
        if end is None or end < hi - WHOLE_DAY_SLACK:
            continue
        f = [x for x in fills if lo <= pd.Timestamp(x.sent_utc) < hi]
        p = [x for x in probes if lo <= pd.Timestamp(x.sent_utc) < hi]
        if any(pd.Timestamp(x.exit_utc) >= end - pd.Timedelta(minutes=COR.FTB_TAIL_MIN) for x in (*f, *p)):
            continue
        if not f and not p:
            return {"version": version, "window": _span(first, z),
                    "skipped": "no closed gold exploration fill or probe in the window"}
        return {**v3_check(table, COR.fill_to_bar_rows(f, p, b, hosts)), "window": _span(first, z)}
    shown = f"{end:%Y-%m-%d %H:%M} UTC" if end is not None else "before the window"
    return {"version": version, "skipped": f"research 1m bars end {shown}: no {REFRESH_SESSION_DAYS} whole session "
                                           f"days within {MAX_SHIFT_SESSION_DAYS} of the slot and after the table's window cover their fills; "
                                           "refresh the research bars"}


def table_stale_quote_s(table: Mapping[str, Any], configured: float) -> tuple[float | None, str | None]:
    """(threshold, None) the v1 table was built with, or (None, why) when the job cannot read it like-for-like (quant
    F3, 2026-12-07): the table's `stale_quote_s` metadata when present; else the "threshold <s> s" its `source` states
    (`cost_of_record.build_table`), used only when it equals `configured` (`risk.stale_tick_seconds` today)."""
    if table.get("stale_quote_s") is not None:
        return float(table["stale_quote_s"]), None
    m = re.search(r"threshold (\d+(?:\.\d+)?) s", str(table.get("source") or ""))
    if m is None:
        return None, "table states no stale-quote threshold: not like-for-like"
    stated = float(m.group(1))
    if stated != float(configured):
        return None, (f"table built with a {stated:g} s stale-quote threshold, the job's is {float(configured):g} s "
                      "(risk.stale_tick_seconds): not like-for-like")
    return stated, None


def _v1(conn: sqlite3.Connection, costs: Any, hosts: Mapping[str, str], store: Any, slot: pd.Timestamp,
        after: pd.Timestamp, stale_quote_s: float | None = None,
        table_meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The v1 half, read with the definitions the table was built on (quant C3): cor-2026-10-31.2 with stop legs in
    the exit slip and no stale-quote rule; every later version as `cost_of_record.main` builds it (stop_legs=False,
    the stale decision-quote rule at the threshold the table was built with, `table_stale_quote_s`; a table built at
    another threshold than `stale_quote_s` (`risk.stale_tick_seconds` when None) is skipped with the reason)."""
    version = str(costs.of_record.version)
    first, z, lo, hi = window(slot)
    if lo < after:
        return _too_young(version, first, z, after)
    if version not in V1_STOP_LEG_VERSIONS:
        if stale_quote_s is None:
            from goldbot.config import load_settings
            stale_quote_s = float(load_settings().risk.stale_tick_seconds)
        stated, why = table_stale_quote_s(table_meta or {}, stale_quote_s)
        if stated is None:
            return {"version": version, "window": _span(first, z), "skipped": why}
        stale_quote_s = stated
    legs: dict[str, pd.DataFrame] = {}
    for host in hosts:
        df = store.read("exit_fills", source=host, symbol=None, start=lo, end=hi)
        legs[host] = df if df is not None else pd.DataFrame()
    if version in V1_STOP_LEG_VERSIONS:
        fr = COR.read_frames(conn, legs, hosts, lo, hi, stop_legs=True)     # as cor-2026-10-31.2 read them (C3)
        definitions = V1_DEFINITIONS
    else:
        assert stale_quote_s is not None        # resolved above for every version read as the builder built it
        attempts: dict[str, pd.DataFrame] = {}
        for host in hosts:
            d = store.read("decisions", source=host, symbol=None, start=lo - DECISIONS_PAD, end=hi + DECISIONS_PAD)
            attempts[host] = d if d is not None else pd.DataFrame()
        fr = COR.read_frames(conn, legs, hosts, lo, hi, stop_legs=False, stale_quote_s=stale_quote_s,
                             close_attempts=attempts)
        definitions = V1_DEFINITIONS_BUILDER.format(s=stale_quote_s)
    if fr.entries.empty:
        return {"version": version, "window": _span(first, z), "skipped": "no exploration fill in the window"}
    trailing = COR.build_table(fr, version="trailing", window_utc=(lo.isoformat(), hi.isoformat()),
                               resamples=V1_RESAMPLES)
    return {**v1_check(costs, trailing), "window": _span(first, z), "definitions": definitions}


# the only errors that are a `skipped` at the compute step (quant C4): unreadable files, aux.db, bad data; a KeyError,
# TypeError or the like is a bug and fails the job (health then says the run failed)
_COMPUTE_ERRORS = (OSError, sqlite3.Error, ValueError, yaml.YAMLError)


def _measured_until(table: Mapping[str, Any]) -> pd.Timestamp:
    end = pd.Timestamp(table["window_utc"][1])
    return end.tz_localize("UTC") if end.tzinfo is None else end


def in_force(config_dir: Path | None = None) -> dict[str, Path]:
    """basis -> the table a NEW pre-registration pins (the newest published version of each basis,
    `cost_versions.newest`; finding COST-OF-RECORD-STALE): the tables point 6 judges. A superseded version keeps
    charging the lines pinned to it, but its refresh is the newer version itself, so it is not re-judged."""
    from goldbot.ops.checks.feeds import COST_OF_RECORD_DIR
    from goldbot.research import cost_versions as CV
    folder = config_dir or COST_OF_RECORD_DIR
    return {basis: CV.newest(basis, folder).path for basis in ("v3", "v1")}


def judged(config_dir: Path | None = None, *, discovery: str | None = None) -> dict[str, Path]:
    """key -> table the job judges (quant NO-GO F1 2026-12-07, option (a)): `in_force` ("v3", "v1") and every table a
    configured consumer resolves (`cost_versions.consumers`) that is not the newest of its basis, as
    "<basis>@<version>". `discovery` defaults to the setting research.discovery.cost_of_record."""
    from goldbot.ops.checks.feeds import COST_OF_RECORD_DIR
    from goldbot.research import cost_versions as CV
    folder = config_dir or COST_OF_RECORD_DIR
    out = in_force(config_dir)
    if discovery is None:
        from goldbot.config import load_settings
        discovery = load_settings().research.discovery.cost_of_record
    newest = {p.resolve() for p in out.values()}
    by_file = {p.path.name: p for p in CV.published(folder).values()}
    for path in CV.consumers(folder, discovery=discovery).values():
        p = by_file.get(path.name)
        if p is not None and p.path.resolve() not in newest:
            out[f"{p.basis}@{p.version}"] = p.path
    return out


def run(accounts: Sequence[Any], state_dir: Path, store: Any, slot: pd.Timestamp, *, bars_path: str | None,
        tables: Mapping[str, Path] | None = None, stale_quote_s: float | None = None) -> dict[str, Any]:
    """The job's result (module docstring): {"window", "v3", "v1", "due"}; `due` lists "<version key> <cell>".
    `tables` (key -> file: "v3", "v1" or "<basis>@<version>") defaults to `judged()`; `stale_quote_s` is the v1 builder's stale-quote threshold
    (`risk.stale_tick_seconds`), read for a v1 version built with it."""
    try:
        paths = dict(tables or judged())
    except (LookupError, ValueError, OSError, yaml.YAMLError) as exc:   # no table, two files of one version: can't check
        why = f"cost of record unreadable: {type(exc).__name__}"
        return {"window": _span(*window(slot)[:2]), "v3": {"skipped": why}, "v1": {"skipped": why}, "due": []}
    first, last, _, _ = window(slot)
    out: dict[str, Any] = {"window": {**_span(first, last), "session_days": REFRESH_SESSION_DAYS}}
    hosts_all = {str(a.account_id): str(a.broker) for a in accounts}
    aux = Path(state_dir) / "aux.db"
    conn = sqlite3.connect(f"file:{aux}?mode=ro", uri=True) if aux.exists() else None
    try:
        for key in sorted(paths, key=lambda k: (k.split("@")[0] != "v3", k)):
            basis = key.split("@")[0]
            try:        # a table that does not load is a skip of its half, whatever the reason
                table = yaml.safe_load(paths[key].read_text(encoding="utf-8"))
                cells, after = dict(table["cells"]), _measured_until(table)
                costs = v1_costs(paths[key]) if basis == "v1" else None
            except Exception as exc:    # noqa: BLE001 - reported in the result; health says can't check
                out[key] = {"skipped": f"cost of record {key} unreadable: {type(exc).__name__}"}
                continue
            hosts = {a: b for a, b in hosts_all.items() if b in cells}
            if conn is None or not hosts:
                why = "no aux.db" if conn is None else "no enabled account of a broker in the table"
                out[key] = {"version": str(table.get("version")), "skipped": why}
                continue
            try:
                out[key] = _v3(conn, table, hosts, bars_path, slot, after) if basis == "v3" else \
                    _v1(conn, costs, hosts, store, slot, after, stale_quote_s, table)
            except _COMPUTE_ERRORS as exc:
                out[key] = {"version": str(table.get("version")), "skipped": f"not computed: {type(exc).__name__}"}
    finally:
        if conn is not None:
            conn.close()
    out["due"] = [f"{k} {c}" for k in paths for c in out[k].get("due", [])]
    return out


__all__ = ["JOB", "LATER_WINDOW", "REFRESH_SESSION_DAYS", "first_later_window", "in_force", "judged", "run", "table_stale_quote_s", "v1_check", "v1_costs", "v3_check", "window", "window_ending"]
