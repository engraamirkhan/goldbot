"""The 1m bid/ask minutes of ONE account's broker, point in time, for replays that must price on the broker the trade
ran on (exploration labels, goldbot/research/exploration_data.py).

Brain 2026-10-27: the nightly learner read `bars_1m` with source=<account>. On the brain `bars_1m` holds only the
reference feed (source=dukascopy), so every replay saw no bars, 0 of 349 candidates were ever labelled and every
bandit run rested on n = 0, with the job reporting ok. The account's own minutes live in, in this order:

  1. `bars_1m_live`   source = the account id, symbol = the broker's symbol (XAUUSD+ on Vantage): the engine's minutes
                      from the broker's ticks, written continuously (goldbot/engine/history.py LIVE_TABLE); under them
                      the minutes stored before the per-account key (source = the broker name, `books.legacy_live_key`),
                      only before the account's cut-over (`live_cutover`: its first engine start that held its writer
                      lock, never its first own minute, which a back-fill moves; quant condition 4 of ADR
                      0091) and only where the account's own key has no copy of the minute;
  2. `bars_1m_broker` source = the account id: the broker's M1 as its terminal reports it (feed_reconcile, nightly);
  3. `bars_1m`        source = the account id: legacy, kept so an older store still reads.

A minute quarantined (bars_quarantine, source = the broker or the account) is read from no feed at all. Otherwise a
minute is taken from the first feed that has it visible by `as_of`: all three are the same broker's prices, never
another broker's and never the reference feed. Point in time: a row counts only once visible (`visible_at`, and
`available_utc` when stored; a row with neither is visible at its minute's close), and of several stored versions of
one minute the last one visible by `as_of`. Timestamps are compared in ns (`timeutil.epoch_ns`), so the parquet unit
(s/ms/us) never matters.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Collection
from typing import Any, Literal

import numpy as np
import pandas as pd

from goldbot.data.timeutil import epoch_ns

log = logging.getLogger(__name__)

MINUTE = pd.Timedelta(minutes=1)
QUARANTINE = "bars_quarantine"           # data/quarantine.py QUARANTINE_TABLE of bars_1m and bars_1m_live
PRICE_COLUMNS = [f"{s}_{c}" for s in ("bid", "ask") for c in ("open", "high", "low", "close")]
# "live": bars_1m_live, the account's own key with the broker's legacy key under it (`live_rows`)
FEEDS: tuple[tuple[str, str], ...] = (("bars_1m_live", "live"), ("bars_1m_broker", "account"),
                                      ("bars_1m", "account"))
LIVE_TABLE = "bars_1m_live"
BOOT_CHECK = "engine_boot"               # engine/history.py BOOT_CHECK: one dq event per engine start
OWN, LEGACY = "own", "legacy"            # `keyed`: which live key a minute was read from


BOOT_COLUMNS = ["ts_utc", "check", "writer", "detail"]   # the only dq_events columns the starts are read from
# account -> its live cut-over (the first locked engine start, `live_cutover`): once found it never moves, so it is
# read once per process (per scheduler job run and after), never per bar read; an account with none is read again
CUTOVER_CACHE: dict[tuple[str, str], pd.Timestamp] = {}


def engine_boots(store: Any, account_id: str) -> pd.DataFrame:
    """Every engine start of `account_id` (dq_events `engine_boot`, any symbol, all time): ts_utc (when it took or
    tried its writer lock), writer (its boot id), locked (it holds the account's exclusive writer lock), sorted.
    Only BOOT_COLUMNS are read; no file with a `writer` column is no start. Raises what the store read raises
    (callers fail closed)."""
    import duckdb
    cols = ["ts_utc", "writer", "locked"]
    try:
        ev = store.read("dq_events", source=account_id, symbol=None, columns=BOOT_COLUMNS)
    except duckdb.BinderException:              # no part of the account's dq_events has a writer: no start recorded
        return pd.DataFrame(columns=cols)
    if ev is None or ev.empty or "check" not in ev.columns or "writer" not in ev.columns:
        return pd.DataFrame(columns=cols)
    ev = ev[ev["check"].astype(str) == BOOT_CHECK]
    if ev.empty:
        return pd.DataFrame(columns=cols)

    def locked(detail: Any) -> bool:
        try:
            return json.loads(str(detail)).get("writer_lock") is True
        except (ValueError, AttributeError):
            return False                          # a record that does not parse proves nothing
    out = pd.DataFrame({"ts_utc": pd.to_datetime(ev["ts_utc"], utc=True), "writer": ev["writer"].astype(object),
                        "locked": [locked(d) for d in ev["detail"]]})
    out = out[out["writer"].notna()]
    return out.sort_values("ts_utc", kind="stable").reset_index(drop=True)


def live_cutover(boots: pd.DataFrame) -> pd.Timestamp | None:
    """The account's live-key cut-over: its first engine start that held the writer lock (`engine_boots`), None
    before any. Legacy-key minutes are read only before it (quant condition 4)."""
    held = boots[boots["locked"].astype(bool)] if not boots.empty else boots
    return pd.Timestamp(held["ts_utc"].iloc[0]) if not held.empty else None


def live_rows(store: Any, *, account_id: str, broker: str, symbol: str, start: pd.Timestamp | None,
              end: pd.Timestamp | None, legacy_before: pd.Timestamp | None) -> pd.DataFrame:
    """The account's bars_1m_live rows: its own key's (source = account), then the broker's legacy key's before
    `legacy_before` (None: no bound) for minutes its own key has no copy of; `keyed` says which (OWN, LEGACY)."""
    own = store.read(LIVE_TABLE, source=account_id, symbol=symbol, start=start, end=end)
    old = store.read(LIVE_TABLE, source=broker, symbol=symbol, start=start, end=end) if broker != account_id \
        else pd.DataFrame()
    parts = []
    if own is not None and not own.empty:
        parts.append(own.reset_index(drop=True).assign(keyed=OWN))
    if old is not None and not old.empty:
        old = old.reset_index(drop=True)
        ts = epoch_ns(pd.DatetimeIndex(pd.to_datetime(old["ts_utc"], utc=True)))
        keep = ~np.isin(ts, epoch_ns(pd.DatetimeIndex(pd.to_datetime(own["ts_utc"], utc=True)))) \
            if own is not None and not own.empty else np.ones(len(old), dtype=bool)
        if legacy_before is not None:
            keep &= ts < int(pd.Timestamp(legacy_before).tz_convert("UTC").value)
        if keep.any():
            parts.append(old[keep].assign(keyed=LEGACY))
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def cached_cutover(store: Any, account_id: str) -> pd.Timestamp | None:
    """`live_cutover` of the account's engine starts, cached once found (CUTOVER_CACHE). Raises what the read raises."""
    key = (str(getattr(store, "root", id(store))), account_id)
    if key not in CUTOVER_CACHE:
        cut = live_cutover(engine_boots(store, account_id))
        if cut is None:
            return None
        CUTOVER_CACHE[key] = cut
    return CUTOVER_CACHE[key]


def _legacy_before(store: Any, account_id: str,
                   legacy_before: pd.Timestamp | None | Literal["boots"]) -> pd.Timestamp | None:
    """The legacy bound of a bar read. An unreadable dq_events never breaks the bar read (data and quant review of
    7b439c30): logged, and the legacy key is read with no bound (the account's own copy still wins). Only the arm
    read's proof fails closed on it (research/arm_integrity: `unproven_writer`)."""
    if not isinstance(legacy_before, str):
        return legacy_before
    try:
        return cached_cutover(store, account_id)
    except Exception as exc:                    # noqa: BLE001 - the bars are read; the proof is not this read's
        log.warning("engine starts of %s unreadable (%s): its live minutes read with no legacy bound", account_id,
                    type(exc).__name__)
        return None


def _visible_ns(df: pd.DataFrame) -> np.ndarray:
    """When each row became knowable: the later of visible_at and available_utc when stored, else the minute's close."""
    ts = pd.DatetimeIndex(pd.to_datetime(df["ts_utc"], utc=True))
    none = np.iinfo(np.int64).min
    close = epoch_ns(ts + MINUTE)
    stamped = np.full(len(df), none, dtype=np.int64)
    for col in ("visible_at", "available_utc"):
        if col in df.columns:
            v = pd.DatetimeIndex(pd.to_datetime(df[col], utc=True))
            stamped = np.maximum(stamped, np.where(np.asarray(v.isna()), none, epoch_ns(v)))
    return np.where(stamped == none, close, stamped)


def account_bars_1m(store: Any, *, account_id: str, broker: str, symbol: str, start: pd.Timestamp | None,
                    end: pd.Timestamp | None, as_of: pd.Timestamp,
                    legacy_before: pd.Timestamp | None | Literal["boots"] = "boots") -> pd.DataFrame:
    """ts_utc + bid/ask OHLC of `account_id`'s broker in [start, end), visible by `as_of` (module docstring), one row
    per minute, sorted, with the `feed` it came from. Empty when no feed has a minute. `legacy_before`: the live
    cut-over ("boots": read from the account's engine starts, `live_cutover`)."""
    cut = int(pd.Timestamp(as_of).tz_convert("UTC").value)
    parts: list[pd.DataFrame] = []
    # a minute quarantined from the broker's live feed or the account's bars is left out of EVERY feed (quant
    # 2026-10-27, MEDIUM): back-filling it from the terminal's M1 would replay the very spike that was quarantined
    taken: set[int] = set()
    for source in dict.fromkeys((broker, account_id)):
        q = store.read(QUARANTINE, source=source, symbol=symbol, start=start, end=end, columns=["ts_utc"])
        if q is not None and not q.empty:
            taken.update(epoch_ns(pd.DatetimeIndex(pd.to_datetime(q["ts_utc"], utc=True))).tolist())
    for table, keyed in FEEDS:
        df = live_rows(store, account_id=account_id, broker=broker, symbol=symbol, start=start, end=end,
                       legacy_before=_legacy_before(store, account_id, legacy_before)) if keyed == "live" \
            else store.read(table, source=account_id, symbol=symbol, start=start, end=end)
        if df is None or df.empty or not set(PRICE_COLUMNS) <= set(df.columns):
            continue
        df = df.reset_index(drop=True)
        df = df[_visible_ns(df) <= cut]
        if df.empty:
            continue
        df = df.assign(_vis=_visible_ns(df)).sort_values(["ts_utc", "_vis"], kind="stable")
        df = df.drop_duplicates("ts_utc", keep="last")                 # the last version visible by as_of
        ts_ns = epoch_ns(pd.DatetimeIndex(pd.to_datetime(df["ts_utc"], utc=True)))
        new = np.array([t not in taken for t in ts_ns.tolist()], dtype=bool)
        if not new.any():
            continue
        taken.update(ts_ns[new].tolist())
        parts.append(df.loc[new, ["ts_utc", *PRICE_COLUMNS]].assign(feed=table))
    if not parts:
        return pd.DataFrame(columns=["ts_utc", *PRICE_COLUMNS, "feed"])
    out = pd.concat(parts, ignore_index=True)
    out["ts_utc"] = pd.to_datetime(out["ts_utc"], utc=True)
    return out.sort_values("ts_utc", kind="stable").reset_index(drop=True)


META_COLUMNS = ["tick_count", "spread_mean", "spread_max"]
LIVE_WRITE_GRACE = pd.Timedelta(minutes=2)   # a minute stored this soon after its close was built live
REFERENCE_FEED = ("bars_1m", "dukascopy")     # the release minutes the engine warm-starts on (engine/history.py)


_NONE = np.iinfo(np.int64).min


def _stamp_ns(df: pd.DataFrame, col: str) -> np.ndarray:
    """`col` of `df` in epoch ns (`timeutil.epoch_ns`, any parquet unit), _NONE where missing or absent."""
    if col not in df.columns:
        return np.full(len(df), _NONE, dtype=np.int64)
    v = pd.DatetimeIndex(pd.to_datetime(df[col], utc=True))
    return np.where(np.asarray(v.isna()), _NONE, epoch_ns(v))


def _feed_key(table: str, source: str) -> str:
    """The feed a stored row belongs to: its table and its source key. The live table's two keys (the account's own
    and the broker's legacy key) are two feeds, so a quarantine row on one never judges the other's copy (code review
    of RC3)."""
    return f"{table}|{source}"


def quarantined_versions(store: Any, *, account_id: str, broker: str, symbol: str, start: pd.Timestamp | None,
                         end: pd.Timestamp | None) -> tuple[set[int], dict[str, dict[int, set[tuple[int, int]]]]]:
    """The account's quarantined minutes (bars_quarantine, source = the broker or the account): (every quarantined
    minute in epoch ns, {feed: {minute: {(visible_at, available_utc) of each quarantined version}}}). A version is the
    stored row `quarantine.move_rows` moved, named by its minute and its two stamps (_NONE where absent). A minute is
    listed under a feed only when every quarantine row of it came from that feed (`from_table`, `_feed_key`): a row
    without `from_table` (origin unknown) or quarantined from two feeds keeps the whole minute out of every feed."""
    bad: set[int] = set()
    rows: list[pd.DataFrame] = []
    for source in dict.fromkeys((broker, account_id)):
        q = store.read(QUARANTINE, source=source, symbol=symbol, start=start, end=end)
        if q is not None and not q.empty:
            rows.append(q.reset_index(drop=True).assign(_src=source))
    if not rows:
        return bad, {}
    q = pd.concat(rows, ignore_index=True)
    ts = epoch_ns(pd.DatetimeIndex(pd.to_datetime(q["ts_utc"], utc=True)))
    bad.update(ts.tolist())
    origin = q["from_table"].astype(object) if "from_table" in q.columns else pd.Series([None] * len(q), dtype=object)
    feed = [None if not isinstance(t, str) or not t else _feed_key(t, str(s))
            for t, s in zip(origin.tolist(), q["_src"].tolist(), strict=True)]
    vis, avail = _stamp_ns(q, "visible_at"), _stamp_ns(q, "available_utc")
    feeds_of: dict[int, set[str | None]] = {}
    for t, f in zip(ts.tolist(), feed, strict=True):
        feeds_of.setdefault(t, set()).add(f)
    exact: dict[str, dict[int, set[tuple[int, int]]]] = {}
    for t, f, v, a in zip(ts.tolist(), feed, vis.tolist(), avail.tolist(), strict=True):
        if f is not None and feeds_of[t] == {f}:
            exact.setdefault(f, {}).setdefault(t, set()).add((v, a))
    return bad, exact


def minute_versions(store: Any, *, account_id: str, broker: str, symbol: str, start: pd.Timestamp | None,
                    end: pd.Timestamp | None, as_of: pd.Timestamp, reference: str | None = "XAUUSD",
                    legacy_before: pd.Timestamp | None | Literal["boots"] = "boots",
                    quarantine: Literal["minute", "version"] = "minute") -> pd.DataFrame:
    """Every stored version of `account_id`'s broker minutes in [start, end) visible by `as_of`, from each feed in
    FEEDS order (`rank` 0, 1, 2), then the release minutes of the `reference` symbol (the engine's release_symbol) the
    engine loads after a restart (rank 3, used only where no broker feed has the minute; None: none). One row per stored row, with `visible_at`: its nominal
    visibility (`_visible_ns` without the write time), or its write time `available_utc` when that is more than
    LIVE_WRITE_GRACE later (a minute back-filled or re-pulled after the fact is known only once written; one the
    engine built live and stored at once was known at its close, as the engine knew it), `written` (a write time is
    stored), `written_at` (that write time, NaT without one), `replaced` (the engine flagged the minute a replacement
    of the one it decided on), the bar columns the features read (META_COLUMNS, NaN where a feed has none) and `rank`.
    `quarantine` "minute" (the default; the arm read and every other caller): a quarantined minute is left out of
    every feed, as in `account_bars_1m`. "version" (the feature snapshot, docs/data/feature-parity-rc3.md): only the
    quarantined versions are left out (`quarantined_versions`), so an honest correction written to the same feed (same
    table and source key) after the quarantine is read as the engine holds it, and only a version in the correction
    form (`data/quarantine.py`: available_utc stamped, visible_at >= available_utc); another feed's copy of the minute
    is still never read (no back-fill of the quarantined spike, quant 2026-10-27).
    `as_of_minutes` cuts it at a decision. The live
    feed (rank 0) is `live_rows` (`legacy_before` as in `account_bars_1m`), each row with its `writer` (the engine
    start that wrote it, None without one) and `keyed` (OWN or LEGACY; "" on the other feeds)."""
    cut = int(pd.Timestamp(as_of).tz_convert("UTC").value)
    bad, exact = quarantined_versions(store, account_id=account_id, broker=broker, symbol=symbol, start=start, end=end)
    feeds = [(t, k if k == "live" else account_id, symbol) for t, k in FEEDS]
    if reference:
        feeds.append((REFERENCE_FEED[0], REFERENCE_FEED[1], reference))
    parts: list[pd.DataFrame] = []
    cut_live = _legacy_before(store, account_id, legacy_before)
    for rank, (table, source, sym) in enumerate(feeds):
        df = live_rows(store, account_id=account_id, broker=broker, symbol=sym, start=start, end=end,
                       legacy_before=cut_live) if source == "live" \
            else store.read(table, source=source, symbol=sym, start=start, end=end)
        if df is None or df.empty or not set(PRICE_COLUMNS) <= set(df.columns):
            continue
        df = df.reset_index(drop=True)
        nominal = _visible_ns(df.drop(columns=["available_utc"], errors="ignore"))
        if "available_utc" in df.columns:
            w = pd.DatetimeIndex(pd.to_datetime(df["available_utc"], utc=True))
            wns = np.where(np.asarray(w.isna()), np.iinfo(np.int64).min, epoch_ns(w))
            # written within LIVE_WRITE_GRACE of its close: built live, known at its close as the engine knew it;
            # written later (a back-fill, a re-pull): known only from its write time
            vis = np.where(wns > nominal + LIVE_WRITE_GRACE.value, wns, nominal)
        else:
            vis = nominal
        ts_ns = epoch_ns(pd.DatetimeIndex(pd.to_datetime(df["ts_utc"], utc=True)))
        clean = np.array([t not in bad for t in ts_ns.tolist()], dtype=bool)
        if quarantine == "version" and not clean.all():
            # version-precise: at a quarantined minute only this feed's own versions not named by a quarantine row
            # stay, only where every quarantine row of the minute came from this feed (else the minute is gone), and
            # only in the correction form of data/quarantine.py: write time stamped and visible_at no earlier than it
            # (quant C1: an unstamped or live-built unnamed version is never read)
            if source == "live":
                legacy = df["keyed"].to_numpy() == LEGACY if "keyed" in df.columns else np.zeros(len(df), dtype=bool)
                keys = [_feed_key(table, broker if old else account_id) for old in legacy.tolist()]
            else:
                keys = [_feed_key(table, source)] * len(df)
            vns, ans = _stamp_ns(df, "visible_at"), _stamp_ns(df, "available_utc")
            named = np.array([t in exact.get(k, {}) and (v, a) not in exact[k][t]
                              for k, t, v, a in zip(keys, ts_ns.tolist(), vns.tolist(), ans.tolist(), strict=True)],
                             dtype=bool)
            clean |= named & (ans != _NONE) & (vns >= ans)
        keep = (vis <= cut) & clean
        if not keep.any():
            continue
        part = df.loc[keep, ["ts_utc", *PRICE_COLUMNS]].copy()
        for col in META_COLUMNS:
            part[col] = pd.to_numeric(df.loc[keep, col], errors="coerce") if col in df.columns else np.nan
        part["visible_at"] = pd.to_datetime(vis[keep], utc=True)
        written = pd.to_datetime(df["available_utc"], utc=True).notna().to_numpy() if "available_utc" in df.columns \
            else np.zeros(len(df), dtype=bool)
        part["written"] = written[keep]
        # the raw write time and the engine's replacement flag (engine/history.py REPLACED_COL): what the engine held
        # at a decision is only provable for a minute not replaced after it (research/arm_integrity.py)
        part["written_at"] = pd.to_datetime(df.loc[keep, "available_utc"], utc=True) \
            if "available_utc" in df.columns else pd.NaT
        part["replaced"] = df.loc[keep, "replaced"].astype("boolean").fillna(False).astype(bool).to_numpy() \
            if "replaced" in df.columns else False
        # the writing engine start and the key (engine/history.py WRITER_COL; quant conditions 1-4): a live minute is
        # proven this account's engine's own copy only through them (research/arm_integrity.py)
        part["writer"] = df.loc[keep, "writer"].astype(object).where(df.loc[keep, "writer"].notna(), None).to_numpy() \
            if "writer" in df.columns else None
        part["keyed"] = df.loc[keep, "keyed"].to_numpy() if "keyed" in df.columns else ""
        part["rank"] = rank
        parts.append(part)
    if not parts:
        return pd.DataFrame(columns=["ts_utc", *PRICE_COLUMNS, *META_COLUMNS, "visible_at", "written", "written_at",
                                     "replaced", "writer", "keyed", "rank"])
    out = pd.concat(parts, ignore_index=True)
    out["ts_utc"] = pd.to_datetime(out["ts_utc"], utc=True)
    return out.sort_values(["ts_utc", "rank"], kind="stable").reset_index(drop=True)


def as_of_minutes(versions: pd.DataFrame, at: pd.Timestamp) -> pd.DataFrame:
    """The minutes as `account_bars_1m` would have read them with as_of = `at`: of the versions visible by `at`, per
    minute the first feed's (lowest `rank`) last visible version. Sorted by ts_utc."""
    v = versions[(pd.to_datetime(versions["visible_at"], utc=True) <= pd.Timestamp(at).tz_convert("UTC")).to_numpy()]
    v = v.sort_values(["ts_utc", "rank", "visible_at"], ascending=[True, True, False], kind="stable")
    return v.drop_duplicates("ts_utc", keep="first").reset_index(drop=True)


# every column the features read from a minute (resample_bars + mid): what a lower copy must match bit for bit
CERTIFY_COLUMNS = [*PRICE_COLUMNS, *META_COLUMNS]


def _bits(df: pd.DataFrame) -> np.ndarray:
    """The IEEE-754 float64 bit patterns of CERTIFY_COLUMNS, one row per minute (bit-equal: no tolerance)."""
    return np.ascontiguousarray(df[CERTIFY_COLUMNS].to_numpy(dtype=np.float64)).view(np.uint64)


# BACKLOG 289, quant ruling (c) (sr-v4 card rev 9 implementation note 4): the brain deploy of 9cb56de3 (PR #390, commit
# 2cc3dfd9 "engine minute writer and broker-M1 reconcile stamp available_utc"), deploys.jsonl 2026-11-13T12:29:23Z.
# From it every writer of the broker feeds (ranks 0-2) stores `available_utc` (tests/test_pit_stamp_epoch.py P1), so an
# unstamped broker minute was stored, with its present content, before it. A test holds this equal to the note
EPOCH_RANKS: tuple[int, ...] = (0, 1, 2)                  # the broker feeds; the release feed (rank 3) never
STAMP_EPOCH = pd.Timestamp("2026-11-13T12:29:23", tz="UTC")


def _unstamped_after(df: pd.DataFrame | None, cut_ns: int) -> int:
    """Rows of `df` with ts_utc >= the epoch and no write time (no `available_utc` column: none has one)."""
    if df is None or df.empty:
        return 0
    ts = epoch_ns(pd.DatetimeIndex(pd.to_datetime(df["ts_utc"], utc=True)))
    late = ts >= cut_ns
    if "available_utc" not in df.columns:
        return int(late.sum())
    return int((late & pd.to_datetime(df["available_utc"], utc=True).isna().to_numpy()).sum())


def stamp_epoch_violations(store: Any, *, account_id: str, broker: str, symbol: str) -> dict[int, int]:
    """P3 of ruling (c), per broker feed rank of `account_id` (EPOCH_RANKS, as `minute_versions` ranks them): how many
    stored rows have ts_utc >= STAMP_EPOCH and no write time. Rank 0 counts both live keys (the account's and the
    broker's legacy one). Any count above 0 voids the rule for that account and feed. Reads only; raises what the
    store read raises (the caller fails closed)."""
    cut = int(STAMP_EPOCH.value)
    live = _unstamped_after(store.read(LIVE_TABLE, source=account_id, symbol=symbol, start=STAMP_EPOCH, end=None), cut)
    if broker != account_id:
        live += _unstamped_after(store.read(LIVE_TABLE, source=broker, symbol=symbol, start=STAMP_EPOCH, end=None), cut)
    return {0: live,
            1: _unstamped_after(store.read("bars_1m_broker", source=account_id, symbol=symbol, start=STAMP_EPOCH,
                                           end=None), cut),
            2: _unstamped_after(store.read("bars_1m", source=account_id, symbol=symbol, start=STAMP_EPOCH, end=None),
                                cut)}


def certified_written(versions: pd.DataFrame, seen: pd.DataFrame, at: pd.Timestamp, *,
                      epoch_ranks: Collection[int] = ()) -> np.ndarray:
    """Per row of `seen` (the minutes read at `at`: `as_of_minutes(versions, at)`, or any slice of it), whether it
    counts as written at `at` (BACKLOG 289, quant-signed fix (a), "certify only, never swap"): the row read carries a
    write time (`written`, the existing rule), or a copy of the same minute in `versions` from a feed of strictly
    lower precedence (higher `rank`) carries a write time <= `at` and is bit-equal to the row read on every
    CERTIFY_COLUMNS column. Reads only; `seen`, `versions` and so the minutes and the vector never change. The
    reference release feed carries no write time, so it never certifies.

    Ruling (c): with `at` >= STAMP_EPOCH, a row read from a feed in `epoch_ranks` (those of EPOCH_RANKS whose P3 check
    found no violation, `stamp_epoch_violations`) counts as written too; rank 3 is never covered."""
    written = seen["written"].astype(bool).to_numpy()
    covered = sorted(set(epoch_ranks) & set(EPOCH_RANKS))
    if covered and pd.Timestamp(at).tz_convert("UTC") >= STAMP_EPOCH:
        written = written | np.isin(seen["rank"].to_numpy(dtype=np.int64), covered)
    if written.all() or versions.empty:
        return written
    copies = versions[versions["written"].astype(bool).to_numpy()]
    if copies.empty:
        return written
    wat = epoch_ns(pd.DatetimeIndex(pd.to_datetime(copies["written_at"], utc=True)))
    copies = copies[wat <= int(pd.Timestamp(at).tz_convert("UTC").value)]
    if copies.empty:
        return written
    need = seen[~written]
    keys = [f"_b{i}" for i in range(len(CERTIFY_COLUMNS))]

    def keyed(df: pd.DataFrame) -> pd.DataFrame:
        out = pd.DataFrame(_bits(df), columns=keys)
        out["_ts"] = epoch_ns(pd.DatetimeIndex(pd.to_datetime(df["ts_utc"], utc=True)))
        out["_rank"] = df["rank"].to_numpy(dtype=np.int64)
        return out
    left = keyed(need).assign(_pos=np.flatnonzero(~written))
    hit = left.merge(keyed(copies), on=["_ts", *keys], suffixes=("", "_copy"))     # exact bit join, same minute
    ok = hit.loc[hit["_rank_copy"].to_numpy() > hit["_rank"].to_numpy(), "_pos"].to_numpy(dtype=np.int64)
    out = written.copy()
    out[ok] = True
    return out


__all__ = ["account_bars_1m", "as_of_minutes", "BOOT_CHECK", "cached_cutover", "certified_written", "CERTIFY_COLUMNS",
           "engine_boots", "EPOCH_RANKS", "FEEDS", "LEGACY", "live_cutover", "live_rows", "META_COLUMNS",
           "minute_versions", "quarantined_versions", "OWN", "REFERENCE_FEED", "STAMP_EPOCH", "stamp_epoch_violations"]
