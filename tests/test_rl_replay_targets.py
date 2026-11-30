"""RL replay targets (quant review H3(c); goldbot/research/rl_reward.py `score_replay`): the trainer's targets, one
per candidate and size f in {0.25, 0.5, 1}, on its r2 replay label:

    z_f = f x r2net - lambda_os x f x o_r2 - lambda_dd x ddelta_r2(f)

o_r2 is the gross gap through the stop on a replay stop exit; ddelta_r2(f) the candidate's share of the drawdown
beyond 1 R of its UTC risk day's path P_v(day) u {i at f}: P_v the variant's own logged takes that day on that broker
(`rl_decisions`, each at its logged f; skips are f 0 and off the path; only the variant's arms), i's own logged take
replaced by f (quant R1). Append-only aux.db `policy_replay_targets`; `policy_rewards` stays the on-policy record."""
from __future__ import annotations

import sqlite3

import pandas as pd
import pytest

from goldbot.research import rl_reward
from goldbot.research.rl_reward import Penalties
from tests.test_rl_reward import BROKER, TUE, _candidate, _db, _obs, _replay

VARIANT = "A"

DAY = TUE + pd.Timedelta(hours=2)                       # Tuesday 22:00 UTC: one risk day
SETTLED = pd.Timestamp("2025-03-05", tz="UTC") + rl_reward.LABEL_WAIT + pd.Timedelta(hours=1)


def _targets(db, variant: str = VARIANT, **kw):
    rl_reward.score_replay(db, broker=BROKER, now=SETTLED, variant_id=variant, **kw)
    t = rl_reward.read_replay_targets(db, broker=BROKER, variant_id=variant)
    return {(r["candidate_id"], r["size_f"]): r for r in t.to_dict("records")}


def _decide(db, cid: str, f: float, *, variant: str = VARIANT, arm: str = "a", served: bool = False,
            explore: bool = False) -> None:
    """The variant's logged decision on candidate `cid` (f 0: skip)."""
    assert rl_reward.record_decision(db, rl_reward.RlDecision(
        candidate_id=cid, variant_id=variant, account_id="icm-demo", broker=BROKER, arm_id=arm + "RL",
        base_arm_id=arm, action="take" if f > 0 else "skip", f_a=f, served=served, explore=explore, mu=0.3,
        decided_utc=DAY))


def _labelled(db, cid: str, net: float, minute: int, *, arm: str = "a") -> None:
    _candidate(db, cid, taken=False, blocked="control_thinned", arm=arm)
    _replay(db, cid, net, at=DAY + pd.Timedelta(minutes=minute), barrier="time")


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


def test_replay_drawdown_path_is_the_variants_own_logged_takes_plus_candidate_i(tmp_path):
    """P_v: p1 taken at f 1 (-1.5), p2 at f 0.5 (-1.0 -> -0.5); s1 a logged skip (-3.0, off the path); i not taken
    (-0.4). At f 1, i's path is p1, p2, i: DD 2.4 R, 1.4 beyond, i's share 0.4 / 2.4. p1's own target at f 0.25
    replaces its logged f 1: -0.375, -0.5, within 1 R."""
    db = _db(tmp_path)
    for k, (cid, net) in enumerate((("p1", -1.5), ("p2", -1.0), ("s1", -3.0), ("i", -0.4))):
        _labelled(db, cid, net, k)
    _decide(db, "p1", 1.0, served=True)
    _decide(db, "p2", 0.5, explore=True)
    _decide(db, "s1", 0.0)
    got = _targets(db, penalties=Penalties(overshoot=0.0, drawdown=0.5))
    assert got[("i", 1.0)]["drawdown_r"] == pytest.approx(0.4 / 2.4 * 1.4)
    assert got[("i", 1.0)]["target"] == pytest.approx(-0.4 - 0.5 * 0.4 / 2.4 * 1.4)
    assert got[("p1", 0.25)]["drawdown_r"] == 0.0
    assert got[("p1", 1.0)]["drawdown_r"] == pytest.approx(1.5 / 2.0 * 1.0)      # p1 1.0, p2 0.5: DD 2.0
    assert got[("s1", 1.0)]["drawdown_r"] == pytest.approx(3.0 / 5.0 * 4.0)       # a skip's own target: s1 at f 1


def test_replay_path_excludes_other_arms_and_other_variants(tmp_path):
    """Takes logged by another variant, or by this variant on an arm outside its set, are not on its path: i alone,
    -1.5 at f 1, carries its own 0.5 R beyond 1 R."""
    db = _db(tmp_path)
    _labelled(db, "b-take", -2.0, 0)
    _labelled(db, "o-take", -2.0, 1, arm="other")
    _labelled(db, "i", -1.5, 2)
    _decide(db, "b-take", 1.0, variant="B")
    _decide(db, "o-take", 1.0, arm="other")
    got = _targets(db, penalties=Penalties(overshoot=0.0, drawdown=0.5), arms={"a"})
    assert got[("i", 1.0)]["drawdown_r"] == pytest.approx(0.5)
    assert ("o-take", 1.0) not in got                                   # an arm outside the set: no target either
    assert got[("b-take", 1.0)]["drawdown_r"] == pytest.approx(1.0)     # alone on A's path (B's take is B's)


def test_score_replay_refuses_no_variant(tmp_path):
    db = _db(tmp_path)
    for variant in (None, ""):
        with pytest.raises(ValueError, match="variant"):
            rl_reward.score_replay(db, broker=BROKER, now=SETTLED, variant_id=variant)  # type: ignore[arg-type]


def test_before_any_logged_decision_the_path_is_the_candidate_alone(tmp_path):
    """Nets -1.5, +0.5, -1.0 with no decision log (before Phase A): each is its own path, at its size."""
    db = _db(tmp_path)
    for k, (cid, r) in enumerate((("a", -1.5), ("b", 0.5), ("c", -1.0))):
        _labelled(db, cid, r, k)
    got = _targets(db, penalties=Penalties(overshoot=0.0, drawdown=0.5))
    assert got[("a", 1.0)]["drawdown_r"] == pytest.approx(0.5) and got[("a", 0.5)]["drawdown_r"] == 0.0
    assert got[("b", 1.0)]["drawdown_r"] == 0.0 and got[("c", 1.0)]["drawdown_r"] == 0.0
    assert got[("a", 1.0)]["target"] == pytest.approx(-1.5 - 0.5 * 0.5)


def test_a_replay_day_is_written_only_once_its_labels_have_had_time_to_resolve(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "c-1", taken=False, blocked="control_thinned")
    _replay(db, "c-1", 0.5, at=DAY)
    assert rl_reward.score_replay(db, broker=BROKER, now=DAY + pd.Timedelta(days=1), variant_id=VARIANT) == 0
    assert rl_reward.score_replay(db, broker=BROKER, now=SETTLED, variant_id=VARIANT) == 3
    assert rl_reward.score_replay(db, broker=BROKER, now=SETTLED, variant_id=VARIANT) == 0      # once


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
    rl_reward.score_replay(db, broker=BROKER, now=SETTLED, variant_id=VARIANT)
    assert rl_reward.read_rewards(db, broker=BROKER).empty
    with db.connection() as conn:
        for sql in ("UPDATE policy_replay_targets SET target = 1.0", "DELETE FROM policy_replay_targets"):
            with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                conn.execute(sql)
