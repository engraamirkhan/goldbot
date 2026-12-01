"""Two engine bugs from the 2026-11-30 loss attribution (icm-probe, RBR15 explore sample at 10:45 UTC).

Bug 1, degenerate entry geometry: the red-box rule built a box with zero height (top == bottom) and a $0.02 target;
the order went to the broker and came back retcode 10016 (invalid stops). The engine now refuses, before the RiskGate
(`entry_refusals`), a signal whose box height is <= 0 (`degenerate_box`) and one whose stop or target distance is below
the broker's stops level or the instrument floor (`stop_below_min`, `target_below_min`). No reward:risk filter: a
small target against a wide stop (the 08:15 fill, $1.28 against $3.64) is still sent (that is hypothesis H-a).

Bug 2, phantom open row: the rejected order stayed in aux.db `exploration_trades` with closed 0 and no position. A
definite broker reject now writes its row void (`ExplorationRecord.void`, closed column VOID_CLOSED), never open; an
ambiguous answer still leaves its row open for the look-up; `repair_records.void_rejected` voids the old rows through
the same function, with an audit reason. The engine's own readers (cohort, learning loss, realised loss, rl-v1 KR
ledger, pending charges) count neither a phantom nor a void row."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.engine import entry_refusals, exploration, exploration_cohort, exploration_learning, rl_serve
from goldbot.engine.entry_refusals import DEGENERATE_BOX, MIN_BRACKET_POINTS, STOP_BELOW_MIN, TARGET_BELOW_MIN
from goldbot.engine.exploration import LEDGER, ExplorationRecord, Pending
from goldbot.execution.broker import OrderIntent, OrderResult
from goldbot.research import arm_rules
from goldbot.research import arm_rules_redbox as redbox
from tests.test_exploration_engine import CLOSE, _actions, _arm, _at, _engine, _sent, _Terminal
from tests.test_exploration_engine import (
    _rules as _rules,  # noqa: F401  (autouse: the test arms' fixed rules)
)

ACCOUNT = "icm-probe"


# ------------------------------------------------------------------------------------------------ helpers
def _ex(eng: Any) -> exploration.Exploration:
    assert eng.exploration is not None
    return eng.exploration


def _sig(*, stop: float = 5.0, target: float = 10.0, box: float | None = None) -> Pending:
    return Pending(arm_id="a", side=1, bar_ts=CLOSE, stop_usd=stop, target_usd=target, hold_bars=4, box_height=box)


def _box_rule(height: float, stop: float = 5.0, target_r: float = 2.0) -> Any:
    """A rule whose candidate carries the red-box rule's `box_height` column."""
    def gen(arm: Any, ctx: arm_rules.RuleContext) -> pd.DataFrame:
        return pd.DataFrame({"idx": [len(ctx.bars) - 1], "side": [1], "risk_usd": [stop], "target_r": [target_r],
                             "max_bars": [3], "box_height": [height]})
    return gen


def _spy_gate(eng: Any) -> list[Any]:
    seen: list[Any] = []
    check = eng.gate.check

    def spy(*a: Any, **k: Any) -> Any:
        seen.append(a)
        return check(*a, **k)

    eng.gate.check = spy
    return seen


def _obs(tmp_path: Path) -> list[dict[str, Any]]:
    import sqlite3
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM exploration_obs ORDER BY arm_id, decision_ns")]


def _rows(tmp_path: Path) -> list[tuple[str, int, int | None]]:
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        return [(str(c), int(k), p) for c, k, p in conn.execute(
            "SELECT client_order_id, closed, position_id FROM exploration_trades ORDER BY client_order_id")]


class _Rejecting(_Terminal):
    """A demo terminal whose every new order the broker refuses with `retcode` (10016: invalid stops)."""

    def __init__(self, retcode: int = 10016, **kw: Any):
        super().__init__(**kw)
        self.retcode = retcode

    def place_order(self, intent: OrderIntent) -> OrderResult:
        return OrderResult(ok=False, retcode=self.retcode, order_id=None, position_id=None, filled_lots=0.0,
                           price=None, message="Invalid stops" if self.retcode == 10016 else "no answer")


def _record(cid: str, *, closed: bool = False, filled: bool = False, retcode: int | None = 10016,
            void: str | None = None, arm_id: str = "a", sent: pd.Timestamp = CLOSE) -> ExplorationRecord:
    """A ledger row: by default the 2026-11-30 phantom (a definite reject, no position, no fill, no exit)."""
    return ExplorationRecord(
        client_order_id=cid, account_id=ACCOUNT, arm_id=arm_id, family="redbox", tf="15m", side=1, lots=0.01,
        signal_utc=sent, sent_utc=sent, atr_usd=3.0, stop_usd=3.0, target_usd=0.02, hold_s=3600,
        requested_price=2650.0, retcode=retcode, position_id=7 if filled else None,
        fill_price=2650.0 if filled else None, stop_loss=2.74, cost=0.30,
        exit_utc=sent + pd.Timedelta(minutes=30) if closed else None, exit_price=2651.0 if closed else None,
        exit_reason="target" if closed else None, pnl=1.0 if closed else None, censored=False if closed else None,
        void=void)


def _write(tmp_path: Path, *recs: ExplorationRecord) -> None:
    with exploration.ledger_db(str(tmp_path)).write() as conn:
        for r in recs:
            LEDGER.upsert(conn, r)


# ------------------------------------------------------------------------------------------------ bug 1: geometry
@pytest.mark.parametrize("height, refused", [(0.0, True), (-0.5, True), (float("nan"), True), (0.01, False),
                                             (3.0, False), (None, False)])
def test_a_box_of_zero_or_negative_or_unknown_height_is_refused_and_a_real_box_or_a_boxless_rule_is_not(
        tmp_path, height, refused):
    eng, _pb = _engine(tmp_path, [_arm("a")])
    arm = _ex(eng).arms["a"]
    assert entry_refusals.degenerate_box(eng, arm, _sig(box=height)) is refused


@pytest.mark.parametrize("stops_level, target, refused", [
    (0.0, 0.02, True),                                # the 10:45 order: $0.02 is under the floor of 10 points
    (0.0, MIN_BRACKET_POINTS * 0.01, False),          # exactly at the floor: allowed
    (0.0, 0.099, True),
    (50.0, 0.40, True),                               # under a broker stops level of 50 points ($0.50)
    (50.0, 0.50, False),
    (0.0, 1.28, False)])                              # the 08:15 fill's target
def test_a_target_below_the_brokers_stops_level_or_the_instrument_floor_is_refused(
        tmp_path, stops_level, target, refused):
    eng, pb = _engine(tmp_path, [_arm("a")])
    _with_stops_level(pb, stops_level)
    arm = _ex(eng).arms["a"]
    assert entry_refusals.target_below_min(eng, arm, _sig(target=target)) is refused


@pytest.mark.parametrize("stops_level, stop, refused", [(0.0, 0.05, True), (0.0, 0.10, False), (30.0, 0.25, True),
                                                        (30.0, 3.64, False)])
def test_a_stop_below_the_brokers_stops_level_or_the_instrument_floor_is_refused(tmp_path, stops_level, stop, refused):
    eng, pb = _engine(tmp_path, [_arm("a")])
    _with_stops_level(pb, stops_level)
    arm = _ex(eng).arms["a"]
    assert entry_refusals.stop_below_min(eng, arm, _sig(stop=stop)) is refused


def _with_stops_level(pb: Any, points: float) -> None:
    info = pb.symbol_info("XAUUSD")
    pb.symbol_info = lambda symbol: info.model_copy(update={"stops_level_points": points})


def test_unreadable_broker_terms_refuse_the_entry_as_a_refusal_error_never_send_it(tmp_path):
    eng, pb = _engine(tmp_path, [_arm("a")])

    def down(symbol: str) -> Any:
        raise ConnectionError("terminal down")
    pb.symbol_info = down                                   # type: ignore[method-assign]
    arm = _ex(eng).arms["a"]
    got = entry_refusals.first_refusal(eng, arm, _sig(target=10.0))
    assert got is not None and got.reason == entry_refusals.ERROR_PREFIX + STOP_BELOW_MIN


def test_the_geometry_refusals_are_appended_after_the_shipped_ones_and_are_not_static():
    names = [r.name for r in entry_refusals.REFUSALS]
    assert names[-3:] == [DEGENERATE_BOX, STOP_BELOW_MIN, TARGET_BELOW_MIN]
    assert not {DEGENERATE_BOX, STOP_BELOW_MIN, TARGET_BELOW_MIN} & entry_refusals.STATIC


def test_there_is_no_reward_to_risk_refusal_a_small_target_against_a_wide_stop_passes_every_refusal(tmp_path):
    """The 08:15 RBR15 fill ($1.28 target, $3.64 stop, a real box): a reward:risk floor is hypothesis H-a, not a bug."""
    eng, _pb = _engine(tmp_path, [_arm("a")])
    arm = _ex(eng).arms["a"]
    s = Pending(arm_id="a", side=1, bar_ts=CLOSE, stop_usd=3.64, target_usd=1.28, hold_bars=4, box_height=4.1)
    hit = [r.name for r in entry_refusals.REFUSALS[-3:] if r.applies(eng, arm, s)]
    assert hit == []


def test_a_signal_carries_its_rules_box_height_and_a_rule_without_one_carries_none():
    arm = _arm("a")
    rows = pd.DataFrame({"side": [1, -1], "risk_usd": [5.0, 4.0], "target_r": [2.0, 1.0], "max_bars": [3, 3],
                         "box_height": [0.0, 2.5]})
    got = exploration._pending(arm, rows, CLOSE)
    assert [p.box_height for p in got] == [0.0, 2.5]
    plain = exploration._pending(arm, rows.drop(columns=["box_height"]), CLOSE)
    assert [p.box_height for p in plain] == [None, None]


def test_the_red_box_rule_can_emit_a_zero_height_box_and_the_signal_built_from_it_is_refused(tmp_path):
    """The 10:45 geometry: a box with top == bottom is crossed and the rule emits it (box_height 0); the engine's
    signal carries that height and `degenerate_box` refuses it."""
    c = np.array([2649.0, 2651.0])
    tops, bots = np.array([2650.0, 2651.02]), np.array([2650.0, 2651.02])        # two zero-height "boxes"
    out = redbox.events(c, c, np.array([1.0, 1.0]), [(tops, bots), (tops, bots)], hold_bars=96)
    [row] = out.to_dict("records")
    assert row["box_height"] == 0.0 and row["side"] == 1
    assert math.isclose(row["target_r"] * row["risk_usd"], 0.02, abs_tol=1e-9)    # the $0.02 target
    eng, _pb = _engine(tmp_path, [_arm("a")])
    [s] = exploration._pending(_arm("a"), out, CLOSE)
    assert entry_refusals.degenerate_box(eng, _ex(eng).arms["a"], s)


def test_in_the_engine_a_zero_height_box_is_refused_shadowed_and_never_reaches_the_riskgate(tmp_path, monkeypatch):
    monkeypatch.setitem(arm_rules.RULE_FUNCS, "random_bracket", _box_rule(0.0))
    eng, pb = _engine(tmp_path, [_arm("a")])
    seen = _spy_gate(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not seen and not pb.positions() and not _sent(eng)
    [row] = _actions(eng, "exploration_refused:")
    assert row["action"] == "exploration_refused:" + DEGENERATE_BOX
    [obs] = _obs(tmp_path)
    assert obs["taken"] == 0 and obs["blocked_reason"] == DEGENERATE_BOX and obs["mu"] == 0.0
    assert _rows(tmp_path) == []                                    # no order: no ledger row at all


def test_in_the_engine_a_two_cent_target_is_refused_before_the_riskgate(tmp_path, monkeypatch):
    monkeypatch.setitem(arm_rules.RULE_FUNCS, "random_bracket", _box_rule(3.0, stop=5.0, target_r=0.004))
    eng, pb = _engine(tmp_path, [_arm("a")])
    seen = _spy_gate(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not seen and not pb.positions() and not _sent(eng)
    [row] = _actions(eng, "exploration_refused:")
    assert row["action"] == "exploration_refused:" + TARGET_BELOW_MIN


def test_in_the_engine_a_healthy_box_signal_is_still_sent_through_the_riskgate(tmp_path, monkeypatch):
    monkeypatch.setitem(arm_rules.RULE_FUNCS, "random_bracket", _box_rule(3.0, stop=3.64, target_r=1.28 / 3.64))
    eng, pb = _engine(tmp_path, [_arm("a")])
    seen = _spy_gate(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert len(seen) == 1 and len(pb.positions()) == 1
    [order] = _sent(eng)
    assert order["action"] == "exploration:executed:auto"


def test_every_geometry_refusal_has_owner_text_a_labs_word_and_a_reward_class():
    from goldbot.api import entry_status as es
    from goldbot.research import rl_reward
    from goldbot.telegram import labs
    for code in (DEGENERATE_BOX, STOP_BELOW_MIN, TARGET_BELOW_MIN):
        r = es.REASONS[code]
        assert r.kind == "wait" and r.text and "_" not in r.text, code
        assert labs.refusal_word(code) != labs.OTHER_REASON, code
        assert rl_reward.classify(code) == "mask", code     # quant ruling on e20fadcf (card erratum E6)


# ------------------------------------------------------------------------------------------------ bug 2: phantom row
def test_a_definite_broker_reject_leaves_no_open_row_its_row_is_void_with_the_retcode(tmp_path):
    eng, pb = _engine(tmp_path, [_arm("a")], pb=_Rejecting(10016, equity=10_000, adverse_slip_points=0.0))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [sent] = _sent(eng)
    assert sent["action"] == "exploration:auto_rejected:10016"
    [(cid, closed, pos)] = _rows(tmp_path)
    assert closed == exploration.VOID_CLOSED and pos is None
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        assert LEDGER.select(conn, "closed = 0") == [] and LEDGER.select(conn, "closed = 1") == []
        rec = LEDGER.get(conn, cid)
    assert rec is not None and rec.retcode == 10016 and rec.void == "send_rejected:10016"
    assert rec.void_utc is not None and rec.exit_utc is None and rec.fill_price is None and rec.pnl is None
    assert not eng.open and not pb.positions()


def test_an_ambiguous_send_keeps_its_row_open_for_the_look_up(tmp_path):
    """Retcode -1 (FAILED_EXEC, no answer) may still be at the broker: the look-up (engine/unconfirmed.py) settles
    it, adopting the position into this row; it is never voided at send."""
    eng, pb = _engine(tmp_path, [_arm("a")], pb=_Rejecting(-1, equity=10_000, adverse_slip_points=0.0))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [(cid, closed, pos)] = _rows(tmp_path)
    assert closed == 0 and pos is None
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        rec = LEDGER.get(conn, cid)
    assert rec is not None and rec.void is None


def test_a_real_close_of_a_void_row_clears_the_void_so_its_loss_is_never_hidden(tmp_path):
    """Defence in depth: should a voided order ever turn out to have opened, its close is recorded as a trade."""
    from goldbot.engine.store import OpenTrade
    eng, _pb = _engine(tmp_path, [_arm("a")])
    cid = "exa-0000000001-deadbeef"
    _write(tmp_path, _record(cid, void="send_rejected:10016"))
    tr = OpenTrade(position_id=9, agent_id="explore:a", side=1, lots=0.01, entry_bar_ts=CLOSE, max_bars=4,
                   sl=2647.0, tp=2652.0, client_order_id=cid, open_price=2650.0, initial_sl=2647.0)
    assert exploration.record_close(eng, 9, tr, "stop", 2647.0, CLOSE + pd.Timedelta(minutes=20))
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        [rec] = LEDGER.select(conn, "closed = 1")
    assert rec.void is None and rec.void_utc is None and rec.exit_utc is not None


@pytest.mark.parametrize("void", [None, "send_rejected:10016"])
def test_no_engine_reader_counts_a_phantom_or_a_void_row_as_a_loss_or_a_pending_close(tmp_path, void):
    """The 2026-11-30 row (a definite reject, no position, no fill) before and after the fix: the cohort read, the
    learning loss read, today's realised loss, the rl-v1 KR ledger and the pending charges all leave it out."""
    from goldbot.ops.accounts import LearningCohort
    eng, _pb = _engine(tmp_path, [_arm("a")])
    _write(tmp_path, _record("exa-0000000001-phantom1", void=void))
    now = CLOSE + pd.Timedelta(hours=2)
    cohort = LearningCohort.model_construct(prereg="p", arms=("a",), since=CLOSE.strftime("%Y-%m-%d"),
                                            until="2025-12-31", arm_loss_cap_gbp=10.0, week_loss_cap_gbp=30.0,
                                            max_per_day=10, max_per_hour=3)
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        read = exploration_cohort.read(conn, cohort, ["a"], now, {"a": 40.0}, accounts=[ACCOUNT])
        learn = exploration_learning.read(conn, "a", 40.0, since=CLOSE - pd.Timedelta(days=1))
        charges, bare = exploration.pending_charges(eng, conn, exploration.unrecorded(eng))
        rows = LEDGER.select(conn)
    assert read.loss == {"a": 0.0} and read.week_pnl == 0.0 and read.fills == 0
    assert (learn.fills, learn.censored, learn.pnl) == (0, 0, 0.0)
    assert exploration.realised(eng, _ex(eng), CLOSE - pd.Timedelta(hours=1)) == {}
    assert rl_serve._closed_nets(eng, rows) == []
    assert charges == [] and bare == []


# ------------------------------------------------------------------------------------------------ repair
def test_the_repair_voids_only_definite_reject_phantoms_through_the_engines_void_with_an_audit_reason(tmp_path):
    from goldbot.ops import repair_records
    phantom = _record("exa-0000000001-phantom1")
    ambiguous = _record("exa-0000000002-ambiguo1", retcode=-1)
    open_fill = _record("exa-0000000003-openfil1", filled=True, retcode=10009)
    closed = _record("exa-0000000004-closed01", filled=True, closed=True, retcode=10009)
    other = _record("exa-0000000005-otheracc").model_copy(update={"account_id": "icm-demo"})
    _write(tmp_path, phantom, ambiguous, open_fill, closed, other)

    dry = repair_records.void_rejected(tmp_path, ACCOUNT, reason="loss attribution 2026-12-01", apply=False).rows
    assert [v.client_order_id for v in dry] == [phantom.client_order_id] and not dry[0].written
    assert ("exa-0000000001-phantom1", 0, None) in _rows(tmp_path)              # a dry run writes nothing

    done = repair_records.void_rejected(tmp_path, ACCOUNT, reason="loss attribution 2026-12-01", apply=True).rows
    assert [(v.client_order_id, v.retcode, v.written) for v in done] == [(phantom.client_order_id, 10016, True)]
    with exploration.ledger_db(str(tmp_path)).connection() as conn:
        rec = LEDGER.get(conn, phantom.client_order_id)
        untouched = {r.client_order_id: r for r in LEDGER.select(conn) if r.client_order_id != phantom.client_order_id}
    assert rec is not None and rec.void == "repair_rejected:10016:loss attribution 2026-12-01"
    assert rec.void_utc is not None and rec.exit_utc is None and rec.pnl is None
    assert untouched == {r.client_order_id: r for r in (ambiguous, open_fill, closed, other)}
    assert dict((c, k) for c, k, _ in _rows(tmp_path))[phantom.client_order_id] == exploration.VOID_CLOSED
    assert repair_records.void_rejected(tmp_path, ACCOUNT, reason="again", apply=True).rows == []  # idempotent


def test_the_repair_refuses_an_empty_audit_reason(tmp_path):
    from goldbot.ops import repair_records
    with pytest.raises(ValueError, match="reason"):
        repair_records.void_rejected(tmp_path, ACCOUNT, reason="  ", apply=True)


def test_the_repair_command_is_dry_run_by_default_and_prints_each_row(tmp_path, capsys):
    from goldbot.ops import repair_records
    _write(tmp_path, _record("exa-0000000001-phantom1"))
    assert repair_records.main_void([ACCOUNT, "--state", str(tmp_path), "--reason", "audit"]) == 0
    out = capsys.readouterr().out
    assert "would void 1" in out and "dry run" in out
    assert ("exa-0000000001-phantom1", 0, None) in _rows(tmp_path)
    assert repair_records.main_void([ACCOUNT, "--state", str(tmp_path), "--reason", "audit", "--apply"]) == 0
    assert ("exa-0000000001-phantom1", exploration.VOID_CLOSED, None) in _rows(tmp_path)
