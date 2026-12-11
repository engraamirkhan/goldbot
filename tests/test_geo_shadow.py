"""geo-v1 shadow bootstrap (quant ruling 2026-12-11 on the promotion deadlock; card section 11).

The deadlock: a refit with no parent and no prequential read held its model, the fine-tune said no_champion, and
nothing was ever served. The ruling's state machine: EMPTY -> SHADOW(sha) on the first refit that passes every
existing gate (no parent comparison); SHADOW -> CHAMPION at ONE fixed look, the first night the shadow sha's own
labelled admissible decisions reach PREQ_MIN_DAYS (20) session days and PREQ_MIN_N (200) rows, promoted only when
strictly above no-model and twin with coverage >= 0.80 and no suspension, else shadow_failed, never a second look;
at most MAX_SHADOW_ATTEMPTS (2) under one K, after which the run reports "bootstrap NULL (underpowered)". Champion
challengers keep the card rule plus the floors on the lineage prequential read. A parentless champion's revert closes
serving (EMPTY). The loop constants are one frozen record hashed into loop_sha with geo_demo.py.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.research import geo_demo as D
from goldbot.research import geo_loop as gl
from goldbot.research import geo_store as gs
from tests.test_geo_loop import (
    COLS,
    DAY,
    GOOD_PREQ,
    HISTORY,
    HISTORY_TRIAL,
    LOOP_SHA,
    NOW,
    ROOT_CUTOFF,
    Trainer,
    _demo,
    _finetune,
    _ns,
    _refit,
    _rollback,
    _root,
)

K_ID = str(HISTORY_TRIAL["config_hash"])


@pytest.fixture
def db(tmp_path) -> Database:
    return Database(tmp_path / "aux.db", "aux")


def _model(db: Database, seed: int = 1, parent: str | None = None) -> gs.GeoModel:
    """A stored artifact (not served)."""
    t = Trainer()
    heads = t.fit(HISTORY.assign(y=HISTORY["y"] * seed), np.ones(len(HISTORY)), init=None, params=None, seed=seed)
    m = gs.build(heads=heads, columns=COLS, parent_sha=parent, kind="refit", spec_version="geo-v1",
                 feature_version="f-test", data_cutoff_ns=_ns(ROOT_CUTOFF) + seed, rows_sha="r" * 64, seed=seed,
                 code_sha="c" * 40, report={})
    gs.put(db, m, now=NOW - 20 * DAY)
    return m


def _shadow(db: Database, seed: int = 1, *, at: pd.Timestamp = NOW - 30 * DAY) -> gs.GeoModel:
    m = _model(db, seed)
    gs.shadow(db, m.model_sha, k_id=K_ID, reason="test bootstrap", now=at,
              max_attempts=gl.LOOP.max_shadow_attempts)
    return m


def _read(n: int = 200, days: int = 20, *, model: float = 0.03, no_model: float = 0.0, twin: float = -0.01,
          coverage: float | None = 0.9) -> gl.PrequentialRead:
    return gl.PrequentialRead(n=n, days=days, model=model, no_model=no_model, twin=twin, coverage=coverage)


def _check(db: Database, read: gl.PrequentialRead | None) -> gl.GeoRun:
    return gl.shadow_check(db, read, now=NOW, booked_loop_sha=LOOP_SHA)


def _actions(db: Database) -> list[str]:
    with db.connection() as c:
        a = [r[0] for r in c.execute("SELECT action FROM geo_serving ORDER BY seq")]
        b = [r[0] for r in c.execute("SELECT action FROM geo_shadow ORDER BY seq")]
    return a + b


# ---------------------------------------------------------------------------------------------- EMPTY -> SHADOW
def test_the_first_refit_after_the_history_pass_writes_shadow_never_promote(db):
    run = _refit(db, _demo(60), gate_ok=True, trainer=Trainer(rounds=40))
    p = gs.serving(db)
    assert p is not None and p.state == "shadow" and p.model_sha == run.challenger_sha
    assert "promote" not in _actions(db) and _actions(db) == ["shadow"]
    assert "geo:shadow" in run.warnings and run.champion_sha is None


def test_a_first_refit_without_the_history_pass_writes_no_shadow(db):
    run = _refit(db, _demo(60), gate_ok=False, trainer=Trainer(rounds=40))
    assert gs.serving(db) is None and _actions(db) == [] and "geo:gate_not_pass" in run.warnings


def test_a_first_refit_with_a_block_under_30_rows_writes_no_shadow(db):
    run = _refit(db, _demo(60, n_block=10), gate_ok=True, trainer=Trainer(rounds=40))
    assert gs.serving(db) is None and any(w.startswith("oos:n=") for w in run.warnings)


def test_a_first_refit_under_the_coverage_floor_writes_no_shadow(db):
    demo = _demo(60)
    demo.loc[demo.index[-60:], ["x0", "x1"]] = np.nan             # the held-back block uncovered
    run = _refit(db, demo, gate_ok=True, trainer=Trainer(rounds=40))
    assert gs.serving(db) is None and any(w.startswith("geo:coverage") for w in run.warnings)


def test_the_weekly_refit_does_not_replace_a_shadow_before_its_look(db):
    m = _shadow(db)
    t = Trainer(rounds=40)
    run = _refit(db, _demo(60), gate_ok=True, trainer=t)
    assert run.not_started == ("shadow_pointer",) and t.calls == []
    p = gs.serving(db)
    assert p is not None and p.state == "shadow" and p.model_sha == m.model_sha


# ---------------------------------------------------------------------------------------------- what SHADOW does
def test_a_fine_tune_on_a_shadow_pointer_does_not_start(db):
    _shadow(db)
    t = Trainer()
    run = _finetune(db, _demo(60), t)
    assert run.not_started == ("shadow_pointer",) and t.calls == []


def test_a_shadow_has_no_revert(db):
    m = _shadow(db)
    run = _rollback(db, gl.HarmRead(n=500, e_vs_parent=99.0, delta_mean=-1.0, delta_se=0.01), now=NOW)
    p = gs.serving(db)
    assert p is not None and p.state == "shadow" and p.model_sha == m.model_sha
    assert "revert" not in _actions(db) and run.not_started == ("shadow_pointer",)


# ---------------------------------------------------------------------------------------------- SHADOW -> CHAMPION
@pytest.mark.parametrize(("n", "days"), [(199, 25), (400, 19), (199, 19)])
def test_the_shadow_check_below_either_floor_does_nothing(db, n, days):
    m = _shadow(db)
    run = _check(db, _read(n, days))
    p = gs.serving(db)
    assert p is not None and p.state == "shadow" and p.model_sha == m.model_sha and _actions(db) == ["shadow"]
    assert run.published == 0 and any(w.startswith("shadow:thin") for w in run.warnings)


def test_the_shadow_check_without_a_read_does_nothing(db):
    _shadow(db)
    _check(db, None)
    assert _actions(db) == ["shadow"]


def test_at_the_floors_a_shadow_strictly_above_both_comparators_is_promoted(db):
    m = _shadow(db)
    run = _check(db, _read(200, 20))
    p = gs.serving(db)
    assert p is not None and p.state == "champion" and p.model_sha == m.model_sha and p.action == "promote"
    assert run.published == 1 and run.prequential is not None and run.prequential.n == 200


@pytest.mark.parametrize("read", [
    _read(model=0.0, no_model=0.0),                      # ties no-model: not strictly above
    _read(model=0.02, twin=0.02),                        # ties twin
    _read(model=-0.01),                                  # below no-model
    _read(coverage=0.79),                                # under the coverage floor
    _read(coverage=None),                                # coverage unread
], ids=["tie_no_model", "tie_twin", "below", "coverage_0.79", "coverage_unread"])
def test_at_the_floors_a_shadow_that_does_not_beat_both_fails_and_gets_no_second_look(db, read):
    m = _shadow(db)
    run = _check(db, read)
    assert gs.serving(db) is None and _actions(db) == ["shadow", "shadow_failed"]
    assert "geo:shadow_failed" in run.warnings and run.published == 0
    _check(db, _read(400, 30))                                      # a later, better read: no second look
    assert gs.serving(db) is None and _actions(db) == ["shadow", "shadow_failed"]
    with pytest.raises(gs.GeoArtifactError, match="failed"):
        gs.shadow(db, m.model_sha, k_id=K_ID, reason="again", now=NOW, max_attempts=gl.LOOP.max_shadow_attempts)


def test_a_suspended_spec_is_never_promoted_from_shadow(db):
    m = _shadow(db)
    gs.suspend(db, m.model_sha, rule="e_process", detail="t", now=NOW)
    _check(db, _read(400, 30))
    assert gs.serving(db) is None and _actions(db) == ["shadow", "shadow_failed"]


# ---------------------------------------------------------------------------------------------- the attempt cap
def test_a_third_shadow_attempt_under_one_k_is_refused(db):
    for seed in (1, 2):
        m = _shadow(db, seed)
        gs.shadow_failed(db, m.model_sha, k_id=K_ID, reason="test", now=NOW)
    assert gs.shadow_attempts(db, K_ID) == 2
    third = _model(db, 3)
    with pytest.raises(gs.GeoArtifactError, match="attempt"):
        gs.shadow(db, third.model_sha, k_id=K_ID, reason="third", now=NOW, max_attempts=gl.LOOP.max_shadow_attempts)
    assert gs.shadow_attempts(db, "another-k") == 0


def test_after_two_failed_shadows_the_refit_stays_empty_and_reports_bootstrap_null(db):
    for seed in (1, 2):
        m = _shadow(db, seed)
        gs.shadow_failed(db, m.model_sha, k_id=K_ID, reason="test", now=NOW)
    t = Trainer(rounds=40)
    run = _refit(db, _demo(60), gate_ok=True, trainer=t)
    assert gs.serving(db) is None and t.calls == [] and run.not_started == ("bootstrap_null",)
    assert "bootstrap NULL (underpowered)" in run.warnings


def test_after_one_failed_shadow_the_next_refit_may_enter_shadow_once_more(db):
    m = _shadow(db)
    gs.shadow_failed(db, m.model_sha, k_id=K_ID, reason="test", now=NOW)
    run = _refit(db, _demo(60), gate_ok=True, trainer=Trainer(rounds=40))
    p = gs.serving(db)
    assert p is not None and p.state == "shadow" and p.model_sha == run.challenger_sha != m.model_sha


# ---------------------------------------------------------------------------------------------- CHAMPION challengers
@pytest.mark.parametrize(("n", "days"), [(199, 20), (200, 19)])
def test_a_thin_prequential_read_holds_a_challenger(n, days):
    oos = gl.GeoOos(n=60, days=5, model=0.05, parent=0.05)
    ok, why = gl.promote_or_hold(oos, gl.PrequentialRead(n=n, days=days, model=0.05, no_model=0.0, twin=-0.1))
    assert not ok and why.startswith("prequential:thin")


def test_a_fine_tune_challenger_with_a_thin_prequential_read_is_held(db):
    root = _root(db)
    run = _finetune(db, _demo(60), prequential=gl.PrequentialRead(n=199, days=20, model=0.05, no_model=0.0,
                                                                   twin=-0.1))
    p = gs.serving(db)
    assert run.published == 0 and any(w.startswith("prequential:thin") for w in run.warnings)
    assert p is not None and p.model_sha == root.model_sha


def test_the_good_prequential_read_of_the_loop_tests_meets_the_floors():
    assert GOOD_PREQ.n >= gl.LOOP.preq_min_n and GOOD_PREQ.days >= gl.LOOP.preq_min_days


def test_the_lineage_is_the_champion_and_its_parent_chain_only(db):
    a = _model(db, 1)
    b = _model(db, 2, parent=a.model_sha)
    c = _model(db, 3, parent=b.model_sha)
    other = _model(db, 4)
    assert gs.lineage(db, c.model_sha) == (c.model_sha, b.model_sha, a.model_sha)
    assert other.model_sha not in gs.lineage(db, c.model_sha)


def _dec(rows: list[tuple[str, int, float]]) -> pd.DataFrame:
    """(model sha, session-day offset from 2026-11-16, model value) -> the decisions frame the reads take."""
    out = []
    for i, (sha, day, v) in enumerate(rows):
        t = pd.Timestamp("2026-11-16 10:00", tz="UTC") + pd.Timedelta(days=day) + pd.Timedelta(minutes=i)
        out.append({"candidate_id": f"c{i}", "branch": "model", "model_sha": sha, "decision_ns": int(t.value),
                    "decided_ns": int(t.value), "read_rule": "engine_read-2", "v_model": v, "r_g0": 0.0,
                    "r_twin": -0.01, "d_g0": v, "x0": 1.0, "x1": 1.0})
    return pd.DataFrame(out)


def test_the_prequential_read_excludes_shas_outside_the_ancestry():
    dec = _dec([("a", d, 0.1) for d in range(5)] + [("x", d, -5.0) for d in range(5)])
    got = D.prequential(dec, shas={"a"}, now=pd.Timestamp("2026-12-01", tz="UTC"))
    assert got is not None and got.n == 5 and got.model == pytest.approx(0.1)


def test_the_prequential_read_keeps_the_last_20_distinct_session_days():
    weekdays = [d for d in range(40) if (pd.Timestamp("2026-11-16") + pd.Timedelta(days=d)).dayofweek < 5]
    dec = _dec([("a", d, float(i)) for i, d in enumerate(weekdays)])
    got = D.prequential(dec, shas={"a"}, now=pd.Timestamp("2027-01-01", tz="UTC"), market=("x0", "x1"))
    assert got is not None and got.days == 20 and got.n == 20 and got.coverage == pytest.approx(1.0)
    assert got.model == pytest.approx(np.mean(range(len(weekdays) - 20, len(weekdays))))


def test_the_shadow_look_reads_only_the_shadow_shas_decisions_after_its_shadow_row():
    dec = _dec([("s", d, 0.1) for d in range(30)])
    since = int((pd.Timestamp("2026-11-16", tz="UTC") + pd.Timedelta(days=10)).value)
    got = D.prequential(dec, shas={"s"}, since_ns=since, days=None, now=pd.Timestamp("2027-01-01", tz="UTC"))
    assert got is not None and got.n == 20


# ---------------------------------------------------------------------------------------------- rollback and loop_sha
def test_reverting_a_parentless_champion_leaves_serving_empty(db):
    m = _model(db)
    gs.promote(db, m.model_sha, reason="test", now=NOW - DAY)
    assert gs.revert(db, reason="harm", now=NOW) is None
    assert gs.serving(db) is None


def test_editing_kill_e_in_a_copy_changes_loop_sha(tmp_path, monkeypatch):
    names = {f.name for f in gl.LOOP_FILES}
    assert {"geo_loop.py", "geo_store.py", "geo_demo.py", "geo_constants.py"} <= names
    copies = []
    for f in gl.LOOP_FILES:
        c = tmp_path / f.name
        c.write_bytes(f.read_bytes())
        copies.append(c)
    monkeypatch.setattr(gl, "LOOP_FILES", tuple(copies))
    assert gl.loop_sha() == LOOP_SHA
    const = tmp_path / "geo_constants.py"
    text = const.read_text()
    pinned = f"kill_e: float = {gl.LOOP.kill_e!r}"
    assert pinned in text
    const.write_text(text.replace(pinned, f"kill_e: float = {gl.LOOP.kill_e + 5.0!r}"))
    assert gl.loop_sha() != LOOP_SHA


def test_the_loop_constants_are_the_rulings_and_the_sim_rung():
    c = gl.LOOP
    assert c.revert_e == c.kill_e and c.kill_e in (20.0, 25.0, 30.0, 40.0) and c.kill_z in (3.0, 3.25, 3.5)
    assert (c.kill_n, c.kill_delta, c.revert_min_n, c.harm_cap, c.bound_min_days) == (500, -0.05, 200, 16, 20)
    assert (c.preq_min_days, c.preq_min_n, c.max_shadow_attempts) == (20, 200, 2)
    assert (c.model_p, c.control_p, c.random_p) == (0.72, 0.20, 0.08)
    assert len(c.kill_sim_sha256) == 64
    assert D.LOOP is gl.LOOP and gl.REVERT_E == c.revert_e


def test_the_served_split_is_the_loop_constants():
    from goldbot.engine import geo_serve
    assert (geo_serve.MODEL_P, geo_serve.CONTROL_P, geo_serve.RANDOM_P) == (gl.LOOP.model_p, gl.LOOP.control_p,
                                                                             gl.LOOP.random_p)


# ---------------------------------------------------------------------------------------------- the kill latch (C4)
def test_after_the_kill_latch_the_refit_writes_no_shadow_and_reports_killed(db):
    """Code review S6 C4 (quant ruling: the kill latch is procedure-wide and terminal for the spec)."""
    gs.suspend(db, "x" * 64, rule="e_process", detail="t", now=NOW - DAY)
    t = Trainer(rounds=40)
    run = _refit(db, _demo(60), gate_ok=True, trainer=t)
    assert run.not_started == ("killed:2026-12-10",) and t.calls == [] and gs.serving(db) is None and _actions(db) == []


def test_after_the_kill_latch_no_shadow_can_be_written(db):
    m = _model(db)
    gs.suspend(db, m.model_sha, rule="delta_bound", detail="t", now=NOW - DAY)
    with pytest.raises(gs.GeoArtifactError, match="killed"):
        gs.shadow(db, m.model_sha, k_id=K_ID, reason="t", now=NOW, max_attempts=gl.LOOP.max_shadow_attempts)


def test_after_the_kill_latch_the_fine_tune_reports_killed(db):
    _root(db)
    gs.suspend(db, "x" * 64, rule="e_process", detail="t", now=NOW - DAY)
    assert _finetune(db, _demo(60)).not_started == ("killed:2026-12-10",)       # dated by the latch (S7 N3)


@pytest.mark.parametrize("job", ["geo_finetune", "geo_refit"])
def test_killed_is_a_terminal_warn_never_a_three_warn_fail_loop_inside_its_closure_week(job):
    """Inside the 7 days from the latch (S7 N3; the FAIL after them is tests/test_learning_contract.py)."""
    from goldbot.ops import learning_contract as LC
    prev = None
    for k in range(6):
        now = pd.Timestamp("2027-03-01 23:55", tz="UTC") + pd.Timedelta(days=k)
        result = {"rows_in": 0, "weights_changed": 0, "published": 0, "not_started": ["killed:2027-03-01"]}
        mark = LC.judge(job, result, prev, now)
        assert mark is not None and mark.status == "warn" and any("terminal" in z for z in mark.zero)
        prev = {**result, LC.CONTRACT_KEY: mark.model_dump(mode="json")}
