"""Research data windows W2 (owner directive 2026-11-02; ADR research-windows-w2, supersedes W1's odd/even years),
frozen before any pre-2010 bar or sprint3000 result was read.

| window    | span (UTC, end exclusive)       | use                                                         |
|-----------|---------------------------------|-------------------------------------------------------------|
| learn_old | 2003-01-01 .. 2006-01-01        | extra learning data, new trials only                        |
| embargo   | 2006-01-01 .. 2006-02-01        | not used (gap between learn_old and test_old)               |
| test_old  | 2006-02-01 .. 2010-01-01        | held-out test, read ONCE, only for confirm-passed rules     |
| learn     | 2010-01-01 .. 2018-01-01        | learn / screen                                              |
| confirm   | 2018-01-01 .. 2025-10-01        | one test                                                    |
| holdout   | 2025-10-01 onward               | sealed: never read here                                     |

Why contiguous blocks, not odd/even years (W1): 2003-2009 was one bull regime, so alternate years share it and a
test on even years is not independent of learning on odd ones; a one-month embargo stops month-scale features and
labels that span the boundary from carrying learn_old information into test_old.

A trade belongs to the window of its ENTRY (`window_of`, `entry_mask`); indicator warm-up may read earlier bars
whatever their window (`read_window_bars(warmup_days=...)`), never a holdout bar.

Guards are explicit exceptions, not `assert` (stripped under `python -O`):
- test_old is returned or read only with `allow_test_old=True` (from `allow_test_old_for`); otherwise `TestOldSealed`.
- holdout is never returned or read: `HoldoutSealed`, whatever the flags; the confirm window's 2025 file is cut at
  HOLDOUT_FROM before it leaves this module. The embargo is never a window to read (`EmbargoSealed`).

Read-once ledger (`READ_ONCE_FAMILIES`, `record_read_once`): a registered family's stage reads of a window are each
read once, recorded in a JSONL ledger beside the research registry BEFORE the read (status `started`); a second read
of the same family and window raises `AlreadyRead`, except ONE resume by the same run (the same `resume_key`, e.g.
the frozen-model hash) after a crash left no stage record (the caller checks the record), so a crash never burns the
read and a different run can never take it. H-101 (prereg-2026-11-25-model-zoo-fusion.md, family
`model_zoo_fusion`): Stage L reads learn once; "Stage C, confirm 2018-01..2025-09, read once"; "Stage T, test_old ...,
read once, winner only (`windows.allow_test_old_for`, CONFIRM-SEEN rule)".
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from goldbot.data.holdout_guard import HOLDOUT_START, HoldoutSealed
from goldbot.data.release import BAR_FILE_PREFIX, read_bar_files

log = logging.getLogger(__name__)

# The read ledger's lock (code review LOW-1 on PR #478): flock on POSIX, msvcrt.locking on byte 0 on Windows (the VPS
# runs goldbot natively; as data/store.py). Neither available: a ledger write refuses (`LedgerLockUnavailable`).
if sys.platform == "win32":                # pragma: no cover - exercised on the Windows VPS
    import msvcrt

    def _lock_fd(fd: int) -> None:
        while True:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                time.sleep(0.01)

    def _try_lock_fd(fd: int) -> bool:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock_fd(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    try:
        import fcntl
    except ImportError:                    # pragma: no cover - a platform with neither lock
        fcntl = None  # type: ignore[assignment]

    def _lock_fd(fd: int) -> None:
        if fcntl is None:
            raise LedgerLockUnavailable("no fcntl on this platform: the read ledger cannot be locked")
        fcntl.flock(fd, fcntl.LOCK_EX)

    def _try_lock_fd(fd: int) -> bool:
        """One non-blocking attempt at the exclusive lock: True when taken."""
        if fcntl is None:
            raise LedgerLockUnavailable("no fcntl on this platform: the read ledger cannot be locked")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False

    def _unlock_fd(fd: int) -> None:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)


class LedgerLockUnavailable(RuntimeError):
    """The platform offers no file lock: a read-once ledger is never written unlocked."""


class Window(StrEnum):
    LEARN_OLD = "learn_old"
    EMBARGO = "embargo"
    TEST_OLD = "test_old"
    LEARN = "learn"
    CONFIRM = "confirm"
    HOLDOUT = "holdout"


class TestOldSealed(PermissionError):
    """test_old was asked for without the explicit flag, or for a strategy that has not passed confirm."""

    __test__ = False   # not a pytest class


class EmbargoSealed(PermissionError):
    """The embargo month (2006-01) was asked for as a window. It is never a learn or test window."""


def _utc(s: str) -> pd.Timestamp:
    return pd.Timestamp(s, tz="UTC")


FIRST_BAR_FROM = _utc("2003-01-01")
HOLDOUT_FROM = HOLDOUT_START          # 2025-10-01 = data.holdout_guard (its HoldoutSealed is this module's too)
MAX_WARMUP_DAYS = 366

# [start, end) per window, in time order; together they tile FIRST_BAR_FROM .. HOLDOUT_FROM with no hole or overlap
SPANS: dict[Window, tuple[pd.Timestamp, pd.Timestamp]] = {
    Window.LEARN_OLD: (FIRST_BAR_FROM, _utc("2006-01-01")),
    Window.EMBARGO: (_utc("2006-01-01"), _utc("2006-02-01")),
    Window.TEST_OLD: (_utc("2006-02-01"), _utc("2010-01-01")),
    Window.LEARN: (_utc("2010-01-01"), _utc("2018-01-01")),
    Window.CONFIRM: (_utc("2018-01-01"), HOLDOUT_FROM),
}


def _window(w: Window | str) -> Window:
    try:
        return Window(w)
    except ValueError:
        raise ValueError(f"unknown window {w!r}; one of {', '.join(x.value for x in Window)}") from None


def bounds(window: Window | str, *, allow_test_old: bool = False) -> tuple[pd.Timestamp, pd.Timestamp]:
    """[start, end) of `window` in UTC. test_old needs `allow_test_old=True`; holdout and embargo always raise."""
    w = _window(window)
    if w is Window.HOLDOUT:
        raise HoldoutSealed("the holdout (2025-10-01 onward) is sealed; no research path reads it")
    if w is Window.EMBARGO:
        raise EmbargoSealed("2006-01 is the embargo between learn_old and test_old; it is never read as a window")
    if w is Window.TEST_OLD and not allow_test_old:
        raise TestOldSealed("test_old (2006-02..2009-12) is read once per strategy, only after it passed confirm; "
                            "pass allow_test_old=allow_test_old_for(id, confirm_passed) from that single read")
    return SPANS[w]


def years(window: Window | str, *, allow_test_old: bool = False) -> tuple[int, ...]:
    """The calendar years `window` touches (test_old: 2006..2009, 2006 from February). Same guards as `bounds`."""
    lo, hi = bounds(window, allow_test_old=allow_test_old)
    return tuple(range(lo.year, (hi - pd.Timedelta(1, "ns")).year + 1))


def window_of(ts: pd.Timestamp | str) -> Window:
    """The window a trade belongs to, by its ENTRY time (UTC; naive times are taken as UTC). Classification only."""
    t = pd.Timestamp(ts)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    if t >= HOLDOUT_FROM:
        return Window.HOLDOUT
    for w, (lo, hi) in SPANS.items():
        if lo <= t < hi:
            return w
    raise ValueError(f"{t} is before any research window (first is {FIRST_BAR_FROM:%Y-%m-%d})")


def entry_mask(ts: Iterable[pd.Timestamp] | pd.Series | pd.DatetimeIndex, window: Window | str, *,
               allow_test_old: bool = False) -> np.ndarray:
    """Boolean per entry time: True where the entry falls in `window`. Runs count only these entries; bars before
    them (warm-up) are not trades. Same guards as `bounds`."""
    lo, hi = bounds(window, allow_test_old=allow_test_old)
    s = ts if isinstance(ts, pd.Series) else pd.Series(list(ts))
    idx = pd.DatetimeIndex(pd.to_datetime(s, utc=True))
    return np.asarray((idx >= lo) & (idx < hi), dtype=bool)


def available_years(folder: Path | str, window: Window | str, *, allow_test_old: bool = False) -> tuple[int, ...]:
    """The years of `window` whose yearly 1m file is on disk in `folder` (old windows are "as available")."""
    folder = Path(folder)
    return tuple(y for y in years(window, allow_test_old=allow_test_old)
                 if (folder / f"{BAR_FILE_PREFIX}{y}.parquet").exists())


def read_window_bars(folder: Path | str, window: Window | str, *, allow_test_old: bool = False,
                     warmup_days: int = 0) -> pd.DataFrame:
    """The 1m bars of `window` from the yearly files in `folder` (release.read_bar_files: error rows dropped, UTC,
    de-duplicated), cut to the window's span, so nothing at or after HOLDOUT_FROM ever leaves.

    `warmup_days` (0..MAX_WARMUP_DAYS) also returns that many calendar days before the window start, whatever window
    they belong to. Callers count only entries where `entry_mask` is True. FileNotFoundError when none of the window's
    years is on disk."""
    if not 0 <= warmup_days <= MAX_WARMUP_DAYS:
        # warm-up is at most a year back: a larger value would pull whole windows in under the name of warm-up
        raise ValueError(f"warmup_days must be in 0..{MAX_WARMUP_DAYS}")
    folder = Path(folder)
    lo, hi = bounds(window, allow_test_old=allow_test_old)
    if not available_years(folder, window, allow_test_old=allow_test_old):
        raise FileNotFoundError(f"no {BAR_FILE_PREFIX}<year>.parquet in {folder} for window {_window(window).value}")
    start = lo - pd.Timedelta(days=warmup_days)
    last_year = (hi - pd.Timedelta(1, "ns")).year
    b = read_bar_files(folder, start.year, last_year)
    out = b[(b["ts_utc"] >= start) & (b["ts_utc"] < hi)].reset_index(drop=True)
    if len(out) and out["ts_utc"].max() >= HOLDOUT_FROM:     # belt and braces: never let a holdout bar out
        raise HoldoutSealed("a holdout bar reached read_window_bars output")
    return out


def label_embargo(max_hold: pd.Timedelta) -> pd.Timedelta:
    """The purge/embargo between a training span and the span judged after it (plan 2026-11-25 W1-B, for sr-v3):
    "EMBARGO = max(1 d, max hold)", so no still-open label and no day-scale feature crosses the cut."""
    hold = pd.Timedelta(max_hold)
    if hold < pd.Timedelta(0):
        raise ValueError(f"a hold is >= 0, got {hold}")
    return max(pd.Timedelta(days=1), hold)


def allow_test_old_for(strategy_id: str, confirm_passed: Iterable[str]) -> bool:
    """The `allow_test_old` flag for one strategy: True only if `strategy_id` is in `confirm_passed` (the ids whose
    confirm read passed), else TestOldSealed. Scripts take `--window test_old` through this, so an id that has not
    passed confirm can never open test_old."""
    if strategy_id not in set(confirm_passed):
        raise TestOldSealed(f"{strategy_id!r} has not passed confirm; test_old stays sealed for it")
    return True


class ReadNotBooked(PermissionError):
    """A gate read (outcome statistics on labels) whose read id has no learn booking in the read-once ledger."""


def require_booked_read(ledger: Path | str, family: str | None, key: str | None) -> None:
    """Refuse unless `ledger` holds a learn booking of `family` whose ref read_key is `key` (`record_read_once`,
    family registered in READ_ONCE_FAMILIES): every learn-window read that computes outcome statistics is booked
    before it scores (quant H3/N1 on #488, quant 1 on #489). Fit-only paths never book."""
    if family is None or key is None or not any(
            r.get("family") == family and r.get("window") == Window.LEARN.value
            and (r.get("ref") or {}).get("read_key") == key for r in read_ledger(ledger)):
        raise ReadNotBooked(f"refused the read: family {family!r} read {key!r} has no learn booking in {ledger} "
                            "(windows.record_read_once before the first scored row)")


class AlreadyRead(PermissionError):
    """A read-once window of a registered family was asked for a second time."""


# family -> the windows it reads once (pre-registered cards only; a new card adds its family in its own commit)
READ_ONCE_FAMILIES: dict[str, frozenset[Window]] = {
    # H-101, prereg-2026-11-25-model-zoo-fusion.md: Stage L (learn labels), Stage C, Stage T
    "model_zoo_fusion": frozenset({Window.LEARN, Window.CONFIRM, Window.TEST_OLD}),
    # sr-v3, prereg-2026-11-26-sr-v3.md (quant H3 on #488): each unit's learn-label read (Stage L) is read once,
    # booked by the trainer before its first label read; one family per unit (= sr_v3.UNITS, pinned by a test)
    **{f"sr-v3:{u}": frozenset({Window.LEARN}) for u in ("1m", "5m", "15m", "30m", "1h", "2h", "4h", "1d+1w")},
    # geo-v1 (architecture plan 2026-12-11 §5, quant review of S1): the history OOF read 2014-17 is read once
    "geo-v1": frozenset({Window.LEARN}),
    # box-learn-v1, prereg-2026-12-15-box-learn-v1.md sections B4-B7: the learn OOF read 2014-17, then (winner cells
    # only, by the evaluator) test_old and confirm, each once; the model and the combination rules on separate keys
    "box_learn_v1/model": frozenset({Window.LEARN, Window.TEST_OLD, Window.CONFIRM}),
    "box_learn_v1/rules": frozenset({Window.LEARN, Window.TEST_OLD, Window.CONFIRM}),
    # box-learn-v2, ruling-2026-12-24-box-learn-rounds.md: one learn read per tuning round (LEARN_ROUNDS), then one
    # nominee's confirm veto and test_old, each once
    "box_learn_v2/model": frozenset({Window.LEARN, Window.TEST_OLD, Window.CONFIRM}),
}
# family -> the order its read-once windows open in (quant pre-read fix 5, box-learn-v1 section B6): test_old only
# after a learn PASS is in the ledger (`record_learn_pass`), confirm only after test_old was read
READ_ORDER: dict[str, tuple[Window, ...]] = {
    "box_learn_v1/model": (Window.LEARN, Window.TEST_OLD, Window.CONFIRM),
    "box_learn_v1/rules": (Window.LEARN, Window.TEST_OLD, Window.CONFIRM),
    # v2: the 2018-25 veto comes before the one test_old read (ruling 2026-12-24 section 4)
    "box_learn_v2/model": (Window.LEARN, Window.CONFIRM, Window.TEST_OLD),
}
# family -> its tuning rounds on the learn window (ruling 2026-12-24 sections 1.5 and 4). A round's look is spent by its
# `scoring` row (`record_scoring`), written just before the first out-of-fold statistic on real labels, not by the
# start: a crash before it may be rerun under the identical key, as often as needed; nothing follows it.
LEARN_ROUNDS: dict[str, tuple[int, ...]] = {"box_learn_v2/model": (2, 3, 4)}
# family -> why it is closed (finding BOXLEARN-CLOSED-IN-CODE): every writer that starts a read, spends a look or unlocks
# a sealed window refuses it (`refuse_closed`); its rows stay readable. An entry is never removed: a line that goes on
# has a new card and a new family
_BOX_LEARN_CLOSED = "docs/research/close-2026-12-25-box-learn-v2.md"
CLOSED_FAMILIES: dict[str, str] = {
    "box_learn_v1/model": f"NOT_READY (ADR 0125), the line closed by {_BOX_LEARN_CLOSED}",
    "box_learn_v1/rules": f"NOT_READY (ADR 0125), the line closed by {_BOX_LEARN_CLOSED}",
    "box_learn_v2/model": f"no model qualified, rounds 3 and 4 not booked: {_BOX_LEARN_CLOSED}",
}
READS_LEDGER = "window_reads.jsonl"     # beside the research registry (state/), never committed


class ReadOutOfOrder(PermissionError):
    """A read-once window asked for before the windows its family's READ_ORDER puts first."""


class FamilyClosed(PermissionError):
    """A closed family (`CLOSED_FAMILIES`) asked for a new read, a score, a learn PASS or a veto."""


def refuse_closed(family: str) -> None:
    if (why := CLOSED_FAMILIES.get(family)) is not None:
        raise FamilyClosed(f"{family!r} is closed ({why}): it books nothing more. Going on needs a new card and a new "
                           "family")


class LedgerCorrupt(ValueError):
    """A read ledger line before the last one does not parse: the ledger is refused, never guessed around."""


def _tail_row(torn: str) -> dict[str, Any] | None:
    """An unterminated final line that parses as a JSON object is a complete row whose newline was lost."""
    try:
        v = json.loads(torn)
    except json.JSONDecodeError:
        return None
    return v if isinstance(v, dict) else None


def parse_ledger(text: str, *, where: str = "ledger") -> list[dict[str, Any]]:
    """The rows of a JSONL read ledger. Every newline-terminated line must parse (`LedgerCorrupt` otherwise). An
    unterminated final line that parses as a JSON object is a real row (its newline was lost) and counts; only an
    unparsable final fragment (a writer that died mid-write) is left out and reported (code review MEDIUM-1 on
    PR #478: a recorded read never disappears)."""
    parts = text.split("\n")
    torn = parts.pop()                      # "" when the text ends with a newline
    rows = []
    for i, line in enumerate(parts):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise LedgerCorrupt(f"{where}: line {i + 1} does not parse: {exc}") from None
    if torn.strip():
        row = _tail_row(torn)
        if row is not None:
            rows.append(row)
        else:
            log.warning("%s: an unparsable unterminated final line (%d bytes) was left out: a torn write", where,
                        len(torn))
    return rows


def read_ledger(path: Path | str) -> list[dict[str, Any]]:
    p = Path(path)
    return parse_ledger(p.read_text(encoding="utf-8"), where=str(p)) if p.exists() else []


@contextmanager
def locked_ledger(path: Path | str) -> Iterator[int]:
    """An O_APPEND descriptor on the ledger under an exclusive lock, for read-check-append. An unterminated final
    line that parses as a JSON object gets its newline (it stays a row); an unparsable one is moved to
    `<ledger>.torn` and cut, so it never becomes a middle line."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o644)
    locked = False
    try:
        _lock_fd(fd)
        locked = True
        data = p.read_bytes()
        if data and not data.endswith(b"\n"):
            keep = data.rfind(b"\n") + 1
            tail = data[keep:].decode("utf-8", errors="replace")
            if _tail_row(tail) is not None:
                _write_all(fd, b"\n")
            else:
                with open(p.with_name(p.name + ".torn"), "ab") as fh:
                    fh.write(data[keep:] + b"\n")
                os.ftruncate(fd, keep)
                log.warning("%s: a torn final line (%d bytes) moved to %s.torn", p, len(data) - keep, p.name)
        yield fd
    finally:
        if locked:
            _unlock_fd(fd)
        os.close(fd)


def _write_all(fd: int, buf: bytes) -> None:
    """One os.write of `buf`; a short write is cut back to the size before it and raises (never a partial row)."""
    before = os.fstat(fd).st_size
    try:
        n = os.write(fd, buf)
    except OSError:
        os.ftruncate(fd, before)
        raise
    if n != len(buf):
        os.ftruncate(fd, before)
        raise OSError(f"short write to the read ledger ({n} of {len(buf)} bytes): cut back, nothing recorded")
    os.fsync(fd)


def append_row(fd: int, row: Mapping[str, Any]) -> None:
    """One row, one os.write on the O_APPEND descriptor (all of it or nothing), then fsync."""
    _write_all(fd, (json.dumps(row, default=str) + "\n").encode("utf-8"))


def reads_of(ledger: Path | str, family: str) -> set[Window]:
    """The read-once windows `family` has already read according to `ledger` (a missing ledger holds none)."""
    rows = read_ledger(ledger)
    return {Window(r["window"]) for r in rows if r.get("family") == family}


def _rows_of(ledger: Path, family: str, window: Window) -> list[dict[str, Any]]:
    rows = read_ledger(ledger)
    return [r for r in rows if r.get("family") == family and r.get("window") == window.value
            and r.get("status") != LEARN_PASS]


LEARN_PASS = "learn_pass"
SCORING = "scoring"
VERDICT = "verdict"                     # a round's one written verdict
SUPERSEDED = "superseded"               # a start given up before its look, under a signed note
LEAK_FAILED = "leak_failed"             # a failed leak leg: the round is NOT_READY under that key
VETO_PASSED, VETO_FAILED = "veto_passed", "veto_failed"


def _check_order(ledger: Path, family: str, w: Window) -> None:
    order = READ_ORDER.get(family)
    if not order or w not in order or order.index(w) == 0:
        return
    rows = [r for r in read_ledger(ledger) if r.get("family") == family]
    # the first sealed window needs the learn PASS, whichever it is (box_learn_v2 reads confirm before test_old)
    if w is Window.TEST_OLD or (w is Window.CONFIRM and Window.TEST_OLD in order[order.index(w) + 1:]):
        if not any(r.get("window") == Window.LEARN.value and r.get("status") == LEARN_PASS for r in rows):
            raise ReadOutOfOrder(f"{family!r}: {w.value} opens only after a learn PASS is recorded in the ledger")
    for prev in order[:order.index(w)]:
        if not any(r.get("window") == prev.value and r.get("status") != LEARN_PASS for r in rows):
            raise ReadOutOfOrder(f"{family!r}: {w.value} opens only after {prev.value} was read")
    if w is Window.TEST_OLD and family in LEARN_ROUNDS and not any(r.get("status") == VETO_PASSED for r in rows):
        raise ReadOutOfOrder(f"{family!r}: test_old opens only after the confirm veto passed")


def nominee_of(ledger: Path | str, family: str) -> dict[str, Any] | None:
    """The line's one nominee as its `learn_pass` row holds it."""
    got = [r["ref"].get("nominee") for r in read_ledger(ledger) if r.get("family") == family
           and r.get("status") == LEARN_PASS]
    return got[0] if got else None


def record_veto(ledger: Path | str, family: str, *, key: str, passed: Mapping[str, bool]) -> None:
    """The confirm veto's result, once, per nominated T: any T that fails ends the line (ruling 2026-12-24 section 4,
    points 4 and 5)."""
    refuse_closed(family)
    p = Path(ledger)
    with locked_ledger(p) as fd:
        rows = _rows_of(p, family, Window.CONFIRM)
        if not passed or not any((r.get("ref") or {}).get("read_key") == key for r in rows):
            raise ReadNotBooked(f"{family!r}: no confirm read {key!r} to record a veto for")
        if any(r.get("status") in (VETO_PASSED, VETO_FAILED) for r in rows):
            raise AlreadyRead(f"{family!r} has its veto result")
        append_row(fd, {"family": family, "window": Window.CONFIRM.value, "key": key,
                        "status": VETO_PASSED if all(passed.values()) else VETO_FAILED,
                        "ts": pd.Timestamp.now(tz="UTC").isoformat(), "ref": {"read_key": key, "passed": dict(passed)}})


def record_learn_pass(ledger: Path | str, family: str, *, read_key: str, cells: Mapping[str, Any],
                      nominee: Mapping[str, Any] | None = None) -> None:
    """Record that `family`'s booked learn read (ref read_key) gave a PASS in `cells`: the precondition of its
    test_old read (READ_ORDER). Refused without that learn read in the ledger or without a PASS cell. A family in
    LEARN_ROUNDS nominates once, exactly the `nominee` its round's verdict row holds."""
    refuse_closed(family)
    if not cells:
        raise ValueError("a learn PASS needs at least one PASS cell")
    p = Path(ledger)
    with locked_ledger(p) as fd:
        rows = [r for r in read_ledger(p) if r.get("family") == family and r.get("window") == Window.LEARN.value]
        if not any((r.get("ref") or {}).get("read_key") == read_key and r.get("status") != LEARN_PASS for r in rows):
            raise ReadNotBooked(f"{family!r}: no booked learn read {read_key!r} to record a PASS against")
        if family in LEARN_ROUNDS:                   # the line's one nomination (ruling 2026-12-24 section 4)
            if any(r.get("status") == LEARN_PASS for r in rows):
                raise AlreadyRead(f"{family!r} has its one nominee already")
            if not any(r.get("status") == SCORING and r.get("key") == read_key for r in rows):
                raise ReadNotBooked(f"{family!r}: read {read_key!r} was never scored")
            held = [(r.get("ref") or {}).get("nominee") for r in rows
                    if r.get("status") == VERDICT and r.get("key") == read_key]
            if nominee is None or held != [dict(nominee)]:
                raise ReadNotBooked(f"{family!r}: {nominee!r} is not the candidate of the verdict of {read_key!r}")
        append_row(fd, {"family": family, "window": Window.LEARN.value, "status": LEARN_PASS, "key": read_key,
                        "ts": pd.Timestamp.now(tz="UTC").isoformat(), "ref": {"read_key": read_key,
                                                                               "cells": dict(cells),
                                                                               **({} if nominee is None else
                                                                                  {"nominee": dict(nominee)})}})


def _check_round(ledger: Path, family: str, round_no: int, key: str | None) -> None:
    """Refuse a round already scored, started under another key, opened before the round before it was scored, or
    opened after the line's nomination."""
    rows = [r for r in read_ledger(ledger) if r.get("family") == family and r.get("window") == Window.LEARN.value]
    if any(r.get("status") == LEARN_PASS for r in rows):
        raise AlreadyRead(f"{family!r} has its nominee: no further round")
    mine = [r for r in rows if r.get("round") == round_no]
    if any(r.get("status") == SCORING for r in mine):
        raise AlreadyRead(f"{family!r} round {round_no} was scored: only a re-score of its saved decisions is left")
    gone = {r.get("key") for r in mine if r.get("status") == SUPERSEDED}
    if key in gone:
        raise AlreadyRead(f"{family!r} round {round_no}: this key was superseded")
    if any(r.get("key") == key and r.get("status") == LEAK_FAILED for r in mine):
        raise AlreadyRead(f"{family!r} round {round_no} is NOT_READY: a leak leg failed; the quant rules on it")
    if any(r.get("key") != key and r.get("key") not in gone for r in mine):
        raise AlreadyRead(f"{family!r} round {round_no} was started under another key")
    scored = {r.get("round") for r in rows if r.get("status") == SCORING}
    if missing := [n for n in LEARN_ROUNDS[family] if n < round_no and n not in scored]:
        raise ReadOutOfOrder(f"{family!r} round {round_no} opens only after round {missing[0]} was scored")


def check_round(ledger: Path | str, family: str, round_no: int, key: str) -> None:
    """Refuse, without writing, a round `record_read_once` would refuse to start under `key`."""
    refuse_closed(family)
    _check_round(Path(ledger), family, round_no, key)


def _mark(ledger: Path | str, family: str, status: str, *, key: str, round_no: int, ref: Mapping[str, Any],
          after_look: bool) -> None:
    """One `status` row of a round started under `key`, on the right side of its look, once."""
    p = Path(ledger)
    with locked_ledger(p) as fd:
        mine = [r for r in _rows_of(p, family, Window.LEARN) if r.get("round") == round_no]
        if not any(r.get("key") == key for r in mine):
            raise ReadNotBooked(f"{family!r} round {round_no} was never started under {key!r}")
        if any(r.get("status") == SCORING for r in mine) != after_look:
            raise AlreadyRead(f"{family!r} round {round_no}: {status} belongs {'after' if after_look else 'before'} "
                              "the look")
        if any(r.get("status") == status and (after_look or r.get("key") == key) for r in mine):
            raise AlreadyRead(f"{family!r} round {round_no} has its {status} row")
        append_row(fd, {"family": family, "window": Window.LEARN.value, "status": status, "key": key,
                        "ts": pd.Timestamp.now(tz="UTC").isoformat(), "ref": dict(ref), "round": round_no})


def record_superseded(ledger: Path | str, family: str, *, key: str, round_no: int, ref: Mapping[str, Any]) -> None:
    """Give up a round's start before its look, so a repaired one can start under a new key (`ref`: the signed note)."""
    _mark(ledger, family, SUPERSEDED, key=key, round_no=round_no, ref=ref, after_look=False)


def record_leak_failed(ledger: Path | str, family: str, *, key: str, round_no: int, ref: Mapping[str, Any]) -> None:
    """A failed leak leg: NOT_READY under this key, no look spent."""
    _mark(ledger, family, LEAK_FAILED, key=key, round_no=round_no, ref=ref, after_look=False)


def record_verdict(ledger: Path | str, family: str, *, key: str, round_no: int, ref: Mapping[str, Any]) -> None:
    """A round's one verdict (`ref`: the file's sha256 and the round's candidate)."""
    _mark(ledger, family, VERDICT, key=key, round_no=round_no, ref=ref, after_look=True)


def record_scoring(ledger: Path | str, family: str, *, key: str, round_no: int, ref: Mapping[str, Any]) -> None:
    """Spend a round's look: the row written after its decisions are saved and before its first out-of-fold statistic
    on real labels (ruling 2026-12-24 section 1.5). Refused unless the round was started under `key`; once only."""
    refuse_closed(family)
    if round_no not in LEARN_ROUNDS.get(family, ()):
        raise ValueError(f"{family!r} has no round {round_no}")
    p = Path(ledger)
    with locked_ledger(p) as fd:
        _check_round(p, family, round_no, key)
        if not any(r.get("round") == round_no for r in _rows_of(p, family, Window.LEARN)):
            raise ReadNotBooked(f"{family!r} round {round_no} was never started under {key!r}")
        append_row(fd, {"family": family, "window": Window.LEARN.value, "status": SCORING, "key": key,
                        "ts": pd.Timestamp.now(tz="UTC").isoformat(), "ref": dict(ref), "round": round_no})


def record_read_once(ledger: Path | str, family: str, window: Window | str, *, ref: Mapping[str, Any],
                     resume_key: str | None = None, round_no: int | None = None) -> None:
    """Record `family`'s single read of `window` BEFORE the read (status started). One resume is allowed for the same
    `resume_key` (status resumed); any other second read raises AlreadyRead. Unregistered family or window:
    ValueError; the holdout and embargo: their sealed errors. A family in LEARN_ROUNDS reads learn once per round
    (`round_no`), and its look is spent by the round's `scoring` row instead."""
    refuse_closed(family)
    w = _window(window)
    if w is Window.HOLDOUT:
        raise HoldoutSealed("the holdout (2025-10-01 onward) is sealed; no research path reads it")
    if w is Window.EMBARGO:
        raise EmbargoSealed("2006-01 is the embargo between learn_old and test_old; it is never read as a window")
    if w not in READ_ONCE_FAMILIES.get(family, frozenset()):
        raise ValueError(f"{family!r} has no read-once registration for {w.value} (windows.READ_ONCE_FAMILIES)")
    rounds = LEARN_ROUNDS.get(family) if w is Window.LEARN else None
    if rounds is not None and (round_no not in rounds or resume_key is None):
        raise ValueError(f"{family!r} reads learn in rounds {rounds} under a key, not round {round_no!r}")
    if rounds is None and round_no is not None:
        raise ValueError(f"{family!r} has no rounds on {w.value}")
    p = Path(ledger)
    with locked_ledger(p) as fd:            # read, check and append under one exclusive lock (LOW-A, LOW-B)
        _check_order(p, family, w)
        prior = _rows_of(p, family, w)
        status = "started"
        if rounds is not None:
            _check_round(p, family, int(round_no or 0), resume_key)
            status = "resumed" if any(r.get("round") == round_no and r.get("key") == resume_key for r in prior) else "started"
        elif prior:
            resumable = (len(prior) == 1 and resume_key is not None and prior[0].get("key") == resume_key)
            if not resumable:
                raise AlreadyRead(f"{family!r} already read {w.value}: read once (one resume by the same run only)")
            status = "resumed"
        row = {"family": family, "window": w.value, "status": status, "key": resume_key,
               "ts": pd.Timestamp.now(tz="UTC").isoformat(), "ref": dict(ref),
               **({} if round_no is None else {"round": round_no})}
        append_row(fd, row)
