"""sr-v4 H-v0 harm watch (goldbot/research/sr_v4_harm.py; Phase B brief H-v0, prereg rev 7 item (9))."""
from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
import pandas as pd
import pytest

from goldbot.engine import exploration
from goldbot.research import sr_v4_harm as H

REPS = 2000                               # the unit-test size; the full 10k-rep run is reported on the branch
V0 = "sr-v4-v0-icm-RBR15-abc"
ACT = pd.Timestamp("2026-12-01", tz="UTC")


def _source() -> np.ndarray:
    return H.synthetic_d(50000, np.random.default_rng(H.SIM_SEED))


def test_synthetic_fixture_matches_the_oof_moments():
    v = _source()
    s = pd.Series(v)
    assert abs(v.mean()) < 1e-12
    assert s.var() == pytest.approx(0.94, rel=0.05)              # 50k draws: 0.920, -3.13, 15.5
    assert s.skew() == pytest.approx(-2.93, rel=0.15) and s.kurt() == pytest.approx(15.7, rel=0.15)


def test_vectorised_run_matches_the_daily_step():
    rng = np.random.default_rng(1)
    n = rng.poisson(5, (3, 200))
    x = np.clip(rng.normal(-0.02, 0.05, (3, 200)), -1, 1)
    fired, at = H.run_days(x, n)
    for r in range(3):
        st, cum, hit = H.State(), 0, -1
        for j in range(200):
            if n[r, j]:
                st, _ = H.step(st, float(x[r, j]), int(n[r, j]))
                cum += int(n[r, j])
                if st.fired and hit < 0:
                    hit = cum
        assert (bool(fired[r]), int(at[r])) == (st.fired, hit)


@pytest.mark.parametrize("variant", [dict(kind="boot"), dict(kind="t3"), dict(kind="boot", deff=1.3)],
                         ids=["bootstrap", "t3", "deff1.3"])
def test_sr_v4_harm_false_alarm_anytime(variant):
    """Under no harm, P(M_t ever >= 20 within 750 days) <= 0.05 with its Clopper-Pearson upper bound <= 0.055."""
    src = _source() if variant["kind"] == "boot" else None
    f = H.simulate(reps=REPS, source=src, **variant)["fired"]
    k = int(f.sum())
    assert k / REPS <= 0.05 and H.clopper_pearson_upper(k, REPS) <= 0.055


def test_sr_v4_harm_eventually_detects_injected_015R():
    """An injected -0.15 R per candidate fires within the 750 days in nearly every replication (the e-process grows)."""
    f = H.simulate(reps=REPS, source=_source(), kind="boot", delta=-0.15)["fired"]
    assert f.mean() >= 0.95


@pytest.mark.xfail(strict=True, reason="BLOCKS PHASE B: under the brief's rule (X_t = D_t/(10 n_t), lambda cap 1/2) "
                   "the drift is at most 0.5 x 0.015 per day, so M_t >= 20 needs >= 400 days (~2,000 candidates) at "
                   "-0.15 R and >= 200 days (~1,000) at -0.30 R; the quant must amend the rule (not tuned here)")
def test_sr_v4_harm_detects_injected_015R():
    for delta, limit in ((-0.15, 1750), (-0.30, 600)):
        a = H.simulate(reps=REPS, source=_source(), kind="boot", delta=delta)["n_at_fire"]
        assert ((a > 0) & (a <= limit)).mean() >= 0.80, (delta, limit)


# ---------------------------------------------------------------------------------------------- aux.db mechanics
def _db(tmp_path):
    db = exploration.ledger_db(str(tmp_path))
    with db.write() as conn:
        conn.execute("INSERT INTO self_retrain_models (model_version, run_id, broker, arm_id, spec_version, status, "
                     "status_reason, gate_pass, cutoff_ns, activation_ns, n_train, n_features, n_weights, model, oos, "
                     "recorded_ns, status_ns) VALUES (?, 'sr-v4-v0', 'icm', 'RBR15', 'sr-v4', 'shadow', 'A', 0, 0, ?, "
                     "1, 1, 2, '{}', '{}', 0, 0)", (V0, int(ACT.value)))
        for c in ("keep INTEGER", "ghat REAL", "cost_x REAL"):       # the cost-inputs lane's recorded columns
            conn.execute(f"ALTER TABLE exploration_model_scores ADD COLUMN {c}")
    return db


def _cands(db, day: str, rows: Sequence[tuple[bool | None, float | None]], *, start: int = 0) -> None:
    """rows: (recorded keep, r2 net R or None = unlabelled); keep None = no live score (fail-closed: offline)."""
    t0 = pd.Timestamp(day, tz="UTC") + pd.Timedelta(hours=1)
    with db.write() as conn:
        for i, (keep, net) in enumerate(rows, start=start):
            cid = f"RBR15:15m:{day}:{i}"
            at = int((t0 + i * pd.Timedelta(minutes=15)).value)
            conn.execute("INSERT INTO exploration_obs (candidate_id, account_id, arm_id, family, style, tf, side, "
                         "is_control, decision_ns, session_day, taken, recorded_ns) VALUES (?, 'icm-probe', 'RBR15', "
                         "'rb', 'intraday', '15m', 1, 0, ?, ?, 0, 0)", (cid, at, day))
            if keep is not None:
                conn.execute("INSERT INTO exploration_model_scores (candidate_id, model_version, model_sha256, "
                             "spec_version, feature_version, vector_sha256, score, is_primary, decision_ns, scored_ns, "
                             "keep) VALUES (?, ?, 'sha', 'sr-v4', 'fv', 'v', ?, 1, ?, ?, ?)",
                             (cid, V0, 0.9 if keep else 0.1, at, at, int(keep)))
            if net is not None:
                _label(conn, cid, at, net)


def _label(conn, cid: str, at: int, net: float) -> None:
    conn.execute("INSERT INTO exploration_replay (candidate_id, replay_version, label_exit_ns, sim_r, mid_r, barrier, "
                 "entry_price, exit_price, entry_charge_usd, exit_charge_usd, cost_model_version, cost_effective_ns, "
                 "labelled_ns) VALUES (?, 'r2', ?, ?, ?, 'time', 1, 1, 0, 0, 'c', 0, 0)", (cid, at, net, net))


def _days(n_days: int, start: str = "2026-12-01") -> list[str]:
    return [str(d.date()) for d in pd.bdate_range(start, periods=n_days)]


def _offline_keep(rec):
    return False, True                    # v0 keeps ~0 (expected effect, rev 7): every candidate dropped, flagged


def test_suspends_but_v0_keeps_scoring(tmp_path):
    """Harm (every dropped candidate wins +2 R) fires M_t >= 20: ONE gate_suspended row with exactly the shared
    columns; v0's self_retrain_models row is untouched; later days are still entered (v0 keeps scoring)."""
    db = _db(tmp_path)
    days = _days(80)
    for d in days:
        _cands(db, d, [(None, 2.0)] * 5)
    out = H.run(db, today="2027-12-31", offline=_offline_keep)
    assert out["fired"] and out["suspended"] and out["t"] == 80 and out["n_recomputed"] == 400
    with db.connection() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(sr_v4_gate_suspended)")]
        rows = conn.execute("SELECT account, arm, model_version, reason FROM sr_v4_gate_suspended").fetchall()
        status = conn.execute("SELECT status, status_reason, status_ns FROM self_retrain_models").fetchone()
    assert cols == ["account", "arm", "model_version", "reason", "trigger", "written_ns"]
    assert rows == [("icm-probe", "RBR15", V0, H.REASON)]
    assert status == ("shadow", "A", 0)
    more = _days(3, "2027-06-01")
    for d in more:
        _cands(db, d, [(None, 2.0)] * 5)
    again = H.run(db, today="2027-12-31", offline=_offline_keep)
    assert again["entered"] == more and again["t"] == 83
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sr_v4_gate_suspended").fetchone()[0] == 1


def test_no_harm_never_suspends_and_no_vector_is_counted_not_imputed(tmp_path):
    db = _db(tmp_path)
    for d in _days(40):
        _cands(db, d, [(False, -1.0)] * 4 + [(None, 5.0)])          # dropped losers; one no-vector winner
    out = H.run(db, today="2027-12-31")                               # no offline scorer: no vector stays None
    assert not out["fired"] and not out["suspended"]
    assert out["n_no_vector"] == 40 and out["n_total"] == 160


def test_restart_resumes_state(tmp_path):
    """Two runs (a restart between them) give the same state as one run over all days; no day enters twice."""
    a, b = _db(tmp_path / "a"), _db(tmp_path / "b")
    rng = np.random.default_rng(3)
    days = _days(30)
    plan = {d: [(None, float(v)) for v in rng.normal(0.3, 1.0, 5)] for d in days}
    for db in (a, b):
        for d in days:
            _cands(db, d, plan[d])
    H.run(a, today=days[15], offline=_offline_keep)
    s1 = H.load_state(a, H.ACCOUNT, H.ARM, V0)
    assert s1.t == 15 and s1.last_day == days[14]
    once = H.run(a, today="2027-12-31", offline=_offline_keep)
    twice = H.run(a, today="2027-12-31", offline=_offline_keep)
    whole = H.run(b, today="2027-12-31", offline=_offline_keep)
    assert once["t"] == whole["t"] == 30 and twice["entered"] == []
    sa, sb = H.load_state(a, H.ACCOUNT, H.ARM, V0), H.load_state(b, H.ACCOUNT, H.ARM, V0)
    assert sa == sb
    assert math.isclose(once["M"], whole["M"], rel_tol=0, abs_tol=0)


def test_late_label_day_waits(tmp_path):
    """A day enters only when every candidate is resolved, and in order: an unlabelled candidate holds its day and
    every later one; once labelled, both enter in order."""
    db = _db(tmp_path)
    d1, d2, d3 = _days(3)
    _cands(db, d1, [(None, 1.0)] * 3)
    _cands(db, d2, [(None, 1.0), (None, None)])
    _cands(db, d3, [(None, 1.0)] * 2)
    out = H.run(db, today="2027-12-31", offline=_offline_keep)
    assert out["entered"] == [d1] and out["waiting"] == d2 and out["n_unresolved"] == 1
    with db.write() as conn:
        cid = f"RBR15:15m:{d2}:1"
        at = conn.execute("SELECT decision_ns FROM exploration_obs WHERE candidate_id = ?", (cid,)).fetchone()[0]
        _label(conn, cid, at, -0.5)
    out = H.run(db, today="2027-12-31", offline=_offline_keep)
    assert out["entered"] == [d2, d3] and out["waiting"] is None


def test_open_session_day_never_enters(tmp_path):
    db = _db(tmp_path)
    d1, d2 = _days(2)
    _cands(db, d1, [(None, 1.0)])
    _cands(db, d2, [(None, 1.0)])
    assert H.run(db, today=d2, offline=_offline_keep)["entered"] == [d1]


def test_recorded_keep_is_the_cost_margin():
    assert H.recorded_keep({"keep": 1}) == (True, False)
    assert H.recorded_keep({"ghat": 0.1, "cost_x": 0.1}) == (False, False)        # m = 0 refuses
    assert H.recorded_keep({"ghat": 0.1 + 1e-12, "cost_x": 0.1}) == (True, False)
    assert H.recorded_keep({"ghat": float("nan"), "cost_x": 0.1}) == (None, False)


def test_d_clips_at_10R():
    assert H.d_value(False, 25.0) == -10.0 and H.d_value(False, -1.2) == pytest.approx(1.2)
    assert H.d_value(True, 3.0) == 0.0
