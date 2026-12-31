"""Quarantine of rows already in the store, and the spans they leave (design: Data quality, point in time).

Rows found wrong after they were written (a feed stamped with the wrong server clock, for example) are never edited in
place and never deleted: `move_rows` moves them out of their table into its quarantine table (`ticks` ->
`ticks_quarantine`, a bar table -> `bars_quarantine`) with `dq_flag`, `quarantine_reason` and `quarantined_utc`, so
every reader that reads the table no longer sees them and the original rows stay reproducible. The quarantine copy is
written first and the table partition is rewritten after it (atomic rename, under the partition's writer lock), so a
crash leaves the rows in both places, never in neither; a re-run moves nothing more (idempotent). Until that re-run
`quarantined_copies` names the versions still in their table, and the engine's history reads leave them out
(goldbot/engine/history.py), so they read what the finished move would leave.

`record_span` writes the time span the quarantine covers to `dq_events` (check `quarantine_span`, columns `span_from`,
`span_to`, source = the table's source), and `spans` reads them back: the D12 reconciliation leaves those minutes out
of its comparison and reports them, instead of grading a known, quarantined window as a feed fault.

A corrected version of quarantined rows, when there is one, is a new row with `available_utc` = the time it was
written and a `visible_at` no earlier than that (never backdated): it was not knowable before.

A span can only hide minutes from D12 when its reason is one of SPAN_REASONS (each a reviewed incident, added here
with its evidence) and rows quarantined for that reason sit inside it in `ticks_quarantine` or `bars_quarantine`; any
other span is ignored, so a span can never be used to wave away a feed fault nobody quarantined.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from goldbot.data.account_bars import _stamp_ns
from goldbot.data.compact import LINEAGE, Segment, _lineage, _order_ns, _recover
from goldbot.data.store import Store
from goldbot.data.timeutil import epoch_ns

SPAN_CHECK = "quarantine_span"
# reviewed incidents. 2026-10-26: the icm bridges converted with Europe/Athens while the broker ran NY+7 (gap week),
# so ticks were stamped one hour ahead (scripts/quarantine_tz_ticks_2026_10_26.py has the evidence)
TZ_MISLABEL = "tz_mislabel_athens_vs_ny7_2026_10_26"
SPAN_REASONS = frozenset({TZ_MISLABEL})
BACKDATED_CORRECTION = "corrected_row_backdated_visible_at"     # a corrected row first written with an early visible_at
MOVE_REASONS = SPAN_REASONS | {BACKDATED_CORRECTION}
QUARANTINE_TABLE = {"ticks": "ticks_quarantine", "bars_1m": "bars_quarantine", "bars_1m_live": "bars_quarantine"}

Select = Callable[[Path, pd.DataFrame], "pd.Series[bool]"]


class QuarantineReadError(RuntimeError):
    """The quarantine spans of a source could not be read (a failed store read of dq_events or a quarantine table): the
    spans are unknown, never "none" (backlog 158). Before, the read error was swallowed and no span was returned, so
    D12 graded quarantined minutes as feed faults, `record_span` could write a span twice, and research kept minutes
    it should leave out. Every caller treats it as unsafe: `record_span` and `spans` raise it; the D12 reconcile
    fails (the scheduler reports the job); the nightly learner does not run; the cost job keeps the slippage prior;
    the daily review records an `unreadable` incident; the labs read holds every candidate of its accounts out of
    n; scripts/evidence_exclusions.py exits with the error; the engine's history read fails closed (entries
    refused, exits run: engine/history.py `read_failed`). A missing table or a schema without the span columns is
    still no spans."""


def move_rows(store: Store, table: str, *, source: str, symbol: str, select: Select, reason: str,
              now: pd.Timestamp, apply: bool = False) -> int:
    """Move the rows `select(part_file, rows)` marks out of `table` (source, symbol) into its quarantine table.
    `select` sees each part file with its own rows (so it can use the file's write time). Returns the rows selected;
    with apply=False (the default) nothing is written. The quarantine table is de-duplicated on its keys
    (store.KEY_COLUMNS), so a re-run after a crash between the copy and the rewrite adds no second copy."""
    if reason not in MOVE_REASONS:
        raise ValueError(f"unknown quarantine reason {reason!r}: add it to goldbot/data/quarantine.py with its evidence")
    qtable = QUARANTINE_TABLE[table]
    root = store.table_dir(table) / f"source={source}" / f"symbol={symbol}"
    moved = 0
    for pdir in sorted(p for p in root.glob("year=*/month=*") if p.is_dir()):
        with store._partition_lock(pdir):
            # a compaction that died between its rename and its unlinks left the old parts beside the new one:
            # finish (or drop) its swap first, so the rewrite below never carries the replaced rows twice (R146 review)
            _recover(pdir)
            # parts in write order, rows in file order: the rewrite keeps each kept row's write time (backlog 240)
            lin = {f: _lineage(f) for f in pdir.glob("*.parquet")}
            files = sorted(lin, key=lambda f: (_order_ns(lin[f], f), f.name))
            keep, out, segs = [], [], []
            for f in files:
                rows = pq.read_table(f).to_pandas()
                mask = select(f, rows).to_numpy(dtype=bool)
                keep.append(rows[~mask])
                out.append(rows[mask])
                segs += _kept_segments(lin[f], ~mask)
            gone = pd.concat(out, ignore_index=True) if out else pd.DataFrame()
            if gone.empty:
                continue
            moved += len(gone)
            if not apply:
                continue
            gone = gone.assign(dq_flag=f"error:{reason}", quarantine_reason=reason,
                               quarantined_utc=pd.Timestamp(now).tz_convert("UTC"), from_table=table)
            store.append(qtable, gone.drop(columns=[c for c in ("source", "symbol", "year", "month") if c in gone]),
                         source=source, symbol=symbol)
            rest = pd.concat(keep, ignore_index=True)   # file order kept: Store.read orders by content anyway
            if not rest.empty:
                store._write_atomic(pdir, rest, metadata={LINEAGE: json.dumps(segs).encode()})
            for f in files:
                f.unlink(missing_ok=True)
    return moved


def quarantined_copies(store: Store, rows: pd.DataFrame, *, source: str, table: str = "bars_1m",
                       symbol: str = "XAUUSD", start: pd.Timestamp | None = None,
                       end: pd.Timestamp | None = None) -> pd.Series[bool]:
    """Per row of `rows` (positional; 1m bars of `table`, `source`, `symbol`): True when bars_quarantine holds this very
    copy of the minute quarantined from that table: same ts_utc, bid and ask close and, where `rows` carry a write
    time (`available_utc`; a release file has none yet when it is checked), the same visible_at and available_utc (none
    equal to none), the identity of `account_bars.quarantined_versions`. Any other copy is not the quarantined one: a
    refetched release minute is checked again and, clean, repairs the minute (code review LOW 3 of afda82e0), and a
    corrected live minute stays readable, also one repaired by its visible_at alone (repair_visible_at,
    scripts/quarantine_tz_ticks_2026_10_26.py). The quarantine row itself stays, as lineage (never edited, never
    deleted). `quarantined_utc` is ignored: this is for a live engine and the ingest, never for a replay with a past
    `now`, which would not know yet what was quarantined later.
    `start`, `end`: the window of `rows`, so only that part of the quarantine is read. No quarantine table names
    nothing; an unreadable one raises QuarantineReadError."""
    none = pd.Series(False, index=range(len(rows)))
    if rows.empty:
        return none
    try:
        q = store.read("bars_quarantine", source=source, symbol=symbol, start=start, end=end)
    except Exception as exc:     # noqa: BLE001 - backlog 158: unknown, never "nothing quarantined"
        raise QuarantineReadError(f"bars_quarantine of {source}/{symbol} unreadable ({type(exc).__name__}: {exc})"[:400]) \
            from exc
    if q.empty or not {"from_table", "bid_close", "ask_close"} <= set(q.columns):
        return none
    q = q[q["from_table"] == table]
    stamped = "available_utc" in rows.columns

    def minute(b: pd.DataFrame) -> np.ndarray:
        return epoch_ns(pd.DatetimeIndex(pd.to_datetime(b["ts_utc"], utc=True)))

    def key(b: pd.DataFrame) -> pd.MultiIndex:
        return pd.MultiIndex.from_arrays([minute(b), b["bid_close"].astype(float), b["ask_close"].astype(float),
                                          *([_stamp_ns(b, c) for c in ("visible_at", "available_utc")] if stamped else [])])
    out = np.isin(minute(rows), minute(q))         # only these minutes are compared: a warm start loads weeks of them
    if out.any():
        out[out] = key(rows[out]).isin(key(q))
    return pd.Series(out, index=none.index)


def _kept_segments(segs: list[Segment], kept: np.ndarray) -> list[Segment]:
    """The lineage segments of one part's kept rows (`kept`: a mask in file row order); empty segments dropped."""
    out: list[Segment] = []
    i = 0
    for g in segs:
        n = int(str(g["rows"]))
        k = int(kept[i:i + n].sum())
        i += n
        if k:
            out.append({"part": g["part"], "written_ns": g["written_ns"], "rows": k})
    return out


def record_span(store: Store, *, source: str, symbol: str, start: pd.Timestamp, end: pd.Timestamp, reason: str,
                detail: str, now: pd.Timestamp) -> bool:
    """Record [start, end) as quarantined for `source` (idempotent: an identical span is not written twice). Only a
    reason in SPAN_REASONS is accepted."""
    if reason not in SPAN_REASONS:
        raise ValueError(f"unknown quarantine span reason {reason!r}: add it to SPAN_REASONS with its evidence")
    start, end = pd.Timestamp(start).tz_convert("UTC"), pd.Timestamp(end).tz_convert("UTC")
    if any(a == start and b == end for a, b, _ in _recorded(store, source, symbol, start, end)):
        return False
    row = pd.DataFrame([{"ts_utc": start, "check": SPAN_CHECK, "severity": "error", "detail": f"{reason}: {detail}", "reason": reason,
                         "span_from": start, "span_to": end, "recorded_utc": pd.Timestamp(now).tz_convert("UTC")}])
    store.append("dq_events", row, source=source, symbol=symbol, dedupe=False)
    return True


def _recorded(store: Store, source: str, symbol: str, start: pd.Timestamp, end: pd.Timestamp,
              lookback: pd.Timedelta = pd.Timedelta(days=31)) -> list[tuple[pd.Timestamp, pd.Timestamp, str]]:
    """Every recorded span (start, end, reason) of `source` overlapping [start, end); a span is stamped at its start."""
    try:      # no events table reads empty (Store.read), a schema without the span columns is checked below
        ev = store.read("dq_events", source=source, symbol=symbol, start=pd.Timestamp(start) - lookback, end=end)
    except Exception as exc:     # noqa: BLE001 - backlog 158: unknown, never "no spans"
        raise QuarantineReadError(f"dq_events of {source}/{symbol} unreadable ({type(exc).__name__}: {exc})"[:400]) \
            from exc
    if ev.empty or "check" not in ev.columns or "span_to" not in ev.columns:
        return []
    ev = ev[ev["check"] == SPAN_CHECK]
    reasons = (ev["reason"] if "reason" in ev.columns else pd.Series([None] * len(ev), index=ev.index)).fillna(
        ev["detail"].astype(str).str.split(":").str[0])                    # rows written before the reason column
    out = []
    for a, b, r in zip(pd.to_datetime(ev["span_from"], utc=True), pd.to_datetime(ev["span_to"], utc=True), reasons):
        if a < end and b > start:
            out.append((pd.Timestamp(a), pd.Timestamp(b), str(r)))
    return sorted(set(out))


def _backed(store: Store, source: str, symbol: str, a: pd.Timestamp, b: pd.Timestamp, reason: str) -> bool:
    """Rows quarantined for `reason` sit inside [a, b) in a quarantine table of `source`."""
    for qtable in sorted(set(QUARANTINE_TABLE.values())):
        try:     # an absent table reads empty (Store.read) and backs nothing
            q = store.read(qtable, source=source, symbol=symbol, start=a, end=b)
        except Exception as exc:  # noqa: BLE001 - backlog 158: unknown, never "not backed"
            raise QuarantineReadError(f"{qtable} of {source}/{symbol} unreadable ({type(exc).__name__}: {exc})"[:400]) \
                from exc
        if not q.empty and "quarantine_reason" in q.columns and (q["quarantine_reason"] == reason).any():
            return True
    return False


def spans(store: Store, *, source: str, symbol: str, start: pd.Timestamp, end: pd.Timestamp,
          lookback: pd.Timedelta = pd.Timedelta(days=31)) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Quarantined spans of `source` overlapping [start, end) that D12 may leave out: a reason in SPAN_REASONS and
    rows quarantined for it inside the span (module docstring)."""
    return sorted({(a, b) for a, b, r in _recorded(store, source, symbol, start, end, lookback)
                   if r in SPAN_REASONS and _backed(store, source, symbol, a, b, r)})


__all__ = ["BACKDATED_CORRECTION", "MOVE_REASONS", "QUARANTINE_TABLE", "SPAN_CHECK", "SPAN_REASONS", "TZ_MISLABEL",
           "QuarantineReadError", "move_rows", "quarantined_copies", "record_span", "spans"]
