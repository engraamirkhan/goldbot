"""Every version of an economic-calendar event, with the time it was received (finding CALENDAR-LAST-COPY-WINS).

`calendar_events` holds ONE current row per event, and the engines' tier-1 news blackout reads it: a copy fetched after
a release replaces the one held before it. This module keeps what that overwrites, in a table of its own:

* `calendar_event_versions` is append-only. A row is added only when what the feed says of an event (`CONTENT`)
  differs from the version before it, so an unchanged daily re-fetch adds nothing;
* `available_utc` is when that version was received (never earlier than the truth): every read and join goes by it.
  `received_utc` is the stamp `calendar_events` carried, the job's slot, which a late run can precede by hours;
* read it with `held_at` (what was held at an instant) or `held_before_release` (the last copy before each event).
  An event moved to another time gets a new `event_id`, as in `calendar_events`: both stay readable.

Written by the `calendar_archive` job after the current rows are stored, and once from the daily backups by
scripts/recover_calendar_versions.py (`copies_in`, `date_copies`).
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

import pandas as pd
import pyarrow.parquet as pq

from goldbot.data.econ_calendar import COLUMNS as EVENT_COLUMNS
from goldbot.data.store import Store

TABLE = "calendar_event_versions"
SOURCE = "forexfactory"
COLUMNS = [*EVENT_COLUMNS, "available_utc"]
CONTENT = ("impact", "tier", "forecast", "previous")      # the rest (country, title, time) is the event_id itself


def _utc_us(s: pd.Series) -> pd.Series:
    """Zoned UTC at microsecond resolution, rounded UP: a receipt time is never made earlier."""
    return pd.to_datetime(s, utc=True).dt.ceil("us").dt.as_unit("us")


def new_versions(known: pd.DataFrame, copies: pd.DataFrame) -> pd.DataFrame:
    """The rows of `copies` (EVENT_COLUMNS + available_utc, any order) that are a version `known` does not hold: their
    content differs from the newest version, known or new, received before them. A copy `known` already holds (same
    event, stamp and content) at that time or later is the same fetch: the backup's file is written just before the live
    job stamps its version. Received later than the known row, it is a value that came back and is judged as any other."""
    new = copies[COLUMNS].copy()
    for c in ("ts_utc", "received_utc", "available_utc"):
        new[c] = _utc_us(new[c])
    if new["available_utc"].isna().any():
        raise ValueError("a calendar copy without a receipt time cannot be placed")
    both = new.assign(_known=False)
    if not known.empty:
        old = known[COLUMNS].copy()
        for c in ("received_utc", "available_utc"):
            old[c] = _utc_us(old[c])
        both = pd.concat([old.assign(_known=True), both], ignore_index=True)
    both = both.sort_values("available_utc", kind="stable").reset_index(drop=True)       # a tie: the known row first
    rows = [(r["event_id"], r["received_utc"], r["available_utc"], bool(r["_known"]),
             tuple("" if pd.isna(r[c]) else str(int(r[c])) if c == "tier" else str(r[c]) for c in CONTENT))
            for r in both.to_dict("records")]
    stored = {(event, stamp, said): at for event, stamp, at, is_known, said in rows if is_known}      # the newest wins
    held: dict[str, tuple[str, ...]] = {}
    add = []
    for i, (event, stamp, at, is_known, said) in enumerate(rows):
        if not is_known:
            if (known_at := stored.get((event, stamp, said))) is not None and known_at >= at:
                continue
            if held.get(event) != said:
                add.append(i)
        held[event] = said
    return both.loc[add, COLUMNS].reset_index(drop=True)


def pending(store: Store, copies: pd.DataFrame, *, source: str = SOURCE) -> pd.DataFrame:
    """`new_versions` against the stored record: what `record` would add."""
    if copies.empty:
        return pd.DataFrame(columns=COLUMNS)
    ts = pd.to_datetime(copies["ts_utc"], utc=True)
    return new_versions(store.read(TABLE, source=source, start=ts.min(), end=ts.max() + pd.Timedelta(seconds=1)), copies)


def record(store: Store, copies: pd.DataFrame, *, source: str = SOURCE) -> int:
    """Add the versions of `copies` the record does not hold; returns how many. Repeating it adds nothing. The waits for
    a partition lock are bounded by the store's lock timeout (StoreLockTimeout)."""
    return store.append(TABLE, pending(store, copies, source=source), source=source, keep="first",
                        lock_timeout_s=store.lock_timeout_s)


# ------------------------------------------------------------------------------------------------ point-in-time reads
def _versions(store: Store, source: str, start: str | pd.Timestamp | None, end: str | pd.Timestamp | None) -> pd.DataFrame:
    v = store.read(TABLE, source=source, start=start, end=end)
    return pd.DataFrame(columns=COLUMNS) if v.empty else v[COLUMNS]


def _newest(v: pd.DataFrame) -> pd.DataFrame:
    return v.sort_values("available_utc", kind="stable").drop_duplicates("event_id", keep="last").sort_values(
        ["ts_utc", "event_id"]).reset_index(drop=True)


def held_at(store: Store, at: pd.Timestamp, *, start: str | pd.Timestamp | None = None,
            end: str | pd.Timestamp | None = None, source: str = SOURCE) -> pd.DataFrame:
    """One row per event scheduled in [start, end): the version held at `at` (received at or before it)."""
    v = _versions(store, source, start, end)
    return v if v.empty else _newest(v[v["available_utc"] <= at])


def held_before_release(store: Store, *, start: str | pd.Timestamp | None = None,
                        end: str | pd.Timestamp | None = None, lead: pd.Timedelta = pd.Timedelta(0),
                        source: str = SOURCE) -> pd.DataFrame:
    """One row per event scheduled in [start, end): the last version received strictly before its time minus `lead`.
    An event first received later than that is left out, never filled from the later copy."""
    v = _versions(store, source, start, end)
    return v if v.empty else _newest(v[v["available_utc"] < v["ts_utc"] - lead])


# ------------------------------------------------------------------------------------------------ copies in stored files
def copies_in(calendar_dir: Path, source: str = SOURCE) -> pd.DataFrame:
    """The rows of a `calendar_events` folder (the live one or one restored from a backup) with `wrote_utc`, the write
    time of the file each was read from."""
    out = []
    for f in sorted((calendar_dir / f"source={source}").rglob("*.parquet")):
        wrote = pd.Timestamp(f.stat().st_mtime_ns, unit="ns", tz="UTC")       # before the read: the file may be replaced
        out.append(pq.ParquetFile(f).read().to_pandas()[EVENT_COLUMNS].assign(wrote_utc=wrote))
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=[*EVENT_COLUMNS, "wrote_utc"])


def _proofs(found: Iterable[pd.DataFrame]) -> pd.DataFrame:
    """The rows of `copies_in` frames with `_row`, the earliest write of any file holding exactly that row, and `_slot`,
    the earliest write of any file holding any row of its stamp."""
    frames = [f for f in found if not f.empty]
    if not frames:
        return pd.DataFrame(columns=[*EVENT_COLUMNS, "_row", "_slot"])
    df = pd.concat(frames, ignore_index=True)
    for c in ("ts_utc", "received_utc", "wrote_utc"):
        df[c] = _utc_us(df[c])
    df["_row"] = df.groupby(EVENT_COLUMNS, dropna=False)["wrote_utc"].transform("min")
    df["_slot"] = df.groupby("received_utc")["wrote_utc"].transform("min")
    return df.drop(columns="wrote_utc").drop_duplicates()


def date_copies(found: Iterable[pd.DataFrame]) -> pd.DataFrame:
    """The distinct copies of `copies_in` frames, each dated by proof: it was received no later than the earliest write
    of a file holding exactly that row, so that write is `available_utc` (never before the row's stamp). Judged per row,
    never per stamp: the stamp is the job's slot, and a slot run again brings later values under the same stamp."""
    df = _proofs(found)
    if df.empty:
        return pd.DataFrame(columns=COLUMNS)
    df["available_utc"] = df["_row"].where(df["_row"] >= df["received_utc"], df["received_utc"])
    return df[COLUMNS].sort_values(["available_utc", "ts_utc", "event_id"]).reset_index(drop=True)


def rerun_rows(found: Iterable[pd.DataFrame]) -> int:
    """Distinct rows whose own proof is over a minute later than their stamp's first: above 0, a slot was run again with
    new values (one fetch writes its month files within seconds)."""
    df = _proofs(found)
    return 0 if df.empty else int((df["_row"] - df["_slot"] > pd.Timedelta(minutes=1)).sum())
