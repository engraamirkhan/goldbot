"""rl-v1 feasibility mask from the candidate row (quant review R2, card T1 and section 2: "Deterministic feasibility
(stop distance <= d_cap, the min-lot arithmetic, the section 7c lot) is a mask, not a penalty").

Every candidate is masked from its own row, whatever was decided: its stop against the d_cap its decision logged
(`RiskGate.max_stop_distance`: the minimum-lot arithmetic at the account's risk), and the minimum lot against the
section 7c lot. The block reason is kept as a cross-check: a reason that says mask where the row says feasible, or a
take on a row that says infeasible, is flagged `mask_mismatch`. Before any decision logs a d_cap the reason decides
(`feasibility_unlogged`)."""
from __future__ import annotations

import json

import pandas as pd
import pytest

from goldbot.research import rl_reward
from goldbot.research.rl_reward import Penalties
from tests.test_rl_replay_targets import DAY, SETTLED, VARIANT
from tests.test_rl_reward import BROKER, NOW, _candidate, _close_of, _db, _replay, _score, _trade, decision


def _logged(db, cid: str, *, d_cap: float | None = None, min_lot: float | None = None,
            lot_cap: float | None = None, f: float = 0.0) -> None:
    assert rl_reward.record_decision(db, decision(cid, f, variant_id=VARIANT, d_cap=d_cap, min_lot=min_lot,
                                                  lot_cap=lot_cap, decision_close_utc=_close_of(db, cid)))


def _flags(got, cid: str) -> set[str]:
    return set(json.loads(got.loc[cid, "flags"]))


def test_infeasible_candidate_is_masked_whether_or_not_a_take_was_proposed(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "skip-wide", taken=False, blocked="control_thinned")      # no take proposed: no mask reason
    _logged(db, "skip-wide", d_cap=4.0)                                       # 5.0 stop > 4.0
    _candidate(db, "taken-wide")
    _trade(db, "taken-wide")
    _logged(db, "taken-wide", d_cap=4.0)
    _candidate(db, "lot", taken=False, blocked="control_thinned")
    _logged(db, "lot", d_cap=9.0, min_lot=0.1, lot_cap=0.01)                  # the section 7c lot
    _candidate(db, "ok", taken=False, blocked="control_thinned")
    _logged(db, "ok", d_cap=6.0)
    for k, cid in enumerate(("skip-wide", "taken-wide", "lot", "ok")):
        _replay(db, cid, -0.5, at=DAY + pd.Timedelta(minutes=k), barrier="time")
    got = _score(db)
    assert got.loc["skip-wide", "action"] == "masked" and pd.isna(got.loc["skip-wide", "reward"])
    assert {"mask:stop_above_cap", "arm:a"} <= _flags(got, "skip-wide")
    assert got.loc["taken-wide", "action"] == "taken" and pd.notna(got.loc["taken-wide", "reward"])  # it happened
    assert {"mask:stop_above_cap", "mask_mismatch"} <= _flags(got, "taken-wide")
    assert got.loc["lot", "action"] == "masked" and "mask:lot_cap_7c" in _flags(got, "lot")
    assert got.loc["ok", "action"] == "skipped" and got.loc["ok", "reward"] == 0.0
    rl_reward.score_replay(db, broker=BROKER, now=SETTLED, variant_id=VARIANT)
    targets = set(rl_reward.read_replay_targets(db, broker=BROKER, variant_id=VARIANT)["candidate_id"])
    assert targets == {"ok"}                                                   # no target for an infeasible one


def test_a_mask_reason_the_row_contradicts_is_flagged_and_left_unscored(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "said-mask", taken=False, blocked="stop_above_cap")
    _logged(db, "said-mask", d_cap=6.0)                                       # the row says it fits
    _replay(db, "said-mask", 0.2)
    got = _score(db)
    assert got.loc["said-mask", "action"] == "unclassified" and pd.isna(got.loc["said-mask", "reward"])
    assert "mask_mismatch" in _flags(got, "said-mask")


def test_without_a_logged_d_cap_the_block_reason_decides_the_stop_mask(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "r-mask", taken=False, blocked="stop_above_cap")
    _replay(db, "r-mask", 0.2)
    got = _score(db, penalties=Penalties())
    assert got.loc["r-mask", "action"] == "masked"
    assert {"mask:stop_above_cap", "feasibility_unlogged"} <= _flags(got, "r-mask")
    assert NOW is not None


def test_the_row_mask_reads_the_stop_against_the_logged_d_cap():
    assert rl_reward.feasibility_mask(stop_dist=5.0, d_cap=4.0, min_lot=None, lot_cap=None) == "stop_above_cap"
    assert rl_reward.feasibility_mask(stop_dist=5.0, d_cap=5.0, min_lot=0.01, lot_cap=0.01) is None
    assert rl_reward.feasibility_mask(stop_dist=5.0, d_cap=0.0, min_lot=None, lot_cap=None) == "stop_above_cap"
    with pytest.raises(ValueError):
        rl_reward.feasibility_mask(stop_dist=5.0, d_cap=None, min_lot=None, lot_cap=None)


# ------------------------------------------------------------------------------------------- time and broker (R3)
FACTS = {"a": rl_reward.ArmFacts(arm_id="a", tf="15m", instrument="XAUUSD", role="strategy"),
         "l": rl_reward.ArmFacts(arm_id="l", tf="15m", instrument="XAUUSD", role="learning")}


def test_the_time_and_broker_refusals_are_masks_and_the_har_reasons_are_not():
    for why in ("window_0207", "f1_pit", "asia_5m", "learning_icm_only", "weekend"):
        assert rl_reward.classify(why) == "mask", why
    assert rl_reward.classify("har_unavailable") == "operational"
    assert rl_reward.classify("har_low_range") == "skip"
    assert rl_reward.classify("weekend_hold") == "refused"          # a mask only when the row shows it (below)


@pytest.mark.parametrize(("cid", "arm", "at", "broker", "want"), [
    ("w0207", "a", pd.Timestamp("2025-03-04 03:00", tz="UTC"), "icm", "window_0207"),
    ("day", "a", pd.Timestamp("2025-03-04 10:00", tz="UTC"), "icm", None),
    ("lrn-v", "l", pd.Timestamp("2025-03-04 10:00", tz="UTC"), "vantage", "learning_icm_only"),
    ("lrn-i", "l", pd.Timestamp("2025-03-04 10:00", tz="UTC"), "icm", None),
    ("sat", "a", pd.Timestamp("2025-03-08 10:00", tz="UTC"), "icm", "weekend"),
    ("fri", "a", pd.Timestamp("2025-03-07 18:00", tz="UTC"), "icm", "weekend_hold"),     # a 1-day hold over the cut
])
def test_the_row_masks_from_decision_time_and_broker_whatever_was_decided(cid, arm, at, broker, want):
    row = {"candidate_id": cid, "arm_id": arm, "taken": False, "blocked_reason": "control_thinned", "stop_dist": 5.0,
           "decision_utc": at, "max_hold_s": 86400}
    got = rl_reward.mask_of(row, {}, facts=FACTS, broker=broker)
    assert got.reason == want


def test_a_time_mask_reason_the_decision_time_contradicts_is_flagged_and_unscored():
    row = {"candidate_id": "x", "arm_id": "a", "taken": False, "blocked_reason": "window_0207", "stop_dist": 5.0,
           "decision_utc": pd.Timestamp("2025-03-04 10:00", tz="UTC"), "max_hold_s": 900}
    got = rl_reward.mask_of(row, {}, facts=FACTS, broker="icm")
    assert got.reason is None and got.contradiction and "mask_mismatch" in got.flags


def test_a_weekend_hold_the_row_does_not_show_stays_a_refusal(tmp_path):
    db = _db(tmp_path)
    _candidate(db, "wh", taken=False, blocked="weekend_hold")              # Tuesday, a 1-day hold: no crossing
    _replay(db, "wh", 0.1)
    got = _score(db, arm_facts=FACTS)
    assert got.loc["wh", "action"] == "refused" and got.loc["wh", "reward"] == pytest.approx(-0.02)


# ------------------------------------------------------------------------------------------- conditions (quant round 2)
@pytest.mark.parametrize("stop", [3.0, 5.9, 6.0, 6.1, 9.0])
def test_logged_d_cap_is_the_gates_max_stop_distance_at_decision(tmp_path, stop):
    """The d_cap a decision logs is `RiskGate.max_stop_distance` at the decision; the reward's mask must agree with
    the gate: a stop above it is refused for its stop (`stop_above_cap`), one at or below it never is."""
    from goldbot.risk import RiskLimits
    from goldbot.risk.gate import RiskGate
    from tests.test_dp_serving_guarantees import NOW as GATE_NOW
    from tests.test_dp_serving_guarantees import _intent, _state
    st = _state(equity=1_000, balance_closed_hwm=1_000, day_start_equity=1_000, week_start_equity=1_000)
    gate = RiskGate(RiskLimits(probe_only=True, demo_unlimited=True, risk_per_trade=0.005))
    intent = _intent(tmp_path, atr_usd=stop, deep_policy=True)
    d_cap = gate.max_stop_distance(intent, st)
    assert d_cap == pytest.approx(6.0)
    refused_for_stop = "stop_above_cap" in gate.check(intent, st, GATE_NOW).reasons
    masked = rl_reward.feasibility_mask(stop_dist=stop, d_cap=d_cap, min_lot=None, lot_cap=None) == "stop_above_cap"
    assert refused_for_stop == masked == (stop > 6.0)


def test_rl_masks_use_each_accounts_server_clock_and_the_engines_weekend_cut():
    """Every rl-v1 account runs NY+7 (config/accounts.yaml: icm-probe, icm-demo, vantage-demo), not EngineConfig's
    Europe/Athens default, so the masks read the account's own server clock; the Friday cut is the engine's, which no
    account can change. In the US-EU DST gap week the two clocks differ by an hour: Friday 2026-03-13 18:45 UTC is
    21:45 on NY+7 (past the 21:30 cut: the weekend) and 20:45 on Athens (not)."""
    from goldbot.engine.runner import EngineConfig
    from goldbot.ops.accounts import Account, load_accounts
    at = pd.Timestamp("2026-03-13 18:45", tz="UTC")
    row = {"candidate_id": "x", "arm_id": "a", "taken": False, "blocked_reason": "control_thinned", "stop_dist": 5.0,
           "decision_utc": at, "max_hold_s": 900, "account_id": "icm-probe"}
    assert rl_reward.mask_of(row, {}, facts={}, broker="icm", clocks={"icm-probe": "NY+7"}).reason == "weekend"
    assert rl_reward.mask_of(row, {}, facts={}, broker="icm", clocks={"icm-probe": "Europe/Athens"}).reason is None
    clocks = rl_reward.account_clocks()
    accounts = load_accounts(logins=False)
    assert all(clocks[a] == accounts[a].server_tz == "NY+7" for a in ("icm-probe", "icm-demo", "vantage-demo"))
    assert "weekend_cut" not in Account.model_fields                      # the cut is the engine's, for every account
    assert rl_reward.WEEKEND_CUT == EngineConfig.model_fields["weekend_cut"].default
