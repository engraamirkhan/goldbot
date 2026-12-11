"""geo-v1 kill clause 2 and revert clause 2 (quant S6 ruling Q1, card sections 8 and 10): the mean delta against G0
trips only when n >= its floor, m < KILL_DELTA (-0.05 R) AND m + KILL_Z x SE_day < 0, SE_day the day-clustered
standard error sqrt(sum_d (S_d - n_d m)^2) / n. The rolling 200-row revert window is gone: the revert reads the served
sha's own rows since its pointer row, cumulatively. Quant S7 ruling: both read the capped harm stream (HARM_CAP rows a
session day, the lowest sha256(candidate_id)) and clause 2 also needs BOUND_MIN_DAYS distinct session days."""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.research import geo_demo as D
from goldbot.research import geo_loop as gl
from goldbot.research import geo_store as gs
from tests.test_geo_loop import NOW, _demo, _finetune, _rollback, _root

DAY0 = pd.Timestamp("2026-11-16 10:00", tz="UTC")
CUTOFF = pd.Timestamp("2027-03-01", tz="UTC")


def _rows(day_values: list[list[float]], *, sha: str = "m" * 64, start: pd.Timestamp = DAY0) -> pd.DataFrame:
    """One session day per inner list (weekdays only), its rows 10 minutes apart: the decisions frame the reads take."""
    out, k, day = [], 0, start
    for vals in day_values:
        while day.dayofweek >= 5:
            day += pd.Timedelta(days=1)
        for j, v in enumerate(vals):
            t = int((day + pd.Timedelta(minutes=10 * j)).value)
            out.append({"candidate_id": f"c{k}", "branch": "model", "model_sha": sha, "decision_ns": t,
                        "decided_ns": t, "read_rule": "engine_read-2", "v_model": v, "r_g0": 0.0, "r_twin": 0.0,
                        "d_g0": v})
            k += 1
        day += pd.Timedelta(days=1)
    return pd.DataFrame(out)


# ---------------------------------------------------------------------------------------------- the bound itself
def test_a_mean_of_minus_0_06_at_500_with_a_day_se_of_0_054_does_not_trip():
    assert gl.LOOP.kill_z >= 3.0
    assert not gl.bound_trips(500, -0.06, 0.054, n_min=gl.LOOP.kill_n, days=40)


def test_a_mean_of_minus_0_20_with_a_day_se_of_0_05_trips():
    assert gl.bound_trips(500, -0.20, 0.05, n_min=gl.LOOP.kill_n, days=40)


@pytest.mark.parametrize(("n", "mean", "se"), [(499, -0.5, 0.01), (500, -0.049, 0.0), (500, -0.2, None),
                                               (500, None, 0.01)])
def test_the_bound_needs_the_floor_a_mean_below_kill_delta_and_a_read(n, mean, se):
    assert not gl.bound_trips(n, mean, se, n_min=500, days=40)


def test_the_bound_does_not_trip_with_fewer_than_bound_min_days_session_days():
    """Quant S7 ruling: clause 2 needs BOUND_MIN_DAYS (20) distinct session days as well as its row floor."""
    k = gl.LOOP.bound_min_days
    assert k == 20
    assert not gl.bound_trips(500, -0.5, 0.01, n_min=500, days=k - 1)
    assert gl.bound_trips(500, -0.5, 0.01, n_min=500, days=k)


def test_the_day_se_comes_from_the_day_sums_so_a_day_effect_widens_it():
    rng = np.random.default_rng(3)
    effect = rng.normal(0.0, 0.6, 40)
    vals = [list(e + rng.normal(0.0, 0.3, 15)) for e in effect]
    d = np.concatenate(vals)
    day = np.repeat(np.arange(40), 15)
    n, m, se = gl.day_bound(d, day)
    iid = float(d.std(ddof=0) / np.sqrt(len(d)))
    assert n == 600 and m is not None and se is not None and m == pytest.approx(d.mean())
    sums = np.array([v.sum() for v in map(np.array, vals)])
    assert se == pytest.approx(np.sqrt(((sums - 15 * m) ** 2).sum()) / 600)
    assert se > 2 * iid


def test_the_day_se_of_one_row_per_day_is_the_iid_se():
    d = np.array([0.3, -0.1, 0.5, -0.7, 0.2])
    _, m, se = gl.day_bound(d, np.arange(5))
    assert se == pytest.approx(np.sqrt(((d - m) ** 2).sum()) / 5)


# ---------------------------------------------------------------------------------------------- kill clause 2
def test_the_kill_rule_does_not_suspend_a_noisy_small_loss_inside_the_day_bound(tmp_path: Path):
    db = Database(tmp_path / "aux.db", "aux")
    rng = np.random.default_rng(1)
    dec = _rows([list(-0.06 + rng.choice([-1.0, 1.0]) * 0.6 + rng.normal(0, 0.5, 20)) for _ in range(40)])
    got = D.kill_rule(db, dec, model_sha="m" * 64, now=CUTOFF)
    assert got["n"] == 40 * gl.LOOP.harm_cap and got["days"] == 40 and got["mean_delta_g0"] < gl.LOOP.kill_delta and "delta_bound" not in got["tripped"]
    assert got["se_day"] > 0.054


def test_the_kill_rule_suspends_a_clear_loss_on_the_day_bound(tmp_path: Path):
    db = Database(tmp_path / "aux.db", "aux")
    rng = np.random.default_rng(2)
    dec = _rows([list(-0.2 + rng.normal(0, 0.3, 20)) for _ in range(40)])
    got = D.kill_rule(db, dec, model_sha="m" * 64, now=CUTOFF)
    assert "delta_bound" in got["tripped"] and gs.suspension_state(db) == "suspended"


def test_a_clear_loss_on_fewer_than_bound_min_days_does_not_kill_on_the_bound(tmp_path: Path):
    """Quant S7 ruling: 19 days of a clear loss (more than KILL_N rows were it uncapped) never trip clause 2."""
    db = Database(tmp_path / "aux.db", "aux")
    rng = np.random.default_rng(2)
    days = gl.LOOP.bound_min_days - 1
    dec = _rows([list(-0.2 + rng.normal(0, 0.3, 40)) for _ in range(days)])
    got = D.kill_rule(db, dec, model_sha="m" * 64, now=CUTOFF)
    assert got["days"] == days and "delta_bound" not in got["tripped"]


# ---------------------------------------------------------------------------------------------- the harm stream cap
def _sha(cid: str) -> str:
    return hashlib.sha256(cid.encode()).hexdigest()


def test_the_harm_stream_keeps_the_harm_cap_rows_with_the_lowest_sha256_of_each_day():
    cap = gl.LOOP.harm_cap
    assert cap == 16
    dec = _rows([[0.0] * 30, [0.0] * 5])
    got = D._harm_stream(dec, cap)
    assert len(got) == cap + 5
    want = set(sorted(dec["candidate_id"].iloc[:30], key=_sha)[:cap])
    assert set(got["candidate_id"]) == want | set(dec["candidate_id"].iloc[30:])
    assert list(got["decision_ns"]) == sorted(got["decision_ns"])                 # decision order kept


def test_the_harm_stream_is_blind_to_outcomes_shuffled_labels_select_the_same_ids():
    rng = np.random.default_rng(5)
    dec = _rows([list(rng.normal(0, 1, 25)) for _ in range(6)])
    shuffled = dec.copy()
    shuffled["d_g0"] = rng.permutation(dec["d_g0"].to_numpy())
    shuffled["v_model"] = shuffled["d_g0"]
    a, b = D._harm_stream(dec, gl.LOOP.harm_cap), D._harm_stream(shuffled, gl.LOOP.harm_cap)
    assert list(a["candidate_id"]) == list(b["candidate_id"]) and len(a) == 6 * gl.LOOP.harm_cap


def test_a_day_with_harm_cap_rows_or_fewer_is_unchanged_by_the_cap():
    dec = _rows([[0.1] * gl.LOOP.harm_cap, [0.2] * 3])
    pd.testing.assert_frame_equal(D._harm_stream(dec, gl.LOOP.harm_cap), dec)


def test_the_revert_read_is_capped_too():
    dec = _rows([[-0.2] * 40 for _ in range(25)])
    r = D.harm_read(dec, served_sha="m" * 64, parent_value=None)
    assert r.n == 25 * gl.LOOP.harm_cap and r.days == 25


# ---------------------------------------------------------------------------------------------- revert clause 2
def test_the_harm_read_is_cumulative_over_the_served_shas_rows_since_its_pointer_row():
    bad = _rows([[-1.0] * 20 for _ in range(15)])                                    # before the pointer row
    since = int(bad["decision_ns"].max())
    clean = _rows([[0.05, -0.05] * 8 for _ in range(15)], start=DAY0 + pd.Timedelta(days=30))
    r = D.harm_read(pd.concat([bad, clean], ignore_index=True), served_sha="m" * 64, parent_value=None,
                    since_ns=since)
    assert r.n == 15 * gl.LOOP.harm_cap and r.days == 15 and r.delta_mean == pytest.approx(0.0) and r.delta_se is not None


def test_a_bad_last_200_rows_no_longer_revert_a_sha_whose_cumulative_read_is_clean(db):
    """The old rule read the last 200 rows (mean -0.1 here: reverted); the cumulative read is +0.05: kept."""
    _root(db)
    run = _finetune(db, _demo(60))
    dec = _rows([[0.1] * 16 for _ in range(40)] + [[-0.1] * 16 for _ in range(13)])
    assert dec["d_g0"].to_numpy()[-200:].mean() == pytest.approx(-0.1)
    r = D.harm_read(dec, served_sha="m" * 64, parent_value=None)
    assert r.n == 53 * 16 and r.delta_mean == pytest.approx((40 - 13) * 0.1 / 53)
    rb = _rollback(db, r, now=NOW)
    assert rb.status == "ok" and rb.served_sha == run.challenger_sha


@pytest.mark.parametrize(("read", "reverts"), [
    (gl.HarmRead(n=200, days=20, e_vs_parent=1.0, delta_mean=-0.2, delta_se=0.05), True),
    (gl.HarmRead(n=199, days=20, e_vs_parent=1.0, delta_mean=-0.2, delta_se=0.05), False),
    (gl.HarmRead(n=200, days=19, e_vs_parent=1.0, delta_mean=-0.2, delta_se=0.05), False),
    (gl.HarmRead(n=500, days=40, e_vs_parent=1.0, delta_mean=-0.06, delta_se=0.054), False),
    (gl.HarmRead(n=50, days=4, e_vs_parent=gl.LOOP.revert_e + 0.5, delta_mean=None, delta_se=None), True),
    (gl.HarmRead(n=50, days=4, e_vs_parent=gl.LOOP.revert_e - 0.5, delta_mean=None, delta_se=None), False),
], ids=["clear_loss_at_200", "under_200", "under_20_days", "inside_the_bound", "e_vs_parent", "e_under_the_rung"])
def test_the_revert_reads_the_e_process_or_the_day_bound_at_200(db, read, reverts):
    _root(db)
    run = _finetune(db, _demo(60))
    rb = _rollback(db, read, now=NOW)
    assert ("geo:reverted" in rb.warnings) is reverts
    assert (gs.serving(db).model_sha == run.challenger_sha) is not reverts               # type: ignore[union-attr]


def test_the_rolling_revert_constants_are_gone():
    assert not hasattr(gl, "REVERT_DELTA") and gl.LOOP.revert_min_n == 200


@pytest.fixture
def db(tmp_path) -> Database:
    return Database(tmp_path / "aux.db", "aux")


# ---------------------------------------------------------------------------------------------- the sim's arithmetic
def _sim():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "geo_kill_sim", Path(__file__).resolve().parents[1] / "scripts" / "research" / "geo_kill_sim.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(("n_min", "days_min"), [(3, 1), (40, 1), (3, 12)])
def test_the_sims_day_end_clause_is_the_loops_day_bound_read_at_every_day_end(n_min, days_min):
    """The sim reads the clause at each session-day end with the same arithmetic as geo_loop.day_bound/bound_trips."""
    sim = _sim()
    rng = np.random.default_rng(11)
    reps, days = 60, 25
    n = rng.poisson(3.0, (reps, days))
    total = np.minimum(n.sum(axis=1), 60)
    v = rng.normal(-0.08, 0.3, (reps, int(total.max()))) + rng.normal(0, 0.2, (reps, 1))
    zs = (0.5, 3.0)
    got = sim.day_end_trips(v, n, total, n_min=n_min, zs=zs, days_min=days_min)
    for i in range(reps):
        day = np.repeat(np.arange(days), n[i])[: total[i]]
        want = []
        for z in zs:
            c = gl.LOOP.model_copy(update={"kill_z": z, "bound_min_days": days_min})
            hit = False
            for k in range(days):
                rows = int(min(n[i, : k + 1].sum(), total[i]))
                cnt, m, se = gl.day_bound(v[i, :rows], day[:rows])
                hit |= gl.bound_trips(cnt, m, se, n_min=n_min, days=len(np.unique(day[:rows])), c=c)
            want.append(hit)
        assert list(got[i]) == want, i


def test_the_sims_cap_and_day_floor_are_the_loops_on_every_path():
    """Quant S7 ruling: the sim applies the loop's cap and day floor; no simulated day carries more than HARM_CAP rows.
    Every grid cell of the ruling is there (none dropped)."""
    sim = _sim()
    assert sim.HARM_CAP == gl.LOOP.harm_cap and sim.DAYS_MIN == gl.LOOP.bound_min_days
    _, n, _ = sim.paths(np.random.default_rng(1), "t3", np.zeros(10), reps=4, rate=100.0, icc=0.0)
    assert int(n.max()) == gl.LOOP.harm_cap
    assert {(icc, rate) for _, icc, rate in sim.VARIANTS} == {(0.0, 5.0), (0.075, 5.0), (0.03, 22.0), (0.03, 42.2),
                                                             (0.03, 100.0), (0.075, 100.0)}
    assert sim.SOURCES == ("synthetic", "t3") and sim.SHARES == {"shadow": 1.0, "champion": 0.72}
    assert sim.E_LADDER == (20.0, 25.0, 30.0, 40.0) and sim.Z_LADDER == (3.0, 3.25, 3.5) and sim.REPS == 10_000


def test_the_sim_picks_the_first_passing_pair_kill_e_outer_kill_z_inner():
    sim = _sim()
    assert sim.first_pass(lambda e, z: (e, z) in {(25.0, 3.0), (20.0, 3.5)}) == (20.0, 3.5)
    assert sim.first_pass(lambda e, z: (e, z) in {(25.0, 3.0), (30.0, 3.0)}) == (25.0, 3.0)
    assert sim.first_pass(lambda e, z: False) is None


def test_the_loops_kill_and_revert_rungs_are_one_pair_of_the_ladder():
    """REVERT_E = KILL_E, both from the sim's first passing pair (quant S7 addendum)."""
    sim = _sim()
    c = gl.LOOP
    assert c.revert_e == c.kill_e and c.kill_e in sim.E_LADDER and c.kill_z in sim.Z_LADDER
