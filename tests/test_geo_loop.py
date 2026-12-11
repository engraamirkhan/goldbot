"""geo-v1 feedback loop (owner requirement 2026-12-11; geo-v1 architecture section 5 "Fine-tune", slice S2).

The model is S1's (goldbot/research/geo_v1.py, written in parallel), so these tests drive the loop with a small
LightGBM trainer that honours the `GeoTrainer` protocol; the loop's own rules (rows, drift, coverage, append-only,
L2 cap, promotion, rollback, freeze, report) are what is under test."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import lightgbm as lgb
import numpy as np
import pandas as pd
import pytest

from goldbot.data.timeutil import epoch_ns
from goldbot.db.connection import Database
from goldbot.research import geo_loop as gl
from goldbot.research import geo_store as gs
from goldbot.research.drift import reference_bins
from goldbot.research.registry import VERDICT

NOW = pd.Timestamp("2026-12-11 23:40", tz="UTC")       # S4 schedules the fine-tune at >= 23:35 UTC
DAY = pd.Timedelta(days=1)
COLS = ("x0", "x1")


def _ns(ts: pd.Timestamp) -> int:
    return int(epoch_ns(pd.DatetimeIndex([ts]))[0])


def _trees(model_str: str) -> int:
    return lgb.Booster(model_str=model_str).current_iteration()


class Trainer:
    """A stand-in for S1's trainer: one LightGBM head ("mean") on x0, x1. `value` scores a model's choice per row;
    by default it rewards the number of trees, so a fine-tuned child beats its parent unless a test says otherwise."""
    columns: tuple[str, ...] = COLS
    market_columns: tuple[str, ...] = COLS
    spec_version = "geo-v1"
    feature_version = "f-test"

    def __init__(self, *, lr: float | None = None, rounds: int | None = None, from_scratch: bool = False,
                 no_trees: bool = False, value: Callable[[Mapping[str, str], pd.DataFrame], np.ndarray] | None = None):
        self.lr, self.rounds, self.from_scratch, self.no_trees = lr, rounds, from_scratch, no_trees
        self._value = value
        self.calls: list[dict[str, Any]] = []

    def design(self, rows: pd.DataFrame) -> pd.DataFrame:
        return rows[list(COLS)].astype(float)

    def fit(self, rows: pd.DataFrame, weight: np.ndarray, *, init: Mapping[str, str] | None,
            params: gl.FitParams | None, seed: int) -> dict[str, str]:
        self.calls.append({"n": len(rows), "init": init is not None, "params": params})
        if self.no_trees and init is not None:
            return dict(init)
        p = params or gl.FitParams(num_boost_round=20, learning_rate=0.1, num_leaves=7, min_data_in_leaf=20)
        lgb_params = {"objective": "regression", "learning_rate": self.lr or p.learning_rate,
                      "num_leaves": p.num_leaves, "min_data_in_leaf": min(p.min_data_in_leaf, max(len(rows) // 4, 1)),
                      "verbose": -1, "seed": seed, "deterministic": True, "num_threads": 1}
        start = None if (init is None or self.from_scratch) else lgb.Booster(model_str=init["mean"])
        b = lgb.train(lgb_params, lgb.Dataset(self.design(rows), rows["y"].to_numpy(), weight=weight),
                      num_boost_round=self.rounds or p.num_boost_round, init_model=start)
        return {"mean": b.model_to_string()}

    def value(self, heads: Mapping[str, str], rows: pd.DataFrame) -> np.ndarray:
        if self._value is not None:
            return self._value(heads, rows)
        return np.full(len(rows), 0.001 * _trees(heads["mean"]))


def _rows(n: int, start: pd.Timestamp, end: pd.Timestamp, *, family: str = "box", arm: str = "A", seed: int = 0,
          shift: float = 0.0, covered: float = 1.0, read_rule: str | None = "engine_read-1") -> pd.DataFrame:
    """`covered`: the share of rows with every market column present (the first rows lose theirs)."""
    rng = np.random.default_rng(seed)
    t = pd.DatetimeIndex(np.linspace(_ns(start), _ns(end), n).astype("int64"), tz="UTC") if n else pd.DatetimeIndex(
        [], tz="UTC")
    x0 = rng.normal(size=n) + shift
    out = pd.DataFrame({"candidate_id": [f"{family}-{seed}-{i}" for i in range(n)], "family": family, "arm_id": arm,
                        "decided_ns": epoch_ns(t), "closed_ns": epoch_ns(t) + 3_600_000_000_000,
                        "read_rule": read_rule, "x0": x0, "x1": rng.normal(size=n),
                        "y": 0.3 * x0 + rng.normal(scale=0.2, size=n), "r_g0": 0.0, "r_twin": 0.0})
    out["taken"] = np.arange(n) % 3 != 0                       # every third candidate untaken
    out["served_role"] = np.where(np.arange(n) % 5 == 0, "skip", "model")    # and some skipped by the model
    out["fill_r"] = np.where(out["taken"], out["y"] - 0.05, np.nan)            # fill of the served template only
    missing = int(round((1 - covered) * n))
    out.loc[:missing - 1, ["x0", "x1"]] = np.nan
    return out


HISTORY = _rows(600, pd.Timestamp("2012-01-02", tz="UTC"), pd.Timestamp("2017-12-29", tz="UTC"), seed=99)
PROBE = _rows(200, pd.Timestamp("2015-01-02", tz="UTC"), pd.Timestamp("2015-06-30", tz="UTC"), seed=98)
ROOT_CUTOFF = NOW - 20 * DAY


@pytest.fixture
def db(tmp_path) -> Database:
    return Database(tmp_path / "aux.db", "aux")


def _root(db: Database, trainer: Trainer | None = None, *, served: bool = True) -> gs.GeoModel:
    t = trainer or Trainer()
    heads = t.fit(HISTORY, np.ones(len(HISTORY)), init=None, params=None, seed=1)
    m = gs.build(heads=heads, columns=COLS, parent_sha=None, kind="refit", spec_version="geo-v1",
                 feature_version="f-test", data_cutoff_ns=_ns(ROOT_CUTOFF), rows_sha=gs.rows_sha(HISTORY), seed=1,
                 code_sha="c" * 40, report={"reference_bins": reference_bins(t.design(HISTORY))})
    gs.put(db, m, now=NOW - 20 * DAY)
    if served:
        gs.promote(db, m.model_sha, reason="history gate", now=NOW - 20 * DAY)
    return m


def _demo(n_new: int, *, n_block: int = 60, shift: float = 0.0, covered: float = 1.0,
          family: str = "box", at: pd.Timestamp = NOW, n_old: int = 240) -> pd.DataFrame:
    """n_old rows closed before the root's cutoff (in the fine-tune window, not new), n_new rows closed between the
    root's cutoff and the held-back block, n_block rows in the 5 days before `at`."""
    old = _rows(n_old, ROOT_CUTOFF - 6 * DAY, ROOT_CUTOFF - 2 * DAY, family=family, seed=3)
    new = _rows(n_new, ROOT_CUTOFF + DAY, at - 8 * DAY, family=family, seed=1, shift=shift, covered=covered)
    block = _rows(n_block, at - 5 * DAY + pd.Timedelta(hours=1), at - pd.Timedelta(hours=3), family=family, seed=2)
    return pd.concat([old, new, block], ignore_index=True)


GOOD_PREQ = gl.PrequentialRead(n=400, days=20, model=0.02, no_model=-0.03, twin=-0.05)
LOOP_SHA = gl.loop_sha()


def _finetune(db: Database, demo: pd.DataFrame, trainer: Trainer | None = None, *, now: pd.Timestamp = NOW,
              seed: int = 3, prequential: gl.PrequentialRead | None = GOOD_PREQ,
              history: pd.DataFrame = HISTORY) -> gl.GeoRun:
    return gl.finetune(db, demo=demo, history=history, probe=PROBE, trainer=trainer or Trainer(), now=now, seed=seed,
                       code_sha="c" * 40, prequential=prequential, booked_loop_sha=LOOP_SHA)


def _rollback(db: Database, read: gl.HarmRead, *, now: pd.Timestamp) -> gl.GeoRun:
    return gl.rollback_check(db, read, now=now, booked_loop_sha=LOOP_SHA)


def _count(db: Database) -> int:
    with db.connection() as c:
        return int(c.execute("SELECT COUNT(*) FROM geo_models").fetchone()[0])


def test_29_new_rows_skips_with_warn_30_runs(db):
    _root(db)
    t29 = Trainer()
    r29 = _finetune(db, _demo(29), t29)
    assert r29.status == "WARN" and "geo:no_update" in r29.warnings and t29.calls == []
    assert r29.published == 0 and r29.weights_changed == 0 and r29.families == {"box": 29}
    t30 = Trainer()
    r30 = _finetune(db, _demo(30), t30)
    assert len(t30.calls) == 1 and t30.calls[0]["init"] and t30.calls[0]["params"] == gl.FINETUNE
    assert r30.rows_used.new_demo == 30


def test_a_family_under_30_new_rows_is_left_out_while_another_runs(db):
    _root(db)
    demo = pd.concat([_demo(40), _demo(10, n_block=0, family="channel", n_old=0)], ignore_index=True)
    run = _finetune(db, demo)
    assert run.families == {"box": 40, "channel": 10} and run.families_skipped == ("channel",)
    assert run.rows_used.new_demo == 40


def test_psi_0_25_runs_above_skips(db):
    assert not gl.drift_skips(0.25) and gl.drift_skips(0.2501)
    _root(db)
    t = Trainer()
    run = _finetune(db, _demo(60, shift=4.0, n_old=0), t)
    assert run.status == "WARN" and "geo:drift" in run.warnings and t.calls == []
    assert run.max_psi is not None and run.max_psi > 0.25 and any(s.startswith("drift:") for s in run.not_started)


def test_a_champion_without_reference_bins_skips_the_fine_tune(db):
    t = Trainer()
    heads = Trainer().fit(HISTORY, np.ones(len(HISTORY)), init=None, params=None, seed=1)
    m = gs.build(heads=heads, columns=COLS, parent_sha=None, kind="refit", spec_version="geo-v1",
                 feature_version="f-test", data_cutoff_ns=_ns(ROOT_CUTOFF), rows_sha="r", seed=1, code_sha="c",
                 report={})
    gs.put(db, m, now=NOW)
    gs.promote(db, m.model_sha, reason="x", now=NOW - 20 * DAY)
    run = _finetune(db, _demo(60), t)
    assert "drift:no_reference" in run.not_started and t.calls == []


def test_coverage_0_79_skips_with_warn_0_80_runs(db):
    _root(db)
    t = Trainer()
    run = _finetune(db, _demo(300, covered=0.79, n_old=0), t)
    assert run.status == "WARN" and "geo:coverage" in run.warnings and t.calls == []
    assert run.features.coverage == pytest.approx((237 + 60) / 360)       # over every admissible row
    t80 = Trainer()
    run80 = _finetune(db, _demo(300, covered=0.80, n_old=0), t80)
    assert len(t80.calls) == 1 and "geo:coverage" not in run80.warnings


def test_coverage_is_the_mean_non_null_share_of_the_market_columns():
    rows = pd.DataFrame({"x0": [1.0, np.nan, 1.0, np.nan], "x1": [1.0, 1.0, np.nan, np.nan]})
    assert gl.coverage(rows, COLS) == pytest.approx((1 + 0.5 + 0.5 + 0) / 4)


def test_demo_rows_before_nominal_from_or_without_a_pit_snapshot_never_enter_the_fit_or_coverage(db):
    _root(db)
    early = _rows(50, gl.NOMINAL_FROM - 3 * DAY, gl.NOMINAL_FROM - pd.Timedelta(hours=2), seed=11, covered=0.0)
    no_pit = _rows(70, ROOT_CUTOFF + DAY, NOW - 8 * DAY, seed=12, read_rule=None, covered=0.0)
    old_rule = _rows(30, ROOT_CUTOFF + DAY, NOW - 8 * DAY, seed=13, read_rule="minute_read-0")
    rule2 = _rows(40, ROOT_CUTOFF + DAY, NOW - 8 * DAY, seed=14, read_rule="engine_read-2")
    t = Trainer()
    run = _finetune(db, pd.concat([_demo(60), early, no_pit, old_rule, rule2], ignore_index=True), t)
    assert run.features.labels == 360 + 50 + 70 + 30 + 40
    assert run.features.admissible == 360 + 40 and run.features.with_features == 400
    assert run.features.coverage == pytest.approx(1.0) and "geo:coverage" not in run.warnings
    assert run.rows_used.new_demo == 100 and t.calls[0]["n"] == 2 * (240 + 100)


def test_every_run_states_with_features_over_admissible_and_admissible_over_labels(db):
    _root(db)
    demo = pd.concat([_demo(100, covered=0.9), _rows(40, ROOT_CUTOFF + DAY, NOW - 8 * DAY, seed=12, read_rule=None)],
                     ignore_index=True)
    run = _finetune(db, demo)
    f = run.features
    assert (f.labels, f.admissible, f.with_features) == (440, 400, 390)
    assert f.with_features_share == pytest.approx(390 / 400) and f.admissible_share == pytest.approx(400 / 440)
    dumped = run.model_dump()["features"]
    assert dumped["with_features_share"] == f.with_features_share and dumped["admissible_share"] == f.admissible_share
    none = _finetune(Database(db.path.with_name("other.db"), "aux"), demo)
    assert none.not_started == ("no_champion",) and none.features.labels == 440


def test_l2_move_capped_at_20_percent(db):
    root = _root(db)
    big = Trainer(lr=1.0, rounds=30)
    run = _finetune(db, _demo(300), big)
    assert run.l2_move is not None and run.l2_move > gl.L2_MOVE_CAP
    assert run.shrink is not None and 0 < run.shrink < 1
    child = gs.load(db, run.challenger_sha or "")
    X = big.design(PROBE)
    assert gl.l2_move(root.heads()["mean"], child.heads()["mean"], X) == pytest.approx(gl.L2_MOVE_CAP, rel=1e-6)


def test_a_small_move_is_not_shrunk(db):
    _root(db)
    run = _finetune(db, _demo(300))
    assert run.l2_move is not None and run.l2_move <= gl.L2_MOVE_CAP and run.shrink == 1.0


def test_challenger_worse_by_more_than_0_01_r_is_not_promoted():
    """Signed card ruling 5: within PARENT_TOL (0.01 R) of the parent on the held-back block promotes."""
    assert gl.PARENT_TOL == 0.01
    assert not gl.promote_or_hold(gl.GeoOos(n=60, days=5, model=0.089, parent=0.1), GOOD_PREQ)[0]
    assert gl.promote_or_hold(gl.GeoOos(n=60, days=5, model=0.0905, parent=0.1), GOOD_PREQ)[0]
    assert gl.promote_or_hold(gl.GeoOos(n=60, days=5, model=0.1, parent=0.1), GOOD_PREQ)[0]


def test_no_model_and_twin_are_judged_on_the_20_day_prequential_score_not_the_block():
    oos = gl.GeoOos(n=60, days=5, model=0.2, parent=0.1)
    assert not gl.promote_or_hold(oos, gl.PrequentialRead(n=400, days=20, model=0.0, no_model=0.0, twin=-0.1))[0]
    assert not gl.promote_or_hold(oos, gl.PrequentialRead(n=400, days=20, model=0.0, no_model=-0.1, twin=0.0))[0]
    assert gl.promote_or_hold(gl.GeoOos(n=60, days=5, model=0.2, parent=None), GOOD_PREQ)[0]


def test_no_prequential_read_holds():
    ok, why = gl.promote_or_hold(gl.GeoOos(n=60, days=5, model=1.0, parent=0.0), None)
    assert not ok and why == "no_prequential"


def test_a_finetune_without_a_prequential_read_is_held(db):
    root = _root(db)
    run = _finetune(db, _demo(60), prequential=None)
    assert run.published == 0 and "no_prequential" in run.warnings
    p = gs.serving(db)
    assert p is not None and p.model_sha == root.model_sha


def test_a_held_back_block_under_30_rows_holds():
    ok, why = gl.promote_or_hold(gl.GeoOos(n=29, days=4, model=1.0, parent=0.0), GOOD_PREQ)
    assert not ok and "oos:n" in why


def test_block_scores_come_from_replay_labels_and_fills_are_reported_apart(db):
    _root(db)
    seen: list[pd.DataFrame] = []

    def value(heads: Mapping[str, str], rows: pd.DataFrame) -> np.ndarray:
        seen.append(rows)
        return np.full(len(rows), 0.001 * _trees(heads["mean"]))

    demo = _demo(60)
    run = _finetune(db, demo, Trainer(value=value))
    block = demo.iloc[-60:]
    assert run.oos is not None and run.oos.model == pytest.approx(0.001 * 70)          # trainer.value, never fill_r
    assert run.oos.fill_n == int(block["taken"].sum())
    assert run.oos.fill_mean == pytest.approx(block.loc[block["taken"], "fill_r"].mean())


def test_the_demo_frame_includes_untaken_and_model_skipped_candidates(db):
    _root(db)
    demo = _demo(60)
    assert (~demo["taken"]).any() and (demo["served_role"] == "skip").any()
    t = Trainer()
    run = _finetune(db, demo, t)
    assert t.calls[0]["n"] == 2 * 300 and run.oos is not None and run.oos.n == 60
    taken_only = _finetune(db, demo[demo["taken"] & (demo["served_role"] != "skip")], Trainer(),
                           now=NOW + DAY)
    assert "geo:taken_only" in taken_only.warnings


def test_challenger_that_loses_to_the_parent_on_the_block_is_stored_but_not_served(db):
    root = _root(db)
    worse = Trainer(value=lambda heads, rows: np.full(len(rows), -0.001 * _trees(heads["mean"])))
    run = _finetune(db, _demo(60), worse)
    assert run.published == 0 and run.weights_changed == 0 and run.status == "WARN" and "geo:held" in run.warnings
    assert run.challenger_sha is not None and run.challenger_weights_changed > 0
    p = gs.serving(db)
    assert p is not None and p.model_sha == root.model_sha
    assert run.oos is not None and run.oos.parent is not None and run.oos.model < run.oos.parent


def test_every_run_reports_rows_used_weights_changed_and_scores_against_no_model_twin_and_parent(db):
    root = _root(db)
    run = _finetune(db, _demo(60))
    assert run.status == "ok" and run.published == 1 and run.weights_changed > 0
    assert run.rows_used.new_demo == 60 and run.rows_used.demo_total == 300 and run.rows_used.history == 300
    assert run.rows_in == 600 and 0 < run.trees_added <= gl.FINETUNE.num_boost_round
    oos = run.oos
    assert oos is not None and oos.n == 60 and oos.parent is not None
    assert oos.vs_parent == pytest.approx(oos.model - oos.parent)
    pre = run.prequential
    assert pre is not None and pre.vs_no_model == pytest.approx(0.05) and pre.vs_twin == pytest.approx(0.07)
    p = gs.serving(db)
    assert p is not None and p.model_sha == run.served_sha == run.challenger_sha != root.model_sha
    assert run.champion_sha == root.model_sha


def test_the_held_back_block_is_never_trained_on(db):
    _root(db)
    t = Trainer()
    _finetune(db, _demo(60, n_block=80), t)
    assert t.calls[0]["n"] == 600                     # 300 demo rows before the block + 300 history rows, 1:1


def test_zero_weights_changed_reports_warn(db):
    _root(db)
    run = _finetune(db, _demo(60), Trainer(no_trees=True))
    assert run.trees_added == 0 and run.weights_changed == 0 and run.status == "WARN"
    assert "geo:no_weights_changed" in run.warnings and run.published == 0


def test_rerun_of_same_slot_writes_no_second_artifact(db):
    _root(db)
    worse = Trainer(value=lambda heads, rows: np.full(len(rows), -0.001 * _trees(heads["mean"])))
    first = _finetune(db, _demo(60), worse)
    n = _count(db)
    again = Trainer()
    second = _finetune(db, _demo(60), again, now=NOW + pd.Timedelta(minutes=5))
    assert _count(db) == n and again.calls == [] and "slot:already_run" in second.not_started
    assert second.challenger_sha == first.challenger_sha and second.status == "WARN"


def test_a_fit_that_rewrites_the_parents_trees_is_refused(db):
    root = _root(db)
    run = _finetune(db, _demo(60), Trainer(from_scratch=True))
    assert "finetune:not_append_only" in run.not_started and run.published == 0
    p = gs.serving(db)
    assert p is not None and p.model_sha == root.model_sha


def test_more_than_50_appended_trees_is_refused(db):
    _root(db)
    run = _finetune(db, _demo(60), Trainer(rounds=51))
    assert "finetune:trees>50" in run.not_started and run.published == 0


def test_training_mix_is_demo_history_1_to_1_with_30_day_half_life_and_arm_shrink():
    demo = pd.concat([_rows(1, NOW - DAY, NOW - DAY, arm="A", seed=1),
                      _rows(1, NOW - 31 * DAY, NOW - 31 * DAY, arm="A", seed=2),
                      _rows(100, NOW - DAY, NOW - DAY, arm="B", seed=3)], ignore_index=True)
    rows, w, used = gl.training_mix(demo, HISTORY, now=NOW, seed=0)
    assert used.history == len(demo) == used.demo_total
    d, h = w[:len(demo)], w[len(demo):]
    assert h.sum() == pytest.approx(d.sum())
    assert d[1] / d[0] == pytest.approx(0.5)                                     # 30 days older: half the weight
    a_shrink, b_shrink = 2 / (2 + 100), 100 / (100 + 100)
    assert d[2] / d[0] == pytest.approx(b_shrink / a_shrink)                     # shrink toward the family, k = 100
    assert set(rows["family"]) == {"box"}


def test_rollback_drops_appended_trees(db):
    root = _root(db)
    run = _finetune(db, _demo(60))
    assert run.published == 1
    rb = _rollback(db, gl.HarmRead(n=50, e_vs_parent=gl.LOOP.revert_e + 1.0, delta_mean=None, delta_se=None), now=NOW + DAY)
    assert rb.status == "WARN" and "geo:reverted" in rb.warnings
    p = gs.serving(db)
    assert p is not None and p.model_sha == root.model_sha
    child = lgb.Booster(model_str=gs.load(db, run.challenger_sha or "").heads()["mean"])
    parent = lgb.Booster(model_str=root.heads()["mean"])
    X = Trainer().design(PROBE)
    assert np.allclose(child.predict(X, num_iteration=parent.current_iteration()), parent.predict(X))


def test_the_day_bound_reverts_from_200_rows_and_not_before(db):
    _root(db)
    _finetune(db, _demo(60))
    def read(n: int) -> gl.HarmRead:
        return gl.HarmRead(n=n, days=gl.LOOP.bound_min_days, e_vs_parent=1.0, delta_mean=-0.2, delta_se=0.05)

    assert _rollback(db, read(199), now=NOW).status == "ok"
    rb = _rollback(db, read(200), now=NOW)
    assert "geo:reverted" in rb.warnings


def test_no_harm_keeps_serving(db):
    _root(db)
    run = _finetune(db, _demo(60))
    rb = _rollback(db, gl.HarmRead(n=500, e_vs_parent=gl.LOOP.revert_e, delta_mean=-0.05, delta_se=0.0), now=NOW)
    assert rb.status == "ok" and rb.served_sha == run.challenger_sha


def test_two_reverts_in_7_days_freeze_and_fail(db):
    _root(db)
    harm = gl.HarmRead(n=50, e_vs_parent=gl.LOOP.revert_e + 5.0, delta_mean=None, delta_se=None)
    _finetune(db, _demo(60, at=NOW - 3 * DAY), now=NOW - 3 * DAY, seed=3)
    first = _rollback(db, harm, now=NOW - 2 * DAY)
    assert first.status == "WARN"
    run = _finetune(db, _demo(60), seed=4)
    assert run.published == 1
    second = _rollback(db, harm, now=NOW + pd.Timedelta(hours=1))
    assert second.status == "FAIL" and "geo:frozen_weekly_only" in second.warnings
    p = gs.serving(db)
    assert p is not None and p.weekly_only
    t = Trainer()
    after = _finetune(db, _demo(60), t, now=NOW + DAY, seed=5)
    assert after.not_started[0].startswith("weekly_only:") and t.calls == []
    # S7 N5: the reason is always dated with the freeze day, never a bare `weekly_only`
    assert after.not_started[0] == f"weekly_only:{NOW + pd.Timedelta(hours=1):%Y-%m-%d}"


def test_finetune_without_a_served_model_does_not_start(db):
    _root(db, served=False)
    run = _finetune(db, _demo(60))
    assert run.not_started == ("no_champion",) and run.status == "WARN"


def test_a_suspended_model_is_not_fine_tuned(db):
    root = _root(db)
    gs.suspend(db, root.model_sha, rule="kill_e", detail="e=21", now=NOW)
    t = Trainer()
    run = _finetune(db, _demo(60), t)
    assert run.not_started == ("killed:2026-12-11",) and t.calls == []


HISTORY_TRIAL = {"ts": "2026-12-12T00:00:00Z", "config_hash": "geo-v1-history", "status": "evaluated"}


def _registry(decision: str | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = [dict(HISTORY_TRIAL)]
    if decision is not None:
        rows.append({"status": VERDICT, "decision": decision, "ts": "2026-12-12T01:00:00Z", "config_hash": "v",
                     "verdict_of": {"ts": HISTORY_TRIAL["ts"], "config_hash": HISTORY_TRIAL["config_hash"]}})
    return rows


READ_KEY, SPEC_SHA = "geo-v1:history:2014-17", "s" * 64


def _gate(db: Database, verdict: gs.Verdict | None = "PASS", *, read_key: str = READ_KEY,
          spec_sha: str = SPEC_SHA) -> dict[str, Any]:
    """The refit's gate inputs: a read ledger beside aux.db with the history read's completion row (none for None)."""
    ledger = db.path.parent / "window_reads.jsonl"
    if verdict is not None and not ledger.exists():
        gs.record_history_read_done(ledger, gs.GeoReadDone(read_key=read_key, spec_sha=spec_sha, verdict=verdict,
                                                           gate_sha="g" * 64, written_ns=1))
    return {"read_ledger": ledger, "booked_read_key": READ_KEY, "booked_spec_sha": SPEC_SHA}


def _refit(db: Database, demo: pd.DataFrame, *, gate_ok: bool, trainer: Trainer | None = None,
           now: pd.Timestamp = NOW) -> gl.GeoRun:
    return gl.refit(db, demo=demo, history=HISTORY, probe=PROBE, trainer=trainer or Trainer(), now=now, seed=5,
                    code_sha="c" * 40, registry_rows=_registry("continue" if gate_ok else "stop"),
                    history_trial=HISTORY_TRIAL, prequential=GOOD_PREQ, booked_loop_sha=LOOP_SHA, **_gate(db))


def test_weekly_refit_without_a_gate_pass_is_stored_but_not_served(db):
    root = _root(db)
    run = _refit(db, _demo(60), gate_ok=False)
    assert run.published == 0 and "geo:gate_not_pass" in run.warnings
    p = gs.serving(db)
    assert p is not None and p.model_sha == root.model_sha


def test_weekly_refit_fits_from_scratch_on_history_and_all_demo_and_clears_weekly_only(db):
    root = _root(db)
    gs.freeze(db, reason="2 reverts in 7 days", now=NOW)
    t = Trainer(rounds=40)
    run = _refit(db, _demo(60), gate_ok=True, trainer=t)
    assert not t.calls[0]["init"] and t.calls[0]["n"] == len(HISTORY) + 300
    assert run.status == "ok" and run.published == 1 and run.rows_used.history == len(HISTORY)
    m = gs.load(db, run.challenger_sha or "")
    assert m.kind == "refit" and m.parent_sha == root.model_sha and "reference_bins" in m.report
    p = gs.serving(db)
    assert p is not None and p.model_sha == m.model_sha and not p.weekly_only


def test_a_refit_runs_even_when_features_drift(db):
    _root(db)
    t = Trainer(rounds=40)
    run = _refit(db, _demo(60, shift=4.0), gate_ok=True, trainer=t)
    assert len(t.calls) == 1 and not any(s.startswith("drift:") for s in run.not_started)


def test_a_trade_still_open_at_the_run_is_neither_trained_on_nor_scored(db):
    _root(db)
    demo = _demo(60)
    still_open = _rows(10, NOW - pd.Timedelta(hours=2), NOW - pd.Timedelta(hours=1), seed=7)
    still_open["closed_ns"] = _ns(NOW + pd.Timedelta(hours=1))
    run = _finetune(db, pd.concat([demo, still_open], ignore_index=True))
    assert run.oos is not None and run.oos.n == 60


def test_an_empty_demo_set_does_not_start(db):
    _root(db)
    run = _finetune(db, _demo(0, n_block=0, n_old=0))
    assert run.not_started == ("no_demo_rows",) and run.status == "WARN"


class NoWalkForward(Trainer):
    def walk_forward(self, *a: Any, **k: Any) -> Any:
        raise AssertionError("refit must never run the walk-forward")


@pytest.mark.parametrize(("decision", "served"), [(None, False), ("inconclusive", False), ("stop", False),
                                                  ("continue", True)])
def test_refit_reads_the_recorded_history_verdict_and_never_calls_the_walk_forward(db, decision, served):
    root = _root(db)
    run = gl.refit(db, demo=_demo(60), history=HISTORY, probe=PROBE, trainer=NoWalkForward(rounds=40), now=NOW,
                   seed=5, code_sha="c", registry_rows=_registry(decision), history_trial=HISTORY_TRIAL,
                   prequential=GOOD_PREQ, booked_loop_sha=LOOP_SHA, **_gate(db))
    assert run.published == int(served) and run.champion_sha == root.model_sha
    assert ("geo:gate_not_pass" in run.warnings) is not served


def test_refit_history_weights_sum_to_the_demo_weights(db):
    _root(db)

    class Weights(Trainer):
        w: np.ndarray

        def fit(self, rows: pd.DataFrame, weight: np.ndarray, *, init: Mapping[str, str] | None,
                params: gl.FitParams | None, seed: int) -> dict[str, str]:
            self.w = weight
            return super().fit(rows, weight, init=init, params=params, seed=seed)

    t = Weights(rounds=40)
    _refit(db, _demo(60), gate_ok=True, trainer=t)
    n_hist = len(HISTORY)
    assert t.w[-n_hist:].sum() == pytest.approx(t.w[:-n_hist].sum())
    assert np.allclose(t.w[-n_hist:], t.w[-1])


def test_refit_reference_bins_come_from_its_demo_rows_from_500_on(db):
    _root(db)
    run = _refit(db, _demo(600), gate_ok=True, trainer=Trainer(rounds=40))
    ref = gs.load(db, run.challenger_sha or "").report["reference_bins"]
    assert ref["x0"]["n"] == 840 and run.reference_source == "demo"


def test_refit_reference_bins_fall_back_to_2017_history_under_500_demo_rows(db):
    _root(db)
    run = _refit(db, _demo(60), gate_ok=True, trainer=Trainer(rounds=40))
    ref = gs.load(db, run.challenger_sha or "").report["reference_bins"]
    n_2017 = int((HISTORY["decided_ns"] >= _ns(pd.Timestamp("2017-01-01", tz="UTC"))).sum())
    assert 0 < n_2017 < len(HISTORY) and ref["x0"]["n"] == n_2017 and run.reference_source == "history:2017"


def test_a_stationary_2026_demo_sample_does_not_trip_psi_after_a_refit(db):
    shifted = HISTORY.assign(x0=HISTORY["x0"] + 1.5)
    t = Trainer()
    heads = t.fit(shifted, np.ones(len(shifted)), init=None, params=None, seed=1)
    m = gs.build(heads=heads, columns=COLS, parent_sha=None, kind="refit", spec_version="geo-v1",
                 feature_version="f-test", data_cutoff_ns=_ns(ROOT_CUTOFF), rows_sha="r", seed=1, code_sha="c",
                 report={"reference_bins": reference_bins(t.design(shifted))})
    gs.put(db, m, now=NOW - 20 * DAY)
    gs.promote(db, m.model_sha, reason="history gate", now=NOW - 20 * DAY)
    assert "geo:drift" in _finetune(db, _demo(600), history=shifted).warnings      # history-built bins: trips
    gl.refit(db, demo=_demo(600), history=shifted, probe=PROBE, trainer=Trainer(rounds=40), now=NOW, seed=5,
             code_sha="c", registry_rows=_registry("continue"), history_trial=HISTORY_TRIAL,
             prequential=GOOD_PREQ, booked_loop_sha=LOOP_SHA, **_gate(db))
    later = _demo(600, at=NOW + 7 * DAY)
    later = later.assign(x0=np.random.default_rng(5).normal(size=len(later)))
    run = _finetune(db, later, history=shifted, now=NOW + 7 * DAY)
    assert run.max_psi is not None and run.max_psi <= gl.PSI_SKIP and "geo:drift" not in run.warnings


def test_a_parent_predicting_about_zero_can_still_move():
    zero = HISTORY.assign(y=0.0)
    t = Trainer()
    parent = t.fit(zero, np.ones(len(zero)), init=None, params=None, seed=1)["mean"]
    child = t.fit(HISTORY, np.ones(len(HISTORY)), init={"mean": parent}, params=gl.FINETUNE, seed=1)["mean"]
    X = t.design(PROBE)
    move = gl.l2_move(parent, child, X)
    assert np.isfinite(move) and move > 0
    heads, _, added, _, shrink, changed = gl._append_and_cap({"mean": parent}, {"mean": child}, X)
    assert heads is not None and added > 0 and 0 < shrink <= 1 and changed > 0


def test_editing_geo_loop_makes_finetune_refuse(db, tmp_path, monkeypatch):
    _root(db)
    copies = []
    for f in gl.LOOP_FILES:
        c = tmp_path / f.name
        c.write_bytes(f.read_bytes())
        copies.append(c)
    monkeypatch.setattr(gl, "LOOP_FILES", tuple(copies))
    assert gl.loop_sha() == LOOP_SHA
    copies[0].write_bytes(copies[0].read_bytes() + b"# edited\n")
    t = Trainer()
    run = _finetune(db, _demo(60), t)
    assert run.status == "FAIL" and run.not_started == ("loop_sha:mismatch",) and t.calls == []
    assert _rollback(db, gl.HarmRead(n=1, e_vs_parent=99.0, delta_mean=None, delta_se=None), now=NOW).status == "FAIL"
    p = gs.serving(db)
    assert p is not None and p.action == "promote"                       # the refused rollback re-pointed nothing


def _refit_with(db: Database, gate: dict[str, Any]) -> gl.GeoRun:
    return gl.refit(db, demo=_demo(60), history=HISTORY, probe=PROBE, trainer=Trainer(rounds=40), now=NOW, seed=5,
                    code_sha="c", registry_rows=_registry("continue"), history_trial=HISTORY_TRIAL,
                    prequential=GOOD_PREQ, booked_loop_sha=LOOP_SHA, **gate)


@pytest.mark.parametrize("verdict", ["ABSTAIN", "NULL", "NOT_READY", "HARMFUL", None])
def test_refit_never_serves_on_abstain_null_not_ready_or_harmful_even_if_registry_says_continue(db, verdict):
    root = _root(db)
    run = _refit_with(db, _gate(db, verdict))
    assert run.published == 0 and "geo:gate_not_pass" in run.warnings
    p = gs.serving(db)
    assert p is not None and p.model_sha == root.model_sha


@pytest.mark.parametrize("field", ["read_key", "spec_sha"])
def test_a_completion_row_with_another_read_key_or_spec_sha_refuses(db, field):
    _root(db)
    gate = _gate(db, "PASS", **{field: "other"})
    ok, why = gs.history_read_passed(gate["read_ledger"], read_key=READ_KEY, spec_sha=SPEC_SHA)
    assert not ok and ("read_key" in why or "spec_sha" in why)
    assert _refit_with(db, gate).published == 0


def test_a_pass_completion_row_and_a_continue_verdict_serve(db):
    _root(db)
    ok, why = gs.history_read_passed(_gate(db, "PASS")["read_ledger"], read_key=READ_KEY, spec_sha=SPEC_SHA)
    assert ok, why
    assert _refit_with(db, _gate(db)).published == 1


def test_the_history_read_completes_once(db):
    ledger = _gate(db, "PASS")["read_ledger"]
    with pytest.raises(ValueError, match="already"):
        gs.record_history_read_done(ledger, gs.GeoReadDone(read_key=READ_KEY, spec_sha=SPEC_SHA, verdict="NULL",
                                                           gate_sha="g" * 64, written_ns=2))


# ---------------------------------------------------------------------------------------------- empty labels (C2)
def _empty_demo(tmp_path) -> pd.DataFrame:
    """What geo_jobs hands the loop on a night with no template labels yet: `load_demo` on an empty aux.db."""
    from goldbot.research import geo_demo as D
    demo, counts = D.load_demo(Database.open(tmp_path / "empty", "aux"), now=NOW, brokers=("icm",), bases={})
    assert demo.empty and counts["labels"] == 0
    return demo


def test_a_fine_tune_with_no_template_labels_reports_warn_not_an_error(db, tmp_path):
    """Code review S6 C2: an empty geo_template_labels gave a frame without closed_ns and _admissible raised."""
    _root(db)
    run = _finetune(db, _empty_demo(tmp_path))
    assert run.status == "WARN" and run.published == 0 and run.features.labels == 0


def test_a_refit_with_no_template_labels_reports_warn_not_an_error(db, tmp_path):
    run = _refit(db, _empty_demo(tmp_path), gate_ok=True)
    assert run.status == "WARN" and run.published == 0 and gs.serving(db) is None


# ---------------------------------------------------------------------------------------------- the freeze gate (C5)
def test_a_frozen_fine_tune_names_the_freeze_day(db):
    """Code review S6 C5: the pre-registered freeze after two reverts is a wait, dated so the contract can gate it."""
    _root(db)
    harm = gl.HarmRead(n=50, e_vs_parent=gl.LOOP.revert_e + 5.0, delta_mean=None, delta_se=None)
    _finetune(db, _demo(60, at=NOW - 3 * DAY), now=NOW - 3 * DAY, seed=3)
    _rollback(db, harm, now=NOW - 2 * DAY)
    _finetune(db, _demo(60), seed=4)
    _rollback(db, harm, now=NOW + pd.Timedelta(hours=1))
    p = gs.serving(db)
    assert p is not None and p.weekly_only and p.frozen_ns == int((NOW + pd.Timedelta(hours=1)).value)
    after = _finetune(db, _demo(60), Trainer(), now=NOW + DAY, seed=5)
    assert after.not_started == (f"weekly_only:{(NOW + pd.Timedelta(hours=1)).date():%Y-%m-%d}",)


def test_the_freeze_is_gated_for_7_days_then_warns():
    from datetime import date

    from goldbot.ops import learning_contract as LC
    job = LC.LEARNING_JOBS["geo_finetune"]
    out = LC.Output(rows=0, weights=0, published=0, not_started=("weekly_only:2027-03-01",))
    assert job.gate(out, date(2027, 3, 8)) == "gated until 2027-03-08"
    assert job.gate(out, date(2027, 3, 9)) is None
    assert job.gate(LC.Output(not_started=("weekly_only:not-a-day",)), date(2027, 3, 2)) is None
