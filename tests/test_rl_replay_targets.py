"""RL replay targets (quant review H3(c); goldbot/research/rl_reward.py `score_replay`): the trainer's targets, one
per candidate and size f in {0.25, 0.5, 1}, on its r2 replay label:

    z_f = f x r2net - lambda_os x f x o_r2 - lambda_dd x ddelta_r2(f)

o_r2 is the gross gap through the stop on a replay stop exit; ddelta_r2(f) the candidate's share of its account's
UTC risk day's replay drawdown beyond 1 R at size f (H3(b)). Append-only aux.db `policy_replay_targets`;
`policy_rewards` stays the on-policy record."""
from __future__ import annotations

import sqlite3

import pandas as pd
import pytest

from goldbot.research import rl_reward
from goldbot.research.rl_reward import Penalties
from tests.test_rl_reward import BROKER, TUE, _candidate, _db, _obs, _replay

DAY = TUE + pd.Timedelta(hours=2)                       # Tuesday 22:00 UTC: one risk day
SETTLED = pd.Timestamp("2025-03-05", tz="UTC") + rl_reward.LABEL_WAIT + pd.Timedelta(hours=1)


def _targets(db, **kw):
    rl_reward.score_replay(db, broker=BROKER, now=SETTLED, **kw)
    t = rl_reward.read_replay_targets(db, broker=BROKER)
    return {(r["candidate_id"], r["size_f"]): r for r in t.to_dict("records")}


def test_the_sizes_are_a_quarter_a_half_and_one():
    assert rl_reward.REPLAY_SIZES == (0.25, 0.5, 1.0)


def test_with_every_lambda_zero_the_target_is_f_times_the_r2_label_to_1e_9(tmp_path):
    db = _db(tmp_path)
    for k, (cid, r) in enumerate((("c-1", 0.7312345678), ("c-2", -0.4), ("c-3", 2.25))):
        _candidate(db, cid, taken=k == 0, blocked=None if k == 0 else "control_thinned")
        _replay(db, cid, r, at=DAY + pd.Timedelta(minutes=k), barrier="target", exit_price=2910.0)
    got = _targets(db, penalties=Penalties(overshoot=0.0, drawdown=0.0, cap=0.0))
    obs = _obs(db, replay_version="r2")
    for cid in ("c-1", "c-2", "c-3"):
        for f in rl_reward.REPLAY_SIZES:
            assert abs(got[(cid, f)]["target"] - f * obs.loc[cid, "label_sim_r"]) < 1e-9
    assert len(got) == 9


def test_the_overshoot_is_the_gross_gap_through_the_stop_on_a_replay_stop_exit_only(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "gap", taken=False, blocked="control_thinned")
    _replay(db, "gap", -1.3, barrier="stop", exit_price=2894.0)          # 6.0 through a 5.0 stop: 0.2 R gross
    _candidate(db, "time", taken=False, blocked="control_thinned")
    _replay(db, "time", -1.3, at=DAY + pd.Timedelta(minutes=1), barrier="time", exit_price=2894.0)
    got = _targets(db, penalties=Penalties(overshoot=1.0, drawdown=0.0))
    assert got[("gap", 1.0)]["overshoot_r"] == pytest.approx(0.2)
    assert got[("gap", 0.5)]["target"] == pytest.approx(0.5 * -1.3 - 1.0 * 0.5 * 0.2)
    assert got[("time", 1.0)]["overshoot_r"] == 0.0 and got[("time", 1.0)]["target"] == pytest.approx(-1.3)


def test_the_drawdown_term_is_each_losers_share_of_the_replay_day_beyond_one_r_at_its_size(tmp_path):
    """Nets -1.5, +0.5, -1.0 on one UTC day: at f 1 the day falls 2.0 R (1.0 beyond, shared 0.6 / 0.4); at f 0.5 it
    falls 1.0 R (none beyond)."""
    db = _db(tmp_path)
    for k, (cid, r) in enumerate((("a", -1.5), ("b", 0.5), ("c", -1.0))):
        _candidate(db, cid, taken=False, blocked="control_thinned")
        _replay(db, cid, r, at=DAY + pd.Timedelta(minutes=k), barrier="time")
    got = _targets(db, penalties=Penalties(overshoot=0.0, drawdown=0.5))
    assert got[("a", 1.0)]["drawdown_r"] == pytest.approx(0.6) and got[("c", 1.0)]["drawdown_r"] == pytest.approx(0.4)
    assert got[("a", 1.0)]["target"] == pytest.approx(-1.5 - 0.5 * 0.6)
    assert got[("b", 1.0)]["drawdown_r"] == 0.0
    assert got[("a", 0.5)]["drawdown_r"] == 0.0 and got[("a", 0.5)]["target"] == pytest.approx(-0.75)


def test_a_replay_day_is_written_only_once_its_labels_have_had_time_to_resolve(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "c-1", taken=False, blocked="control_thinned")
    _replay(db, "c-1", 0.5, at=DAY)
    assert rl_reward.score_replay(db, broker=BROKER, now=DAY + pd.Timedelta(days=1)) == 0
    assert rl_reward.score_replay(db, broker=BROKER, now=SETTLED) == 3
    assert rl_reward.score_replay(db, broker=BROKER, now=SETTLED) == 0                  # once


def test_a_masked_candidate_has_no_replay_target_and_is_off_the_path(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "mask", taken=False, blocked="stop_above_cap")
    _replay(db, "mask", -3.0, at=DAY, barrier="time")
    _candidate(db, "real", taken=False, blocked="control_thinned")
    _replay(db, "real", -0.5, at=DAY + pd.Timedelta(minutes=1), barrier="time")
    got = _targets(db, penalties=Penalties(drawdown=0.5))
    assert {c for c, _ in got} == {"real"} and got[("real", 1.0)]["drawdown_r"] == 0.0


def test_replay_targets_are_append_only_and_leave_the_on_policy_record_alone(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "c-1", taken=False, blocked="control_thinned")
    _replay(db, "c-1", 0.5, at=DAY)
    rl_reward.score_replay(db, broker=BROKER, now=SETTLED)
    assert rl_reward.read_rewards(db, broker=BROKER).empty
    with db.connection() as conn:
        for sql in ("UPDATE policy_replay_targets SET target = 1.0", "DELETE FROM policy_replay_targets"):
            with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                conn.execute(sql)
