"""box-learn-v2 Stage B runner (scripts/research/box_learn_stage_b.py): what has to hold before a round's look is spent
(quant ruling 2026-12-24 section 1.5; v1 card errata rev 5e, items 34-39). Synthetic data only; no model is fitted."""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import time
from collections.abc import Callable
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


@pytest.fixture(autouse=True)
def _line_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """The line closed 2026-12-25 (`windows.CLOSED_FAMILIES`, tests/test_research_windows.py): what follows tests how its
    rounds booked while it was open."""
    monkeypatch.setattr(WN, "CLOSED_FAMILIES", {})

ROOT = Path(__file__).resolve().parents[1]
TF = "1h"
MASKED = BF.GROUPS["D"]
REAL_K_BOOKED = BM.require_k_booked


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


def test_a_synthetic_row_is_rebuilt_on_its_own_clock_from_the_minutes_known_at_its_decision(S, monkeypatch, calendar):
    """Quant review 2026-12-24, defect 7: the prefix leg covers the synthetic rows, on their shifted bars."""
    m = ticks_to_1m(synthetic_ticks("2012-01-09", "2012-05-30", ticks_per_minute=1, seed=11))
    lo, hi = pd.Timestamp("2012-01-01", tz="UTC"), pd.Timestamp("2012-06-01", tz="UTC")
    c = S.BS.candidates(m, "4h", 2, lo, hi).tail(2).set_index("event_id")
    assert len(c) == 2
    f = S.BS.features(c[S.FEATURE_KEYS], m, calendar, "4h", 2)
    pool = [k for k in BF.POOL if k not in MASKED]
    full = pd.concat([c[list(S.LEVEL_COLS)], f[pool].set_axis(c.index).add_prefix("feature:")], axis=1)
    monkeypatch.setattr(S, "_SHARED", (c, "4h", epoch_ns(utc_index(m["visible_at"])), m, calendar, pool))
    assert BM.prefix_leg(full, lambda ids: pd.concat([S._rebuild_one(i) for i in ids]))["ok"]
    monkeypatch.setattr(S, "_SHARED", (c.assign(shift_h=1), "4h", epoch_ns(utc_index(m["visible_at"])), m, calendar, pool))
    with pytest.raises(RuntimeError, match="is not a 4h bar close"):                       # another clock
        S._rebuild_one(c.index[0])


def test_a_missing_decision_column_is_refused_not_skipped(S, stage_a):
    p = stage_a / "learn" / f"candidates_{TF}.parquet"
    pd.read_parquet(p).drop(columns="kz_tfs").to_parquet(p)
    with pytest.raises(SystemExit, match="kz_tfs"):
        S.prefix_leg(stage_a, [TF], 3, 1, Path("."))


def test_a_prefix_result_is_complete_only_with_every_cell_column_and_event(S):
    cell = {"ok": True, "events": 250, "level_columns": len(BC.DECISION_COLS) - 1, "feature_columns": 60}
    good = {"ok": True, **{f"{w}/{tf}": dict(cell) for w in S.WINDOWS for tf in ("4h", "1d")}}
    assert S.prefix_complete(good, ["4h", "1d"], 500, MASKED)
    assert not S.prefix_complete(good, ["15m", "4h", "1d"], 500, MASKED)                  # a T never checked
    assert not S.prefix_complete(good, ["4h", "1d"], 501, MASKED)                         # an event short
    # 15m and 1h have no learn_old rows: their 500 come from learn alone
    assert S.prefix_complete({"ok": True, "learn/1h": {**cell, "events": 500}}, ["1h"], 500, MASKED)
    assert not S.prefix_complete(good, ["4h", "1d"], 500, MASKED, 100)                    # no synthetic event checked
    both = {**good, **{f"synth/{w}/{tf}": {**cell, "events": 50} for w in S.WINDOWS for tf in ("4h", "1d")}}
    assert S.prefix_complete(both, ["4h", "1d"], 500, MASKED, 100)
    assert not S.prefix_complete({**both, "synth/learn/1d": {**cell, "events": 49}}, ["4h", "1d"], 500, MASKED, 100)
    for k, v in (("feature_columns", 0), ("level_columns", 18), ("ok", False)):
        assert not S.prefix_complete({**good, "learn/4h": {**cell, k: v}}, ["4h", "1d"], 500, MASKED), k


# --------------------------------------------------------------------------------------------------- the legs mode
def _legs_args(tmp_path: Path, stage_a: Path, n: int = 3) -> argparse.Namespace:
    return argparse.Namespace(stage_a=stage_a, out=tmp_path / "out", bars_dir=Path("."), prefix_n=n, prefix_workers=1,
                              synth=tmp_path / "synth", prefix_synth_n=0)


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


def _change_run(S, two_tfs: Path, monkeypatch: pytest.MonkeyPatch, change: str) -> int:
    if change == "commit":
        monkeypatch.setattr(S, "clean_commit", lambda: "d" * 40)
    elif change == "inputs":
        _tamper(two_tfs, "features", "mfi_k1", 2)
    return 4 if change == "n" else 3


@pytest.mark.parametrize("change", ["commit", "n", "inputs"])
def test_a_legs_ledger_of_another_commit_size_or_input_is_never_overwritten(S, two_tfs, tmp_path, monkeypatch, change):
    _fake_rebuild(S, monkeypatch, two_tfs)
    assert S.legs(_legs_args(tmp_path, two_tfs)) == 0
    ledger = tmp_path / "out" / "legs-passed.json"
    before = ledger.read_bytes()
    n = _change_run(S, two_tfs, monkeypatch, change)
    seen = _fake_rebuild(S, monkeypatch, two_tfs)
    with pytest.raises(SystemExit, match="REFUSED: .*legs-passed.json holds .* another run"):
        S.legs(_legs_args(tmp_path, two_tfs, n))
    assert ledger.read_bytes() == before and seen == []


@pytest.mark.parametrize("change", ["commit", "n", "inputs"])
def test_a_saved_event_is_not_reused_under_another_commit_size_or_input(S, two_tfs, tmp_path, monkeypatch, change):
    _fake_rebuild(S, monkeypatch, two_tfs)
    assert S.legs(_legs_args(tmp_path, two_tfs)) == 0
    n = _change_run(S, two_tfs, monkeypatch, change)
    seen = _fake_rebuild(S, monkeypatch, two_tfs)
    args = _legs_args(tmp_path, two_tfs, n)
    args.out = tmp_path / "fresh"                                     # a new ledger: the old one is never reused
    S.legs(args)
    assert len(seen) == 6


def test_a_legs_ledger_of_another_run_with_nothing_passed_is_replaced(S, two_tfs, tmp_path, monkeypatch):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "legs-passed.json").write_text(json.dumps({"run": {"commit": "d" * 40}, "passed": {}}))
    _fake_rebuild(S, monkeypatch, two_tfs)
    assert S.legs(_legs_args(tmp_path, two_tfs)) == 0
    assert json.loads((tmp_path / "out" / "legs-passed.json").read_text())["run"]["commit"] == "c" * 40


def test_a_partial_legs_ledger_given_to_the_prefix_leg_computes_only_the_remainder(S, two_tfs, tmp_path, monkeypatch):
    _fake_rebuild(S, monkeypatch, two_tfs, die_after=4)
    with pytest.raises(KeyboardInterrupt):
        S.legs(_legs_args(tmp_path, two_tfs))
    passed = json.loads((tmp_path / "out" / "legs-passed.json").read_text())["passed"]
    seen = _fake_rebuild(S, monkeypatch, two_tfs)
    p = S.prefix_leg(two_tfs, ["15m", TF], 3, BM.FROZEN.boot_seed, Path("."), passed=passed)
    assert len(seen) == 2 and p["ok"]
    assert S.prefix_complete(p, ["15m", TF], 3, MASKED)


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
        self.stage_a, self.synth = tmp / "stage-a", tmp / "synth"
        self.calls: list[str] = []
        self.scored = 0
        self.real_preflight: Callable[[], None] = S.preflight
        self.die = ""                                            # where `history_read` dies: "fit" or "score"
        for root, tfs in ((self.stage_a, BM.PRIMARY_TFS), (self.synth, tuple(S.BS.SHIFTS_H))):
            for w in S.WINDOWS:
                (root / w).mkdir(parents=True)
                for k in ("entries", "labels", "rows_1m", *(f"{a}_{t}" for v, t in S.cells_of(tfs) if v == w
                                                            for a in ("candidates", "features"))):
                    (root / w / f"{k}.parquet").write_text(f"{root.name}{w}{k}")
                (root / w / "manifest.json").write_text("{}")
        self.registry = tmp / "registry.jsonl"
        self.registry.write_text("")
        c5 = tmp / "c5.json"
        c5.write_text("{}")
        ev = pd.DataFrame({"event_id": ["a", "b"], "tf": ["4h", "1h"]})
        inp = SimpleNamespace(events=ev, excluded=MASKED)
        cell = {"ok": True, "level_columns": len(BC.DECISION_COLS) - 1, "feature_columns": 60}
        self.prefix: dict[str, Any] = {"ok": True, **{f"{w}/{tf}": {**cell, "events": 250 if tf in ("4h", "1d") else 500}
                                                      for w, tf in S.cells_of(BM.PRIMARY_TFS)},
                                       **{f"synth/{w}/{tf}": {**cell, "events": 50} for w, tf in S.cells_of(("4h", "1d"))}}
        mp.setattr(BM, "C5_RESULT", c5)
        mp.setattr(BM, "CARD_SHA256", "f" * 64)
        mp.setattr(BM, "require_k_booked", lambda *a, **k: [])
        mp.setattr("goldbot.research.registry.n_trials_effective", lambda rows: 10)
        mp.setattr(S, "clean_commit", lambda: self.commit)
        self.info: dict[str, Any] = {"read_hash": "h", **{w: {"label_hash": S.LABEL_HASH} for w in (
            *S.WINDOWS, *(f"synth/{w}" for w in S.WINDOWS))}}
        self.parts = {"code": "v", "events": "e"}
        self.commit = "c" * 40
        self.ledger.write_text('{"family": "v1"}\n')
        mp.setattr(S, "LEDGER", self.ledger)
        mp.setattr(S, "LEDGER_HEAD", (1, S.sha256(self.ledger)))
        self.repair: list[tuple[str, str]] = []
        self.note = tmp / "note.md"
        self.note.write_text("a repair\nSigned: quant-reviewer, 2027-01-01\n")
        mp.setattr(S, "require_scoring_repair", lambda old, new: self.repair.append((old, new)))
        mp.setattr(S, "signed_note", self._note)
        self.rehearsed = tmp / "rehearsal.json"
        mp.setattr(S, "load", lambda *a, **k: (inp, object(), self.info))
        mp.setattr(S, "fill_leg", lambda *a, **k: {"ok": True})
        mp.setattr(S, "prefix_leg", self._prefix)
        mp.setattr(S, "upstream", lambda: {"ok": True})
        mp.setattr(S, "final_minutes", lambda *a, **k: {"4h": {"n": 1}})
        mp.setattr(BM, "read_parts", lambda *a, evidence, **k: {**self.parts, "evidence": evidence})
        mp.setattr(BM, "read_key", lambda *a, evidence, **k: self.key(evidence))
        mp.setattr(BM, "history_read", self._history)
        mp.setattr(BM, "score_round", self._score)
        mp.setattr(BM, "combination_table", lambda *a, **k: BM.RuleRead(source="t", rules=()))
        mp.setattr(BM, "interaction_report", lambda *a, **k: {"shap_main": {"side": 1.0}})

    def key(self, evidence: Any = None) -> str:
        inputs = self.S.input_shas(self.stage_a, self.synth, BM.PRIMARY_TFS, self.registry)
        inputs.pop("registry")
        ev = evidence or {"commit": self.commit, "inputs": inputs}
        return "key-" + self.S.hashlib.sha256(json.dumps([self.parts, ev], sort_keys=True).encode()).hexdigest()

    def _note(self, path: Path | None, commit: str, key: str, ledger: Path) -> dict[str, str]:
        self.noted = key
        if path is None:
            raise SystemExit("REFUSED: this needs --quant-note")
        return {"path": path.name, "sha256": self.S.sha256(path)}

    def _prefix(self, *a: Any, **k: Any) -> dict[str, Any]:
        self.calls.append("prefix")
        assert k.get("save") is None, "the read never writes a legs ledger"
        self.passed = k.get("passed")
        return self.prefix

    def _history(self, *a: Any, data_legs: Any, save: Any, ledger: Any, booked_read: str, **k: Any) -> Any:
        """`history_read`'s order: fits, save, the scoring row, the scores."""
        self.calls.append("history")
        self.data_legs = data_legs
        if self.die == "fit":
            raise RuntimeError("fit")
        if self.die == "leak":
            raise BM.LeakSuiteFailed("failed", SimpleNamespace(shuffle={"C0/nn": False}, planted={}, truncation={}))
        fits = {k: FakeFit(k) for k in ("C0/nn", "C0/lightgbm")}
        sha = save({"leak": True}, fits)
        WN.record_scoring(ledger, BM.FAMILY_MODEL, key=booked_read, round_no=2, ref={"saved_sha256": sha})
        if self.die == "score":
            raise RuntimeError("score")
        return self._score(fits), fits

    def _score(self, fits: Any, *a: Any, **k: Any) -> Any:
        self.scored += 1
        self.score_key = k.get("key")
        return FakeRead(json.dumps({"read": sorted(fits)}))

    def _run(self, mode: str, *extra: str) -> int:
        return int(self.S.main([mode, "--registry", str(self.registry), "--ledger", str(self.ledger), "--out",
                                str(self.out), "--stage-a", str(self.stage_a), "--synth", str(self.synth), *extra]))

    commit: str

    def rehearse(self) -> None:
        """A completed rehearsal of the present commit and inputs."""
        inputs = self.S.input_shas(self.stage_a, self.synth, BM.PRIMARY_TFS, self.registry)
        inputs.pop("registry")
        self.rehearsed.write_text(json.dumps({"completed": True, "commit": self.commit, "inputs_sha256": inputs}))

    def read(self, *extra: str) -> int:
        self.rehearse()
        return self._run("read", "--rehearsal", str(self.rehearsed), *extra)

    def rescore(self, *extra: str) -> int:
        return self._run("rescore", *extra)

    def rows(self) -> list[dict[str, Any]]:
        return [r for r in WN.read_ledger(self.ledger) if r["family"] != "v1"]


class FakeRead:
    """A HistoryRead of one text."""
    nominee = None

    def __init__(self, text: str) -> None:
        self.text = text

    def model_dump_json(self, indent: int | None = None) -> str:
        return self.text

    @classmethod
    def model_validate_json(cls, text: str) -> FakeRead:
        return cls(text)


class FakeFit:
    def __init__(self, name: str) -> None:
        self.name = name

    def sha(self) -> str:
        return self.name


@pytest.fixture
def world(S, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    w = World(S, tmp_path, monkeypatch)
    monkeypatch.setattr(S, "preflight", lambda: None)               # the environment check has its own test
    monkeypatch.setattr(BM, "HistoryRead", FakeRead)
    return w


def test_a_read_whose_environment_cannot_fit_the_nn_is_refused_before_anything_is_booked(S, world, monkeypatch):
    """2026-12-24: torch was missing, the first NN fit died after the one resume had been booked."""
    from goldbot.research import box_learn_nn as NN

    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("ModuleNotFoundError: No module named 'torch'")
    monkeypatch.setattr(S, "preflight", world.real_preflight)
    monkeypatch.setattr(NN, "fit_many", broken)
    monkeypatch.setitem(sys.modules, "shap", ModuleType("shap"))
    with pytest.raises(SystemExit, match="preflight failed.*torch"):
        world.read()
    assert world.rows() == [] and world.calls == []


def test_the_read_refuses_fewer_than_500_prefix_events_per_t(world):
    with pytest.raises(SystemExit, match="500"):
        world.read("--prefix-n", "499")
    assert world.rows() == [] and world.calls == []


def test_the_read_refuses_fewer_than_100_synthetic_prefix_events_per_t(world):
    with pytest.raises(SystemExit, match="100"):
        world.read("--prefix-synth-n", "99")
    assert world.rows() == [] and world.calls == []


def test_the_read_needs_a_completed_rehearsal_of_this_commit_and_these_inputs(world):
    """Quant review 2026-12-24, defect 6: nothing enforced the rehearsal, which is how v1 died."""
    with pytest.raises(SystemExit, match="needs --rehearsal"):
        world._run("read")
    world.rehearse()
    good = json.loads(world.rehearsed.read_text())
    for bad in ({"completed": False}, {"commit": "d" * 40}, {"inputs_sha256": {**good["inputs_sha256"], "uv.lock": "0"}}):
        world.rehearsed.write_text(json.dumps({**good, **bad}))
        with pytest.raises(SystemExit, match="not a completed rehearsal"):
            world._run("read", "--rehearsal", str(world.rehearsed))
    assert world.rows() == [] and world.calls == []


def test_only_the_ledger_of_record_is_read_or_rescored(S, world, tmp_path):
    """Quant review 2026-12-24, defect 4: a new ledger file gave the round a second look."""
    record, copy = world.ledger, tmp_path / "copy.jsonl"
    copy.write_bytes(record.read_bytes())
    world.ledger = copy
    for go in (world.read, world.rescore):
        with pytest.raises(SystemExit, match="not the ledger of record"):
            go()
    world.ledger = record
    record.write_text('{"family": "other"}\n')
    with pytest.raises(SystemExit, match="does not begin"):
        world.read()
    assert world.calls == []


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
            world.commit = "d" * 40
        return {"ok": True}
    monkeypatch.setattr(S, "upstream", upstream)
    with pytest.raises(SystemExit, match="changed during the data legs"):
        world.read()
    assert world.rows() == []


def _start(world: World, key: str) -> None:
    WN.record_read_once(world.ledger, BM.FAMILY_MODEL, "learn", ref={"read_key": key}, resume_key=key, round_no=2)


def test_a_draft_card_is_never_read(world, monkeypatch):
    monkeypatch.setattr(BM, "CARD_SHA256", "DRAFT")
    with pytest.raises(SystemExit, match="draft"):
        world.read()
    assert world.rows() == [] and world.calls == []


def test_a_ledger_that_cannot_take_the_booking_is_refused_before_the_data_legs(world):
    _start(world, "other")
    with pytest.raises(WN.AlreadyRead, match="another key"):
        world.read()
    assert len(world.rows()) == 1 and world.calls == []


def test_the_booking_carries_the_sha256_of_every_input_and_the_commit_and_resumes_on_the_key_alone(world):
    key = world.key()
    _start(world, key)
    world.registry.write_text("\n")                                  # the registry may grow: it is not in the key
    assert world.read() == 0
    row = world.rows()[1]
    assert (row["status"], row["key"], row["ref"]["read_key"], row["ref"]["git_commit"]) == ("resumed", key, key, "c" * 40)
    assert row["ref"]["rehearsal_sha256"]
    sha = row["ref"]["inputs_sha256"]
    want = {"registry", "c5-result", "uv.lock"}
    for tag, tfs in (("", BM.PRIMARY_TFS), ("synth/", ("4h", "1d"))):
        want |= {f"{tag}{w}/{k}" for w in world.S.WINDOWS for k in (
            "manifest.json", "entries.parquet", "labels.parquet", "rows_1m.parquet")}
        want |= {f"{tag}{w}/{a}_{t}.parquet" for w, t in world.S.cells_of(tfs) for a in ("candidates", "features")}
    assert set(sha) == want and all(len(v) == 64 for v in sha.values())
    assert "learn_old/features_15m.parquet" not in sha


def test_a_crash_before_the_look_is_rerun_under_the_same_key_as_often_as_needed(world):
    world.die = "fit"
    for _ in range(2):
        with pytest.raises(RuntimeError, match="fit"):
            world.read()
    assert [r["status"] for r in world.rows()] == ["started", "resumed"] and not (world.out / "decisions.pkl").exists()
    world.die = ""
    assert world.read() == 0
    assert [r["status"] for r in world.rows()] == ["started", "resumed", "resumed", WN.SCORING, WN.VERDICT]


def test_a_rebuilt_input_file_is_another_read(world):
    """Quant review 2026-12-24, defect 3: the same events with rebuilt labels passed as the same read."""
    world.die = "fit"
    with pytest.raises(RuntimeError):
        world.read()
    (world.stage_a / "learn" / "labels.parquet").write_text("rebuilt")
    with pytest.raises(WN.AlreadyRead, match="another key"):
        world.read()


def test_a_repair_before_the_look_takes_the_round_over_with_a_signed_note(world):
    world.die = "fit"
    with pytest.raises(RuntimeError):
        world.read()
    old = world.key()
    world.die, world.commit, world.parts["code"] = "", "d" * 40, "w"
    with pytest.raises(WN.AlreadyRead, match="another key"):
        world.read()
    assert world.read("--quant-note", str(world.note)) == 0
    rows = world.rows()
    assert [r["status"] for r in rows] == ["started", WN.SUPERSEDED, "started", WN.SCORING, WN.VERDICT]
    assert rows[1]["key"] == old and rows[1]["ref"]["by"] == world.key() == rows[2]["key"]
    assert rows[1]["ref"]["quant_note"]["sha256"] == world.S.sha256(world.note) and world.noted == old


def test_a_failed_leak_leg_is_not_ready_and_is_not_simply_run_again(world):
    world.die = "leak"
    with pytest.raises(SystemExit, match="NOT_READY"):
        world.read()
    world.die = ""
    with pytest.raises(WN.AlreadyRead, match="NOT_READY"):
        world.read()
    assert [r["status"] for r in world.rows()] == ["started", WN.LEAK_FAILED] and world.scored == 0


def test_decisions_that_cannot_be_saved_stop_the_read_before_the_look_is_spent(S, world, monkeypatch):
    def full(path: Path, data: bytes) -> None:
        raise OSError("disk full")
    monkeypatch.setattr(S, "write_atomic", full)
    with pytest.raises(OSError, match="disk full"):
        world.read()
    assert [r["status"] for r in world.rows()] == ["started"] and world.scored == 0


def _die_scoring(world: World) -> str:
    world.die = "score"
    with pytest.raises(RuntimeError, match="score"):
        world.read()
    world.die = ""
    return world.key()


def test_after_the_look_only_a_rescore_of_the_saved_decisions_is_left(world, tmp_path):
    with pytest.raises(SystemExit, match="no scoring row"):
        world.rescore()
    key = _die_scoring(world)
    with pytest.raises(WN.AlreadyRead, match="scored"):
        world.read()
    assert world.calls.count("history") == 1
    saved = (world.out / "decisions.pkl").read_bytes()
    assert world.rescore() == 0
    text = (world.out / "history_read.json").read_text()
    assert json.loads(text) == {"read": ["C0/lightgbm", "C0/nn"]} and world.score_key == key
    row = world.rows()[-1]
    assert row["status"] == WN.VERDICT and row["ref"]["verdict_sha256"] == world.S.sha256(world.out / "history_read.json")
    with pytest.raises(SystemExit, match="has its verdict"):
        world.rescore()
    scored = world.scored
    world.out = tmp_path / "elsewhere"                                # a copied file gives no second verdict
    world.out.mkdir()
    (world.out / "decisions.pkl").write_bytes(saved)
    with pytest.raises(SystemExit, match="not the verdict the ledger names"):
        world.rescore()
    assert world.scored == scored


def test_a_crash_after_the_verdict_leaves_the_combination_table_to_be_written_and_nothing_scored(world, monkeypatch):
    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("table")
    good = BM.combination_table
    monkeypatch.setattr(BM, "combination_table", boom)
    with pytest.raises(RuntimeError, match="table"):
        world.read()
    monkeypatch.setattr(BM, "combination_table", good)
    before = (world.out / "history_read.json").read_bytes()
    assert world.rescore() == 0 and world.scored == 1
    assert (world.out / "history_read.json").read_bytes() == before and (world.out / "rules_read.json").exists()
    assert [r["status"] for r in world.rows()] == ["started", WN.SCORING, WN.VERDICT]


def test_a_repaired_scoring_code_needs_a_signed_note_and_unchanged_inputs(world):
    key = _die_scoring(world)
    world.commit, world.parts["code"] = "d" * 40, "w"
    with pytest.raises(SystemExit, match="quant-note"):
        world.rescore()
    world.parts["events"] = "f"
    with pytest.raises(SystemExit, match="'code', 'events'"):
        world.rescore("--quant-note", str(world.note))
    world.parts["events"] = "e"
    f = world.stage_a / "learn" / "labels.parquet"
    f.write_text("rebuilt")
    with pytest.raises(SystemExit, match="'inputs'"):
        world.rescore("--quant-note", str(world.note))
    f.write_text("stage-alearnlabels")
    assert world.rescore("--quant-note", str(world.note)) == 0
    row = world.rows()[-1]
    assert row["key"] == key == world.score_key == world.noted and world.repair == [("c" * 40, "d" * 40)]
    assert (row["ref"]["rescore_commit"], row["ref"]["quant_note"]["path"]) == ("d" * 40, "note.md")
    (world.out / "rules_read.json").unlink()                          # the table alone, by the code already noted
    assert world.rescore() == 0 and world.scored == 1


def test_a_changed_decisions_file_is_never_rescored(world):
    world.die = "score"
    with pytest.raises(RuntimeError):
        world.read()
    f = world.out / "decisions.pkl"
    f.write_bytes(f.read_bytes() + b"x")
    with pytest.raises(SystemExit, match="not the file"):
        world.rescore()


def test_a_row_whose_horizon_reaches_2018_is_dropped_and_an_unknown_horizon_is_not(S):
    ends = [pd.Timestamp(t) for t in ("2017-12-31 23:59", "2018-01-01 00:00", "2018-01-07 08:54", "NaT")]
    ev = pd.DataFrame({"event_id": list("abcd"), "horizon_end_utc": pd.to_datetime(ends, utc=True)})
    inp = S.BM.Inputs(events=ev, X=pd.DataFrame({"f": np.arange(4.0)}), mask=np.ones((4, S.BM.N_TPL), bool))
    out = S.BM.Outcomes(**{k: np.arange(4.0) for k in S.BM.FIELDS})
    got, o, n = S.inside_seal(inp, out)
    assert n == 2 and list(got.events["event_id"]) == ["a", "d"]                 # d: `assert_fit_windows` refuses it
    assert list(got.X["f"]) == [0.0, 3.0] and list(o._a["atr"]) == [0.0, 3.0] and len(got.mask) == 2
    assert S.inside_seal(got, o)[2] == 0


def test_the_read_records_no_nomination(world):
    assert world.read() == 0
    assert not [r for r in world.rows() if r["status"] == WN.LEARN_PASS]


def test_a_shap_failure_still_writes_the_combination_table(world, monkeypatch):
    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("shap")
    monkeypatch.setattr(BM, "interaction_report", boom)
    assert world.read() == 0
    assert json.loads((world.out / "rules_read.json").read_text())["source"] == "t"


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
    ev = pd.DataFrame({"tf": "4h", "year": [2014, 2014, 2014, 2011],
                       "decision_utc": [close - pd.Timedelta(hours=4), close, close - pd.Timedelta(hours=3), close]})
    got = S.final_minutes(tmp_path, ev)
    assert got == {"4h": {"n": 3, "no_minute_at_close": pytest.approx(2 / 3), "gap_15m_or_more": pytest.approx(1 / 3)}}


def test_without_legs_from_the_read_trusts_no_saved_cell(world):
    assert world.read() == 0
    assert world.passed is None
    assert set(world.rows()[0]["ref"]) == {"read_key", "git_commit", "inputs_sha256", "rehearsal_sha256"}


# --------------------------------------------------------------- the signed label spec (v2 card section 4)
def test_the_runtime_label_spec_is_the_signed_one(S):
    spec = S.BL.LabelSpec()
    S.require_label_spec(spec, {w: {"label_hash": S.LABEL_HASH} for w in S.WINDOWS})
    assert spec.label_hash() == S.LABEL_HASH and spec.swap.model_dump() == S.SWAP_V2


def test_the_signed_swap_is_long_minus_60_short_minus_20_triple_wednesday_athens_100_oz_at_3900(S):
    assert S.SWAP_V2 == {"long_usd_per_lot": -60.0, "short_usd_per_lot": -20.0, "triple_weekday": 2,
                          "server_tz": "Europe/Athens", "contract_oz": 100.0, "ref_price_usd": 3900.0,
                          "seven_night": False}


def test_a_runtime_label_hash_other_than_the_signed_one_is_refused_before_anything_runs(S, world, monkeypatch):
    monkeypatch.setattr(S.BL.LabelSpec, "label_hash", lambda self: "e" * 64)
    with pytest.raises(SystemExit, match="label hash"):
        world.read()
    assert world.rows() == [] and world.calls == []


@pytest.mark.parametrize("build", ["learn_old", "synth/learn"])
def test_a_manifest_label_hash_other_than_the_signed_one_is_refused_before_anything_runs(world, build):
    world.info[build] = {"label_hash": "e" * 64}
    with pytest.raises(SystemExit, match="label hash"):
        world.read()
    assert world.rows() == [] and world.calls == []


def test_a_swap_spec_other_than_the_cards_is_refused_even_under_the_signed_hash(S, world, monkeypatch):
    from goldbot.labels.triple_barrier import SwapSpec
    other = S.BL.LabelSpec(swap=SwapSpec(**{**S.SWAP_V2, "short_usd_per_lot": 0.0}))
    monkeypatch.setattr(S.BL, "LabelSpec", lambda: SimpleNamespace(label_hash=lambda: S.LABEL_HASH, swap=other.swap))
    with pytest.raises(SystemExit, match="swap"):
        world.read()
    assert world.rows() == [] and world.calls == []


# ------------------------------------------------------------- --legs-from: the legs ledger as prefix-leg evidence
def _git(repo: Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(S, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    """A git repository holding this harness at one commit (the legs run's)."""
    r = tmp_path / "repo"
    (r / "scripts" / "research").mkdir(parents=True)
    (r / S.HARNESS).write_text((ROOT / S.HARNESS).read_text())
    _git(r, "init", "-q")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "legs")
    monkeypatch.setattr(S, "ROOT", r)
    return r, _git(r, "rev-parse", "HEAD")


def _commit(repo: Path, path: str, edit: Callable[[str], str]) -> str:
    p = repo / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(edit(p.read_text() if p.exists() else ""))
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "read")
    return _git(repo, "rev-parse", "HEAD")


def test_a_later_commit_that_changes_only_other_harness_code_tests_and_docs_keeps_the_prefix_evidence(S, repo):
    r, legs = repo
    _commit(r, S.HARNESS, lambda s: s.replace("The prefix leg alone", "The prefix leg on its own"))
    _commit(r, "tests/test_box_learn_stage_b.py", lambda s: s + "x = 1\n")
    now = _commit(r, "docs/research/card.md", lambda s: s + "erratum 43\n")
    S.require_prefix_code(legs, now)


@pytest.mark.parametrize(("name", "old", "new"), [
    ("_rebuild_one", 'side="right"))]', 'side="left"))]'),
    ("prefix_complete", "return bool(p[\"ok\"])", "return True"),
    ("WARMUP_DAYS", "WARMUP_DAYS = 560", "WARMUP_DAYS = 561"),
    ("_memo", "if len(runs) > 4:", "if len(runs) > 5:"),
])
def test_a_changed_prefix_function_body_refuses_the_legs_ledger(S, repo, name, old, new):
    r, legs = repo
    assert old in (r / S.HARNESS).read_text()
    now = _commit(r, S.HARNESS, lambda s: s.replace(old, new, 1))
    with pytest.raises(SystemExit, match=f"REFUSED: .*{name}"):
        S.require_prefix_code(legs, now)


def test_a_changed_module_outside_the_harness_refuses_the_legs_ledger(S, repo):
    r, legs = repo
    now = _commit(r, "goldbot/research/box_learn_candidates.py", lambda s: s + "x = 1\n")
    with pytest.raises(SystemExit, match="box_learn_candidates"):
        S.require_prefix_code(legs, now)


def test_a_legs_commit_that_is_not_an_ancestor_of_the_read_commit_is_refused(S, repo):
    r, legs = repo
    _git(r, "checkout", "-qb", "side")
    side = _commit(r, "docs/a.md", lambda s: "side\n")
    _git(r, "checkout", "-q", "-")
    now = _commit(r, "docs/b.md", lambda s: "main\n")
    with pytest.raises(SystemExit, match="ancestor"):
        S.require_prefix_code(side, now)
    with pytest.raises(SystemExit, match="ancestor"):
        S.require_prefix_code("f" * 40, now)


def test_a_module_moved_into_docs_is_seen_as_a_change_outside_the_harness(S, repo):
    r, legs = repo
    base = _commit(r, "goldbot/research/m.py", lambda s: "x = 1\n")
    (r / "docs").mkdir(exist_ok=True)
    _git(r, "-c", "diff.renames=true", "mv", "goldbot/research/m.py", "docs/m.md")
    _git(r, "commit", "-qm", "move")
    now = _git(r, "rev-parse", "HEAD")
    with pytest.raises(SystemExit, match="goldbot/research/m.py"):
        S.require_prefix_code(base, now)


@pytest.mark.parametrize("ref", ["HEAD", "abc1234"])
def test_a_legs_ledger_commit_that_is_not_a_full_sha_is_refused(S, repo, ref):
    r, legs = repo
    now = _commit(r, "docs/c.md", lambda s: "x\n")
    with pytest.raises(SystemExit, match="full 40-hex sha"):
        S.require_prefix_code(ref, now)


MODEL_SRC = "def score():\n    return 1\n\n\ndef verdict():\n    return 1\n\n\nALPHA = 0.05\n"


@pytest.fixture
def scored(S, repo) -> tuple[Path, str]:
    r, _ = repo
    return r, _commit(r, S.MODEL, lambda s: MODEL_SRC)


@pytest.mark.parametrize(("old", "new", "bad"), [
    ("def score():\n    return 1", "def score():\n    return 2", None),
    ("def verdict():\n    return 1", "def verdict():\n    return 2", "verdict"),
    ("ALPHA = 0.05", "ALPHA = 0.10", "ALPHA"),
    ("ALPHA = 0.05", "ALPHA = 0.05\nverdict = score", "verdict"),
    ("ALPHA = 0.05", "ALPHA = 0.05\nscore.x = 1", "score"),
])
def test_after_the_look_a_repair_touches_the_scoring_code_alone(S, scored, old, new, bad):
    r, look = scored
    assert old in MODEL_SRC
    now = _commit(r, S.MODEL, lambda s: s.replace(old, new))
    if bad is None:
        S.require_scoring_repair(look, now)
    else:
        with pytest.raises(SystemExit, match=f"REFUSED: .*{bad}"):
            S.require_scoring_repair(look, now)


def test_after_the_look_no_other_module_or_fit_code_of_the_harness_may_change(S, scored):
    r, look = scored
    docs = _commit(r, "docs/research/note.md", lambda s: "x\n")
    S.require_scoring_repair(look, docs)
    harness = _commit(r, S.HARNESS, lambda s: s.replace("PREFIX_MIN = 500", "PREFIX_MIN = 5"))
    with pytest.raises(SystemExit, match="PREFIX_MIN"):
        S.require_scoring_repair(look, harness)
    other = _commit(r, "goldbot/research/box_learn_labels.py", lambda s: "x = 1\n")
    with pytest.raises(SystemExit, match="box_learn_labels"):
        S.require_scoring_repair(harness, other)
    with pytest.raises(SystemExit, match="ancestor"):
        S.require_scoring_repair(other, look)


def test_every_scoring_definition_exists_and_the_reading_rules_are_not_among_them(S):
    for f, names in S.SCORING_CODE.items():
        assert names <= set(S.definitions((ROOT / f).read_text())[0]), f
    assert not S.SCORING_CODE[S.MODEL] & {"verdict", "keep_test", "nominee", "ModelSpec", "FROZEN", "walk_forward", "_fold", "_val",
                                          "policy_value", "cluster_bound", "cluster_bounds", "c_rand_draw", "perm_expectation",
                                          "seed_gate", "history_read"}


def test_a_quant_note_is_a_committed_signed_file_under_docs_research_for_one_key_and_one_use(S, repo, tmp_path):
    r, _ = repo
    led, key = tmp_path / "l.jsonl", "ab" * 32
    p = r / "docs" / "research" / "n.md"
    now = _commit(r, "docs/research/n.md", lambda s: f"ZeroDivisionError in score, key {key}\nSigned: quant-reviewer, 2027-01-01\n")
    note = S.signed_note(p, now, key, led)
    assert note == {"path": "docs/research/n.md", "sha256": S.sha256(p)}
    with pytest.raises(SystemExit, match="does not name the key"):
        S.signed_note(p, now, "cd" * 32, led)
    led.write_text(json.dumps({"family": "f", "ref": {"quant_note": note}}) + "\n")
    with pytest.raises(SystemExit, match="used already"):
        S.signed_note(p, now, key, led)
    led.unlink()
    p.write_text(p.read_text() + "more\n")
    with pytest.raises(SystemExit, match="not committed"):
        S.signed_note(p, now, key, led)
    now = _commit(r, "docs/research/u.md", lambda s: "no signature\n")
    with pytest.raises(SystemExit, match="carries no line"):
        S.signed_note(r / "docs" / "research" / "u.md", now, key, led)
    for bad in (None, r / "n.md"):
        with pytest.raises(SystemExit, match="REFUSED"):
            S.signed_note(bad, now, key, led)


class LegsWorld:
    """`world` with --legs-from: a legs ledger of the read's own run, bars and calendar older than its commit."""

    def __init__(self, S: ModuleType, world: World, tmp: Path, mp: pytest.MonkeyPatch) -> None:
        self.S, self.world = S, world
        self.bars = tmp / "bars"
        (self.bars / "calendar").mkdir(parents=True)
        for y in (2003, 2012, 2017, 2025):
            (self.bars / f"xauusd_1m_dukascopy_{y}.parquet").write_text(f"bars{y}")
        (self.bars / "calendar" / "us_calendar.parquet").write_text("calendar")
        self.code_checked: list[tuple[str, str]] = []
        self.born = time.time() + 3600                               # the legs commit: after every input above
        self.running: list[str] = []
        mp.setattr(S, "require_prefix_code", self._code)
        mp.setattr(S, "commit_time", lambda c: self.born)
        mp.setattr(S, "legs_running", lambda: self.running)
        self.path = tmp / "legs" / "legs-passed.json"
        self.path.parent.mkdir()
        self.passed = {"learn/4h": ["a"], "learn_old/4h": ["b", "c"]}
        self.write()

    def _code(self, old: str, new: str) -> None:
        """`require_prefix_code` on a history where only "c" * 40 is the read commit's ancestor (tested above)."""
        self.code_checked.append((old, new))
        if old != "c" * 40:
            raise SystemExit(f"REFUSED: the legs commit {old} is not an ancestor of the read commit {new}")

    def write(self, **run: Any) -> None:
        r = {**self.S.legs_run(self.world.stage_a, list(BM.PRIMARY_TFS), 500, "c" * 40, self.world.synth, 100), **run}
        self.path.write_text(json.dumps({"run": r, "passed": self.passed}))

    def read(self, *extra: str) -> int:
        return self.world.read("--legs-from", str(self.path), "--bars-dir", str(self.bars), *extra)


@pytest.fixture
def legs_world(S, world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LegsWorld:
    return LegsWorld(S, world, tmp_path, monkeypatch)


def test_legs_from_gives_the_prefix_leg_the_ledger_and_books_every_hash_it_rests_on(S, legs_world):
    w = legs_world.world
    assert legs_world.read() == 0
    assert w.passed == legs_world.passed and legs_world.code_checked[0] == ("c" * 40, "c" * 40)
    ref = w.rows()[0]["ref"]
    lf = ref["legs_from"]
    assert lf["ledger_sha256"] == S.sha256(legs_world.path) and lf["run_commit"] == "c" * 40
    assert lf["c5-result"] == ref["inputs_sha256"]["c5-result"]
    assert set(lf["bars_sha256"]) == {f"xauusd_1m_dukascopy_{y}.parquet" for y in (2003, 2012, 2017)}  # never 2025
    assert set(lf["calendar_sha256"]) == {"us_calendar.parquet"}


@pytest.mark.parametrize(("run", "match"), [({"commit": "d" * 40}, "commit"), ({"n": 499}, "n"), ({"n_synth": 99}, "n_synth"),
                                            ({"seed": 1}, "seed"), ({"inputs_sha256": {}}, "inputs_sha256")])
def test_a_legs_ledger_of_another_commit_size_seed_or_input_is_refused_before_anything_runs(legs_world, run, match):
    legs_world.write(**run)
    with pytest.raises(SystemExit, match=f"REFUSED: .*{match}"):
        legs_world.read()
    assert legs_world.world.rows() == [] and legs_world.world.calls == []


def test_a_stage_a_input_changed_since_the_legs_run_is_refused(legs_world):
    (legs_world.world.stage_a / "learn" / "features_4h.parquet").write_text("changed")
    with pytest.raises(SystemExit, match="inputs_sha256"):
        legs_world.read()
    assert legs_world.world.rows() == []


def test_legs_from_needs_the_read_size_of_500(legs_world):
    legs_world.write(n=501)
    with pytest.raises(SystemExit, match="500"):
        legs_world.read("--prefix-n", "501")
    assert legs_world.world.calls == []


@pytest.mark.parametrize("what", ["c5", "bars", "calendar"])
def test_an_input_newer_than_the_legs_commit_is_refused(S, legs_world, what):
    p = {"c5": Path(BM.C5_RESULT), "bars": legs_world.bars / "xauusd_1m_dukascopy_2012.parquet",
         "calendar": legs_world.bars / "calendar" / "us_calendar.parquet"}[what]
    legs_world.born = p.stat().st_mtime - 1
    with pytest.raises(SystemExit, match=f"REFUSED: .*{p.name}"):
        legs_world.read()
    assert legs_world.world.rows() == [] and legs_world.world.calls == []


def test_a_running_legs_process_refuses_the_read(legs_world):
    legs_world.running = ["123 python scripts/research/box_learn_stage_b.py legs --out x"]
    with pytest.raises(SystemExit, match="legs process"):
        legs_world.read()
    assert legs_world.world.rows() == [] and legs_world.world.calls == []


@pytest.mark.parametrize("what", ["ledger", "bars", "running"])
def test_a_ledger_bars_or_legs_process_that_changes_during_the_data_legs_is_refused_before_booking(S, legs_world,
                                                                                                    monkeypatch, what):
    def upstream() -> dict[str, Any]:
        if what == "ledger":
            legs_world.passed = {**legs_world.passed, "learn/1h": ["z"]}
            legs_world.write()
        elif what == "bars":
            (legs_world.bars / "xauusd_1m_dukascopy_2012.parquet").write_text("changed")
        else:
            legs_world.running = ["123 python scripts/research/box_learn_stage_b.py legs"]
        return {"ok": True}
    monkeypatch.setattr(S, "upstream", upstream)
    with pytest.raises(SystemExit, match="REFUSED"):
        legs_world.read()
    assert legs_world.world.rows() == []


def test_legs_running_finds_a_legs_process_and_not_a_read_with_legs_from(S, monkeypatch):
    ps = ("1 python scripts/research/box_learn_stage_b.py read --legs-from x/legs-passed.json\n"
          "2 .venv/bin/python scripts/research/box_learn_stage_b.py legs --out y\n3 python other.py legs\n")
    monkeypatch.setattr(S.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=ps, returncode=0))
    assert S.legs_running() == ["2 .venv/bin/python scripts/research/box_learn_stage_b.py legs --out y"]


# ------------------------------------------------------------------------------------------------- the rehearsal mode
def test_the_rehearsal_refuses_every_path_that_is_not_a_rehearsal_folder(S, world, tmp_path):
    def go(out: Path, ledger: Path) -> None:
        S.main(["rehearse", "--registry", str(world.registry), "--ledger", str(ledger), "--out", str(out),
                "--stage-a", str(world.stage_a), "--synth", str(world.synth)])
    with pytest.raises(SystemExit, match="rehearsal"):
        go(S.OUT / "official", S.OUT / "official" / "window_reads.jsonl")
    with pytest.raises(SystemExit, match="rehearsal"):
        go(tmp_path / "rehearsal", S.OUT / "official" / "window_reads.jsonl")
    assert world.calls == []


def test_the_rehearsal_permutes_the_labels_takes_every_t_and_never_carries_the_read_key(S, world, tmp_path, monkeypatch):
    out = tmp_path / "rehearsal"
    for k, v in world.prefix.items():
        if isinstance(v, dict):
            v["events"] = 12 if k.endswith(("4h", "1d")) else 24                    # synthetic: 24 per T too
    monkeypatch.setattr(BM, "CARD_SHA256", "DRAFT")                       # it runs before the card is frozen
    monkeypatch.setattr(BM, "require_k_booked", REAL_K_BOOKED)            # on stand-in K rows
    monkeypatch.setattr(S, "permuted_labels", lambda inp, o: "permuted")
    monkeypatch.setattr(BM, "read_key", lambda *a, family, label_hash, **k: f"{family}|{label_hash}")
    used: dict[str, Any] = {}
    inner = BM.history_read

    def history(inp: Any, o: Any, *a: Any, **k: Any) -> Any:
        used.update(out=o, label_hash=k["label_hash"])
        return inner(inp, o, *a, **k)
    monkeypatch.setattr(BM, "history_read", history)
    assert S.main(["rehearse", "--registry", str(world.registry), "--ledger", str(out / "ledger.jsonl"), "--out",
                   str(out), "--stage-a", str(world.stage_a), "--synth", str(world.synth), "--prefix-n", "24"]) == 0
    assert used == {"out": "permuted", "label_hash": "REHEARSAL-PERMUTED|h"}
    assert [r["status"] for r in WN.read_ledger(out / "ledger.jsonl")] == ["started", WN.SCORING, WN.VERDICT]
    assert world.rows() == []
    # what it leaves behind says that it completed and holds no statistic
    assert sorted(p.name for p in out.iterdir()) == ["ledger.jsonl", "rehearsal.json"]
    assert set(json.loads((out / "rehearsal.json").read_text())) == {
        "completed", "commit", "inputs_sha256", "key", "prefix_n", "prefix_synth_n", "threads", "seconds"}
    assert "read" not in WN.read_ledger(out / "ledger.jsonl")[-1]["ref"]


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
    net = S.permuted_labels(inp, out)._a
    sign = np.where(net["atr"][:, 0] < 0, -1, 1)
    assert 0.2 < (sign < 0).mean() < 0.8                               # no class keeps its real average
    for f in ("r", "usd", "stress_atr", "stress_r"):
        assert np.array_equal(net[f], net["atr"]), f                     # one sign per event, on every net field
    assert (net["cost_r"] >= 0).all()
    got = np.abs(net["atr"][:, 0]).astype(int)
    cls = BM.feas_class(inp, with_side=False)
    assert sorted(got) == list(range(n)) and (got != np.arange(n)).mean() > 0.5
    assert (cls[got] == cls).all()
