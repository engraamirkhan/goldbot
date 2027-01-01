"""CALENDAR-LAST-COPY-WINS: every version of a calendar event the feed served is kept with its receipt time, while
`calendar_events` (the tier-1 news blackout's table) keeps exactly one current row per event, as before."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pandas as pd
import pytest

from goldbot.config import load_settings
from goldbot.data import calendar_versions as cv
from goldbot.data.econ_calendar import COLUMNS, parse_ff_week
from goldbot.data.store import Store, StoreLockTimeout, asof_join
from goldbot.ops.jobs import JobContext, calendar_archive
from goldbot.research.model_registry import ModelRegistry
from goldbot.research.population import Population
from goldbot.research.registry import TrialRegistry

ROOT = Path(__file__).resolve().parents[1]
TIER1 = ["CPI", "NFP", "FOMC", "PCE"]
DAY = pd.Timedelta(days=1)
MON = pd.Timestamp("2026-10-12 06:10", tz="UTC")
CPI = pd.Timestamp("2026-10-14 12:30", tz="UTC")


def _feed(cpi_forecast: str = "0.2%", title: str = "CPI m/m") -> list[dict[str, str]]:
    return [{"title": title, "country": "USD", "date": "2026-10-14T08:30:00-04:00", "impact": "High",
             "forecast": cpi_forecast, "previous": "0.3%"},
            {"title": "Trade Balance", "country": "AUD", "date": "2026-10-15T00:30:00+00:00", "impact": "Low",
             "forecast": "", "previous": "1.0B"}]


def _ctx(root: Path, feed: Any, at: pd.Timestamp) -> JobContext:
    return JobContext(settings=load_settings(), store=Store(root / "data", lock_timeout_s=0.2), state_dir=root,
                      models=ModelRegistry(root / "m"), trials=TrialRegistry(root / "t.jsonl"), accounts=[],
                      population=Population(root / "p.json"), fetch_calendar=lambda: json.dumps(feed), clock=lambda: at)


def _run(root: Path, feed: Any, slot: pd.Timestamp, at: pd.Timestamp | None = None) -> dict[str, Any]:
    return calendar_archive(_ctx(root, feed, at if at is not None else slot + pd.Timedelta(seconds=9)), slot)


def _versions(root: Path, title: str = "CPI m/m") -> list[tuple[str, pd.Timestamp]]:
    v = Store(root / "data").read(cv.TABLE)
    v = v[v["title"] == title].sort_values("available_utc")
    return list(zip(v["forecast"], v["available_utc"]))


# ------------------------------------------------------------------------------------------------ the daily job
def test_a_copy_fetched_after_the_release_does_not_lose_the_forecast_held_before_it(tmp_path):
    _run(tmp_path, _feed("0.2%"), MON)
    _run(tmp_path, _feed("0.4%"), MON + 3 * DAY)                     # Thursday: after Wednesday's release
    now = Store(tmp_path / "data").read("calendar_events")
    assert sorted(now["title"]) == ["CPI m/m", "Trade Balance"]      # readers: one current row per event
    assert now.set_index("title").loc["CPI m/m", "forecast"] == "0.4%"
    nine = pd.Timedelta(seconds=9)
    assert _versions(tmp_path) == [("0.2%", MON + nine), ("0.4%", MON + 3 * DAY + nine)]
    held = cv.held_before_release(Store(tmp_path / "data")).set_index("title")
    assert held.loc["CPI m/m", "forecast"] == "0.2%"


def test_calendar_events_is_the_same_with_and_without_the_versions_record(tmp_path, monkeypatch):
    for d, f in enumerate(["0.2%", "0.2%", "0.3%"]):
        _run(tmp_path / "a", _feed(f), MON + d * DAY)
    monkeypatch.setattr(cv, "record", lambda *a, **k: 0)
    for d, f in enumerate(["0.2%", "0.2%", "0.3%"]):
        _run(tmp_path / "b", _feed(f), MON + d * DAY)
    a, b = (Store(tmp_path / x / "data").read("calendar_events") for x in "ab")
    pd.testing.assert_frame_equal(a, b)
    assert set(COLUMNS) <= set(a.columns) and "available_utc" not in a.columns


def test_unchanged_refetches_add_nothing_and_a_value_that_comes_back_is_a_new_version(tmp_path):
    for d in range(6):
        out = _run(tmp_path, _feed("0.2%"), MON + d * DAY)
        assert out["versions"] == (2 if d == 0 else 0)
    _run(tmp_path, _feed("0.3%"), MON + 6 * DAY)
    _run(tmp_path, _feed("0.2%"), MON + 7 * DAY)
    assert [f for f, _ in _versions(tmp_path)] == ["0.2%", "0.3%", "0.2%"]
    assert len(list((tmp_path / "data" / cv.TABLE).rglob("*.parquet"))) == 1


def test_a_late_run_is_stamped_with_the_time_it_ran_not_its_slot(tmp_path):
    late = MON + pd.Timedelta(hours=5)
    _run(tmp_path, _feed(), MON, at=late)
    assert _versions(tmp_path) == [("0.2%", late)]
    v = Store(tmp_path / "data").read(cv.TABLE)
    assert (v["received_utc"] == MON).all()                          # the stamp calendar_events carried, kept as is


@pytest.mark.parametrize("exc", [OSError("disk full"), StoreLockTimeout("held"), ValueError("bad part")])
def test_a_failed_versions_write_never_stops_the_current_rows_and_is_reported(tmp_path, monkeypatch, caplog, exc):
    from goldbot.ops.checks.loop import _inner_errors

    def boom(*a: Any, **k: Any) -> int:
        assert len(Store(tmp_path / "data").read("calendar_events")) == 2      # the current rows are already stored
        raise exc
    monkeypatch.setattr(cv, "record", boom)
    out = _run(tmp_path, _feed(), MON)
    assert out["events"] == 2 and "versions" not in out
    assert "calendar versions not recorded" in _inner_errors(out)[0]           # health's jobs line reads this
    assert "calendar versions not recorded" in caplog.text


def test_a_held_versions_lock_is_given_up_on_not_waited_for(tmp_path):
    _run(tmp_path, _feed(), MON)
    pdir = next((tmp_path / "data" / cv.TABLE).rglob(".lock")).parent
    with Store._partition_lock(pdir):
        out = _run(tmp_path, _feed("0.9%"), MON + DAY)
    assert "StoreLockTimeout" in out["error"]
    now = Store(tmp_path / "data").read("calendar_events").set_index("title")
    assert now.loc["CPI m/m", "forecast"] == "0.9%"


def test_append_gives_up_on_a_held_partition_only_when_asked(tmp_path):
    s = Store(tmp_path)
    rows = pd.DataFrame({"ts_utc": [CPI], "event_id": ["x"]})
    s.append("calendar_events", rows, source="ff")
    with Store._partition_lock(next(tmp_path.rglob(".lock")).parent), pytest.raises(StoreLockTimeout):
        s.append("calendar_events", rows, source="ff", lock_timeout_s=0.05)


# ------------------------------------------------------------------------------------------------ reading as of
def _seed(root: Path, rows: list[tuple[str, pd.Timestamp]]) -> Store:
    s = Store(root / "data")
    for f, at in rows:
        cv.record(s, parse_ff_week(_feed(f), at, TIER1).assign(available_utc=at))
    return s


def test_held_at_reads_only_what_had_been_received(tmp_path):
    s = _seed(tmp_path, [("0.2%", MON), ("0.3%", MON + DAY), ("9.9%", CPI + DAY)])     # the last is a future copy

    def cpi(at: pd.Timestamp) -> list[str]:
        h = cv.held_at(s, at)
        return list(h.loc[h["title"] == "CPI m/m", "forecast"])
    assert cpi(MON - pd.Timedelta(seconds=1)) == []
    assert cpi(MON) == ["0.2%"]
    assert cpi(CPI) == ["0.3%"]
    assert cpi(CPI + 2 * DAY) == ["9.9%"]
    assert cv.held_at(s, CPI, start=CPI + pd.Timedelta(hours=1))["title"].tolist() == ["Trade Balance"]


def test_held_before_release_is_strict_and_leaves_out_an_event_first_seen_after_it(tmp_path):
    s = _seed(tmp_path, [("0.2%", MON), ("0.5%", CPI)])              # received at the release instant: not before it
    got = cv.held_before_release(s).set_index("title")["forecast"]
    assert got["CPI m/m"] == "0.2%"
    assert "CPI m/m" not in set(cv.held_before_release(s, lead=3 * DAY)["title"])
    late = _seed(tmp_path / "late", [("0.4%", CPI + pd.Timedelta(minutes=1))])
    assert "CPI m/m" not in set(cv.held_before_release(late)["title"])


def test_the_record_joins_on_its_receipt_time(tmp_path):
    s = _seed(tmp_path, [("0.2%", MON), ("9.9%", CPI + DAY)])
    v = s.read(cv.TABLE)
    bars = pd.DataFrame({"ts_utc": [MON - DAY, CPI, CPI + 2 * DAY]})
    out = asof_join(bars, v[v["title"] == "CPI m/m"][["available_utc", "forecast"]])
    assert out["forecast"].tolist()[1:] == ["0.2%", "9.9%"] and pd.isna(out["forecast"].iloc[0])


def test_empty_store_reads_empty(tmp_path):
    s = Store(tmp_path)
    assert cv.held_at(s, CPI).empty and cv.held_before_release(s).empty
    assert list(cv.held_at(s, CPI).columns) == cv.COLUMNS


# ------------------------------------------------------------------------------------------------ filling in later
def test_earlier_copies_found_later_slot_in_without_changing_what_was_held_after_them(tmp_path):
    s = _seed(tmp_path, [("0.2%", MON + 4 * DAY)])                   # live record starts late
    old = pd.concat([parse_ff_week(_feed(f), at, TIER1).assign(available_utc=at)
                     for f, at in (("0.2%", MON), ("0.3%", MON + DAY), ("0.3%", MON + 2 * DAY))])
    assert cv.record(s, old) == 3                                    # CPI twice, Trade Balance once
    assert cv.record(s, old) == 0                                    # again: nothing
    assert [f for f, _ in _versions(tmp_path)] == ["0.2%", "0.3%", "0.2%"]


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("recover_cv", ROOT / "scripts" / "recover_calendar_versions.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeRestic:
    """`snapshots` and `restore --include` over folders; anything else is a test failure."""

    def __init__(self, repo: Path, stage: str):
        self.repo, self.stage, self.calls = repo, stage, []          # type: ignore[var-annotated]
        self.broken: set[str] = set()

    def __call__(self, argv: list[str], **kw: Any) -> "subprocess.CompletedProcess[str]":
        assert argv[1] == "--no-lock" and argv[2] in {"snapshots", "restore"}, argv
        self.calls.append(argv)
        ids = sorted(p.name for p in self.repo.iterdir())
        if argv[2] == "snapshots":
            assert argv[argv.index("--host") + 1] == "brain" and argv[argv.index("--tag") + 1] == "goldbot"
            out = [{"id": i, "short_id": i[:8], "time": f"{i[1:]}T22:15:00Z", "paths": [self.stage]} for i in ids]
            return subprocess.CompletedProcess(argv, 0, json.dumps(out), "")
        sid, target = argv[3], Path(argv[argv.index("--target") + 1])
        if sid in self.broken:
            return subprocess.CompletedProcess(argv, 1, "", "pack SECRET damaged")
        assert argv[argv.index("--include") + 1] == f"{self.stage}/data/calendar_events"
        src = self.repo / sid / "calendar_events"
        if src.is_dir():
            shutil.copytree(src, target / self.stage.lstrip("/") / "data" / "calendar_events")    # keeps mtimes
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture
def brain(tmp_path):
    """Five nights of the old behaviour: last copy wins in the table, one snapshot of it a night."""
    repo, live = tmp_path / "repo", Store(tmp_path / "data")
    (repo / "s2026-10-11").mkdir(parents=True)                       # a snapshot from before the calendar was archived
    for d, f in enumerate(["0.2%", "0.3%", "0.3%", "0.4%", "0.4%"]):
        slot = MON + d * DAY
        live.append("calendar_events", parse_ff_week(_feed(f), slot, TIER1), source="forexfactory")
        wrote = (slot + pd.Timedelta(seconds=20)).timestamp()
        for p in live.root.rglob("*.parquet"):
            os.utime(p, (wrote, wrote))
        shutil.copytree(live.root / "calendar_events", repo / f"s{slot:%Y-%m-%d}" / "calendar_events")
    mod = _load_script()
    fake = FakeRestic(repo, "/var/work/snapshot")
    secrets = {"restic-repository": "r", "restic-password": "SECRET", "restic-s3-access-key": "AK",
               "restic-s3-secret-key": "SK"}

    def run(*args: str) -> int:
        return mod.main([*args], get_secret=secrets.get, runner=fake, data_root=tmp_path / "data",
                        work_dir=tmp_path / "work", host="brain")
    return tmp_path, fake, run


def _tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_recovery_is_a_dry_run_by_default(brain, capsys):
    root, fake, run = brain
    before = _tree(root / "data")
    assert run() == 0
    assert _tree(root / "data") == before
    out = capsys.readouterr().out
    assert "0 rows dated differently per row than per slot" in out
    assert "6 snapshots" in out and "4 versions to add" in out and "nothing written" in out
    assert not any((root / "work").iterdir())                        # scratch removed


def test_recovery_builds_the_versions_once_and_never_touches_the_current_table(brain, capsys):
    root, fake, run = brain
    current, repo = _tree(root / "data" / "calendar_events"), _tree(fake.repo)
    assert run("--apply") == 0
    sec = pd.Timedelta(seconds=20)                                   # the file's write time, not the 06:10 slot
    assert _versions(root) == [("0.2%", MON + sec), ("0.3%", MON + DAY + sec), ("0.4%", MON + 3 * DAY + sec)]
    held = cv.held_before_release(Store(root / "data")).set_index("title")["forecast"]
    assert held["CPI m/m"] == "0.3%"                                 # what the table had lost
    assert _tree(root / "data" / "calendar_events") == current and _tree(fake.repo) == repo
    first = _tree(root / "data")
    assert run("--apply") == 0 and _tree(root / "data") == first     # again: nothing
    assert "0 versions to add" in capsys.readouterr().out


def test_recovery_with_an_unreadable_snapshot_keeps_the_rest_fails_and_heals_on_the_next_run(brain, capsys):
    root, fake, run = brain
    fake.broken = {"s2026-10-13"}
    assert run("--apply") == 1
    out = capsys.readouterr().out
    assert "s2026-10" in out and "SECRET" not in out and "run it again" in out
    fake.broken = set()
    assert run("--apply") == 0
    held = cv.held_at(Store(root / "data"), MON + DAY + pd.Timedelta(minutes=1)).set_index("title")["forecast"]
    assert held["CPI m/m"] == "0.3%"


def test_a_copy_collapsed_by_the_live_record_still_ends_an_earlier_one_it_missed(brain):
    """The live record saw A, failed on B, saw A again (collapsed). Recovery adds B and the A after it."""
    root, fake, run = brain
    s = Store(root / "data")
    t = MON - pd.Timedelta(days=1)
    cv.record(s, parse_ff_week(_feed("0.4%"), t, TIER1).assign(available_utc=t))
    assert run("--apply") == 0
    assert [f for f, _ in _versions(root)] == ["0.4%", "0.2%", "0.3%", "0.4%"]


def test_recovery_refuses_to_write_as_another_user(brain, monkeypatch, capsys):
    root, fake, run = brain
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(root).st_uid + 1)
    assert run("--apply") == 1
    assert not (root / "data" / cv.TABLE).exists() and "service user" in capsys.readouterr().out


def test_a_receipt_time_is_never_earlier_than_the_proof(tmp_path):
    """A stamp seen only under a later write of its month is dated by that write; seen on its own day, by that day's."""
    root = tmp_path / "calendar_events"
    pdir = root / "source=forexfactory" / "symbol=XAUUSD" / "year=2026" / "month=10"
    pdir.mkdir(parents=True)
    a, b = parse_ff_week(_feed("0.2%"), MON, TIER1), parse_ff_week(_feed(title="CPI y/y"), MON + DAY, TIER1)
    part = pdir / "part-1.parquet"
    pd.concat([a[a["country"] == "USD"], b]).to_parquet(part, index=False)
    wrote = MON + DAY + pd.Timedelta(seconds=20)
    os.utime(part, (wrote.timestamp(), wrote.timestamp()))
    got = cv.date_copies([cv.copies_in(root)])
    assert (got["available_utc"] == wrote).all() and set(got["received_utc"]) == {MON, MON + DAY}


def _part(root: Path, name: str, df: pd.DataFrame, wrote: pd.Timestamp) -> Path:
    """A `calendar_events` folder holding `df` in one file written at `wrote`."""
    pdir = root / name / "source=forexfactory" / "symbol=XAUUSD" / "year=2026" / "month=10"
    pdir.mkdir(parents=True)
    df.to_parquet(pdir / "part-1.parquet", index=False)
    os.utime(pdir / "part-1.parquet", (wrote.timestamp(), wrote.timestamp()))
    return root / name


def test_a_forced_rerun_under_the_old_slot_is_dated_by_its_own_file(tmp_path):
    """Monday's slot run again on Wednesday, an hour after the release, with a backup in between: both copies carry
    Monday's stamp, and the later one must not take the earlier one's time."""
    before, after = MON + pd.Timedelta(seconds=20), CPI + pd.Timedelta(hours=1)
    found = [cv.copies_in(_part(tmp_path, "mon", parse_ff_week(_feed("0.2%"), MON, TIER1), before)),
             cv.copies_in(_part(tmp_path, "wed", parse_ff_week(_feed("9.9%"), MON, TIER1), after))]
    got = cv.date_copies(found)
    assert dict(zip(got["forecast"], got["available_utc"]))["9.9%"] == after
    s = Store(tmp_path / "data")
    cv.record(s, got)
    assert cv.held_before_release(s).set_index("title")["forecast"]["CPI m/m"] == "0.2%"
    assert cv.rerun_rows(found) == 1                                 # the CPI row; the unchanged one is not a re-run's
    assert cv.rerun_rows(found[:1]) == 0


def test_a_missing_value_is_part_of_the_row_not_a_reason_to_lose_it(tmp_path):
    df = parse_ff_week(_feed("0.2%"), MON, TIER1)
    df.loc[0, "forecast"] = None
    got = cv.date_copies([cv.copies_in(_part(tmp_path, "a", df, MON + DAY))])
    assert len(got) == 2 and (got["available_utc"] == MON + DAY).all()


def test_recovery_adds_nothing_the_live_job_already_recorded(tmp_path):
    """The live job stores the current rows, then stamps the version: the file is a little older than the stamp."""
    found = []
    for d, f in enumerate(["0.2%", "0.3%", "0.2%"]):                 # A, B, A: three versions
        slot = MON + d * DAY
        _run(tmp_path, _feed(f), slot, at=slot + pd.Timedelta(seconds=9))
        for p in (tmp_path / "data" / "calendar_events").rglob("*.parquet"):
            t = (slot + pd.Timedelta(seconds=8.99)).timestamp()
            os.utime(p, (t, t))
        found.append(cv.copies_in(tmp_path / "data" / "calendar_events"))
    s = Store(tmp_path / "data")
    assert [f for f, _ in _versions(tmp_path)] == ["0.2%", "0.3%", "0.2%"]
    assert cv.pending(s, cv.date_copies(found)).empty
    fresh = Store(tmp_path / "fresh" / "data")
    assert cv.record(fresh, cv.date_copies(found)) == 4              # from the backups alone: the same three, and one
    assert [f for f, _ in _versions(tmp_path / "fresh")] == ["0.2%", "0.3%", "0.2%"]


def test_a_value_that_comes_back_within_one_slot_is_still_recorded_live(tmp_path):
    for h, f in enumerate(["0.2%", "0.3%", "0.2%"]):                 # the same slot, forced again twice
        _run(tmp_path, _feed(f), MON, at=MON + pd.Timedelta(hours=h + 1))
    assert [f for f, _ in _versions(tmp_path)] == ["0.2%", "0.3%", "0.2%"]


def test_a_failed_write_and_a_rerun_after_the_release_do_not_hide_the_earlier_receipt(tmp_path, monkeypatch):
    """Monday's versions write failed; the slot is forced again after the release, unchanged. The backup proves Monday."""
    with monkeypatch.context() as m:
        m.setattr(cv, "record", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
        assert "error" in _run(tmp_path, _feed("0.2%"), MON)
    wrote = MON + pd.Timedelta(seconds=8)
    found = [cv.copies_in(_part(tmp_path, "mon", parse_ff_week(_feed("0.2%"), MON, TIER1), wrote))]
    _run(tmp_path, _feed("0.2%"), MON, at=CPI + pd.Timedelta(hours=1))
    s = Store(tmp_path / "data")
    assert "CPI m/m" not in set(cv.held_before_release(s)["title"])
    cv.record(s, cv.date_copies(found))
    got = cv.held_before_release(s).set_index("title")
    assert got.loc["CPI m/m", "forecast"] == "0.2%" and got.loc["CPI m/m", "available_utc"] == wrote
    assert cv.pending(s, cv.date_copies(found)).empty


def test_a_value_that_comes_back_within_one_slot_is_recovered_from_the_backups_alone(tmp_path):
    found = [cv.copies_in(_part(tmp_path, f"b{h}", parse_ff_week(_feed(f), MON, TIER1), MON + pd.Timedelta(hours=h)))
             for h, f in enumerate(["0.2%", "0.3%", "0.2%"], 1)]
    s = Store(tmp_path / "data")
    cv.record(s, cv.date_copies(found))
    assert _versions(tmp_path) == [(f, MON + pd.Timedelta(hours=h)) for h, f in enumerate(["0.2%", "0.3%", "0.2%"], 1)]
    assert cv.pending(s, cv.date_copies(found)).empty


def test_the_live_jobs_own_reruns_within_one_slot_are_not_doubled(tmp_path):
    """Two known rows of one stamp and content: a file is matched to the one stamped just after it, not the newest."""
    found = []
    for h, f in enumerate(["0.2%", "0.3%", "0.2%"], 1):
        at = MON + pd.Timedelta(hours=h)
        _run(tmp_path, _feed(f), MON, at=at)
        found.append(cv.copies_in(_part(tmp_path, f"b{h}", parse_ff_week(_feed(f), MON, TIER1),
                                        at - pd.Timedelta(milliseconds=10))))
    assert cv.pending(Store(tmp_path / "data"), cv.date_copies(found)).empty
