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
from tests.test_rl_reward import BROKER, TUE, _candidate, _close_of, _db, _obs, _replay, decision

VARIANT = "A"

DAY = TUE + pd.Timedelta(hours=2)                       # Tuesday 22:00 UTC: one risk day
SETTLED = pd.Timestamp("2025-03-05", tz="UTC") + rl_reward.LABEL_WAIT + pd.Timedelta(hours=1)


def _targets(db, variant: str = VARIANT, **kw):
    rl_reward.score_replay(db, broker=BROKER, now=SETTLED, variant_id=variant, **kw)
    t = rl_reward.read_replay_targets(db, broker=BROKER, variant_id=variant)
    return {(r["candidate_id"], r["size_f"]): r for r in t.to_dict("records")}


def _decide(db, cid: str, f: float, *, variant: str = VARIANT, arm: str = "a", served: bool = False,
            explore: bool = False, account: str = "icm-demo") -> None:
    """The variant's logged decision on candidate `cid` (f 0: skip), at the candidate's own decision close."""
    assert rl_reward.record_decision(db, decision(cid, f, variant_id=variant, arm_id=arm + "RL", base_arm_id=arm,
                                                  served=served, explore=explore, account_id=account,
                                                  decision_close_utc=_close_of(db, cid)))


def _labelled(db, cid: str, net: float, minute: int, *, arm: str = "a", account: str = "icm-demo",
              at: pd.Timestamp | None = None) -> None:
    _candidate(db, cid, taken=False, blocked="control_thinned", arm=arm, account=account, at=at)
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


WED = pd.Timestamp("2025-03-05", tz="UTC")              # the end of DAY's UTC risk day


def _count(db, now) -> int:
    return rl_reward.score_replay(db, broker=BROKER, now=now, variant_id=VARIANT)


def test_a_replay_day_settles_an_hour_after_it_ends_once_every_path_member_has_resolved(tmp_path):
    """Quant R4 (a): the earliest of end + 1 h with every P_v member and i resolved, and end + LABEL_WAIT."""
    db = _db(tmp_path)
    _labelled(db, "p1", -0.5, 0)
    _labelled(db, "i", 0.5, 1)
    _decide(db, "p1", 1.0)
    assert _count(db, DAY + pd.Timedelta(minutes=30)) == 0                    # the day has not ended
    assert _count(db, WED + pd.Timedelta(minutes=30)) == 0                    # ended, not an hour ago
    assert _count(db, WED + rl_reward.DAY_SETTLE) == 6                        # p1 and i, three sizes each
    assert _count(db, WED + rl_reward.DAY_SETTLE) == 0                        # once


def test_an_unresolved_path_member_holds_the_day_until_label_wait(tmp_path):
    """p2, a take decided on the day that may still exit on it, is unresolved: the day waits to end + LABEL_WAIT and
    is then written on the path it has."""
    db = _db(tmp_path)
    _labelled(db, "i", -1.5, 1)
    _candidate(db, "p2", taken=False, blocked="control_thinned")             # decided Tuesday, no label yet
    _decide(db, "p2", 1.0)
    assert _count(db, WED + pd.Timedelta(days=2)) == 0
    assert _count(db, WED + rl_reward.LABEL_WAIT) == 3
    got = _targets(db, penalties=Penalties(overshoot=0.0, drawdown=0.5))
    assert got[("i", 1.0)]["drawdown_r"] == pytest.approx(0.5)               # i alone


def test_a_take_whose_hold_cannot_reach_the_day_does_not_hold_it(tmp_path):
    db = _db(tmp_path)
    _labelled(db, "i", 0.5, 1)
    _candidate(db, "old", taken=False, blocked="control_thinned", at=TUE - pd.Timedelta(days=2))   # 1-day hold
    _decide(db, "old", 1.0)
    assert _count(db, WED + rl_reward.DAY_SETTLE) == 3


def test_a_late_label_is_scored_on_the_full_current_path_and_written_rows_never_change(tmp_path):
    db = _db(tmp_path)
    _labelled(db, "i", -1.5, 1)
    _decide(db, "i", 1.0)
    _candidate(db, "p2", taken=False, blocked="control_thinned")
    _decide(db, "p2", 1.0)
    assert _count(db, WED + rl_reward.LABEL_WAIT) == 3
    before = _targets(db, penalties=Penalties(overshoot=0.0, drawdown=0.5))[("i", 1.0)]
    _replay(db, "p2", -1.0, at=DAY + pd.Timedelta(minutes=2), barrier="time")   # resolves late, on the same day
    got = _targets(db, penalties=Penalties(overshoot=0.0, drawdown=0.5))
    assert got[("i", 1.0)]["drawdown_r"] == before["drawdown_r"] == pytest.approx(0.5)      # never revised
    assert got[("p2", 1.0)]["drawdown_r"] == pytest.approx(1.0 / 2.5 * 1.5)                # i -1.5, p2 -1.0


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


def test_replay_overshoot_is_the_stop_leg_only_no_entry_slippage_no_spread(tmp_path):
    """Quant R6: the r2 entry is the ask (long) / bid (short) open before any charge, the entry slippage s_e is its own
    column, and the stop level is measured from that entry; a stop filled at level - s_x has o_r2 = s_x / stop_dist
    exactly: neither the spread nor the entry slippage is overshoot."""
    db = _db(tmp_path)
    _candidate(db, "long", taken=False, blocked="control_thinned")
    _replay(db, "long", -1.2, at=DAY, barrier="stop", exit_price=2900.0 - 5.0 - 0.3)      # s_e 0.1 in its column
    _candidate(db, "short", side=-1, taken=False, blocked="control_thinned")
    _replay(db, "short", -1.2, at=DAY + pd.Timedelta(minutes=1), barrier="stop", exit_price=2900.0 + 5.0 + 0.3)
    got = _targets(db, penalties=Penalties(overshoot=1.0, drawdown=0.0))
    assert got[("long", 1.0)]["overshoot_r"] == pytest.approx(0.3 / 5.0, abs=1e-12)
    assert got[("short", 1.0)]["overshoot_r"] == pytest.approx(0.3 / 5.0, abs=1e-12)


# ------------------------------------------------------------------------------------------- event key (quant F1)
def test_one_event_on_two_icm_accounts_is_one_path_step_and_one_target(tmp_path):
    """The candidate id hashes the account, so one icm signal is two candidates (icm-probe, icm-demo). Keyed by event
    (broker, base arm, decision close, side) it is one step of the variant's path and one target per size: the
    serving account's row (A serves on icm-probe)."""
    db = _db(tmp_path)
    for account, cid in (("icm-probe", "e-probe"), ("icm-demo", "e-demo")):
        _labelled(db, cid, -1.5, 0, account=account, at=TUE)            # one signal: the same close, arm and side
    _decide(db, "e-probe", 1.0, account="icm-probe", served=True)
    # quant M4 on slice A: at most one row per (event, variant), by the table's unique index: a second is refused
    assert not rl_reward.record_decision(db, decision("e-demo", 1.0, variant_id=VARIANT, arm_id="aRL", base_arm_id="a",
                                                      account_id="icm-demo",
                                                      decision_close_utc=_close_of(db, "e-demo")))
    _labelled(db, "i", -0.4, 1, account="icm-probe", at=TUE + pd.Timedelta(minutes=15))
    got = _targets(db, penalties=Penalties(overshoot=0.0, drawdown=0.5))
    assert {c for c, _ in got} == {"e-probe", "i"}                        # one event, one target per size
    assert got[("i", 1.0)]["drawdown_r"] == pytest.approx(0.4 / 1.9 * 0.9)   # -1.5 once, not twice (3.4 R)
    keys = rl_reward.read_replay_targets(db, broker=BROKER, variant_id=VARIANT)["event_key"]
    assert keys.nunique() == 2 and len(keys) == 6
    assert rl_reward.event_key(BROKER, "a", TUE, 1) == got[("e-probe", 1.0)]["event_key"]


@pytest.mark.usefixtures("unknown_arms_are_gold")      # made-up arm ids read as gold (conftest)
def test_r2_label_identical_across_accounts_of_one_broker(tmp_path):
    """One event's r2 label is the same on every account of the broker (the broker's bars and cost cells, the arm's
    send delay: nothing of the account), so the event's label may be read from any of its rows."""
    from goldbot.research import exploration_data as ex
    from tests.test_eval2_replay_v2 import T0, _cand, _fixed, _m1, _v2
    db = _db(tmp_path)
    for account in ("icm-probe", "icm-demo"):
        _cand(db, f"x-{account}", account=account)
    bars = _m1(T0, [(2000.0, 2000.0, 2000.0), (2000.0, 2003.0, 1999.5)] + [(2000.0, 2000.0, 2000.0)] * 20)
    assert ex.label_candidates_v2(db, bars, _fixed(_v2()), broker="icm", cutoff=T0 + pd.Timedelta(minutes=30)) == 2
    obs = ex.read_obs(db, replay_version="r2").set_index("candidate_id")
    for col in ("label_sim_r", "label_mid_r", "label_exit_utc", "label_barrier"):
        assert obs.loc["x-icm-probe", col] == obs.loc["x-icm-demo", col], col
