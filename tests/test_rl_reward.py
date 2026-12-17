"""RL reward rl-v1 (RL plan item B1; goldbot/research/rl_reward.py) and its append-only aux.db table `policy_rewards`.

Rule: a taken trade scores its net R = gross - spread - commission - slippage (that broker's measured cost) - swap,
less lambda_os x the loss beyond the stop and lambda_dd x its share of the day's drawdown beyond 1 % of balance; a
cap/RiskGate refusal scores -c_cap; a skipped candidate scores 0 and logs its r2 counterfactual; an unreadable fill
P&L scores the loss at the stop plus the round trip; a missing swap is flagged, never read as 0."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.engine import exploration
from goldbot.engine.exploration import ExplorationRecord
from goldbot.labels.triple_barrier import SwapSpec
from goldbot.research import rl_reward
from goldbot.research.exploration_data import read_obs, record_candidate
from goldbot.research.rl_reward import Penalties

BROKER = "icm"
ACCOUNT = "icm-demo"
TUE = pd.Timestamp("2025-03-04 20:00", tz="UTC")           # a Tuesday evening: a hold to Wednesday crosses a rollover
FX = 0.79                                                   # GBP per USD
SWAP = SwapSpec(long_usd_per_lot=-50.0, short_usd_per_lot=10.0, triple_weekday=2, server_tz="Europe/Athens")
NOW = TUE + pd.Timedelta(days=3)
ZERO = Penalties(overshoot=0.0, drawdown=0.0, cap=0.0)    # every lambda 0: the reward is the net R


def _db(tmp_path: Path) -> Database:
    return Database.open(tmp_path, "aux")


def _close(cid: str) -> pd.Timestamp:
    """A test candidate's own decision close inside TUE's hour (distinct candidates are distinct events, quant F1)."""
    return TUE + pd.Timedelta(seconds=int(hashlib.sha1(cid.encode()).hexdigest(), 16) % 3600)


def _close_of(db: Database, cid: str) -> pd.Timestamp:
    with db.connection() as conn:
        (ns,) = conn.execute("SELECT decision_ns FROM exploration_obs WHERE candidate_id = ?", (cid,)).fetchone()
    return pd.Timestamp(int(ns), unit="ns", tz="UTC")


def _candidate(db: Database, cid: str, *, side: int = 1, taken: bool = True, blocked: str | None = None,
               stop: float = 5.0, at: pd.Timestamp | None = None, arm: str = "a", account: str = ACCOUNT) -> None:
    assert record_candidate(db, candidate_id=cid, account_id=account, broker=BROKER, arm_id=arm, family="fam",
                            style="intraday", tf="15m", side=side, decision_utc=_close(cid) if at is None else at, stop_dist=stop, target_dist=10.0,
                            max_hold_s=86400, taken=taken, blocked_reason=blocked, mu=0.5 if taken else 0.0)


def _replay(db: Database, cid: str, sim_r: float, *, at: pd.Timestamp = TUE + pd.Timedelta(hours=2),
            barrier: str = "stop", exit_price: float = 2895.0) -> None:
    """An r2 label (the exploration_replay side table), entered at 2900."""
    ns = int(at.value)
    with db.write() as conn:
        conn.execute("INSERT INTO exploration_replay VALUES (?, 'r2', ?, ?, ?, ?, 2900.0, ?, 0.1, 0.1, "
                     "'r2-test', ?, ?, NULL, NULL)", (cid, ns, sim_r, sim_r + 0.1, barrier, exit_price, ns - 10**12, ns))


def _trade(db: Database, cid: str, *, side: int = 1, fill: float | None = 2900.0, exit_px: float | None = 2893.0,
           swap: float | None = -0.42, commission: float | None = 0.07, pnl: float | None = -5.5,
           exit_at: pd.Timestamp = TUE + pd.Timedelta(hours=13), censored: bool = False,
           stop_loss: float | None = 3.95, cost: float | None = 0.40) -> ExplorationRecord:
    """A closed exploration ledger row at 0.01 lots (1 oz) and its fill row, written by the engine's own writer
    (`exploration._observe` -> `record_fill`, which computes label_fill_r)."""
    rec = ExplorationRecord(client_order_id=cid, account_id=ACCOUNT, arm_id="a", family="fam", tf="15m", side=side,
                            lots=0.01, signal_utc=TUE, sent_utc=TUE + pd.Timedelta(seconds=1), atr_usd=5.0,
                            stop_usd=5.0, target_usd=10.0, hold_s=86400, fill_price=fill, exit_utc=exit_at,
                            exit_price=exit_px, exit_reason="stop", swap=swap, commission=commission, pnl=pnl,
                            censored=censored, fx_acct_per_usd=FX, stop_loss=stop_loss, cost=cost)
    with db.write() as conn:
        exploration.LEDGER.upsert(conn, rec)
    exploration._observe(SimpleNamespace(_contract_size=lambda: 100.0), db, rec, None)    # type: ignore[arg-type]
    return rec


def decision(cid: str, f: float = 0.0, **kw: Any) -> rl_reward.RlDecision:
    """A logged rl-v1 decision on candidate `cid` (f 0: skip) with the test defaults: variant A on icm-demo, arm a,
    long, decided at TUE (the candidates' decision close), shadow."""
    p_ts = kw.pop("p_ts", (0.4, 0.2, 0.2, 0.2))
    eps = kw.pop("epsilon", 0.1)
    base: dict[str, Any] = dict(candidate_id=cid, variant_id="A", account_id=ACCOUNT, broker=BROKER, arm_id="aRL",
                                base_arm_id="a", side=1, decision_close_utc=TUE, action="take" if f > 0 else "skip",
                                f_a=f, served=False, explore=False, decided_utc=TUE, p_ts_skip=p_ts[0],
                                p_ts_f025=p_ts[1], p_ts_f050=p_ts[2], p_ts_f100=p_ts[3], epsilon=eps,
                                explore_u=0.5, posterior_sha="sha-test", mu=rl_reward.mu_of(f, p_ts, eps))
    return rl_reward.RlDecision(**{**base, **kw})


def _served(db: Database, cid: str, f: float = 1.0, *, variant: str = "A") -> None:
    """The variant's served take of `cid` at f (an `<ARM>RL` row)."""
    assert rl_reward.record_decision(db, decision(cid, f, variant_id=variant, served=True,
                                                  decision_close_utc=_close_of(db, cid)))


def _score(db: Database, **kw: Any) -> Any:
    """The broker's rewards by candidate id after scoring (Any: cells are read with .loc)."""
    rl_reward.score(db, broker=BROKER, now=NOW, **kw)
    return rl_reward.read_rewards(db, broker=BROKER).set_index("candidate_id")


def _obs(db: Database, **kw: Any) -> Any:
    """The broker's candidates by id (`read_obs`; Any: cells are read with .loc)."""
    return read_obs(db, broker=BROKER, **kw).set_index("candidate_id")


# ------------------------------------------------------------------------------------------- the rule, pure
def test_the_lambdas_and_the_cap_cost_are_the_rl_v1_cards_values():
    """prereg-2026-11-30-rl-v1 section 2: lambda_os 1.0, lambda_dd 0.5, c_cap 0.02 R, reward version rl-v1."""
    assert (rl_reward.LAMBDA_OVERSHOOT, rl_reward.LAMBDA_DRAWDOWN, rl_reward.C_CAP) == (1.0, 0.5, 0.02)
    assert Penalties() == Penalties(overshoot=1.0, drawdown=0.5, cap=0.02)
    assert rl_reward.REWARD_VERSION == "rl-v1"


def test_the_card_penalties_apply_by_default(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "r-cap", taken=False, blocked="global_cap")
    _replay(db, "r-cap", 0.5)
    assert _score(db).loc["r-cap", "reward"] == pytest.approx(-0.02)


def test_the_overshoot_penalty_is_zero_inside_the_stop_and_grows_monotonically_with_the_loss_beyond_it():
    nets = [1.5, 0.0, -0.5, -1.0, -1.2, -1.5, -3.0]
    pens = [rl_reward.overshoot_r(r) for r in nets]
    assert pens[:4] == [0.0, 0.0, 0.0, 0.0]
    assert pens[4:] == pytest.approx([0.2, 0.5, 2.0])
    assert all(a <= b for a, b in zip(pens, pens[1:], strict=False))


def test_a_larger_overshoot_lambda_never_raises_a_taken_reward_and_lowers_one_beyond_the_stop():
    def reward(lam: float, exit_px: float) -> float:
        s = rl_reward.taken_reward(fill_r=exit_px - 100.0, commission_r=0.0, swap_r=0.0, drawdown_r=0.0,
                                   stopped=True, size_f=1.0, penalties=Penalties(overshoot=lam))
        assert s.reward is not None
        return s.reward
    beyond = [reward(lam, 98.5) for lam in (0.0, 0.5, 1.0, 2.0)]                   # net -1.5 R: 0.5 R beyond
    assert beyond == pytest.approx([-1.5, -1.75, -2.0, -2.5])
    assert [reward(lam, 100.5) for lam in (0.0, 2.0)] == pytest.approx([0.5, 0.5])  # a winner pays nothing
    deeper = [reward(1.0, x) for x in (99.5, 99.0, 98.8, 98.0)]
    assert all(a > b for a, b in zip(deeper, deeper[1:], strict=False))


def test_a_stop_exit_at_the_stop_price_has_zero_overshoot_whatever_its_costs():
    """Quant H3(a): the overshoot is the GROSS gap through the stop (the fill against the level, before commission
    and swap), and only on a stop exit: costs that take a stopped trade's net below -1 R are not overshoot."""
    pen = Penalties(overshoot=1.0)
    at_level = rl_reward.taken_reward(fill_r=-1.0, commission_r=0.3, swap_r=0.2, drawdown_r=0.0, stopped=True,
                                      size_f=1.0, penalties=pen)
    assert at_level.components["overshoot_r"] == 0.0 and at_level.reward == pytest.approx(-1.5)
    gapped = rl_reward.taken_reward(fill_r=-1.4, commission_r=0.3, swap_r=0.2, drawdown_r=0.0, stopped=True,
                                    size_f=1.0, penalties=pen)
    assert gapped.components["overshoot_r"] == pytest.approx(0.4) and gapped.reward == pytest.approx(-1.9 - 0.4)
    timed = rl_reward.taken_reward(fill_r=-1.4, commission_r=0.3, swap_r=0.2, drawdown_r=0.0, stopped=False,
                                   size_f=1.0, penalties=pen)
    assert timed.components["overshoot_r"] == 0.0 and timed.reward == pytest.approx(-1.9)   # not a stop exit


def test_a_scored_stop_exit_through_its_level_pays_the_gross_gap_and_a_target_exit_pays_none(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "t-gap")
    _trade(db, "t-gap", exit_px=2894.0)                       # 6.0 through a 5.0 stop: 0.2 R gross beyond it
    got = _score(db, penalties=Penalties(overshoot=1.0, drawdown=0.0))
    comp = json.loads(got.loc["t-gap", "components"])
    assert comp["overshoot_r"] == pytest.approx(0.2) and got.loc["t-gap", "reward"] == pytest.approx(comp["net_r"] - 0.2)


def test_the_drawdown_term_is_each_losers_share_of_the_days_r_drawdown_beyond_one_r():
    """Quant H3(b): DD = peak-to-trough of the day's cumulative f x net R in exit order (peak from 0), threshold 1 R;
    each loser carries (its loss / the day's total loss) x max(0, DD - 1 R); a winner none."""
    got = rl_reward.day_drawdown_shares([("a", -1.5), ("b", 0.5), ("c", -1.0)])     # cum -1.5, -1.0, -2.0: DD 2.0
    assert got == pytest.approx({"a": 0.6, "b": 0.0, "c": 0.4})                       # 1.0 R beyond, by 1.5 : 1.0
    assert rl_reward.day_drawdown_shares([("a", 2.0), ("b", -0.8)]) == {"a": 0.0, "b": 0.0}   # 2 -> 1.2: DD 0.8
    assert rl_reward.day_drawdown_shares([("a", 2.0), ("b", -2.5)]) == pytest.approx({"a": 0.0, "b": 1.5})
    assert rl_reward.day_drawdown_shares([("a", -0.5), ("b", -0.4)]) == {"a": 0.0, "b": 0.0}   # inside 1 R
    s = rl_reward.taken_reward(fill_r=-1.0, commission_r=0.0, swap_r=0.0, drawdown_r=0.6, stopped=True,
                               size_f=1.0, penalties=Penalties(drawdown=0.5))
    assert s.reward == pytest.approx(-1.0 - 0.5 * 0.6)
    half = rl_reward.taken_reward(fill_r=-1.4, commission_r=0.1, swap_r=0.0, drawdown_r=0.0, stopped=True,
                                  size_f=0.5, penalties=Penalties(overshoot=1.0))
    assert half.reward == pytest.approx(0.5 * -1.5 - 1.0 * 0.5 * 0.4)                  # f x net - lambda_os x f x o


def test_a_refusal_scores_minus_the_cap_cost_and_a_skip_scores_zero():
    assert rl_reward.refused_reward(Penalties(cap=0.25)).reward == -0.25
    assert rl_reward.refused_reward(ZERO).reward == 0.0
    assert rl_reward.skipped_reward().reward == 0.0


def test_an_unreadable_fill_scores_the_loss_at_the_stop_plus_the_round_trip():
    s = rl_reward.unreadable_reward(round_trip_r=0.08)
    assert s.reward == pytest.approx(-1.08) and "pnl_unreadable" in s.flags


def test_a_missing_swap_without_the_brokers_rate_leaves_the_reward_null_and_flagged_never_zero():
    s = rl_reward.taken_reward(fill_r=1.0, commission_r=0.0, swap_r=None, drawdown_r=0.0, stopped=False,
                               size_f=1.0, penalties=Penalties())
    assert s.reward is None and "swap_missing" in s.flags and s.components["swap_r"] is None


# ------------------------------------------------------------------------------------------- the table, scored
def test_with_every_lambda_zero_a_taken_reward_reproduces_label_fill_r_to_1e_9(tmp_path):
    db = _db(tmp_path)
    for cid, side, exit_px, swap in (("t-long", 1, 2893.0, -0.42), ("t-win", 1, 2911.0, -0.42),
                                     ("t-short", -1, 2896.0, 0.13)):
        _candidate(db, cid, side=side)
        _trade(db, cid, side=side, exit_px=exit_px, swap=swap)
    got = _score(db, penalties=ZERO)
    obs = _obs(db)
    for cid in ("t-long", "t-win", "t-short"):
        assert got.loc[cid, "action"] == "taken"
        assert abs(got.loc[cid, "reward"] - obs.loc[cid, "label_fill_r"]) < 1e-9
        assert not got.loc[cid, "swap_missing"]
    comp = json.loads(got.loc["t-long", "components"])
    assert comp["net_r"] == pytest.approx(got.loc["t-long", "reward"]) and comp["swap_r"] > 0


def test_a_skipped_candidate_scores_zero_and_logs_its_r2_counterfactual_to_1e_9(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "s-thin", taken=False, blocked="control_thinned")
    _candidate(db, "s-gate", taken=False, blocked="model_gate:below_threshold")
    _replay(db, "s-thin", -0.7312345678)
    _replay(db, "s-gate", 1.2345678901)
    got = _score(db)
    obs = _obs(db, replay_version="r2")
    for cid in ("s-thin", "s-gate"):
        assert got.loc[cid, "action"] == "skipped" and got.loc[cid, "reward"] == 0.0
        assert abs(got.loc[cid, "counterfactual"] - obs.loc[cid, "label_sim_r"]) < 1e-9
        assert got.loc[cid, "counterfactual_version"] == "r2"


def test_a_cap_refusal_scores_minus_c_cap_and_still_logs_its_counterfactual(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "r-cap", taken=False, blocked="global_cap")
    _replay(db, "r-cap", 0.5)
    got = _score(db, penalties=Penalties(cap=0.1))
    assert got.loc["r-cap", "action"] == "refused" and got.loc["r-cap", "reward"] == pytest.approx(-0.1)
    assert got.loc["r-cap", "counterfactual"] == pytest.approx(0.5)


def test_an_unlabelled_skip_waits_for_its_counterfactual_then_is_written_flagged_after_the_wait(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "s-wait", taken=False, blocked="control_thinned")
    assert rl_reward.score(db, broker=BROKER, now=TUE + pd.Timedelta(hours=3)) == 0
    assert rl_reward.score(db, broker=BROKER, now=TUE + rl_reward.LABEL_WAIT + pd.Timedelta(hours=1)) == 1
    [row] = rl_reward.read_rewards(db, broker=BROKER).to_dict("records")
    assert row["counterfactual"] is None or pd.isna(row["counterfactual"])
    assert "counterfactual_unresolved" in json.loads(row["flags"])


def test_an_unreadable_fill_pnl_scores_the_rows_own_stop_loss_plus_its_measured_round_trip(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "t-lost")
    _trade(db, "t-lost", pnl=None, stop_loss=3.95, cost=0.40)
    got = _score(db, penalties=ZERO)
    assert got.loc["t-lost", "reward"] == pytest.approx(-1.0 - 0.40 / 3.95)
    assert "pnl_unreadable" in json.loads(got.loc["t-lost", "flags"])


def test_a_missing_swap_on_an_overnight_trade_is_flagged_and_imputed_from_the_brokers_rate_not_zero(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "t-known")
    _trade(db, "t-known", swap=0.0)
    _candidate(db, "t-noswap")
    _trade(db, "t-noswap", swap=None)
    with_rate = _score(db, swap_spec=SWAP, penalties=ZERO)
    assert bool(with_rate.loc["t-noswap", "swap_missing"]) and not bool(with_rate.loc["t-known", "swap_missing"])
    assert "swap_imputed" in json.loads(with_rate.loc["t-noswap", "flags"])
    # one rollover (Tue -> Wed) at -$50 a lot = $0.50/oz paid on a 5.0 stop: 0.1 R below the zero-swap trade
    assert with_rate.loc["t-noswap", "reward"] == pytest.approx(with_rate.loc["t-known", "reward"] - 0.1)


def test_a_missing_swap_without_a_rate_is_written_with_a_null_reward(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "t-noswap")
    _trade(db, "t-noswap", swap=None)
    got = _score(db)
    assert pd.isna(got.loc["t-noswap", "reward"]) and bool(got.loc["t-noswap", "swap_missing"])


def test_an_open_taken_trade_is_not_scored_until_it_closes(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "t-open")
    assert rl_reward.score(db, broker=BROKER, now=NOW) == 0


def test_scoring_twice_writes_each_candidate_once(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "s-thin", taken=False, blocked="control_thinned")
    _replay(db, "s-thin", 0.3)
    assert rl_reward.score(db, broker=BROKER, now=NOW) == 1
    assert rl_reward.score(db, broker=BROKER, now=NOW) == 0
    assert len(rl_reward.read_rewards(db, broker=BROKER)) == 1


def test_another_brokers_candidates_are_never_scored_under_this_broker(tmp_path):
    db = _db(tmp_path)
    assert record_candidate(db, candidate_id="v-1", account_id="vantage-demo", broker="vantage", arm_id="a",
                            family="fam", style="intraday", tf="15m", side=1, decision_utc=TUE, stop_dist=5.0,
                            target_dist=10.0, max_hold_s=86400, taken=False, blocked_reason="control_thinned", mu=0.0)
    _replay(db, "v-1", 0.3)
    assert rl_reward.score(db, broker=BROKER, now=NOW) == 0


def test_the_policy_rewards_table_is_append_only(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "s-thin", taken=False, blocked="control_thinned")
    _replay(db, "s-thin", 0.3)
    rl_reward.score(db, broker=BROKER, now=NOW)
    with db.connection() as conn:
        for sql in ("UPDATE policy_rewards SET reward = 1.0", "DELETE FROM policy_rewards"):
            with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                conn.execute(sql)


def test_the_scored_drawdown_runs_per_account_and_utc_risk_day_with_unreadable_fills_at_the_stop_plus_round_trip(
        tmp_path):
    """Wednesday (UTC): two readable losers and an unreadable fill (-(1 + cost / stop_loss)) are one path; a loser
    at 00:30 UTC Thursday is a new risk day (the New York session day would have pooled it with 23:30 Wednesday)."""
    db = _db(tmp_path)
    wed = pd.Timestamp("2025-03-05", tz="UTC")
    for cid, at, pnl in (("t-1", wed + pd.Timedelta(hours=9), -5.5), ("t-lost", wed + pd.Timedelta(hours=10), None),
                         ("t-3", wed + pd.Timedelta(hours=23, minutes=30), -5.5),
                         ("t-late", wed + pd.Timedelta(hours=24, minutes=30), -5.5)):
        _candidate(db, cid)
        _trade(db, cid, exit_at=at, pnl=pnl)
        _served(db, cid)
    _candidate(db, "base")                                     # not an RL row: never on the variant's path
    _trade(db, "base", exit_at=wed + pd.Timedelta(hours=9, minutes=30), pnl=-5.5)
    obs = _obs(db)
    n1, n3, n4 = (float(obs.loc[c, "label_fill_r"]) for c in ("t-1", "t-3", "t-late"))
    lost = -(1.0 + 0.40 / 3.95)
    want = rl_reward.day_drawdown_shares([("t-1", n1), ("t-lost", lost), ("t-3", n3)])
    assert want["t-1"] > 0                                                             # the day is beyond 1 R
    got = _score(db, penalties=Penalties(overshoot=0.0, drawdown=0.5), variant_id="A")
    for cid in ("t-1", "t-lost", "t-3"):
        assert json.loads(got.loc[cid, "components"])["drawdown_r"] == pytest.approx(want[cid])
    assert got.loc["base", "reward"] == pytest.approx(float(obs.loc["base", "label_fill_r"]))   # no path, no term
    assert "no_rl_path" in json.loads(got.loc["base", "flags"])
    assert got.loc["t-1", "reward"] == pytest.approx(n1 - 0.5 * want["t-1"])
    assert got.loc["t-lost", "reward"] == pytest.approx(lost - 0.5 * want["t-lost"])
    assert json.loads(got.loc["t-late", "components"])["drawdown_r"] == pytest.approx(-n4 - 1.0)   # alone, Thursday


def test_an_rl_rows_risk_day_is_scored_only_once_it_has_ended(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "t-1")
    _trade(db, "t-1", exit_at=TUE + pd.Timedelta(hours=13))                            # Wednesday 09:00 UTC
    _served(db, "t-1")
    kw: dict[str, Any] = {"broker": BROKER, "variant_id": "A"}
    assert rl_reward.score(db, now=TUE + pd.Timedelta(hours=14), **kw) == 0            # Wednesday not over
    assert rl_reward.score(db, now=TUE + pd.Timedelta(hours=28) + rl_reward.DAY_SETTLE, **kw) == 1


def test_a_day_with_an_unknown_trade_leaves_its_drawdown_unknown_and_never_zero(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "t-1")
    _trade(db, "t-1")
    _candidate(db, "t-noswap")
    _trade(db, "t-noswap", swap=None, exit_at=TUE + pd.Timedelta(hours=13, minutes=5))   # overnight, no rate
    _served(db, "t-1")
    _served(db, "t-noswap")
    got = _score(db, penalties=Penalties(drawdown=0.5), variant_id="A")
    assert "drawdown_unknown" in json.loads(got.loc["t-1", "flags"]) and pd.isna(got.loc["t-1", "reward"])


# ------------------------------------------------------------------------------------------- label_fill_r_v2 (quant M2)
def test_label_fill_r_v2_never_reads_missing_cost_as_zero(tmp_path):
    """v2 of the fill label, the reward's own net R: a missing commission, fx or contract size is NULL (v1 reads 0);
    a missing swap on an overnight hold is imputed from the broker's rate and flagged, NULL without one. v1 stands."""
    db = _db(tmp_path)
    _candidate(db, "t-v2")
    full = _trade(db, "t-v2", swap=-0.42)
    v1 = _obs(db).loc["t-v2", "label_fill_r"]
    ok = rl_reward.label_fill_r_v2(full, side=1, stop_dist=5.0, swap_spec=None)
    assert ok.net_r is not None and abs(ok.net_r - v1) < 1e-9 and ok.flags == ()
    for update, flag in (({"commission": None}, "commission_missing"), ({"fx_acct_per_usd": None}, "fx_unknown"),
                         ({"symbol": "NOT_AN_INSTRUMENT"}, "contract_unknown")):
        got = rl_reward.label_fill_r_v2(full.model_copy(update=update), side=1, stop_dist=5.0, swap_spec=SWAP)
        assert got.net_r is None and flag in got.flags
    no_swap = full.model_copy(update={"swap": None})
    bare = rl_reward.label_fill_r_v2(no_swap, side=1, stop_dist=5.0, swap_spec=None)
    assert bare.net_r is None and "swap_missing" in bare.flags                 # overnight, no rate: never 0
    imputed = rl_reward.label_fill_r_v2(no_swap, side=1, stop_dist=5.0, swap_spec=SWAP)
    assert imputed.net_r is not None and {"swap_missing", "swap_imputed"} <= set(imputed.flags)
    zero = rl_reward.label_fill_r_v2(full.model_copy(update={"swap": 0.0}), side=1, stop_dist=5.0, swap_spec=None)
    assert zero.net_r is not None and imputed.net_r == pytest.approx(zero.net_r - 0.1)   # one night at $0.50/oz


def test_a_hold_that_crossed_no_rollover_has_swap_zero_unflagged_even_without_the_brokers_rate(tmp_path):
    """Quant L4: no server midnight between entry and exit, so no swap is owed: 0, not missing, with or without a
    SwapSpec. The same row held overnight stays missing."""
    db = _db(tmp_path)
    _candidate(db, "t-intraday")
    _trade(db, "t-intraday", swap=None, exit_at=TUE + pd.Timedelta(minutes=30))
    fn = rl_reward.label_fill_r_v2(_ledger_row(db, "t-intraday"), side=1, stop_dist=5.0, swap_spec=None,
                                   server_tz="NY+7")                  # the account's own clock (quant G2)
    assert fn.net_r is not None and fn.swap_r == 0.0 and fn.flags == ()
    got = _score(db)
    assert pd.notna(got.loc["t-intraday", "reward"]) and not bool(got.loc["t-intraday", "swap_missing"])
    assert "swap_missing" not in json.loads(got.loc["t-intraday", "flags"])


def _ledger_row(db: Database, cid: str) -> ExplorationRecord:
    with db.connection() as conn:
        rec = exploration.LEDGER.get(conn, cid)
    assert rec is not None
    return rec


# ------------------------------------------------------------------------------------------- RL rows' f (quant R5)
def test_rl_row_reward_scales_with_its_logged_f(tmp_path):
    """An `<ARM>RL` row is scored at the f its decision logged (the intended f_a: f x net - lambda_os x f x o), its
    realised lot beside it; any other taken row at f 1."""
    db = _db(tmp_path)
    _candidate(db, "rl")
    _trade(db, "rl", exit_px=2894.0)                           # 6.0 through a 5.0 stop: 0.2 R gross beyond
    _served(db, "rl", 0.5)
    _candidate(db, "plain")
    _trade(db, "plain", exit_px=2894.0)
    got = _score(db, penalties=Penalties(overshoot=1.0, drawdown=0.0), variant_id="A")
    comp = json.loads(got.loc["rl", "components"])
    assert got.loc["rl", "size_f"] == 0.5 and comp["size_f"] == 0.5 and comp["realised_lots"] == 0.01
    assert got.loc["rl", "reward"] == pytest.approx(0.5 * comp["net_r"] - 1.0 * 0.5 * 0.2)
    assert got.loc["plain", "size_f"] == 1.0
    assert got.loc["plain", "reward"] == pytest.approx(json.loads(got.loc["plain", "components"])["net_r"] - 0.2)


# ------------------------------------------------------------------------------------------- the decision log (F2)
_COPY = ("INSERT INTO rl_decisions SELECT candidate_id, 'B', event_key, account_id, broker, arm_id, base_arm_id, side, "
         "decision_close_ns, {action}, {f_a}, served, explore, {mu}, d_cap, min_lot, lot_cap, p_ts_skip, p_ts_f025, "
         "p_ts_f050, p_ts_f100, epsilon, explore_u, posterior_sha, gate, decided_ns, written_ns, cost_r, cost_model_version, cost_broker, gap_r, p_none FROM rl_decisions")


def test_rl_decision_carries_full_propensity_vectors(tmp_path):
    """Card section 3: mu(a | x) = (1 - eps) p_TS(a | x) + eps / 3 for each take size, (1 - eps) p_TS(skip | x) for
    skip; p_TS beside it, every size; the explore draw and the posterior that scored it. Checked in the record and by
    the table (aux migration 47)."""
    db = _db(tmp_path)
    _candidate(db, "c", taken=False, blocked="control_thinned")
    d = decision("c", 0.5, p_ts=(0.1, 0.2, 0.3, 0.4), epsilon=0.1, decision_close_utc=_close_of(db, "c"))
    assert d.mu == pytest.approx(0.9 * 0.3 + 0.1 / 3)
    assert rl_reward.record_decision(db, d)
    with db.connection() as conn:
        row = conn.execute("SELECT p_ts_skip, p_ts_f025, p_ts_f050, p_ts_f100, epsilon, explore_u, posterior_sha, mu, "
                           "gate FROM rl_decisions").fetchone()
    assert row == (0.1, 0.2, 0.3, 0.4, 0.1, 0.5, "sha-test", pytest.approx(d.mu), None)
    props = rl_reward.take_propensities(d)
    assert props == pytest.approx({0.25: 0.9 * 0.2 + 0.1 / 3, 0.5: d.mu, 1.0: 0.9 * 0.4 + 0.1 / 3})
    assert sum(props.values()) + 0.9 * 0.1 == pytest.approx(1.0)
    for bad in ({"mu": 0.5}, {"p_ts_f100": 0.5}, {"explore_u": 1.0}, {"posterior_sha": ""}, {"epsilon": 1.5}):
        with pytest.raises(ValueError):
            rl_reward.RlDecision(**{**d.model_dump(), **bad})
    with db.write() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(_COPY.format(action="action", f_a="f_a", mu="0.5"))   # 0.5 is not the card's propensity


def test_fail_closed_decision_has_zero_take_propensity(tmp_path):
    """Card section 3, non-finite guard: a fail-closed decision is a skip with propensity 0 for every take (logged
    `rl_gate:*`); a gated take with any propensity is refused by the record and by the table."""
    db = _db(tmp_path)
    _candidate(db, "g", taken=False, blocked="rl_gate:nonfinite")
    gated = decision("g", 0.0, p_ts=(1.0, 0.0, 0.0, 0.0), gate="rl_gate:nonfinite", mu=1.0,
                     decision_close_utc=_close_of(db, "g"))
    assert rl_reward.record_decision(db, gated)
    assert rl_reward.take_propensities(gated) == {0.25: 0.0, 0.5: 0.0, 1.0: 0.0}
    with pytest.raises(ValueError):
        decision("g", 1.0, gate="rl_gate:nonfinite", mu=0.3)
    with pytest.raises(ValueError):
        decision("g", 0.0, gate="not_a_gate", mu=1.0)
    with db.write() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(_COPY.format(action="'take'", f_a="1.0", mu="0.3"))


@pytest.mark.parametrize("gate", ["rl_gate:kill_latch", "rl_gate:breaker", "rl_gate:suspended", "rl_gate:kill_unread",
                                  "rl_gate:ledger_unread"])
def test_kill_or_breaker_gated_decision_keeps_the_variants_p_ts(tmp_path, gate):
    """Quant G1: a gated decision whose posterior and inputs exist (kill latch, breaker, suspension, an unread kill or
    ledger) is a skip at mu 1 with every take at propensity 0, and keeps the variant's computed p_TS for the OPE."""
    db = _db(tmp_path)
    _candidate(db, "k", taken=False, blocked=gate)
    d = decision("k", 0.0, p_ts=(0.4, 0.2, 0.2, 0.2), gate=gate, mu=1.0, decision_close_utc=_close_of(db, "k"))
    assert rl_reward.record_decision(db, d)
    with db.connection() as conn:
        assert conn.execute("SELECT p_ts_skip, p_ts_f100, mu FROM rl_decisions").fetchone() == (0.4, 0.2, 1.0)
    assert rl_reward.take_propensities(d) == {0.25: 0.0, 0.5: 0.0, 1.0: 0.0}
    with pytest.raises(ValueError):
        decision("k", 0.0, p_ts=(0.4, 0.2, 0.2, 0.2), gate=gate, mu=0.36)     # a gated skip is mu 1


@pytest.mark.parametrize("gate", ["rl_gate:stale", "rl_gate:nonfinite"])
def test_stale_or_nonfinite_gate_records_p_ts_skip_one(tmp_path, gate):
    """Quant G1: only a stale artifact or a non-finite input leaves no p_TS: those rows record p_TS(skip) 1, by the
    record and by the table."""
    db = _db(tmp_path)
    _candidate(db, "s", taken=False, blocked=gate)
    assert rl_reward.record_decision(db, decision("s", 0.0, p_ts=(1.0, 0.0, 0.0, 0.0), gate=gate, mu=1.0,
                                                  decision_close_utc=_close_of(db, "s")))
    with pytest.raises(ValueError):
        decision("s", 0.0, p_ts=(0.4, 0.2, 0.2, 0.2), gate=gate, mu=1.0)
    with db.write() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO rl_decisions SELECT candidate_id, 'B', event_key, account_id, broker, arm_id, "
                     "base_arm_id, side, decision_close_ns, action, f_a, served, explore, mu, d_cap, min_lot, "
                     "lot_cap, 0.4, 0.2, 0.2, 0.2, epsilon, explore_u, posterior_sha, gate, decided_ns, written_ns, cost_r, cost_model_version, cost_broker, gap_r, p_none "
                     "FROM rl_decisions")


def test_time_mask_agrees_with_the_engine_on_n1a_for_vantage_demo_rl_rows():
    """prereg-amendment-2026-12-01-n1a-rl-variant-c.md (trading-safety N1): the replay's time mask runs the engine's
    own N-1a with the row's account and the arm's rl_policy, so a vantage-demo RL row is not masked
    `learning_icm_only` while the same row on vantage-247, and a non-RL learning arm on vantage-demo, are."""
    at = pd.Timestamp("2026-12-02 10:00", tz="UTC")
    rl = rl_reward.ArmFacts(arm_id="RBR15RL", tf="15m", instrument="XAUUSD", role="learning", rl_policy=True)
    plain = rl_reward.ArmFacts(arm_id="Z3D", tf="5m", instrument="XAUUSD", role="learning")

    def mask(facts: rl_reward.ArmFacts, broker: str, account: str | None) -> str | None:
        return rl_reward.time_mask(arm_id=facts.arm_id, decision_utc=at, max_hold_s=900, broker=broker,
                                   facts=facts, server_tz="Etc/GMT-2", account_id=account)[0]
    assert mask(rl, "vantage", "vantage-demo") is None
    assert mask(rl, "vantage247", "vantage-247") == "learning_icm_only"
    assert mask(rl, "vantage", "vantage-247") == "learning_icm_only"
    assert mask(plain, "vantage", "vantage-demo") == "learning_icm_only"
    assert mask(rl, "vantage", None) == "learning_icm_only"            # no account: the carve-out cannot hold
    facts = rl_reward.load_arm_facts()
    assert facts["RBR15RL"].rl_policy is True and facts["RBR15"].rl_policy is False
