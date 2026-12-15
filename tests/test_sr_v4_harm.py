"""sr-v4 H-v0 harm watch (goldbot/research/sr_v4_harm.py; Phase B brief H-v0, prereg rev 7 item (9))."""
from __future__ import annotations

import json
import math
from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.engine import exploration
from goldbot.engine import sr_v4_inputs as I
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


def test_vectorised_run_matches_the_row_step():
    rng = np.random.default_rng(1)
    d = np.clip(rng.normal(-0.3, 1.0, (4, 1500)), -12, 12)
    length = np.array([1500, 900, 1500, 10])
    fired, at = H.run_rows(d, length)
    for r in range(4):
        st, hit = H.State(), -1
        for j in range(int(length[r])):
            st, _ = H.step(st, float(d[r, j]))
            if st.fired:
                hit = j + 1
                break
        assert (bool(fired[r]), int(at[r])) == (st.fired, hit)
    assert fired.any()


VARIANTS = [dict(kind="boot"), dict(kind="t3"), dict(kind="boot", icc=0.075),
            dict(kind="boot", icc=0.03, rate=22.0, reps=500)]
IDS = ["bootstrap", "t3", "icc0.075@5", "icc0.03@22"]


def _sim(variant, **kw):
    v = dict(variant)
    reps = v.pop("reps", REPS)
    src = _source() if v["kind"] == "boot" else None
    return H.simulate(reps=reps, source=src, **v, **kw), reps


@pytest.mark.parametrize("variant", VARIANTS, ids=IDS)
def test_sr_v4_harm_false_alarm_anytime(variant):
    """Under no harm, P(M_s ever >= FIRE_THRESHOLD over 750 days) <= 0.05 with its Clopper-Pearson upper bound <= 0.055."""
    out, reps = _sim(variant)
    k = int(out["fired"].sum())
    assert k / reps <= 0.05 and H.clopper_pearson_upper(k, reps) <= 0.055


@pytest.mark.parametrize("variant", VARIANTS, ids=IDS)
def test_sr_v4_harm_detects_injected_015R(variant):
    """Power >= 0.80 of firing by 1,750 candidates at -0.15 R and by 600 at -0.30 R (rev 9 acceptance at c*)."""
    for delta, limit in ((-0.15, 1750), (-0.30, 600)):
        a = _sim(variant, delta=delta, horizon=limit)[0]["n_at_fire"]
        assert ((a > 0) & (a <= limit)).mean() >= 0.80, (delta, limit)


# ---------------------------------------------------------------------------------------------- aux.db mechanics
def test_suspension_goes_through_the_gate_lanes_table_and_writer(tmp_path):
    """The shared six columns, created by the gate lane's schema (sr_v4_inputs.ensure_schema) and read by its own
    `suspended` (the gate refuses on any row for (account, arm))."""
    db = _db(tmp_path)
    for d in _days(20):
        _cands(db, d, [(None, 2.0)] * 5)
    H.run(db, today="2027-12-31", offline=_offline_keep)
    with db.connection() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(sr_v4_gate_suspended)")]
        assert I.suspended(conn, H.ACCOUNT, H.ARM)
    assert cols == ["account", "arm", "model_version", "reason", "trigger", "written_ns"]


def test_fires_at_exactly_log_c_star_and_not_at_log_20():
    """The fire threshold is c* (rev 9): a state at log M just under log c* has not fired, at log c* it has; with
    c* > 20 a path at log 20 < log M < log c* never fires."""
    assert H.FIRE_THRESHOLD in (20.0, 25.0, 30.0, 40.0) and H.FIRE == H.FIRE_THRESHOLD
    base = H.State(log_m=math.log(H.FIRE_THRESHOLD) - 0.05)   # s = 1: lambda at the cap 1/2
    up, _ = H.step(base, -10.0)                   # xi = +1 at lambda 1/2: log M += 0.5 - psi_E(0.5) = +0.307
    assert up.fired and up.log_m >= math.log(H.FIRE_THRESHOLD)
    flat, _ = H.step(base, 0.0)                   # xi = 0: log M unchanged
    assert not flat.fired and math.log(H.FIRE_THRESHOLD) > flat.log_m
    if H.FIRE_THRESHOLD > 20.0:
        mid = H.State(log_m=(math.log(20.0) + math.log(H.FIRE_THRESHOLD)) / 2 - 0.3)
        st, _ = H.step(mid, -10.0)
        assert math.log(20.0) <= st.log_m < math.log(H.FIRE_THRESHOLD) and not st.fired


def test_envelope_breach_writes_one_row_and_never_suspends(tmp_path):
    """20 session days at 25 candidates a day (no harm: dropped losers): one harm_watch_out_of_envelope row for the
    episode, every day still entered and scored, and no gate_suspended row."""
    db = _db(tmp_path)
    days = _days(20)
    for d in days:
        _cands(db, d, [(False, -1.0)] * 25)
    out = H.run(db, today="2027-12-31")
    assert out["entered"] == days and out["t"] == 500 and out["out_of_envelope"] and out["breach_opened"] == [days[0]]
    with db.connection() as conn:
        rows = conn.execute("SELECT session_day, mean_rate FROM harm_watch_out_of_envelope").fetchall()
        assert conn.execute("SELECT COUNT(*) FROM sr_v4_gate_suspended").fetchone()[0] == 0
    assert rows == [(days[0], 25.0)]
    assert not out["fired"] and not out["suspended"]


def test_health_warns_while_out_of_envelope_and_the_job_is_scheduled(tmp_path):
    from types import SimpleNamespace

    from goldbot.config import load_settings
    from goldbot.ops import jobs
    from goldbot.ops.checks.sr_v4_harm import check_sr_v4_harm
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=pd.Timestamp("2026-12-04 12:00", tz="UTC"))
    db = _db(tmp_path)
    assert check_sr_v4_harm(ctx) is None                  # the watch has never run
    for d in _days(3):
        _cands(db, d, [(False, -1.0)] * 25)
    H.run(db, today="2027-12-31")
    c = check_sr_v4_harm(ctx)
    assert c is not None and c.status == "warn" and "out of the simulated envelope" in c.reason
    assert "sr_v4_harm" not in jobs.JOBS  # focus ruling 2026-12-15; slot kept to W4
    sch = load_settings().scheduler.sr_v4_harm
    assert (sch.kind, sch.at, sch.max_late_hours) == ("daily", "00:20", 20)


@pytest.mark.parametrize(("no_vector_per_day", "warns"), [(2, False), (3, True)], ids=["10pct-ok", "15pct-warns"])
def test_health_warns_above_10pct_no_vector_over_20_days(tmp_path, no_vector_per_day, warns):
    """20 days of 20 candidates each: 2 no-vector a day is exactly 10 % (ok), 3 a day is 15 % (WARN). The day record
    keeps n_no_vector; the share is over the trailing 20 entered days."""
    from types import SimpleNamespace

    from goldbot.ops.checks.sr_v4_harm import check_sr_v4_harm
    db = _db(tmp_path)
    for d in _days(25):
        _cands(db, d, [(False, -1.0)] * (20 - no_vector_per_day) + [(None, -1.0)] * no_vector_per_day)
    out = H.run(db, today="2027-12-31")                   # no offline scorer: no-vector rows stay counted
    assert out["n_no_vector"] == 25 * no_vector_per_day
    with db.connection() as conn:
        assert {r[0] for r in conn.execute("SELECT n_no_vector FROM sr_v4_harm_days")} == {no_vector_per_day}
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=pd.Timestamp("2027-12-31 12:00", tz="UTC"))
    c = check_sr_v4_harm(ctx)
    assert c is not None and (c.status == "warn") is warns
    assert ("unscored (no-vector + no-cost + unresolved-timeout) share" in c.reason) is warns


def test_a_new_breach_episode_writes_a_new_row(tmp_path):
    db = _db(tmp_path)
    days = _days(45)
    for i, d in enumerate(days):
        _cands(db, d, [(False, -1.0)] * (30 if i < 3 or i >= 28 else 5))
    H.run(db, today=days[20])                      # a restart inside the quiet stretch keeps the episode state
    out = H.run(db, today="2027-12-31")
    with db.connection() as conn:
        rows = [r[0] for r in conn.execute("SELECT session_day FROM harm_watch_out_of_envelope ORDER BY session_day")]
    assert rows[0] == days[0] and len(rows) == 2 and out["out_of_envelope"]


def _db(tmp_path):
    db = exploration.ledger_db(str(tmp_path))
    I.ensure_schema(db)
    with db.write() as conn:
        conn.execute("INSERT INTO self_retrain_models (model_version, run_id, broker, arm_id, spec_version, status, "
                     "status_reason, gate_pass, cutoff_ns, activation_ns, n_train, n_features, n_weights, model, oos, "
                     "recorded_ns, status_ns) VALUES (?, 'sr-v4-v0', 'icm', 'RBR15', 'sr-v4', 'shadow', 'A', 0, 0, ?, "
                     "1, 1, 2, '{}', '{}', 0, 0)", (V0, int(ACT.value)))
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
                conn.execute("INSERT INTO sr_v4_gate_decisions (candidate_id, account, arm, model_version, "
                             "decision_ns, outcome, keep, propensity, written_ns) "
                             "VALUES (?, 'icm-probe', 'RBR15', ?, ?, ?, ?, ?, 0)",
                             (cid, V0, at, "kept" if keep else "rejected", int(keep), 1.0 if keep else 0.0))
            if net is not None:
                _label(conn, cid, at, net)


def _label(conn, cid: str, at: int, net: float) -> None:
    conn.execute("INSERT INTO exploration_replay (candidate_id, replay_version, label_exit_ns, sim_r, mid_r, barrier, "
                 "entry_price, exit_price, entry_charge_usd, exit_charge_usd, cost_model_version, cost_effective_ns, "
                 "labelled_ns) VALUES (?, 'r2', ?, ?, ?, 'time', 1, 1, 0, 0, 'c', 0, 0)", (cid, at, net, net))


def _days(n_days: int, start: str = "2026-12-01") -> list[str]:
    return [str(d.date()) for d in pd.bdate_range(start, periods=n_days)]


def _offline_keep(rec):
    return False, True, None              # v0 keeps ~0 (expected effect, rev 7): every candidate dropped, flagged


def test_suspends_but_v0_keeps_scoring(tmp_path):
    """Harm (every dropped candidate wins +2 R) fires M_t >= 20: ONE gate_suspended row with exactly the shared
    columns; v0's self_retrain_models row is untouched; later days are still entered (v0 keeps scoring)."""
    db = _db(tmp_path)
    days = _days(80)
    for d in days:
        _cands(db, d, [(None, 2.0)] * 5)
    out = H.run(db, today="2027-12-31", offline=_offline_keep)
    assert out["fired"] and out["suspended"] and out["t"] == 400 and out["n_recomputed"] == 400
    with db.connection() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(sr_v4_gate_suspended)")]
        rows = conn.execute("SELECT account, arm, model_version, reason FROM sr_v4_gate_suspended").fetchall()
        status = conn.execute("SELECT status, status_reason, status_ns FROM self_retrain_models").fetchone()
    assert cols == ["account", "arm", "model_version", "reason", "trigger", "written_ns"]   # the shared six
    assert rows == [("icm-probe", "RBR15", V0, H.REASON)]
    assert status == ("shadow", "A", 0)
    more = _days(3, "2027-06-01")
    for d in more:
        _cands(db, d, [(None, 2.0)] * 5)
    again = H.run(db, today="2027-12-31", offline=_offline_keep)
    assert again["entered"] == more and again["t"] == 415
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sr_v4_gate_suspended").fetchone()[0] == 1


def test_no_harm_never_suspends_and_no_vector_is_counted_not_imputed(tmp_path):
    db = _db(tmp_path)
    for d in _days(40):
        _cands(db, d, [(False, -1.0)] * 4 + [(None, 5.0)])          # dropped losers; one no-vector winner
    out = H.run(db, today="2027-12-31")                               # no offline scorer: no vector stays None
    assert not out["fired"] and not out["suspended"]
    assert out["n_no_vector"] == 40 and out["t"] == 160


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
    assert s1.t == 75 and s1.last_day == days[14]
    once = H.run(a, today="2027-12-31", offline=_offline_keep)
    twice = H.run(a, today="2027-12-31", offline=_offline_keep)
    whole = H.run(b, today="2027-12-31", offline=_offline_keep)
    assert once["t"] == whole["t"] == 150 and twice["entered"] == []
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
    today = "2026-12-04"                              # inside the unresolved timeout (code review M1)
    out = H.run(db, today=today, offline=_offline_keep)
    assert out["entered"] == [d1] and out["waiting"] == d2 and out["n_unresolved"] == 1
    with db.write() as conn:
        cid = f"RBR15:15m:{d2}:1"
        at = conn.execute("SELECT decision_ns FROM exploration_obs WHERE candidate_id = ?", (cid,)).fetchone()[0]
        _label(conn, cid, at, -0.5)
    out = H.run(db, today=today, offline=_offline_keep)
    assert out["entered"] == [d2, d3] and out["waiting"] is None


def _day_rows(db):
    with db.connection() as conn:
        return conn.execute("SELECT session_day, t, n, log_m, max_log_m, fired FROM sr_v4_harm_days "
                            "ORDER BY session_day").fetchall()


def test_fires_mid_day_on_the_in_day_max(tmp_path):
    """60 dropped +2 R winners take M past c* mid-day, 80 dropped -1 R losers bring it back under by the day's end:
    the watch fires on the row that crossed (the day row keeps max log M), not on the end-of-day value."""
    db = _db(tmp_path)
    (day,) = _days(1)
    _cands(db, day, [(None, 2.0)] * 60 + [(None, -1.0)] * 80)
    out = H.run(db, today="2027-12-31", offline=_offline_keep)
    ((_, t, n, log_m, peak, fired),) = _day_rows(db)
    assert (t, n, fired) == (140, 140, 1) and log_m < math.log(H.FIRE) <= peak
    assert out["fired"] and out["suspended"]
    with db.connection() as conn:
        trig = json.loads(conn.execute("SELECT trigger FROM sr_v4_gate_suspended").fetchone()[0])
    assert trig["t"] <= 60 and trig["candidate_id"].startswith(f"RBR15:15m:{day}:")


def _two_days(tmp_path):
    db = _db(tmp_path)
    d1, d2 = _days(2)
    _cands(db, d1, [(None, 0.5)] * 5)
    _cands(db, d2, [(None, 2.0)] * 50)            # fires on d2 (and opens an envelope breach: 27.5 a day)
    return db, d1, d2


def test_restart_mid_day_entry_does_not_double_count(tmp_path, monkeypatch):
    """A crash inside a day's write rolls the whole day back (rows are stepped again only because none was
    persisted); the rerun enters it once, each row once, and writes one suspension."""
    db, d1, d2 = _two_days(tmp_path)
    calls = {"n": 0}
    real = H.now_ns

    def crash() -> int:
        calls["n"] += 1
        if calls["n"] == 3:                       # d1's day row, d2's day row, then d2's envelope row: crash
            raise RuntimeError("power cut")
        return real()
    monkeypatch.setattr(H, "now_ns", crash)
    with pytest.raises(RuntimeError):
        H.run(db, today="2027-12-31", offline=_offline_keep)
    assert [r[0] for r in _day_rows(db)] == [d1] and not H.suspended(db, H.ACCOUNT, H.ARM)
    monkeypatch.setattr(H, "now_ns", real)
    out = H.run(db, today="2027-12-31", offline=_offline_keep)
    assert out["entered"] == [d2] and out["t"] == 55
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sr_v4_gate_suspended").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM harm_watch_out_of_envelope").fetchone()[0] == 1


def test_a_crash_between_the_fired_day_and_the_suspension_is_repaired(tmp_path, monkeypatch):
    """The fired day commits, then `sr_v4_inputs.suspend` fails: the next run writes the suspension from the persisted
    state without re-entering the day."""
    db, d1, d2 = _two_days(tmp_path)

    def boom(*_a, **_k):
        raise RuntimeError("power cut")
    monkeypatch.setattr(I, "suspend", boom)
    with pytest.raises(RuntimeError):
        H.run(db, today="2027-12-31", offline=_offline_keep)
    assert [r[0] for r in _day_rows(db)] == [d1, d2] and not H.suspended(db, H.ACCOUNT, H.ARM)
    monkeypatch.undo()
    out = H.run(db, today="2027-12-31", offline=_offline_keep)
    assert out["entered"] == [] and out["t"] == 55 and out["suspended"]
    with db.connection() as conn:
        (trig,) = conn.execute("SELECT trigger FROM sr_v4_gate_suspended").fetchone()
    assert json.loads(trig)["repair"] is True


def test_rows_step_in_decision_then_candidate_id_order(tmp_path):
    """Order matters (lambda and mu are predictable): rows given out of order step by (decision_ns, candidate_id)."""
    db = exploration.ledger_db(str(tmp_path))
    vals = {"b": -3.0, "a": 5.0, "c": -2.0}
    rows = [H.Row(candidate_id=c, session_day="2026-12-01", decision_ns=100 if c != "c" else 50, keep=False,
                  net_r=v) for c, v in sorted(vals.items(), reverse=True)]
    out = H.advance(db, rows, account="x", arm="RBR15", model_version="v", today="2026-12-02")
    st = H.State()
    for c in ("c", "a", "b"):                     # decision 50 first, then the tie at 100 by candidate id
        st, _ = H.step(st, H.d_value(False, vals[c]))
    assert out["t"] == 3 and H.load_state(db, "x", "RBR15", "v").log_m == st.log_m
    wrong = H.State()
    for c in ("c", "b", "a"):
        wrong, _ = H.step(wrong, H.d_value(False, vals[c]))
    assert wrong.log_m != st.log_m


def test_open_session_day_never_enters(tmp_path):
    db = _db(tmp_path)
    d1, d2 = _days(2)
    _cands(db, d1, [(None, 1.0)])
    _cands(db, d2, [(None, 1.0)])
    assert H.run(db, today=d2, offline=_offline_keep)["entered"] == [d1]


def test_recorded_keep_is_the_cost_margin():
    assert H.recorded_keep({"outcome": "kept", "keep": 1}) == (True, False)
    assert H.recorded_keep({"outcome": "rejected", "keep": 0, "ghat": 0.5, "cost_x": 0.1}) == (False, False)
    assert H.recorded_keep({"outcome": "stale", "keep": 0, "ghat": 0.5, "cost_x": 0.1}) == (True, False)  # v0's own
    assert H.recorded_keep({"outcome": "stale", "keep": 0}) == (None, False)          # offline scorer, flagged
    assert H.recorded_keep({"ghat": 0.1, "cost_x": 0.1}) == (False, False)        # m = 0 refuses
    assert H.recorded_keep({"ghat": 0.1 + 1e-12, "cost_x": 0.1}) == (True, False)
    assert H.recorded_keep({"ghat": float("nan"), "cost_x": 0.1}) == (None, False)


def test_d_clips_at_10R():
    assert H.d_value(False, 25.0) == -10.0 and H.d_value(False, -1.2) == pytest.approx(1.2)
    assert H.d_value(True, 3.0) == 0.0


# ---------------------------------------------------------------------------------------------- round 1 review
def _decided(db, day: str, i: int, *, outcome: str, ghat: float | None, cost: float | None, net: float | None,
             features: str | None = None, reason: str = "no_slip") -> str:
    """One candidate with a decision row of `outcome` carrying the recorded ĝ and cost(x)."""
    t0 = pd.Timestamp(day, tz="UTC") + pd.Timedelta(hours=1, minutes=7)     # its own decision bar
    cid = f"RBR15:15m:{day}:d{i}"
    at = int((t0 + i * pd.Timedelta(minutes=15)).value)
    with db.write() as conn:
        conn.execute("INSERT INTO exploration_obs (candidate_id, account_id, arm_id, family, style, tf, side, "
                     "is_control, decision_ns, session_day, taken, recorded_ns, features) VALUES (?, 'icm-probe', "
                     "'RBR15', 'rb', 'intraday', '15m', 1, 0, ?, ?, 0, 0, ?)", (cid, at, day, features))
        conn.execute("INSERT INTO sr_v4_gate_decisions (candidate_id, account, arm, model_version, decision_ns, "
                     "outcome, reason, ghat, cost_x, keep, propensity, written_ns) "
                     "VALUES (?, 'icm-probe', 'RBR15', ?, ?, ?, ?, ?, ?, 0, 0, 0)",
                     (cid, V0, at, outcome, reason if outcome == "stale" else None, ghat, cost))
        if net is not None:
            _label(conn, cid, at, net)
    return cid


def test_a_stale_row_with_a_vector_counts_stale_and_no_cost_never_no_vector(tmp_path):
    """Quant R1 (c): a no_slip refusal recorded ĝ but no cost: n_stale and n_no_cost, never n_no_vector."""
    db = _db(tmp_path)
    [d1] = _days(1)
    _decided(db, d1, 0, outcome="stale", ghat=0.5, cost=None, net=2.0)
    _cands(db, d1, [(False, -1.0)])
    out = H.run(db, today="2027-12-31")
    assert out["entered"] == [d1] and out["t"] == 1
    assert (out["n_stale"], out["n_no_cost"], out["n_no_vector"]) == (1, 1, 0)
    with db.connection() as conn:
        assert conn.execute("SELECT n_stale, n_no_cost, n_no_vector, n_recomputed FROM sr_v4_harm_days"
                            ).fetchone() == (1, 1, 0, 0)


@pytest.mark.parametrize(("ghat", "cost", "d"), [(0.5, 0.1, 0.0), (-0.5, -5.0, 0.0), (0.1, 0.5, -2.0)],
                         ids=["kept", "cost_negative", "dropped"])
def test_a_stale_row_with_recorded_ghat_and_cost_steps_on_v0s_own_decision(tmp_path, ghat, cost, d):
    """Quant R1 (c): keep = ĝ − cost > 0 on the recorded numbers (cost_negative included), not recomputed."""
    db = _db(tmp_path)
    [d1] = _days(1)
    _decided(db, d1, 0, outcome="stale", ghat=ghat, cost=cost, net=2.0)
    out = H.run(db, today="2027-12-31")
    assert out["t"] == 1 and out["n_stale"] == 1 and out["n_recomputed"] == 0 and out["n_no_cost"] == 0
    with db.connection() as conn:
        assert conn.execute("SELECT d_sum FROM sr_v4_harm_days").fetchone()[0] == d


def test_an_unlabelled_candidate_is_voided_three_session_days_after_its_horizon_and_its_day_enters(tmp_path):
    """Code review M1 (~/tmp/srv4rev/exp3.py): one label the labeller never writes held every later day forever."""
    db = _db(tmp_path)
    days = _days(6)                                       # Tue 12-01 .. Tue 12-08
    _cands(db, days[0], [(False, None), (False, -1.0)])
    for d in days[1:]:
        _cands(db, d, [(False, -1.0)])
    held = H.run(db, today="2026-12-04")                  # Wed, Thu after Tue's horizon: 2 session days
    assert held["entered"] == [] and held["waiting"] == days[0] and held["n_unresolved"] == 1
    out = H.run(db, today="2026-12-07")                   # Wed, Thu, Fri: 3 -> void, the days enter in order
    assert out["entered"] == days[:4] and out["n_timeout"] == 1 and out["waiting"] is None
    with db.connection() as conn:
        row = conn.execute("SELECT n_rows, n, n_excluded, n_timeout FROM sr_v4_harm_days WHERE session_day = ?",
                           (days[0],)).fetchone()
    assert row == (2, 1, 1, 1)                             # counted void, never stepped


def test_the_timeout_runs_from_the_horizon_not_the_decision():
    r = H.Row("a", "2026-12-01", 0, keep=False, net_r=None, horizon_day="2026-12-03")
    assert not H.timed_out(r, "2026-12-07") and H.timed_out(r, "2026-12-09")
    assert not H.timed_out(H.Row("b", "2026-12-01", 0, keep=False, net_r=1.0, horizon_day="2026-12-01"), "2027-01-01")
    assert H.session_days_between("2026-12-04", "2026-12-08") == 1          # Fri -> Tue: Monday only


def _check(tmp_path, now: str):
    from types import SimpleNamespace

    from goldbot.ops.checks.sr_v4_harm import check_sr_v4_harm
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=pd.Timestamp(now, tz="UTC"))
    return check_sr_v4_harm(ctx)


def test_health_warns_when_the_oldest_waiting_day_is_more_than_two_session_days_behind(tmp_path):
    db = _db(tmp_path)
    d1, d2 = _days(2)
    _cands(db, d1, [(False, None)])
    _cands(db, d2, [(False, -1.0)])
    H.run(db, today="2026-12-03")
    ok = _check(tmp_path, "2026-12-03 12:00")                # waiting 12-01, 2 session days behind
    assert ok is not None and ok.status == "ok"
    late = _check(tmp_path, "2026-12-04 12:00")              # 3 behind
    assert late is not None and late.status == "warn" and "still waiting to enter" in late.reason


def test_health_warns_when_no_day_has_entered_two_session_days_after_activation(tmp_path):
    db = _db(tmp_path)                                       # v0 active from 2026-12-01, no candidate yet
    H.run(db, today="2026-12-02")
    ok = _check(tmp_path, "2026-12-02 12:00")
    assert ok is not None and ok.status == "ok" and "no day entered" in ok.reason
    late = _check(tmp_path, "2026-12-04 12:00")
    assert late is not None and late.status == "warn" and "entered no day" in late.reason


def test_health_reports_the_four_shares_and_warns_above_10pct_stale(tmp_path):
    db = _db(tmp_path)
    for d in _days(20):
        _cands(db, d, [(False, -1.0)] * 8)
        _decided(db, d, 0, outcome="stale", ghat=0.5, cost=0.1, net=-1.0)
        _decided(db, d, 1, outcome="stale", ghat=0.5, cost=0.1, net=-1.0)
    H.run(db, today="2027-12-31")
    c = _check(tmp_path, "2027-12-31 12:00")
    assert c is not None and c.status == "warn" and "fail-closed (stale) share 40/200 = 20.0%" in c.reason
    assert "stale 40/200 = 20.0%, recomputed 0/200 = 0.0%, no cost 0/200 = 0.0%, no vector 0/200 = 0.0%" in c.reason


def _job_ctx(tmp_path):
    from types import SimpleNamespace
    return SimpleNamespace(state_dir=tmp_path, clock=lambda: pd.Timestamp("2027-12-31 00:20", tz="UTC"), accounts=[],
                           store=None)


def test_the_job_scores_unpriced_candidates_with_the_offline_scorer(tmp_path, monkeypatch):
    """Code review M2: the daily job builds v0's OfflineScorer (backlog 284) and hands it to the watch."""
    from goldbot.ops import jobs
    db = _db(tmp_path)
    for d in _days(2):
        _cands(db, d, [(None, 2.0)] * 3)
    seen: dict[str, Any] = {}

    def for_v0(db: Any, *, model_version: str, broker: str, minutes: Any) -> Any:
        seen.update(model_version=model_version, broker=broker)
        return _offline_keep
    monkeypatch.setattr(H.OfflineScorer, "for_v0", for_v0)
    out = jobs.sr_v4_harm(_job_ctx(tmp_path), pd.Timestamp("2027-12-31 00:20", tz="UTC"))
    assert seen == {"model_version": V0, "broker": "icm"}
    assert out["status"] == "ok" and out["t"] == 6 and out["n_recomputed"] == 6 and "offline_error" not in out


def test_the_job_runs_unscored_and_says_why_when_v0_cannot_be_loaded(tmp_path):
    from goldbot.ops import jobs
    db = _db(tmp_path)                                    # v0's model '{}' fails the provenance check
    _cands(db, _days(1)[0], [(None, 2.0)])
    out = jobs.sr_v4_harm(_job_ctx(tmp_path), pd.Timestamp("2027-12-31 00:20", tz="UTC"))
    assert out["status"] == "ok" and out["offline_error"] and out["n_no_vector"] == 1 and out["t"] == 0


@pytest.mark.parametrize(("delta", "keep"), [(0.0, False), (1e-12, True), (-1e-12, False)])
def test_the_offline_keep_refuses_at_a_zero_margin_and_keeps_above_it(delta, keep):
    db: Any = None
    scorer = H.OfflineScorer(db, model=None, model_version=V0, broker="icm", minutes=lambda: None)
    assert scorer({"ghat": 0.3 + delta, "cost_x": 0.3, "decision_ns": 0}) == (keep, True, None)


# ---------------------------------------------------------------------------------------------- round 2 review
def _held(db, cid: str, at: pd.Timestamp, hold_s: float | None) -> None:
    """One unpriced candidate decided at `at` with its stored max_hold_s (no decision row, no label)."""
    with db.write() as conn:
        conn.execute("INSERT INTO exploration_obs (candidate_id, account_id, arm_id, family, style, tf, side, "
                     "is_control, decision_ns, session_day, taken, recorded_ns, max_hold_s) VALUES (?, 'icm-probe', "
                     "'RBR15', 'rb', 'intraday', '15m', 1, 0, ?, ?, 0, 0, ?)",
                     (cid, int(at.value), str(at.tz_convert("America/New_York").date()), hold_s))


def test_the_horizon_is_decision_plus_send_delay_plus_the_stored_hold_read_by_column_name(tmp_path):
    """Code review round 2 M1 (~/tmp/srv4rr/exp_horizon.py): the horizon read sr_v4_harm's 10th column, which became
    r.sim_r once the vector columns gained feature_version, so an unlabelled row timed out from its decision day.
    A Friday decision with a 3-day hold ends Monday; 60 s of MAX_SEND_DELAY carries a hold ending 30 s before the
    17:00 New York roll into Tuesday's session (sr.horizon_end); a NULL hold falls back to the decision day."""
    db = _db(tmp_path)
    fri = pd.Timestamp("2026-12-04 20:00", tz="UTC")                       # 15:00 New York, session day Fri 12-04
    _held(db, "a", fri, 3 * 86400.0)
    _held(db, "b", fri + pd.Timedelta(minutes=1), 3 * 86400.0 + 7110.0)   # ends Mon 21:59:30 UTC (16:59:30 NY)
    _held(db, "c", fri + pd.Timedelta(minutes=2), None)
    rows = {r.candidate_id: r for r in H.read_rows(db, account="icm-probe", arm="RBR15", model_version=V0,
                                                    activation_ns=int(ACT.value))}
    assert (rows["a"].horizon_day, rows["b"].horizon_day, rows["c"].horizon_day) == \
        ("2026-12-07", "2026-12-08", "2026-12-04")


def test_an_unlabelled_friday_candidate_with_a_3_day_hold_is_voided_three_session_days_after_monday(tmp_path):
    db = _db(tmp_path)
    _held(db, "a", pd.Timestamp("2026-12-04 20:00", tz="UTC"), 3 * 86400.0)
    held = H.run(db, today="2026-12-10", offline=_offline_keep)            # Tue, Wed after Monday's horizon: 2
    assert held["entered"] == [] and held["waiting"] == "2026-12-04" and held["n_unresolved"] == 1
    out = H.run(db, today="2026-12-11", offline=_offline_keep)             # Tue, Wed, Thu: 3 -> void
    assert out["entered"] == ["2026-12-04"] and out["n_timeout"] == 1


def test_a_cost_model_refusal_is_no_cost_never_stepped_on_its_recorded_numbers(tmp_path):
    """Quant r2 F3: a stale:cost_model row's cost(x) was priced on the gate's DecisionCost, not v0's priors, so it is
    not v0's decision: no cost (counted n_no_cost), never stepped, whatever its recorded ĝ and cost."""
    rec = {"outcome": "stale", "reason": "cost_model", "ghat": 0.5, "cost_x": 0.1}
    assert H.recorded_keep(rec) == (None, False)
    db = _db(tmp_path)
    [d1] = _days(1)
    _decided(db, d1, 0, outcome="stale", ghat=0.5, cost=0.1, net=2.0, reason="cost_model")
    out = H.run(db, today="2027-12-31")
    assert out["entered"] == [d1] and out["t"] == 0
    assert (out["n_stale"], out["n_no_cost"], out["n_no_vector"], out["n_recomputed"]) == (1, 1, 0, 0)
    [row] = H.read_rows(db, account="icm-probe", arm="RBR15", model_version=V0, activation_ns=int(ACT.value))
    assert row.missing == "cost" and row.keep is None


@pytest.mark.parametrize(("timeouts", "warns"), [(8, False), (10, True)], ids=["2pct-ok", "2.5pct-warns"])
def test_health_reports_the_timeout_share_and_warns_above_2pct_over_20_days(tmp_path, timeouts, warns):
    """Code review r2 L1 / quant r2 F5: 20 days of 20 candidates, `timeouts` of them never labelled (voided
    unresolved_timeout): the reason shows the timeout share; above 2 % it WARNs (the labeller is failing)."""
    db = _db(tmp_path)
    for i, d in enumerate(_days(20)):
        k = 1 if i < timeouts else 0
        _cands(db, d, [(False, -1.0)] * (20 - k) + [(False, None)] * k)
    out = H.run(db, today="2027-12-31")
    assert out["n_timeout"] == timeouts
    c = _check(tmp_path, "2027-12-31 12:00")
    assert c is not None and (c.status == "warn") is warns
    assert f"timeout {timeouts}/400 = {timeouts / 400:.1%}" in c.reason
    assert (f"unresolved-timeout share {timeouts}/400" in c.reason) is warns


def test_timeouts_count_toward_the_10pct_unscored_share(tmp_path):
    """Code review r2 L1: a timed-out row is not stepped either, so it thins the watch like a missing vector: 2
    no-vector a day (10 %, ok alone) plus 2 timeouts (0.5 %, ok alone) is 10.5 % unscored: WARN."""
    db = _db(tmp_path)
    for i, d in enumerate(_days(20)):
        k = 1 if i < 2 else 0
        _cands(db, d, [(False, -1.0)] * (18 - k) + [(None, -1.0)] * 2 + [(False, None)] * k)
    H.run(db, today="2027-12-31")
    c = _check(tmp_path, "2027-12-31 12:00")
    assert c is not None and c.status == "warn"
    assert "unscored (no-vector + no-cost + unresolved-timeout) share 42/400 = 10.5%" in c.reason
    assert "unresolved-timeout share 2/400" not in c.reason


# ---------------------------------------------------------------------------------------------- quant F2 (12-01)
def _bare(db, cid: str, day: str, i: int, *, features: str | None = None, fver: str | None = None,
          stale_before_model: bool = False, net: float | None = None) -> int:
    """One unpriced RBR15 candidate on its own decision bar; optionally a stale row written before the gate chose a
    model (outcome stale, model_version NULL, nothing priced: the timing bug's rows)."""
    at = int((pd.Timestamp(day, tz="UTC") + pd.Timedelta(hours=2) + i * pd.Timedelta(minutes=15)).value)
    with db.write() as conn:
        conn.execute("INSERT INTO exploration_obs (candidate_id, account_id, arm_id, family, style, tf, side, "
                     "is_control, decision_ns, session_day, taken, recorded_ns, features, feature_version, stop_dist, "
                     "max_hold_s) VALUES (?, 'icm-probe', 'RBR15', 'rb', 'intraday', '15m', 1, 0, ?, ?, 0, 0, ?, ?, "
                     "5.0, 3600.0)", (cid, at, day, features, fver))
        if stale_before_model:
            conn.execute("INSERT INTO sr_v4_gate_decisions (candidate_id, account, arm, model_version, decision_ns, "
                         "outcome, reason, keep, propensity, written_ns) "
                         "VALUES (?, 'icm-probe', 'RBR15', NULL, ?, 'stale', 'models_not_loaded', 0, 0, 0)", (cid, at))
        if net is not None:
            _label(conn, cid, at, net)
    return at


def _snapshot(db, cid: str, at: int, features: str, pit: str) -> None:
    sha = (cid + pit).encode().hex().ljust(64, "0")[:64]
    with db.write() as conn:
        conn.execute("INSERT INTO exploration_feature_vectors VALUES (?, 'fv-snap', 1, ?, 0)", (sha, features))
        conn.execute("INSERT INTO exploration_feature_snapshots (candidate_id, status, vector_sha256, decision_ns, "
                     "bars_as_of_ns, pit, recorded_ns) VALUES (?, 'ok', ?, ?, ?, ?, 0)", (cid, sha, at, at, pit))


def _engine_score(db, cid: str, at: int, score: float, *, version: str = V0, spec: str = "sr-v4") -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO exploration_model_scores (candidate_id, model_version, model_sha256, spec_version, "
                     "feature_version, vector_sha256, score, is_primary, decision_ns, scored_ns) "
                     "VALUES (?, ?, ?, ?, 'fv', ?, ?, 1, ?, ?)", (cid, version, "m" * 64, spec, "v" * 64, score, at, at))


class _Margin:
    @staticmethod
    def margin_row(x: Any) -> float:
        return float(x["g"])


class _Model:
    """A stand-in for v0 as `load_models` serves it: margin = the vector's 'g' (design_row patched to the identity)."""
    feature_versions = ("fv-obs", "fv-snap")
    model = _Margin()


@pytest.fixture
def _identity_design(monkeypatch):
    from goldbot.research import self_retrain as sr
    monkeypatch.setattr(sr, "design_row", lambda f, side: f)


class _FixedCost(H.OfflineScorer):
    """The real ĝ path with a fixed cost(x) (the cost path is tested in test_sr_v4_phase_b)."""
    fixed: float | None = 0.3

    def cost(self, rec: Any) -> float | None:
        return self.fixed


def _scorer(db: Any, cost: float | None = 0.3) -> H.OfflineScorer:
    s = _FixedCost(db, model=_Model(), model_version=V0, broker="icm", minutes=lambda: None)
    s.fixed = cost
    return s


def _logistic(g: float) -> float:
    return 1.0 / (1.0 + math.exp(-g))


@pytest.mark.parametrize(("score", "d"), [(_logistic(2.0), 0.0), (_logistic(-2.0), -1.5), (_logistic(0.31), 0.0),
                                          (_logistic(0.29), -1.5)], ids=["keep", "drop", "just-above", "just-below"])
def test_a_stale_before_model_row_without_a_written_snapshot_is_scored_from_the_engines_v0_score(
        tmp_path, _identity_design, score, d):
    """Quant F2 (12-01): obs.features NULL and only a 'nominal' snapshot (the brain's RBR15 rows), but the engine
    logged v0's decision-time score: keep = 1[gross_from_score(score) - cost > 0], flagged recomputed, stepped; never
    missing "vector"."""
    from goldbot.research import sr_v4
    db = _db(tmp_path)
    [d1] = _days(1)
    at = _bare(db, "c", d1, 0, stale_before_model=True, net=1.5)
    _snapshot(db, "c", at, json.dumps({"g": 9.0}), "nominal")            # never read: write times unknown
    _engine_score(db, "c", at, score)
    assert sr_v4.gross_from_score(score) == pytest.approx(math.log(score / (1 - score)))
    scorer = _scorer(db, cost=0.3)
    out = H.run(db, today="2027-12-31", offline=scorer)
    assert (out["t"], out["n_stale"], out["n_recomputed"], out["n_no_vector"], out["n_no_cost"]) == (1, 1, 1, 0, 0)
    assert out["offline"] == {"scored": 1, "no_vector": 0, "no_cost": 0}
    with db.connection() as conn:
        assert conn.execute("SELECT d_sum FROM sr_v4_harm_days").fetchone()[0] == pytest.approx(d)


def test_the_ghat_source_is_obs_vector_then_written_snapshot_then_engine_score(tmp_path, _identity_design):
    """Precedence (prereg rev 9 implementation note 2): exploration_obs.features > a pit-'written' snapshot > the
    engine's v0 score; a 'nominal' snapshot is never read. Each candidate's sources disagree in sign, so its keep says
    which one was used."""
    db = _db(tmp_path)
    [d1] = _days(1)
    up, down = json.dumps({"g": 5.0}), json.dumps({"g": -5.0})
    a = _bare(db, "a", d1, 0, features=up, fver="fv-obs", net=2.0)        # obs keeps; snapshot and score drop
    _snapshot(db, "a", a, down, "written")
    _engine_score(db, "a", a, _logistic(-5.0))
    b = _bare(db, "b", d1, 1, net=2.0)                                    # snapshot keeps; score drops
    _snapshot(db, "b", b, up, "written")
    _engine_score(db, "b", b, _logistic(-5.0))
    c = _bare(db, "c", d1, 2, net=2.0)                                    # nominal snapshot ignored; score drops
    _snapshot(db, "c", c, up, "nominal")
    _engine_score(db, "c", c, _logistic(-5.0))
    rows = {r.candidate_id: r for r in H.read_rows(db, account="icm-probe", arm="RBR15", model_version=V0,
                                                    activation_ns=int(ACT.value), offline=_scorer(db))}
    assert {k: (r.keep, r.recomputed) for k, r in rows.items()} == \
        {"a": (True, True), "b": (True, True), "c": (False, True)}


def test_a_foreign_feature_version_vector_falls_through_to_the_engine_score(_identity_design):
    """A vector of a feature version v0 never trained on is no vector (OfflineScorer), so the next source applies."""
    db: Any = None
    s = _scorer(db)
    rec = {"decision_ns": 0, "side": 1, "features": json.dumps({"g": 5.0}), "feature_version": "other"}
    assert s.ghat(rec | {"score": _logistic(-1.0)}) == pytest.approx(-1.0)
    assert s.ghat(rec) is None


@pytest.mark.parametrize("score", [0.0, 1.0, float("nan"), None])
def test_a_degenerate_or_absent_engine_score_is_no_vector_never_imputed(score):
    db: Any = None
    s = _scorer(db)
    assert s({"decision_ns": 0, "side": 1, "features": None, "score": score}) == (None, False, "vector")
    assert s.counts == {"scored": 0, "no_vector": 1, "no_cost": 0}


def test_the_fallback_reads_only_v0s_own_sr_v4_score(tmp_path, _identity_design):
    """Another model's score (a learning version, an sr-v2 filter) of the same candidate is never v0's ĝ: the row stays
    unscored and is counted no-vector, with and without the offline scorer."""
    db = _db(tmp_path)
    [d1] = _days(1)
    at = _bare(db, "c", d1, 0, stale_before_model=True, net=1.5)
    _engine_score(db, "c", at, 0.9, version="sr-v4-v1-icm-RBR15-def")
    _engine_score(db, "c", at, 0.9, version="sr-v2-icm-RBR15", spec="sr-v2")
    [row] = H.read_rows(db, account="icm-probe", arm="RBR15", model_version=V0, activation_ns=int(ACT.value),
                        offline=_scorer(db))
    assert (row.keep, row.missing) == (None, "vector")
    out = H.run(db, today="2027-12-31")
    assert (out["t"], out["n_no_vector"], out["n_stale"]) == (0, 1, 1)


def test_a_row_with_no_vector_no_snapshot_and_no_score_is_counted_unscored_never_imputed(tmp_path, _identity_design):
    db = _db(tmp_path)
    [d1] = _days(1)
    _bare(db, "c", d1, 0, stale_before_model=True, net=1.5)
    out = H.run(db, today="2027-12-31", offline=_scorer(db))
    assert out["entered"] == [d1] and (out["t"], out["n_no_vector"], out["n_stale"]) == (0, 1, 1)
    assert out["offline"] == {"scored": 0, "no_vector": 1, "no_cost": 0}


def test_without_a_scorer_a_row_with_only_an_engine_score_is_no_cost_not_no_vector(tmp_path):
    """The job runs unscored when v0 cannot be loaded: a row whose ĝ is known from the engine score lacks only its
    cost, so it is counted no-cost."""
    db = _db(tmp_path)
    [d1] = _days(1)
    at = _bare(db, "c", d1, 0, stale_before_model=True, net=1.5)
    _engine_score(db, "c", at, 0.9)
    [row] = H.read_rows(db, account="icm-probe", arm="RBR15", model_version=V0, activation_ns=int(ACT.value))
    assert (row.keep, row.missing) == (None, "cost")


# ---------------------------------------------------------------------------------------------- re-record (F2 cond. 2)
def _engine_scored_day(db, day: str, scores: Sequence[float], nets: Sequence[float]) -> None:
    """A day of stale-before-model candidates the engine scored (no vector, no snapshot): unscored by a reader
    without the engine-score source, scored by the current one."""
    for i, (p, net) in enumerate(zip(scores, nets, strict=True)):
        cid = f"RBR15:15m:{day}:e{i}"
        at = _bare(db, cid, day, i, stale_before_model=True, net=net)
        _engine_score(db, cid, at, p)


def _old_reader_run(db, today: str) -> dict[str, Any]:
    """The 2026-11-30 situation: the day recorded by a reader that could not score these rows (t = 0)."""
    return H.run(db, today=today)


def _state_cols(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in r.items() if k != "written_ns"} for r in rows]


def _rerecord(db, day: str, **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"account": "icm-probe", "arm": "RBR15", "model_version": V0, "day": day, "reason": "quant F2 note 2",
            "today": "2027-12-31", "offline": _scorer(db)} | kw
    return H.rerecord(db, **args)


SCORES, NETS = (_logistic(-2.0), _logistic(2.0), _logistic(-3.0)), (2.5, -1.0, 4.0)


def test_rerecord_gives_exactly_the_state_the_current_reader_would_have_produced_from_the_start(
        tmp_path, _identity_design):
    """Quant F2 condition 2: a day recorded at t = 0 by the old reader, re-recorded, equals (every column but the
    write time) the same day entered by the current reader from the start; a later day then continues from it
    exactly as it would have."""
    old, fresh = _db(tmp_path / "old"), _db(tmp_path / "fresh")
    d1, d2 = _days(2)
    for db in (old, fresh):
        _engine_scored_day(db, d1, SCORES, NETS)
    assert _old_reader_run(old, today=d2)["t"] == 0
    assert H.run(fresh, today=d2, offline=_scorer(fresh))["t"] == 3
    out = _rerecord(old, d1)
    assert out["old"]["t"] == 0 and out["new"]["t"] == 3
    assert _state_cols(H.day_rows(old, "icm-probe", "RBR15", V0)) == _state_cols(H.day_rows(fresh, "icm-probe",
                                                                                             "RBR15", V0))
    assert H.load_state(old, "icm-probe", "RBR15", V0) == H.load_state(fresh, "icm-probe", "RBR15", V0)
    for db in (old, fresh):
        _engine_scored_day(db, d2, SCORES[:2], NETS[:2])
        H.run(db, today="2027-12-31", offline=_scorer(db))
    assert _state_cols(H.day_rows(old, "icm-probe", "RBR15", V0)) == _state_cols(H.day_rows(fresh, "icm-probe",
                                                                                             "RBR15", V0))


def test_after_a_rerecord_every_reader_sees_the_day_once_with_its_new_row(tmp_path, _identity_design):
    """The view hides the superseded row and shows its re-record once (load_state, the envelope window, health);
    the old row stays in sr_v4_harm_days and the audit row keeps the reason, the old row and the time."""
    from goldbot.ops.checks import sr_v4_harm as C
    db = _db(tmp_path)
    [d1] = _days(1)
    _engine_scored_day(db, d1, SCORES, NETS)
    _old_reader_run(db, today="2027-12-31")
    _rerecord(db, d1)
    rows = H.day_rows(db, "icm-probe", "RBR15", V0)
    assert [(r["session_day"], r["t"]) for r in rows] == [(d1, 3)]
    assert H.load_state(db, "icm-probe", "RBR15", V0).t == 3
    assert H._recent(db, "icm-probe", "RBR15", V0) == ([3], False)
    with db.connection() as conn:
        assert conn.execute("SELECT t FROM sr_v4_harm_days").fetchall() == [(0,)]          # never deleted
        reason, old, new, at = conn.execute("SELECT reason, old_row, new_row, written_ns FROM sr_v4_harm_supersede"
                                            ).fetchone()
        assert reason == "quant F2 note 2" and json.loads(old)["t"] == 0 and json.loads(new)["t"] == 3 and at > 0
        for t in ("sr_v4_harm_supersede", "sr_v4_harm_days_rerecorded"):
            with pytest.raises(Exception, match="append-only"):
                conn.execute(f"DELETE FROM {t}")
    from goldbot.db.connection import db_path
    con = __import__("sqlite3").connect(str(db_path(tmp_path, "aux")))
    try:
        waits = C.waits_of(con, pd.Timestamp("2027-12-31 12:00", tz="UTC"))
    finally:
        con.close()
    assert next(iter(waits.values())).entered_any
    c = _check(tmp_path, "2027-12-31 12:00")
    assert c is not None and f": 3 rows to {d1}" in c.reason and "recomputed 3/3 = 100.0%" in c.reason, c.reason


def test_rerecord_refuses_a_day_that_is_not_the_latest(tmp_path, _identity_design):
    db = _db(tmp_path)
    d1, d2 = _days(2)
    _engine_scored_day(db, d1, SCORES, NETS)
    _engine_scored_day(db, d2, SCORES, NETS)
    _old_reader_run(db, today="2027-12-31")
    with pytest.raises(H.RerecordRefused, match="not the latest"):
        _rerecord(db, d1)
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sr_v4_harm_supersede").fetchone()[0] == 0


@pytest.mark.parametrize("reason", ["", "   "])
def test_rerecord_refuses_without_a_reason(tmp_path, _identity_design, reason):
    db = _db(tmp_path)
    [d1] = _days(1)
    _engine_scored_day(db, d1, SCORES, NETS)
    _old_reader_run(db, today="2027-12-31")
    with pytest.raises(H.RerecordRefused, match="reason"):
        _rerecord(db, d1, reason=reason)
    assert H.load_state(db, "icm-probe", "RBR15", V0).t == 0


def test_rerecord_is_once_per_day_and_refuses_a_day_never_recorded(tmp_path, _identity_design):
    db = _db(tmp_path)
    d1, d2 = _days(2)
    _engine_scored_day(db, d1, SCORES, NETS)
    _old_reader_run(db, today="2027-12-31")
    with pytest.raises(H.RerecordRefused, match="not recorded"):
        _rerecord(db, d2)
    _rerecord(db, d1)
    with pytest.raises(H.RerecordRefused, match="already re-recorded"):
        _rerecord(db, d1)


def test_rerecord_refuses_when_the_old_row_was_not_entered_from_the_stored_state(tmp_path, _identity_design):
    """The state stored before the day must be the one the old row was entered from (here: a later day's row whose
    t does not continue the chain)."""
    db = _db(tmp_path)
    d1, d2 = _days(2)
    H.ensure_tables(db)
    with db.write() as conn:
        for day, t, n in ((d1, 2, 2), (d2, 7, 1)):                    # 7 - 1 != 2: a broken chain
            H._insert_day(conn, H.DAYS_TABLE, ("icm-probe", "RBR15", V0, day, t, n, n, 0.0, 0.1, 0.0, 0.0, 0.0, 0.0,
                                               0.0, 1.0, 0, 0, 0, 0, 0, 0, 1.0, 0, 0, 1))
    with pytest.raises(H.RerecordRefused, match="not entered from the state"):
        _rerecord(db, d2)


def test_rerecord_refuses_a_fired_day(tmp_path, _identity_design):
    db = _db(tmp_path)
    [d1] = _days(1)
    H.ensure_tables(db)
    with db.write() as conn:
        H._insert_day(conn, H.DAYS_TABLE, ("icm-probe", "RBR15", V0, d1, 0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
                                           0.0, 1.0, 0, 0, 0, 0, 0, 0, 0.0, 0, 1, 1))
    with pytest.raises(H.RerecordRefused, match="fired"):
        _rerecord(db, d1)


def test_the_rerecord_cli_refuses_without_a_reason_and_while_the_job_lock_is_held(tmp_path, monkeypatch):
    from goldbot.ops.scheduler import job_lock, job_lock_path
    assert H.main(["rerecord", "--account", "icm-probe", "--arm", "RBR15", "--model", V0, "--day", "2026-11-30",
                   "--reason", " ", "--state-dir", str(tmp_path)]) == 2
    _db(tmp_path)
    with job_lock(job_lock_path(tmp_path, "sr_v4_harm")):
        assert H.main(["rerecord", "--account", "icm-probe", "--arm", "RBR15", "--model", V0, "--day", "2026-11-30",
                       "--reason", "quant F2", "--state-dir", str(tmp_path)]) == 2


def test_the_job_rerecord_uses_the_jobs_scorer_and_refuses_when_it_cannot_load_v0(tmp_path, monkeypatch,
                                                                                    _identity_design):
    """The re-record runs on the daily job's own reader (`jobs._harm_scorer`), never a weaker one."""
    from goldbot.ops import jobs
    db = _db(tmp_path)
    [d1] = _days(1)
    _engine_scored_day(db, d1, SCORES, NETS)
    _old_reader_run(db, today="2027-12-31")
    kw: dict[str, Any] = {"account": "icm-probe", "arm": "RBR15", "model_version": V0, "day": d1, "reason": "F2"}
    now = pd.Timestamp("2027-12-31 12:00", tz="UTC")
    with pytest.raises(H.RerecordRefused, match="offline scorer is unavailable"):   # v0's model '{}': not loadable
        jobs.sr_v4_harm_rerecord(_job_ctx(tmp_path), now, **kw)
    monkeypatch.setattr(H.OfflineScorer, "for_v0", classmethod(lambda cls, db, **_k: _scorer(db)))
    out = jobs.sr_v4_harm_rerecord(_job_ctx(tmp_path), now, **kw)
    assert (out["old"]["t"], out["new"]["t"]) == (0, 3)


def test_the_rerecord_cli_refuses_and_writes_nothing_when_the_job_lock_cannot_be_taken(tmp_path, monkeypatch,
                                                                                         _identity_design):
    """Quant F2.R2: job_lock yields False when the flock cannot be taken for any reason but another holder (no flock,
    an unwritable state dir): the re-record is refused (exit 2) and never reaches the job."""
    from contextlib import contextmanager

    from goldbot.ops import jobs, scheduler
    db = _db(tmp_path)
    [d1] = _days(1)
    _engine_scored_day(db, d1, SCORES, NETS)
    _old_reader_run(db, today="2027-12-31")

    @contextmanager
    def no_lock(_path):
        yield False

    reached: list[Any] = []

    def job(*a: Any, **k: Any) -> dict[str, Any]:
        reached.append(a)
        return {}

    monkeypatch.setattr(scheduler, "job_lock", no_lock)
    monkeypatch.setattr(jobs, "sr_v4_harm_rerecord", job)
    assert H.main(["rerecord", "--account", "icm-probe", "--arm", "RBR15", "--model", V0, "--day", d1,
                   "--reason", "quant F2", "--state-dir", str(tmp_path)]) == 2
    assert reached == []
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sr_v4_harm_supersede").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM sr_v4_harm_days_rerecorded").fetchone()[0] == 0


def test_health_fails_when_an_audit_row_has_no_rerecorded_row(tmp_path, _identity_design):
    """Quant F2.R1: the view hides a recorded day only through a supersede row; one whose re-recorded row is missing
    would hide the day silently, so health FAILs naming it. A complete re-record stays ok/warn."""
    db = _db(tmp_path)
    [d1] = _days(1)
    _engine_scored_day(db, d1, SCORES, NETS)
    _old_reader_run(db, today="2027-12-31")
    _rerecord(db, d1)
    c = _check(tmp_path, "2027-12-31 12:00")
    assert c is not None and c.status != "fail"
    with db.write() as conn:
        conn.execute("DROP TRIGGER sr_v4_harm_days_rerecorded_no_delete")
        conn.execute("DELETE FROM sr_v4_harm_days_rerecorded")
    assert H.day_rows(db, "icm-probe", "RBR15", V0) == []                 # the day is hidden
    c = _check(tmp_path, "2027-12-31 12:00")
    assert c is not None and c.status == "fail"
    assert f"icm-probe/RBR15/{V0} {d1}" in c.reason and "no re-recorded row" in c.reason


# ---------------------------------------------------------------------------------------------- SRE F1 / F2 (12-01)
@pytest.mark.parametrize("case", ["no_flock", "root", "not_owner"])
def test_the_rerecord_cli_refuses_as_root_as_a_non_owner_and_without_the_lock_and_writes_nothing(
        tmp_path, monkeypatch, _identity_design, case):
    """SRE F1 (mirrors run_job.refusal and Scheduler.run_job): exit 2, the job never reached, nothing written, when
    the flock cannot be taken, when run as root, or by a user who does not own state/aux.db."""
    import os
    from contextlib import contextmanager

    from goldbot.ops import jobs, scheduler
    db = _db(tmp_path)
    [d1] = _days(1)
    _engine_scored_day(db, d1, SCORES, NETS)
    _old_reader_run(db, today="2027-12-31")
    reached: list[Any] = []

    def job(*a: Any, **k: Any) -> dict[str, Any]:
        reached.append(a)
        return {}

    monkeypatch.setattr(jobs, "sr_v4_harm_rerecord", job)
    if case == "no_flock":
        @contextmanager
        def no_lock(_path):
            yield False
        monkeypatch.setattr(scheduler, "job_lock", no_lock)
    else:
        uid = 0 if case == "root" else os.geteuid() + 1
        monkeypatch.setattr(os, "geteuid", lambda: uid)
    assert H.main(["rerecord", "--account", "icm-probe", "--arm", "RBR15", "--model", V0, "--day", d1,
                   "--reason", "quant F2", "--state-dir", str(tmp_path)]) == 2
    assert reached == []
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sr_v4_harm_supersede").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM sr_v4_harm_days_rerecorded").fetchone()[0] == 0


def _day(conn, day: str, t: int, n: int) -> None:
    H._insert_day(conn, H.DAYS_TABLE, ("icm-probe", "RBR15", V0, day, t, n, n, 0.0, 0.1, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0,
                                       0, 0, 0, 0, 0, 0, float(n), 0, 0, 1))


def test_health_warns_when_the_current_chain_forks(tmp_path):
    """SRE F2: each current row's t - n must equal the previous current row's t (0 for the first) for the same
    (account, arm, model); a fork (a rollback below the re-record spanning a 00:20 run) WARNs naming the day."""
    db = _db(tmp_path)
    d1, d2, d3 = _days(3)
    H.ensure_tables(db)
    with db.write() as conn:
        _day(conn, d1, 3, 3)
        _day(conn, d2, 5, 2)
    c = _check(tmp_path, "2027-12-31 12:00")
    assert c is not None and "chain" not in c.reason
    with db.write() as conn:
        _day(conn, d3, 4, 2)                                            # entered from t = 2, not 5: forked
    c = _check(tmp_path, "2027-12-31 12:00")
    assert c is not None and c.status == "warn"
    assert f"icm-probe/RBR15/{V0} {d3}: t - n = 2 != previous t 5" in c.reason, c.reason
