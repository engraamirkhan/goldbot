"""box-learn-v1 Stage B runner (scripts/research/box_learn_stage_b.py): what has to hold before the single resume of
the learn read (quant ruling 2026-12-17; card errata rev 5e, items 34-39). Synthetic data only; no model is fitted."""
from __future__ import annotations

import argparse
import importlib.util
import json
import pickle
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.data.resample import ticks_to_1m
from goldbot.data.synthetic import synthetic_ticks
from goldbot.data.timeutil import epoch_ns, utc_index
from goldbot.features import key_levels as kl
from goldbot.features import smc_replica as smc
from goldbot.research import box_learn_candidates as BC
from goldbot.research import box_learn_features as BF
from goldbot.research import box_learn_model as BM
from goldbot.research import windows as WN

ROOT = Path(__file__).resolve().parents[1]
TF = "1h"
MASKED = BF.GROUPS["D"]


@pytest.fixture(scope="module")
def S() -> ModuleType:
    spec = importlib.util.spec_from_file_location("box_learn_stage_b",
                                                  ROOT / "scripts" / "research" / "box_learn_stage_b.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------------------------------ the per-event prefix leg
@pytest.fixture(scope="module")
def minutes() -> pd.DataFrame:
    return ticks_to_1m(synthetic_ticks("2012-01-09", "2012-03-10", ticks_per_minute=1, seed=5))


@pytest.fixture(scope="module")
def calendar() -> pd.DataFrame:
    t = pd.Timestamp("2012-02-01 13:30", tz="UTC")
    return pd.DataFrame({"event_id": ["nfp:a"], "tier": [1], "status": ["scheduled"], "event_utc": [t],
                         "available_utc": [t - pd.Timedelta(days=7)]})


@pytest.fixture(scope="module")
def stored(minutes: pd.DataFrame, calendar: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The last 3 candidates of the synthetic minutes and their feature rows, as Stage A stored them."""
    c = BC.build_candidates(minutes, TF).tail(3).reset_index(drop=True)
    assert len(c) == 3
    f = BF.build_features(c[["decision_utc", "side", "tf", "level"]], minutes, calendar=calendar)
    return c, pd.concat([c[["event_id", "tf", "decision_utc", "side"]], f], axis=1)


@pytest.fixture
def stage_a(S: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minutes: pd.DataFrame,
            calendar: pd.DataFrame, stored: tuple[pd.DataFrame, pd.DataFrame]) -> Path:
    """A Stage A directory of one window (learn) and one T, served from the synthetic minutes."""
    d = tmp_path / "stage-a" / "learn"
    d.mkdir(parents=True)
    stored[0].to_parquet(d / f"candidates_{TF}.parquet")
    stored[1].to_parquet(d / f"features_{TF}.parquet")
    monkeypatch.setattr(S, "WINDOWS", ("learn",))
    monkeypatch.setattr(S, "read_bar_files", lambda *a: minutes)
    monkeypatch.setattr(S, "read_us_calendar_files", lambda p: calendar)
    monkeypatch.setattr(S, "PREFIX_WORKERS", 1)
    monkeypatch.setattr(BM, "C5_RESULT", tmp_path / "c5.json")
    (tmp_path / "c5.json").write_text(json.dumps({"masked_D_columns": list(MASKED)}))
    return d.parent


def _tamper(stage_a: Path, kind: str, col: str, row: int) -> None:
    p = stage_a / "learn" / f"{kind}_{TF}.parquet"
    f = pd.read_parquet(p)
    v = f[col].iloc[row]
    vals = list(f[col])
    if isinstance(v, np.ndarray):
        assert len(v), "the fixture must carry zones"
        vals[row] = np.concatenate([[v[0] + 1], v[1:]])
    else:
        vals[row] = np.nextafter(v, np.inf) if np.isfinite(v) else 1.0
    f[col] = vals
    f.to_parquet(p)


def test_the_prefix_leg_rebuilds_every_decision_column_and_every_unmasked_pool_column(S, stage_a):
    p = S.prefix_leg(stage_a, [TF], 3, 1, Path("."))
    assert p["ok"], p
    cell = p[f"learn/{TF}"]
    assert (cell["events"], cell["level_columns"], cell["feature_columns"]) == (3, len(BC.DECISION_COLS) - 1, 60)
    assert S._SHARED == ()


@pytest.mark.parametrize(("kind", "col"), [("candidates", "kz_tfs"), ("candidates", "kz_touches"),
                                           ("candidates", "kz_strength"), ("candidates", "mfi"),
                                           ("features", "mfi_k1"), ("features", "room_htf_box_atr"),
                                           ("features", "kz_break_crossed80")])
def test_one_stored_value_off_by_one_step_fails_the_prefix_leg_and_names_column_and_event(S, stage_a, stored, kind,
                                                                                          col):
    _tamper(stage_a, kind, col, 2)
    cell = S.prefix_leg(stage_a, [TF], 3, 1, Path("."))[f"learn/{TF}"]
    assert not cell["ok"]
    assert cell["columns_failed"] == [col if kind == "candidates" else f"feature:{col}"]
    assert cell["events_failed"] == [stored[0]["event_id"].iloc[2]]


def test_a_c5_masked_column_is_not_compared(S, stage_a):
    _tamper(stage_a, "features", MASKED[0], 2)
    assert S.prefix_leg(stage_a, [TF], 3, 1, Path("."))["ok"]


def test_the_forked_rebuild_gives_the_same_result_and_leaves_no_shared_minutes_behind(S, stage_a, monkeypatch):
    one = S.prefix_leg(stage_a, [TF], 3, 1, Path("."))
    monkeypatch.setattr(S, "PREFIX_WORKERS", 2)
    two = S.prefix_leg(stage_a, [TF], 3, 1, Path("."))
    for p in (one, two):
        p[f"learn/{TF}"].pop("seconds")
    assert one == two and two["ok"]
    assert S._SHARED == ()


def test_the_memo_changes_no_rebuilt_value_and_is_gone_afterwards(S, minutes, calendar, stored):
    c = stored[0].set_index("event_id")
    before = (smc._channels_now, smc._channel_run, kl._inputs)
    S._SHARED = (c, TF, epoch_ns(utc_index(minutes["visible_at"])), minutes, calendar, list(BF.POOL))
    try:
        with S._memo():
            memo = pd.concat([S._rebuild_one(i) for i in c.index])
        assert (smc._channels_now, smc._channel_run, kl._inputs) == before
        plain = pd.concat([S._rebuild_one(i) for i in c.index])
    finally:
        S._SHARED = ()
    pd.testing.assert_frame_equal(memo, plain, check_exact=True)


def test_a_missing_decision_column_is_refused_not_skipped(S, stage_a):
    p = stage_a / "learn" / f"candidates_{TF}.parquet"
    pd.read_parquet(p).drop(columns="kz_tfs").to_parquet(p)
    with pytest.raises(SystemExit, match="kz_tfs"):
        S.prefix_leg(stage_a, [TF], 3, 1, Path("."))


def test_a_prefix_result_is_complete_only_with_every_cell_column_and_event(S):
    cell = {"ok": True, "events": 250, "level_columns": len(BC.DECISION_COLS) - 1, "feature_columns": 60}
    good = {"ok": True, **{f"{w}/{tf}": dict(cell) for w in S.WINDOWS for tf in ("15m", "1h")}}
    assert S.prefix_complete(good, ["15m", "1h"], 500, MASKED)
    assert not S.prefix_complete(good, ["15m", "1h", "4h"], 500, MASKED)                  # a T never checked
    assert not S.prefix_complete(good, ["15m", "1h"], 501, MASKED)                        # an event short
    for k, v in (("feature_columns", 0), ("level_columns", 18), ("ok", False)):
        assert not S.prefix_complete({**good, "learn/1h": {**cell, k: v}}, ["15m", "1h"], 500, MASKED), k


# --------------------------------------------------------------------------------------------------- the legs mode
def _legs_args(tmp_path: Path, stage_a: Path, n: int = 3) -> argparse.Namespace:
    return argparse.Namespace(stage_a=stage_a, out=tmp_path / "out", bars_dir=Path("."), prefix_n=n, prefix_workers=1)


@pytest.fixture
def two_tfs(S, stage_a: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The same stored rows under two T names: two cells."""
    d = stage_a / "learn"
    for k in ("candidates", "features"):
        (d / f"{k}_15m.parquet").write_bytes((d / f"{k}_{TF}.parquet").read_bytes())
    monkeypatch.setattr(BM, "PRIMARY_TFS", ("15m", TF))
    monkeypatch.setattr(S, "clean_commit", lambda: "c" * 40)
    return stage_a


def _fake_rebuild(S, monkeypatch: pytest.MonkeyPatch, stage_a: Path, die_after: int = 99, wrong: int = -1
                  ) -> list[str]:
    """`_rebuild` that returns the stored rows themselves (the `wrong`th one spoilt) and dies after `die_after`."""
    seen: list[str] = []

    def rebuild(c: pd.DataFrame, w: str, tf: str, bars_dir: Path, calendar: pd.DataFrame, pool: list[str],
                workers: int) -> Any:
        f = pd.read_parquet(stage_a / w / f"features_{tf}.parquet").set_index("event_id")
        for i in c.index:
            if len(seen) == die_after:
                raise KeyboardInterrupt
            seen.append(f"{tf}/{i}")
            row = pd.concat([c.loc[[i], list(S.LEVEL_COLS)], f.loc[[i], pool].add_prefix("feature:")], axis=1)
            yield i, row.assign(level=-1.0) if len(seen) - 1 == wrong else row
    monkeypatch.setattr(S, "_rebuild", rebuild)
    return seen


def test_a_killed_legs_run_resumes_where_it_stopped_under_the_same_commit(S, two_tfs, tmp_path, monkeypatch):
    first = _fake_rebuild(S, monkeypatch, two_tfs, die_after=4)               # the 15m cell and one event of the next
    with pytest.raises(KeyboardInterrupt):
        S.legs(_legs_args(tmp_path, two_tfs))
    then = _fake_rebuild(S, monkeypatch, two_tfs)
    assert S.legs(_legs_args(tmp_path, two_tfs)) == 0
    assert (len(first), len(then)) == (4, 2) and not set(first) & set(then)


@pytest.mark.parametrize("change", ["commit", "n", "inputs"])
def test_a_saved_event_is_not_reused_under_another_commit_size_or_input(S, two_tfs, tmp_path, monkeypatch, change):
    _fake_rebuild(S, monkeypatch, two_tfs)
    assert S.legs(_legs_args(tmp_path, two_tfs)) == 0
    n = 3
    if change == "commit":
        monkeypatch.setattr(S, "clean_commit", lambda: "d" * 40)
    elif change == "n":
        n = 4
    else:
        _tamper(two_tfs, "features", "mfi_k1", 2)
    seen = _fake_rebuild(S, monkeypatch, two_tfs)
    S.legs(_legs_args(tmp_path, two_tfs, n))
    assert len(seen) == 6


def test_a_mismatched_event_fails_the_legs_and_is_checked_again(S, two_tfs, tmp_path, monkeypatch):
    first = _fake_rebuild(S, monkeypatch, two_tfs, wrong=1)
    assert S.legs(_legs_args(tmp_path, two_tfs)) == 1
    assert len(first) == 6, "the leg goes on after a mismatch, to name every one"
    seen = _fake_rebuild(S, monkeypatch, two_tfs)
    assert S.legs(_legs_args(tmp_path, two_tfs)) == 0
    assert seen == [first[1]]


def test_a_dirty_tree_is_refused_and_a_clean_one_gives_its_commit(S, tmp_path, monkeypatch):
    def git(*a: str) -> str:
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                              check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    (tmp_path / "a.py").write_text("x = 1\n")
    git("add", "a.py")
    git("commit", "-qm", "t")
    monkeypatch.setattr(S, "ROOT", tmp_path)
    assert S.clean_commit() == git("rev-parse", "HEAD")
    (tmp_path / "b.py").write_text("y = 1\n")                        # an untracked module can be imported too
    with pytest.raises(SystemExit, match="dirty"):
        S.clean_commit()


# ----------------------------------------------------------------------------------------------------- the read mode
class World:
    """`read` with its heavy parts stubbed: what it refuses, books, writes and survives."""

    def __init__(self, S: ModuleType, tmp: Path, mp: pytest.MonkeyPatch) -> None:
        self.S, self.out, self.ledger = S, tmp / "out", tmp / "ledger.jsonl"
        self.stage_a = tmp / "stage-a"
        self.calls: list[str] = []
        self.winners: dict[str, str | None] = {"4h": "nn", "1h": None}
        for w in S.WINDOWS:
            (self.stage_a / w).mkdir(parents=True)
            for k in ("entries", "labels", "rows_1m", *(f"{a}_{t}" for a in ("candidates", "features")
                                                        for t in BM.PRIMARY_TFS)):
                (self.stage_a / w / f"{k}.parquet").write_text(f"{w}{k}")
            (self.stage_a / w / "manifest.json").write_text("{}")
        self.registry = tmp / "registry.jsonl"
        self.registry.write_text("")
        c5 = tmp / "c5.json"
        c5.write_text("{}")
        ev = pd.DataFrame({"event_id": ["a", "b"], "tf": ["4h", "1h"]})
        inp = SimpleNamespace(events=ev, excluded=MASKED)
        cell = {"ok": True, "events": 250, "level_columns": len(BC.DECISION_COLS) - 1, "feature_columns": 60}
        self.prefix: dict[str, Any] = {"ok": True, **{f"{w}/{tf}": cell for w in S.WINDOWS for tf in BM.PRIMARY_TFS}}
        mp.setattr(BM, "C5_RESULT", c5)
        mp.setattr(BM, "require_k_booked", lambda *a, **k: [])
        mp.setattr("goldbot.research.registry.n_trials_effective", lambda rows: 10)
        mp.setattr(S, "clean_commit", lambda: "c" * 40)
        mp.setattr(S, "load", lambda *a, **k: (inp, object(), {"read_hash": "h"}))
        mp.setattr(S, "fill_leg", lambda *a, **k: {"ok": True})
        mp.setattr(S, "prefix_leg", self._prefix)
        mp.setattr(S, "upstream", lambda: {"ok": True})
        mp.setattr(S, "final_minutes", lambda *a, **k: {"4h": {"n": 1}})
        mp.setattr(BM, "read_key", lambda i, m, *, family, window, label_hash: f"key-{family}")
        mp.setattr(BM, "history_read", self._history)
        mp.setattr(BM, "rules_read", self._rules)
        mp.setattr(BM, "discover_rules", self._rules)
        mp.setattr(BM, "interaction_report", lambda *a, **k: {"shap_main": {"side": 1.0}})

    def _prefix(self, *a: Any, **k: Any) -> dict[str, Any]:
        self.calls.append("prefix")
        assert k.get("passed") is None and k.get("save") is None, "the read trusts no saved cell"
        return self.prefix

    def _history(self, *a: Any, data_legs: Any, **k: Any) -> Any:
        self.calls.append("history")
        self.data_legs = data_legs
        hr = SimpleNamespace(model_dump_json=lambda indent: '{"read": 1}', winners=self.winners,
                             seed_gate=SimpleNamespace(passed={"4h": True}))
        return hr, {"learner": "lightgbm"}, {"learner": "nn"}

    def _rules(self, *a: Any, **k: Any) -> Any:
        return BM.RuleRead(source="t", rules=())

    def read(self, *extra: str) -> int:
        return int(self.S.main(["read", "--registry", str(self.registry), "--ledger", str(self.ledger), "--out",
                                str(self.out), "--stage-a", str(self.stage_a), *extra]))

    def rows(self) -> list[dict[str, Any]]:
        return WN.read_ledger(self.ledger)


@pytest.fixture
def world(S, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(S, tmp_path, monkeypatch)


def test_the_read_refuses_fewer_than_500_prefix_events_per_t(world):
    with pytest.raises(SystemExit, match="500"):
        world.read("--prefix-n", "499")
    assert world.rows() == [] and world.calls == []


def test_the_read_refuses_when_its_verdict_is_already_on_disk(world):
    world.out.mkdir()
    (world.out / "history_read.json").write_text("{}")
    with pytest.raises(SystemExit, match="history_read.json"):
        world.read()
    assert world.rows() == [] and world.calls == []


def test_the_read_refuses_a_dirty_tree_before_anything_runs(S, world, monkeypatch):
    def dirty() -> str:
        raise SystemExit("REFUSED: dirty")
    monkeypatch.setattr(S, "clean_commit", dirty)
    with pytest.raises(SystemExit, match="dirty"):
        world.read()
    assert world.rows() == [] and world.calls == []


def test_an_incomplete_prefix_leg_is_refused_before_booking(world):
    world.prefix = {k: v for k, v in world.prefix.items() if k != "learn_old/4h"}         # ok is True, a cell is missing
    with pytest.raises(SystemExit, match="before booking"):
        world.read()
    assert world.rows() == []


@pytest.mark.parametrize("what", ["input", "commit"])
def test_an_input_or_commit_that_changes_during_the_legs_is_refused_before_booking(S, world, monkeypatch, what):
    def upstream() -> dict[str, Any]:
        if what == "input":
            (world.stage_a / "learn" / "labels.parquet").write_text("changed")
        else:
            monkeypatch.setattr(S, "clean_commit", lambda: "d" * 40)
        return {"ok": True}
    monkeypatch.setattr(S, "upstream", upstream)
    with pytest.raises(SystemExit, match="changed during the data legs"):
        world.read()
    assert world.rows() == []


def test_a_ledger_that_cannot_take_the_booking_is_refused_before_the_data_legs(world):
    WN.record_read_once(world.ledger, BM.FAMILY_MODEL, "learn", ref={"read_key": "other"}, resume_key="other")
    with pytest.raises(SystemExit, match="other"):
        world.read()
    assert len(world.rows()) == 1 and world.calls == []


def test_the_booking_carries_the_sha256_of_every_input_and_the_commit_and_resumes_on_the_key_alone(world):
    key = f"key-{BM.FAMILY_MODEL}"
    WN.record_read_once(world.ledger, BM.FAMILY_MODEL, "learn", ref={"read_key": key}, resume_key=key)
    assert world.read() == 0
    row = world.rows()[1]
    assert (row["status"], row["key"], row["ref"]["read_key"], row["ref"]["git_commit"]) == ("resumed", key, key,
                                                                                         "c" * 40)
    sha = row["ref"]["inputs_sha256"]
    want = {f"{w}/{k}.parquet" for w in world.S.WINDOWS for k in (
        "entries", "labels", "rows_1m", *(f"{a}_{t}" for a in ("candidates", "features") for t in BM.PRIMARY_TFS))}
    want |= {f"{w}/manifest.json" for w in world.S.WINDOWS} | {"registry", "c5-result"}
    assert set(sha) == want and all(len(v) == 64 for v in sha.values())
    rules = next(r for r in world.rows() if r["family"] == BM.FAMILY_RULES)
    assert rules["ref"]["inputs_sha256"] == sha


def test_a_crash_in_the_rules_step_loses_neither_verdict_decisions_nor_learn_pass(world, monkeypatch):
    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("rules")
    monkeypatch.setattr(BM, "rules_read", boom)
    with pytest.raises(RuntimeError, match="rules"):
        world.read()
    assert json.loads((world.out / "history_read.json").read_text()) == {"read": 1}
    with open(world.out / "decisions.pkl", "rb") as fh:
        assert pickle.load(fh) == {"lightgbm": {"learner": "lightgbm"}, "nn": {"learner": "nn"}}
    won = [r for r in world.rows() if r["status"] == WN.LEARN_PASS]
    assert [(r["family"], r["ref"]["cells"]) for r in won] == [(BM.FAMILY_MODEL, {"4h": "nn"})]


def test_without_a_winner_no_learn_pass_is_recorded(world):
    world.winners = {"4h": None}
    assert world.read() == 0
    assert not [r for r in world.rows() if r["status"] == WN.LEARN_PASS]


def test_a_shap_failure_still_writes_the_rules_and_their_learn_pass(world, monkeypatch):
    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("shap")
    monkeypatch.setattr(BM, "interaction_report", boom)
    assert world.read() == 0
    assert json.loads((world.out / "rules_read.json").read_text())["source"].startswith("nn:")
    assert [r["family"] for r in world.rows() if r["status"] == WN.LEARN_PASS] == [BM.FAMILY_MODEL, BM.FAMILY_RULES]


def test_the_read_reports_the_missing_final_minutes_inside_the_leak_detail(world):
    world.read()
    assert world.data_legs.detail["final_minutes"] == {"4h": {"n": 1}}


def test_final_minutes_counts_oof_candidates_without_a_minute_at_the_close(S, tmp_path):
    d = tmp_path / "learn"
    d.mkdir()
    close = pd.Timestamp("2014-03-03 12:00", tz="UTC")
    vis = pd.to_datetime([close - pd.Timedelta(hours=8), close - pd.Timedelta(hours=4),
                          close - pd.Timedelta(minutes=1)], utc=True)
    pd.DataFrame({"visible_at": vis}).to_parquet(d / "rows_1m.parquet")
    ev = pd.DataFrame({"tf": "4h", "year": [2014, 2014, 2014, 2013],
                       "decision_utc": [close - pd.Timedelta(hours=4), close, close - pd.Timedelta(hours=3), close]})
    got = S.final_minutes(tmp_path, ev)
    assert got == {"4h": {"n": 3, "no_minute_at_close": pytest.approx(2 / 3), "gap_15m_or_more": pytest.approx(1 / 3)}}


# ------------------------------------------------------------------------------------------------- the rehearsal mode
def test_the_rehearsal_refuses_every_path_that_is_not_a_rehearsal_folder(S, world, tmp_path):
    def go(out: Path, ledger: Path) -> None:
        S.main(["rehearse", "--registry", str(world.registry), "--ledger", str(ledger), "--out", str(out),
                "--stage-a", str(world.stage_a)])
    with pytest.raises(SystemExit, match="rehearsal"):
        go(S.OUT / "official", S.OUT / "official" / "window_reads.jsonl")
    with pytest.raises(SystemExit, match="rehearsal"):
        go(tmp_path / "rehearsal", S.OUT / "official" / "window_reads.jsonl")
    assert world.calls == []


def test_the_rehearsal_permutes_the_labels_and_never_carries_the_read_key(S, world, tmp_path, monkeypatch):
    out = tmp_path / "rehearsal"
    world.prefix = {"ok": True, **{f"{w}/4h": {**world.prefix["learn/4h"], "events": 12} for w in S.WINDOWS}}
    world.winners = {"4h": None}
    used: dict[str, Any] = {}
    monkeypatch.setattr(S, "permuted_labels", lambda inp, o: "permuted")
    monkeypatch.setattr(BM, "read_key", lambda i, m, *, family, window, label_hash: f"{family}|{label_hash}")
    inner = BM.history_read

    def history(inp: Any, o: Any, *a: Any, **k: Any) -> Any:
        used.update(out=o, label_hash=k["label_hash"])
        return inner(inp, o, *a, **k)
    monkeypatch.setattr(BM, "history_read", history)
    assert S.main(["rehearse", "--registry", str(world.registry), "--ledger", str(out / "ledger.jsonl"), "--out",
                   str(out), "--stage-a", str(world.stage_a), "--tfs", "4h", "--prefix-n", "24"]) == 0
    assert used == {"out": "permuted", "label_hash": "REHEARSAL-PERMUTED|h"}
    rows = WN.read_ledger(out / "ledger.jsonl")
    assert [r["status"] for r in rows if r["family"] == BM.FAMILY_RULES] == ["started", WN.LEARN_PASS]   # a stand-in
    assert world.rows() == []                                                                        # winner: PASS path


def test_permuted_labels_stay_inside_t_and_feasibility_class_and_move(S):
    n = 60
    rng = np.random.default_rng(0)
    mask = np.zeros((n, BM.N_TPL), bool)
    mask[:, :90] = True
    mask[::2] = True
    ev = pd.DataFrame({"tf": np.where(np.arange(n) < 30, "4h", "1h"), "side": 1})
    inp = BM.Inputs(events=ev, X=pd.DataFrame(index=range(n)), mask=mask)
    ident = np.repeat(np.arange(n, dtype=float)[:, None], BM.N_TPL, 1)
    out = BM.Outcomes(**{f: ident if f not in ("fill_y", "fill_known", "aux", "aux_known") else rng.random((n, 2))
                         for f in BM.FIELDS})
    got = S.permuted_labels(inp, out)._a["atr"][:, 0].astype(int)
    cls = BM.feas_class(inp, with_side=False)
    assert sorted(got) == list(range(n)) and (got != np.arange(n)).mean() > 0.5
    assert (cls[got] == cls).all()
