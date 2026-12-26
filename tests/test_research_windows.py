"""W2 research windows (ADR research-windows-w2): frozen spans, entry-time rule, test_old flag, embargo, holdout sealed."""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pandas as pd
import pytest

from goldbot.data.resample import BAR_COLUMNS
from goldbot.research import windows as w

U = w._utc


def _year_file(folder, year: int, end: str | None = None, flag_first: str = "") -> int:
    ts = pd.date_range(f"{year}-01-01", end or f"{year}-12-31 23:00", freq="6h", tz="UTC")
    df = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1)})
    for c in BAR_COLUMNS[2:]:
        df[c] = 1000.0
    df["dq_flag"] = ""
    df.loc[0, "dq_flag"] = flag_first
    df.to_parquet(folder / f"xauusd_1m_dukascopy_{year}.parquet", index=False)
    return len(df)


def test_frozen_spans_match_amendment_w2():
    assert w.bounds("learn_old") == (U("2003-01-01"), U("2006-01-01"))
    assert w.bounds("test_old", allow_test_old=True) == (U("2006-02-01"), U("2010-01-01"))
    assert w.bounds("learn") == (U("2010-01-01"), U("2018-01-01"))
    assert w.bounds("confirm") == (U("2018-01-01"), U("2025-10-01"))
    assert w.years("learn_old") == (2003, 2004, 2005)
    assert w.years("test_old", allow_test_old=True) == (2006, 2007, 2008, 2009)
    assert w.years("learn") == tuple(range(2010, 2018))
    assert w.years("confirm") == tuple(range(2018, 2026))


def test_spans_tile_2003_to_the_holdout_without_hole_or_overlap():
    spans = list(w.SPANS.values())
    assert spans[0][0] == w.FIRST_BAR_FROM and spans[-1][1] == w.HOLDOUT_FROM
    assert all(a[1] == b[0] for a, b in zip(spans, spans[1:]))


def test_holdout_constant_agrees_with_the_rest_of_research():
    from goldbot.research.arms import HOLDOUT_FROM
    from goldbot.research.exploration_data import HOLDOUT_START
    assert w.HOLDOUT_FROM == HOLDOUT_FROM == HOLDOUT_START


def test_test_old_needs_the_explicit_flag():
    for call in (lambda: w.years("test_old"), lambda: w.bounds("test_old"),
                 lambda: w.entry_mask([U("2008-03-01")], "test_old")):
        with pytest.raises(w.TestOldSealed):
            call()


@pytest.mark.parametrize("flag", [False, True])
def test_holdout_and_embargo_are_never_returned(flag):
    with pytest.raises(w.HoldoutSealed):
        w.years("holdout", allow_test_old=flag)
    with pytest.raises(w.EmbargoSealed):
        w.years("embargo", allow_test_old=flag)


def test_unknown_window_is_refused():
    with pytest.raises(ValueError, match="unknown window"):
        w.years("test")


@pytest.mark.parametrize("ts,expected", [
    ("2003-05-05 00:00", "learn_old"), ("2005-12-31 23:59", "learn_old"), ("2006-01-15", "embargo"),
    ("2006-02-01 00:00", "test_old"), ("2008-09-15", "test_old"), ("2009-12-31 23:59", "test_old"),
    ("2010-01-01", "learn"), ("2017-12-31 23:59", "learn"), ("2018-01-01", "confirm"),
    ("2025-09-30 23:59:59", "confirm"), ("2025-10-01", "holdout"), ("2026-03-01", "holdout"),
])
def test_entry_time_decides_the_window(ts, expected):
    assert w.window_of(ts) == expected


def test_window_of_converts_other_timezones_to_utc():
    # 2009-12-31 22:00 New York is 2010-01-01 03:00 UTC: the entry belongs to learn, not test_old
    assert w.window_of(pd.Timestamp("2009-12-31 22:00", tz="America/New_York")) == "learn"


def test_window_of_refuses_dates_before_the_first_window():
    with pytest.raises(ValueError):
        w.window_of("2002-06-01")


def test_entry_mask_keeps_only_entries_in_the_window():
    ts = pd.Series(pd.to_datetime(["2005-12-31 23:00", "2006-01-20 00:00", "2006-02-01 00:00", "2025-09-30 00:00", "2025-10-01 00:00"], utc=True))
    assert w.entry_mask(ts, "learn_old").tolist() == [True, False, False, False, False]
    assert w.entry_mask(ts, "test_old", allow_test_old=True).tolist() == [False, False, True, False, False]
    assert w.entry_mask(ts, "confirm").tolist() == [False, False, False, True, False]   # 2025-10-01 is holdout


def test_read_window_bars_cuts_confirm_at_the_holdout(tmp_path):
    _year_file(tmp_path, 2025)
    _year_file(tmp_path, 2026, end="2026-06-30")
    b = w.read_window_bars(tmp_path, "confirm", warmup_days=w.MAX_WARMUP_DAYS)
    assert b["ts_utc"].max() < w.HOLDOUT_FROM and len(b) > 200
    assert list(b.columns) == BAR_COLUMNS


def test_read_window_bars_keeps_the_span_and_the_seals(tmp_path):
    for y in range(2003, 2011):
        _year_file(tmp_path, y)
    lo = w.read_window_bars(tmp_path, "learn_old")
    assert lo["ts_utc"].min() >= U("2003-01-01") and lo["ts_utc"].max() < U("2006-01-01")
    with pytest.raises(w.TestOldSealed):
        w.read_window_bars(tmp_path, "test_old")
    t = w.read_window_bars(tmp_path, "test_old", allow_test_old=True)
    assert t["ts_utc"].min() == U("2006-02-01") and t["ts_utc"].max() < U("2010-01-01")
    for sealed, exc in (("holdout", w.HoldoutSealed), ("embargo", w.EmbargoSealed)):
        with pytest.raises(exc):
            w.read_window_bars(tmp_path, sealed, allow_test_old=True)


def test_warmup_reads_earlier_bars_but_entries_stay_in_window(tmp_path):
    for y in (2009, 2010):
        _year_file(tmp_path, y)
    b = w.read_window_bars(tmp_path, "learn", warmup_days=30)
    pre = b[b["ts_utc"] < U("2010-01-01")]
    assert len(pre) and pre["ts_utc"].min() >= U("2009-12-02")
    assert not w.entry_mask(pre["ts_utc"], "learn").any()
    with pytest.raises(ValueError):
        w.read_window_bars(tmp_path, "learn", warmup_days=w.MAX_WARMUP_DAYS + 1)


def test_available_years_is_as_on_disk(tmp_path):
    _year_file(tmp_path, 2004)
    _year_file(tmp_path, 2005)
    assert w.available_years(tmp_path, "learn_old") == (2004, 2005)
    with pytest.raises(FileNotFoundError):
        w.read_window_bars(tmp_path, "learn")


def test_test_old_opens_only_for_confirm_passed_ids():
    assert w.allow_test_old_for("H-80", {"H-80", "H-12"}) is True
    with pytest.raises(w.TestOldSealed):
        w.allow_test_old_for("H-99", {"H-80"})
    assert w.years("test_old", allow_test_old=w.allow_test_old_for("H-80", ["H-80"])) == (2006, 2007, 2008, 2009)


def test_error_rows_are_dropped_like_every_research_read(tmp_path):
    n = _year_file(tmp_path, 2011, flag_first="error:bid_gt_ask")
    b = w.read_window_bars(tmp_path, "learn")
    assert len(b) == n - 1


def test_the_label_embargo_is_one_day_or_the_longest_hold_whichever_is_longer():
    """Plan 2026-11-25 W1-B, exported for sr-v3: EMBARGO = max(1 d, max hold)."""
    assert w.label_embargo(pd.Timedelta(hours=4)) == pd.Timedelta(days=1)
    assert w.label_embargo(pd.Timedelta(days=10)) == pd.Timedelta(days=10)
    assert w.label_embargo(pd.Timedelta(0)) == pd.Timedelta(days=1)
    with pytest.raises(ValueError):
        w.label_embargo(pd.Timedelta(hours=-1))


# ------------------------------------------------------------------ read ledger: fail closed (code review on PR #478)
def test_a_complete_row_without_its_newline_still_counts(tmp_path: Path) -> None:
    """MEDIUM-1: a recorded read whose newline was lost is a real row: a second read of that window is refused, and
    the next append gives the row its newline (it is never moved to .torn)."""
    import json as _json

    from goldbot.research import windows as WN
    ledger = tmp_path / WN.READS_LEDGER
    WN.record_read_once(ledger, "model_zoo_fusion", "confirm", ref={"stage": "C"})
    ledger.write_text(ledger.read_text().rstrip("\n"))          # the newline is lost
    with pytest.raises(WN.AlreadyRead):
        WN.record_read_once(ledger, "model_zoo_fusion", "confirm", ref={"stage": "C"})
    WN.record_read_once(ledger, "model_zoo_fusion", "learn", ref={"stage": "L"})
    rows = [_json.loads(x) for x in ledger.read_text().splitlines()]
    assert [r["window"] for r in rows] == ["confirm", "learn"]
    assert not (tmp_path / (WN.READS_LEDGER + ".torn")).exists()


def test_a_short_write_records_nothing_and_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MEDIUM-1: a short os.write is cut back to the size before it and raises, so no partial row is left to be
    evicted later; the read is recorded only by a complete write, after which a second read is refused."""
    import os as _os

    from goldbot.research import windows as WN
    ledger = tmp_path / WN.READS_LEDGER
    WN.record_read_once(ledger, "model_zoo_fusion", "learn", ref={"stage": "L"})
    before = ledger.read_bytes()
    real = _os.write

    def short(fd: int, buf: bytes) -> int:
        return real(fd, buf[: len(buf) // 2])

    monkeypatch.setattr(_os, "write", short)
    with pytest.raises(OSError, match="short write"):
        WN.record_read_once(ledger, "model_zoo_fusion", "confirm", ref={"stage": "C"})
    monkeypatch.setattr(_os, "write", real)
    assert ledger.read_bytes() == before                         # nothing partial left behind
    WN.record_read_once(ledger, "model_zoo_fusion", "confirm", ref={"stage": "C"})
    with pytest.raises(WN.AlreadyRead):
        WN.record_read_once(ledger, "model_zoo_fusion", "confirm", ref={"stage": "C"})


def test_windows_imports_without_fcntl_and_refuses_to_write_unlocked(tmp_path: Path) -> None:
    """LOW-1: windows.py imports on a platform without fcntl (the native Windows VPS takes msvcrt instead); with no
    lock at all a ledger write raises rather than writing unlocked."""
    import subprocess
    import sys
    import textwrap

    root = Path(__file__).resolve().parents[1]
    code = textwrap.dedent(f"""
        import importlib.util, sys, types
        sys.modules["fcntl"] = None
        stub = types.ModuleType("goldbot.data.release")
        stub.BAR_FILE_PREFIX = "x"
        stub.read_bar_files = lambda *a, **k: None
        sys.modules["goldbot.data.release"] = stub
        spec = importlib.util.spec_from_file_location("w", r"{root / 'goldbot' / 'research' / 'windows.py'}")
        w = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(w)
        assert w.fcntl is None
        try:
            with w.locked_ledger(r"{tmp_path / 'l.jsonl'}"):
                pass
        except w.LedgerLockUnavailable:
            print("refused")
    """)
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=root, timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "refused"


# ---- closed families (finding BOXLEARN-CLOSED-IN-CODE) ----------------------------------------------------------------
BOX_LEARN = ("box_learn_v1/model", "box_learn_v1/rules", "box_learn_v2/model")
CLOSING_NOTE = "docs/research/close-2026-12-25-box-learn-v2.md"


def _booked_learn(led: Path, fam: str) -> None:
    """The rows of a learn read booked and scored before the closure."""
    row = {"family": fam, "window": "learn", "key": "k", "ref": {"read_key": "k"}, "round": 2}
    held = {"ref": {"nominee": {"a": 1}}}
    led.write_text("".join(json.dumps(row | extra) + "\n" for extra in (
        {"status": "started"}, {"status": w.SCORING}, {"status": w.VERDICT, **held})))


def test_the_closed_families_are_the_box_learn_ones_and_name_a_note_that_exists() -> None:
    assert set(w.CLOSED_FAMILIES) == set(BOX_LEARN) <= set(w.READ_ONCE_FAMILIES)
    assert all(CLOSING_NOTE in why for why in w.CLOSED_FAMILIES.values())
    assert (Path(__file__).parents[1] / CLOSING_NOTE).is_file()


@pytest.mark.parametrize("fam", BOX_LEARN)
def test_a_closed_family_starts_no_read_and_records_no_learn_pass_score_or_veto(tmp_path: Path, fam: str) -> None:
    led = tmp_path / w.READS_LEDGER
    _booked_learn(led, fam)
    before = led.read_bytes()
    new = tmp_path / "new.jsonl"
    calls: list[Callable[[], None]] = [
        lambda: w.record_learn_pass(led, fam, read_key="k", cells={"4h": "lightgbm"}, nominee={"a": 1}),
        lambda: w.record_learn_pass(led, fam, read_key="k", cells={"4h": "lightgbm"}),
        lambda: w.record_veto(led, fam, key="k", passed={"4h": True}),
        *(lambda n=n: w.record_scoring(led, fam, key="k", round_no=n, ref={}) for n in (2, 3)),
        *(lambda n=n: w.check_round(led, fam, n, "k3") for n in (3, 4)),
        *(lambda n=n: w.record_read_once(led, fam, "learn", ref={}, resume_key="k3", round_no=n)
          for n in (None, 2, 3, 4)),
        lambda: w.record_read_once(led, fam, "learn", ref={}, resume_key="k"),          # nor a resume
        *(lambda win=win: w.record_read_once(led, fam, win, ref={}, resume_key="t") for win in ("confirm", "test_old")),
        lambda: w.record_read_once(new, fam, "learn", ref={}, resume_key="k", round_no=2)]
    for call in calls:
        with pytest.raises(w.FamilyClosed, match=CLOSING_NOTE) as e:
            call()
        assert fam in str(e.value) and "new card and a new family" in str(e.value)
    assert led.read_bytes() == before and not new.exists()


@pytest.mark.parametrize("fam", BOX_LEARN)
def test_the_rows_a_closed_family_booked_stay_readable(tmp_path: Path, fam: str) -> None:
    led = tmp_path / w.READS_LEDGER
    _booked_learn(led, fam)
    assert len(w.read_ledger(led)) == 3 and w.reads_of(led, fam) == {w.Window.LEARN}
    assert w.nominee_of(led, fam) is None
    w.require_booked_read(led, fam, "k")                      # a re-score of the saved decisions of the booked read
