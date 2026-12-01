"""Quant ruling on e20fadcf (rl-v1 card erratum E6) and trading-safety's follow-ups.

(1) The three geometry refusals (entry_refusals degenerate_box, stop_below_min, target_below_min) are MASKS: the
action did not exist, so no reward and no replay target (a skip would keep a phantom replay target at an extreme R).
`mask_of` decides from the row (its stop or target distance below the instrument floor); the block reason is the
cross-check and decides alone where the row cannot show it (box height and the broker's stops level are not logged on
the candidate: `geometry_unlogged`).

(2) A definite broker reject is a refusal, never a taken candidate: `exploration_obs` taken 0, `broker_rejected:<retcode>`,
its propensity kept. 10014-10016 are masks (flagged `mask_mismatch`: the pre-send refusals should make them rare),
10004/10006/10018/10019/10024/10031 operational, never `refused`, any other retcode unclassified (reward NULL). An
ambiguous send that reconciliation settles as no trade is operational `broker_no_fill`. A rejected send is never a
fill: not in KR1/KR2, the fill gap's selection or the fill check, never charged -(1 + round trip)."""
from __future__ import annotations

import json
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import cost_probe, exploration, rl_serve
from goldbot.engine.exploration import LEDGER, PI_RANDOM
from goldbot.research import rl_reward
from goldbot.research.exploration_data import record_candidate
from goldbot.research.rl_reward import ArmFacts, Penalties
from tests.test_degenerate_entry_phantom_row import _ex, _obs, _record, _Rejecting, _write
from tests.test_exploration_engine import CLOSE, _arm, _at, _engine
from tests.test_exploration_engine import (
    _rules as _rules,  # noqa: F401  (autouse: the test arms' fixed rules)
)
from tests.test_rl_replay_targets import DAY, SETTLED
from tests.test_rl_reward import BROKER, NOW, _close, _db, _replay

FACTS = {"a": ArmFacts(arm_id="a", tf="15m", instrument="XAUUSD")}
CLOCKS = {"icm-demo": "Etc/GMT-2"}


def _cand(db: Any, cid: str, *, blocked: str | None, stop: float = 5.0, target: float = 10.0,
          taken: bool = False) -> None:
    assert record_candidate(db, candidate_id=cid, account_id="icm-demo", broker=BROKER, arm_id="a", family="fam",
                            style="intraday", tf="15m", side=1, decision_utc=_close(cid), stop_dist=stop,
                            target_dist=target, max_hold_s=3600, taken=taken, blocked_reason=blocked,
                            mu=0.5 if taken else 0.0)
    _replay(db, cid, -7.5, at=DAY, barrier="time")             # an extreme r2 label a skip would have kept


def _scored(db: Any) -> Any:
    rl_reward.score(db, broker=BROKER, now=NOW, penalties=Penalties(cap=0.02), arm_facts=FACTS, clocks=CLOCKS)
    return rl_reward.read_rewards(db, broker=BROKER).set_index("candidate_id")


def _targets(db: Any) -> set[str]:
    rl_reward.score_replay(db, broker=BROKER, now=SETTLED, variant_id="A", arm_facts=FACTS, clocks=CLOCKS)
    return set(rl_reward.read_replay_targets(db, broker=BROKER, variant_id="A")["candidate_id"])


# ------------------------------------------------------------------------------------------------ (1) geometry masks
def test_degenerate_geometry_is_masked_with_no_replay_target(tmp_path):
    db = _db(tmp_path)
    _cand(db, "g-box", blocked="degenerate_box")                         # box height is not on the row
    _cand(db, "g-tgt", blocked="target_below_min", target=0.02)          # the row shows it: $0.02 < 10 points
    _cand(db, "g-stp", blocked="stop_below_min")                         # a broker stops level above the floor
    _cand(db, "g-take", blocked=None, taken=True, stop=0.05)             # a take on a row below the floor
    _cand(db, "ctl", blocked="control_thinned")
    for code in ("degenerate_box", "stop_below_min", "target_below_min"):
        assert rl_reward.classify(code) == "mask" and code in rl_reward.MASK_REASONS
        assert code not in rl_reward.SKIP_REASONS
    got = _scored(db)
    flags = {c: set(json.loads(got.loc[c, "flags"])) for c in ("g-box", "g-tgt", "g-stp")}
    for cid, code in (("g-box", "degenerate_box"), ("g-tgt", "target_below_min"), ("g-stp", "stop_below_min")):
        assert got.loc[cid, "action"] == "masked" and pd.isna(got.loc[cid, "reward"]), cid
        assert {f"mask:{code}", "arm:a"} <= flags[cid]
    assert "geometry_unlogged" in flags["g-box"] and "geometry_unlogged" in flags["g-stp"]
    assert "geometry_unlogged" not in flags["g-tgt"]                     # decided from the row itself
    mk = rl_reward.mask_of({"candidate_id": "g-take", "arm_id": "a", "taken": 1, "account_id": "icm-demo",
                            "decision_utc": _close("g-take"), "max_hold_s": 3600, "stop_dist": 0.05,
                            "target_dist": 10.0}, {}, facts=FACTS, broker=BROKER, clocks=CLOCKS)
    assert mk.reason == "stop_below_min" and "mask_mismatch" in mk.flags
    assert _targets(db) == {"ctl"}                                       # no masked candidate has a target


def test_the_geometry_unlogged_share_is_reported_per_account_and_arm_and_warned_above_five_percent(tmp_path, caplog):
    """Quant condition on #588: beside the reject shares, the share of a cell's candidates masked geometry_unlogged
    (decided on the block reason alone) per (account, arm), and a WARNING when it exceeds 5 % of the cell."""
    db = _db(tmp_path)
    _cand(db, "g-box", blocked="degenerate_box")                         # geometry_unlogged
    _cand(db, "g-tgt", blocked="target_below_min", target=0.02)          # decided from the row: not unlogged
    for i in range(8):
        _cand(db, f"ctl-{i}", blocked="control_thinned")
    kw: dict[str, Any] = {"broker": BROKER, "arm_facts": FACTS, "clocks": CLOCKS}
    assert rl_reward.GEOMETRY_UNLOGGED_WARN_SHARE == 0.05
    assert rl_reward.geometry_unlogged_shares(db, **kw) == {("icm-demo", "a"): (1, 10, 0.1)}
    with caplog.at_level("WARNING", logger="goldbot.rl_reward"):
        assert rl_reward.warn_geometry_unlogged(db, **kw) == {"icm-demo/a": "1/10"}
    assert "geometry_unlogged above 5%" in caplog.text and "icm-demo/a" in caplog.text
    for i in range(8, 20):                                                # 1 of 22: 4.5 %, no warning
        _cand(db, f"ctl-{i}", blocked="control_thinned")
    caplog.clear()
    with caplog.at_level("WARNING", logger="goldbot.rl_reward"):
        assert rl_reward.warn_geometry_unlogged(db, **kw) == {}
    assert "geometry_unlogged" not in caplog.text


# ------------------------------------------------------------------------------------------------ (2) broker rejects
@pytest.mark.parametrize("retcode, klass", [(10014, "mask"), (10015, "mask"), (10016, "mask"),
                                            (10004, "operational"), (10006, "operational"), (10018, "operational"),
                                            (10019, "operational"), (10024, "operational"), (10031, "operational"),
                                            (10030, "unclassified"), (10013, "unclassified")])
def test_definite_broker_reject_is_not_taken_and_classed_by_retcode(tmp_path, retcode, klass):
    code = f"broker_rejected:{retcode}"
    assert rl_reward.classify(code) == klass and rl_reward.classify(code) != "refused"
    db = _db(tmp_path)
    _cand(db, "r", blocked=code)
    got = _scored(db)
    flags = set(json.loads(got.loc["r", "flags"]))
    if klass == "mask":
        assert got.loc["r", "action"] == "masked" and pd.isna(got.loc["r", "reward"])
        assert {f"mask:{code}", "mask_mismatch"} <= flags
        assert _targets(db) == set()
    elif klass == "operational":
        assert (got.loc["r", "action"], got.loc["r", "reward"]) == ("skipped", 0.0) and f"blocked:{code}" in flags
    else:
        assert got.loc["r", "action"] == "unclassified" and pd.isna(got.loc["r", "reward"])


@pytest.mark.parametrize("retcode", [10016, 10019])
def test_in_the_engine_a_definite_reject_records_its_candidate_not_taken_with_its_propensity(tmp_path, retcode):
    eng, pb = _engine(tmp_path, [_arm("a")], pb=_Rejecting(retcode, equity=10_000, adverse_slip_points=0.0))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [obs] = _obs(tmp_path)
    assert obs["taken"] == 0 and obs["blocked_reason"] == f"broker_rejected:{retcode}"
    assert obs["mu"] == pytest.approx(PI_RANDOM) and obs["quarantine"] is None


def test_an_ambiguous_send_settled_as_no_trade_is_broker_no_fill_and_a_late_adoption_restores_it(tmp_path):
    eng, pb = _engine(tmp_path, [_arm("a")], pb=_Rejecting(-1, equity=10_000, adverse_slip_points=0.0))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [obs] = _obs(tmp_path)
    assert obs["taken"] == 1                                            # ambiguous: stays as it is at send
    cost_probe.note_resolution(eng, "explore:a", obs["candidate_id"], "unfilled")
    [obs] = _obs(tmp_path)
    assert obs["taken"] == 0 and obs["blocked_reason"] == rl_reward.BROKER_NO_FILL
    assert rl_reward.classify(rl_reward.BROKER_NO_FILL) == "operational"
    cost_probe.note_resolution(eng, "explore:a", obs["candidate_id"], "adopted")
    [obs] = _obs(tmp_path)
    assert obs["taken"] == 1 and obs["blocked_reason"] is None


def test_rejected_send_never_enters_kr1_kr2_or_the_fill_gap(tmp_path):
    """The void row (closed column 2) is outside every fill selection: KR1/KR2 (`_closed_nets`),
    the fill gap's `closed = 1` filter (research/rl_gap.py `fills_where`, on its own branch) and the fill check; its
    candidate is masked, never charged -(1 + round trip)."""
    eng, pb = _engine(tmp_path, [_arm("a")], pb=_Rejecting(10016, equity=10_000, adverse_slip_points=0.0))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    ex = _ex(eng)
    with ex.db.connection() as conn:
        rows = LEDGER.select(conn)
        (n_fills,) = conn.execute("SELECT COUNT(*) FROM exploration_trades WHERE closed = 1").fetchone()
    assert len(rows) == 1 and rows[0].void is not None
    assert rl_serve._closed_nets(eng, rows) == [] and n_fills == 0
    from goldbot.research import rl_gap
    where, params = rl_gap.fills_where(["a"], broker=ex.broker, horizon_ns=2**62)
    with ex.db.connection() as conn:
        (n_gap,) = conn.execute(f"SELECT COUNT(*) FROM exploration_trades WHERE {where}", params).fetchone()
    assert n_gap == 0                                   # the fill gap's selection (closed = 1) never sees the void row
    shares = rl_reward.reject_shares(ex.db, broker=ex.broker)
    assert shares == {("icm-probe", "a"): (1, 1, 1.0)}


# ------------------------------------------------------------------------------------------------ repair
def test_the_repair_sets_taken_0_by_retcode_and_prints_counts_and_the_residue_only(tmp_path, capsys):
    from goldbot.ops import repair_records
    _write(tmp_path, _record("exa-0000000001-phantom1"), _record("exa-0000000002-ambiguo1", retcode=-1),
           _record("exa-0000000003-ambiguo2", retcode=-1))
    db = exploration.ledger_db(str(tmp_path))
    for cid in ("exa-0000000001-phantom1", "exa-0000000002-ambiguo1"):
        assert record_candidate(db, candidate_id=cid, account_id="icm-probe", broker="icm", arm_id="a", family="f",
                                style="intraday", tf="15m", side=1, decision_utc=CLOSE, stop_dist=3.0,
                                target_dist=6.0, max_hold_s=3600, taken=True, mu=0.5)
    assert repair_records.main_void(["icm-probe", "--state", str(tmp_path), "--reason", "audit"]) == 0
    out = capsys.readouterr().out
    assert "not voided: retcode -1: 2" in out and "exa-" not in out             # counts only, no ids
    assert repair_records.main_void(["icm-probe", "--state", str(tmp_path), "--reason", "audit", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "voided 1" in out and "candidates set not taken 1" in out
    taken = {o["candidate_id"]: (o["taken"], o["blocked_reason"]) for o in _obs(tmp_path)}
    assert taken == {"exa-0000000001-phantom1": (0, "broker_rejected:10016"), "exa-0000000002-ambiguo1": (1, None)}


# ------------------------------------------------------------------------------------------------ readers (TS INFO)
def test_report_readers_leave_void_rows_out(tmp_path):
    from goldbot.telegram import labs
    _write(tmp_path, _record("exa-0000000001-void0001", void="send_rejected:10016"),
           _record("exa-0000000002-fill0001", filled=True, closed=True, retcode=10009))
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        assert [t.client_order_id for t in labs.trades(conn)] == ["exa-0000000002-fill0001"]


def test_the_engine_and_the_reward_name_the_broker_reject_codes_alike():
    assert (exploration.BROKER_REJECTED, exploration.BROKER_NO_FILL) == (rl_reward.BROKER_REJECTED,
                                                                         rl_reward.BROKER_NO_FILL)
    assert not rl_reward.BROKER_REJECT_MASK & rl_reward.BROKER_REJECT_OPERATIONAL
