"""COHORT-EXECUTION-READ: the script against docs/research/note-2026-12-24-g3-cohort-basis.md, on synthetic rows only."""
from __future__ import annotations

import importlib.util
import json
import logging
import re
import sys
import warnings
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.data.store import Store
from goldbot.db.connection import Database
from goldbot.engine.exploration import LEDGER, ExplorationRecord, void_send
from goldbot.research import cost_of_record as cor
from goldbot.research import evidence_exclusions as ev
from goldbot.research import exploration_data as ed

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.clock_at("2027-01-05T12:00:00Z")


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("cohort_execution_read", ROOT / "scripts/research/cohort_execution_read.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["cohort_execution_read"] = mod          # pydantic resolves the records' annotations through sys.modules
    spec.loader.exec_module(mod)
    return mod


R = _load()
LONDON = pd.Timestamp("2026-12-01 10:00", tz="UTC")          # a Tuesday, London
NEWYORK = pd.Timestamp("2026-12-01 15:00", tz="UTC")
SHUT = pd.Timestamp("2026-12-05 12:00", tz="UTC")            # a Saturday
PX, FX = 4123.77, 0.75
OPEN = dict(limits_epoch="unlimited", in_blackout=False, evidence_class="learning_cohort", capped_reasons=[])


class World:
    """A state dir and a store with synthetic cohort fills. Default fill: long 1 lot-hundredth at PX, 0.10 spread,
    0.02 entry slip, closed by its hold 0.03 worse than asked, 0.06 commission (0.08 USD/oz at FX), no swap."""

    def __init__(self, tmp: Path):
        self.state, self.data = tmp / "state", tmp / "data"
        self.db = Database.open(self.state, "aux")
        self.legs: list[dict[str, Any]] = []
        self.n = 0

    def fill(self, cid: str | None = None, *, at: pd.Timestamp = LONDON, arm: str = "Z3D", side: int = 1,
             account: str = "icm-probe", reason: str = "exploration_hold", slip: float = 0.02, exit_slip: float = 0.03,
             exit_at: pd.Timestamp | None = None, sim_r: float | None = 0.1, r1: float | None = None,
             fill_cost: float = 0.08, taken: bool = True, candidate: bool = True, leg: bool | None = None,
             kind: str | None = "", censored: bool = False, stop: float = 3.0, over: float | None = None,
             quarantine: bool = False, **rec: Any) -> str:
        self.n += 1
        cid = cid or f"c{self.n:04d}"
        tf = R.ARM_TF.get(arm, "5m")
        exit_at = exit_at or at + pd.Timedelta(minutes=20)
        filled = PX + side * slip
        asked = PX + side * 1.0                                             # the exit quote the close was sent on
        got = asked - side * exit_slip
        if over is not None:                                                # an exit `over` beyond the initial stop
            asked = PX - side * stop
            got = asked - side * over
        broker = "vantage" if account.startswith("vantage") else "icm"
        if candidate:
            ed.record_candidate(self.db, candidate_id=cid, account_id=account, broker=broker, arm_id=arm, family="f",
                                style="scalp", tf=tf, side=side, decision_utc=at, stop_dist=stop, target_dist=stop,
                                max_hold_s=3600, taken=taken, branch="random", u=0.5, mu=1.0)
            if taken:
                ed.record_fill(self.db, candidate_id=cid, entry_utc=min(at, exit_at), exit_utc=exit_at,
                               entry_price=filled, exit_price=got, cost_per_oz=fill_cost, censored=censored)
        with self.db.write() as conn:
            if quarantine:
                conn.execute("UPDATE exploration_obs SET quarantine = 'x' WHERE candidate_id = ?", (cid,))
            if r1 is not None:
                conn.execute("UPDATE exploration_obs SET label_sim_r = ? WHERE candidate_id = ?", (r1, cid))
            if sim_r is not None:
                conn.execute("INSERT INTO exploration_replay (candidate_id, replay_version, label_exit_ns, sim_r, mid_r, "
                             "barrier, entry_price, exit_price, entry_charge_usd, exit_charge_usd, cost_model_version, "
                             "cost_effective_ns, labelled_ns) VALUES (?, 'r2', ?, ?, 0, 'time', ?, 1, 0, 0, 'v', 1, 1)",
                             (cid, int(exit_at.value), sim_r, PX))
            if not taken:
                return cid
            body = dict(client_order_id=cid, account_id=account, arm_id=arm, family="f", tf=tf, side=side, lots=0.01,
                        signal_utc=at, sent_utc=at, atr_usd=stop, stop_usd=stop, target_usd=stop, hold_s=3600,
                        requested_price=PX, spread_usd=0.10, position_id=self.n, fill_price=filled, exit_utc=exit_at,
                        exit_price=got, exit_reason=reason, swap=0.0, commission=0.06, fx_acct_per_usd=FX, pnl=1.0)
            LEDGER.upsert(conn, ExplorationRecord(**{**body, **OPEN, **rec}))
        if leg if leg is not None else True:
            self.leg(cid, at=exit_at, arm=arm, side=side, kind=reason if kind == "" else kind, asked=asked, got=got)
        return cid

    def leg(self, cid: str | None, *, at: pd.Timestamp, asked: float, got: float, arm: str = "Z3D", side: int = 1,
            kind: str | None = "exploration_hold") -> None:
        self.legs.append({"ts_utc": at, "position_id": len(self.legs), "client_order_id": cid,
                          "agent_id": f"explore:{arm}", "side": side, "lots": 0.01, "kind": kind, "requested": asked,
                          "filled": got, "spread": 0.1, "retcode": 1})

    def many(self, n: int, *, days: int = 5, **kw: Any) -> list[str]:
        at = kw.pop("at", LONDON)
        return [self.fill(at=at + pd.Timedelta(days=i % days if i % days < 4 else 7, minutes=i), **kw) for i in range(n)]

    def legs_frame(self) -> pd.DataFrame:
        cols = ["ts_utc", "position_id", "client_order_id", "agent_id", "side", "lots", "kind", "requested", "filled",
                "spread", "retcode"]
        return pd.DataFrame(self.legs, columns=cols).astype({"client_order_id": "string", "kind": "string"})

    def measure(self, keep: bool = True) -> Any:
        return R.measure(self.db, self.legs_frame(), keep_values=keep)

    def save(self) -> list[str]:
        """Write the legs and settle aux.db; the command line's inputs."""
        Store(self.data).append("exit_fills", self.legs_frame(), source="icm-probe")
        with self.db.connection() as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return ["--state-dir", str(self.state), "--data-root", str(self.data)]


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def _rows(m: Any, metric: str) -> dict[str, Any]:
    return {r.ref: r for r in m.rows if r.metric == metric}


def _report(m: Any, trusted: bool | None = True) -> dict[str, Any]:
    return R.report(m, stops=R.StopTest(trusted=trusted, stop_exits=41), sums={"aux.db": "0" * 64}, commit="unknown")


# ------------------------------------------------------------------------------------------------------ definitions
def test_each_metric_of_one_fill(world):
    world.fill("a", swap=-0.15, sim_r=0.05, r1=0.02)
    m = world.measure()
    assert _rows(m, R.ENTRY_SLIP)["a"].value == pytest.approx(0.02)
    assert _rows(m, R.EXIT_SLIP)["a#0"].value == pytest.approx(0.03)
    assert _rows(m, R.COST)["a"].value == pytest.approx(0.10 + 0.02 + 0.03 + 0.08 + 0.20)      # 0.15 / 0.75 paid swap
    fill_r = (1.0 - 0.03 - 0.02 - 0.08) / 3.0
    gap = _rows(m, R.GAP)["a"]
    assert gap.value == pytest.approx(fill_r - 0.05) and gap.r1 == pytest.approx(fill_r - 0.02)
    assert (gap.session, gap.order_type, gap.tf, gap.epoch) == ("london", "market", "5m", "unlimited")
    assert _rows(m, R.EXIT_SLIP)["a#0"].order_type == "exploration_hold"


def test_a_short_reads_adverse_positive_and_a_favourable_slip_is_not_floored(world):
    world.fill("s", side=-1, slip=-0.04, exit_slip=0.05)
    m = world.measure()
    assert _rows(m, R.ENTRY_SLIP)["s"].value == pytest.approx(-0.04)
    assert _rows(m, R.COST)["s"].value == pytest.approx(0.10 - 0.04 + 0.05 + 0.08)


def test_a_swap_credit_is_ignored(world):
    world.fill("credit", swap=5.0)
    world.fill("none", swap=0.0)
    cost = _rows(world.measure(), R.COST)
    assert cost["credit"].value == pytest.approx(cost["none"].value)


def test_a_target_fill_adds_no_exit_slippage(world):
    world.fill("t", reason="target", exit_slip=-0.40)
    m = world.measure()
    assert _rows(m, R.COST)["t"].value == pytest.approx(0.10 + 0.02 + 0.08)
    assert not _rows(m, R.EXIT_SLIP) and m.counts["left_out"]["exit slippage/unlimited/target"] == 1


def test_an_initial_stop_is_charged_once_as_overshoot_and_a_moved_stop_as_slippage(world):
    world.fill("stop", reason="stop", over=0.25)
    world.fill("moved", reason="stop", exit_slip=0.07)          # closed 4 USD better than the initial stop
    m = world.measure()
    assert {k: v.value for k, v in _rows(m, R.OVERSHOOT).items()} == {"stop": pytest.approx(0.25)}
    assert set(_rows(m, R.EXIT_SLIP)) == {"moved#0"}
    assert _rows(m, R.COST)["stop"].value == pytest.approx(0.10 + 0.02 + 0.25 + 0.08)
    assert m.counts["moved_stop_exits"] == {"unlimited": 1}
    assert m.counts["left_out"]["exit slippage/unlimited/initial_stop"] == 1


def test_sessions_are_the_entry_sends_for_entries_and_the_exits_for_exits(world):
    world.fill("a", at=LONDON, exit_at=NEWYORK)
    world.fill("b", at=LONDON, exit_at=NEWYORK, reason="stop", over=0.1)
    m = world.measure()
    assert all(_rows(m, x)["a"].session == "london" for x in (R.ENTRY_SLIP, R.COST, R.GAP))
    assert _rows(m, R.EXIT_SLIP)["a#0"].session == _rows(m, R.OVERSHOOT)["b"].session == "newyork"


def test_the_legs_equal_cost_of_records_frames(world):
    """The definitions are that file's: same slips, overshoot, commission and sessions on the same fills."""
    world.fill("h", side=-1, exit_at=NEWYORK)
    world.fill("t", reason="target")
    world.fill("s", reason="engine_stop_close", over=0.4)
    world.fill("v", reason="stop", exit_slip=0.01)
    m = world.measure()
    with world.db.connection() as conn:
        fr = cor.read_frames(conn, {"icm-probe": world.legs_frame()}, {"icm-probe": "icm"}, R.SINCE, R.UNTIL, stop_legs=False)

    def pairs(metric: str) -> list[tuple[str, float]]:
        return sorted((r.session, round(r.value, 9)) for r in m.rows if r.metric == metric)
    assert pairs(R.ENTRY_SLIP) == sorted(zip(fr.entries["session"], fr.entries["slip"].round(9), strict=True))
    assert pairs(R.EXIT_SLIP) == sorted(zip(fr.legs["session"], fr.legs["xslip"].round(9), strict=True))
    over = fr.closes.dropna(subset=["over"])
    assert pairs(R.OVERSHOOT) == sorted(zip(over["session"], over["over"].round(9), strict=True))
    assert fr.closes["comm"].tolist() == pytest.approx([0.08] * 4)
    assert fr.n_stop_legs == m.counts["left_out"]["exit slippage/unlimited/initial_stop"] == 1


# ------------------------------------------------------------------------------------------- epochs and exclusions
def test_the_epoch_tag_decides_and_never_the_date(world):
    world.fill("early", at=pd.Timestamp("2026-11-24 10:00", tz="UTC"))
    world.fill("late", at=pd.Timestamp("2026-12-14 10:00", tz="UTC"), limits_epoch=None)
    world.fill("odd", limits_epoch="other")
    m = world.measure()
    assert {k: r.epoch for k, r in _rows(m, R.COST).items()} == {"early": "unlimited", "late": "capped"}
    assert m.counts["excluded_fills"] == {"unknown_epoch/Z3D/unknown": 1}


def test_each_exclusion_is_left_out_and_counted(world):
    keep = world.fill("keep")
    world.fill("news", in_blackout=True, blackout_kind="tier1")                       # kept: the pre-change window fills
    world.fill("shock", in_blackout=True, blackout_kind="news_shock")
    world.fill("unread", capped_reasons=["unread"])
    world.fill("capped", limits_epoch=None, in_blackout=True, blackout_kind="news_shock")   # the rule is unlimited's
    world.fill("quar", quarantine=True)
    void = world.fill("void")
    ev.record(world.db, [ev.Exclusion(client_order_id=void, kind="exploration", account_id="icm-probe",
                                      scope=ev.EXPLORATION_SCOPE, reason="r", span_ref="s", decided_utc=LONDON)])
    world.fill("untaken", taken=False)
    world.fill("orphan", candidate=False, sim_r=None)
    world.fill("open", exit_utc=None, exit_price=None, exit_reason=None, leg=False)
    for arm in ("LCZ3D", "F1C", "RBRC15", "S0"):
        world.fill(arm=arm)
    for arm in ("GD1P", "RBR15RL", "BXL15", "BXLC15"):
        world.fill(arm=arm)
    world.fill(account="vantage-demo")
    world.fill(account="icm-demo")
    world.fill(at=pd.Timestamp("2026-11-23 23:30", tz="UTC"))                         # before the registered window
    with world.db.write() as conn:
        r = LEDGER.get(conn, keep)
        assert r is not None
        LEDGER.upsert(conn, void_send(r.model_copy(update={
            "client_order_id": "reject", "position_id": None, "fill_price": None, "exit_utc": None}), "x", LONDON))
    m = world.measure()
    assert set(_rows(m, R.COST)) == {"keep", "news", "capped"}
    assert {r.ref.split("#")[0] for r in m.rows} == {"keep", "news", "capped"}
    assert m.counts["excluded_fills"] == {
        "unlimited_market_state/Z3D/unlimited": 2, "quarantined/Z3D/unlimited": 1, "evidence_void/Z3D/unlimited": 1,
        "candidate_not_taken_or_unknown/Z3D/unlimited": 1, "still_open/Z3D/unlimited": 1,
        "order_never_held/Z3D/unlimited": 1}
    assert m.counts["excluded_orders"] == {"control": 4, "other_arm": 4, "vantage_demo": 1, "other_account": 1}
    assert m.counts["excluded_candidates"] == {"replay_only/Z3D": 1, "control": 4, "other_arm": 4, "vantage_demo": 1,
                                               "other_account": 1}
    assert m.counts["cohort_orders"]["Z3D"] == sum(m.counts["fills"].values()) + sum(m.counts["excluded_fills"].values())


def test_a_leg_stamped_while_the_market_is_closed_is_left_out_and_counted(world):
    world.fill("in", at=SHUT, exit_at=SHUT + pd.Timedelta(days=2))
    world.fill("out", exit_at=SHUT)
    world.fill("stop", exit_at=SHUT, reason="stop", over=0.1)
    m = world.measure()
    assert set(_rows(m, R.ENTRY_SLIP)) == {"out", "stop"} and set(_rows(m, R.EXIT_SLIP)) == {"in#0"}
    assert not _rows(m, R.OVERSHOOT) and not _rows(m, R.COST) and set(_rows(m, R.GAP)) == {"out", "stop"}
    left = m.counts["left_out"]
    assert all(left[f"{x}/unlimited/market_closed"] == 1 for x in R.METRICS)
    assert m.counts["cost_parts_missing"] == {"unlimited/exit": 2}


# --------------------------------------------------------------------------------------------------- missing parts
@pytest.mark.parametrize(("part", "gone"), [
    ("spread", {"spread_usd": None}), ("entry_slippage", {"requested_price": None}),
    ("commission", {"commission": None}), ("swap", {"swap": None}), ("currency_rate", {"fx_acct_per_usd": None}),
    ("currency_rate", {"fx_acct_per_usd": 0.0}), ("exit", {"leg": False}), ("exit", {"kind": None}),
    ("exit", {"exit_reason": "stop", "exit_price": None}), ("lots", {"lots": 0.0})])
def test_a_missing_part_leaves_the_fill_out_of_its_cost_and_is_never_zero(world, part, gone):
    world.fill("gone", **gone)
    world.fill("whole")
    m = world.measure()
    assert set(_rows(m, R.COST)) == {"whole"}
    assert m.counts["cost_parts_missing"] == {f"unlimited/{part}": 1}
    assert m.counts["left_out"]["cost per fill/unlimited/missing_part"] == 1


def test_an_exit_leg_without_a_kind_is_unread_and_an_unreadable_stop_is_not_slippage(world):
    world.fill(kind=None)
    world.fill(reason="stop", over=0.1, exit_price=None)
    world.leg(None, at=LONDON, asked=1.0, got=1.0)
    m = world.measure()
    assert not _rows(m, R.EXIT_SLIP) and not _rows(m, R.OVERSHOOT)
    left = m.counts["left_out"]
    assert left["exit slippage/unlimited/unread"] == left["exit slippage/unlimited/initial_stop"] == 1
    assert left["stop overshoot/unlimited/missing_price"] == 1 and m.counts["exit_legs_left_out"] == {"no_order_id": 1}


def test_an_adopted_fill_without_its_fill_price_is_in_no_metric_that_needs_one(world):
    world.fill(reason="stop", over=0.1, fill_price=None)
    m = world.measure()
    assert not _rows(m, R.OVERSHOOT) and not _rows(m, R.EXIT_SLIP) and not _rows(m, R.COST)
    assert m.counts["left_out"]["stop overshoot/unlimited/no_fill_price"] == 1
    assert m.counts["cost_parts_missing"] == {"unlimited/entry_slippage": 1}


def test_a_non_positive_spread_is_a_quote_error_never_a_free_spread(world):
    world.fill(spread_usd=0.0)
    m = world.measure()
    assert not _rows(m, R.COST) and not _rows(m, R.ENTRY_SLIP)
    assert m.counts["left_out"]["cost per fill/unlimited/non_positive_spread"] == 1


def test_the_gap_needs_both_labels_and_counts_the_labels_with_a_missing_cost(world):
    world.fill("no_r2", sim_r=None, r1=0.3)
    world.fill("cut", censored=True)
    world.fill("half", commission=None, fx_acct_per_usd=None)
    m = world.measure()
    assert set(_rows(m, R.GAP)) == {"half"} and _rows(m, R.GAP)["half"].label_cost_missing
    assert _rows(m, R.GAP)["half"].r1 is None
    left = m.counts["left_out"]
    assert left["fill minus replay/unlimited/missing_r2_label"] == 1
    assert left["fill minus replay/unlimited/censored_fill_label"] == 1
    assert m.counts["label_costs_missing"] == {"unlimited/commission": 1, "unlimited/currency_rate": 1}


# ---------------------------------------------------------------------------------------------------------- report
def _cells(rep: dict[str, Any], metric: str) -> list[dict[str, Any]]:
    return [c for c in rep["cells"] if c["metric"] == metric]


def test_a_cell_with_29_fills_is_not_readable_and_shows_no_value(world):
    world.many(30, arm="Z3D")
    world.many(29, arm="Z1P")
    rep = _report(world.measure())
    got = {c["tf"]: c for c in _cells(rep, R.COST)}
    assert got["5m"]["readable"] and got["5m"]["n"] == 30 and got["5m"]["days"] == 5
    assert not got["1m"]["readable"] and got["1m"]["n"] == 29
    assert all(got["1m"][k] is None for k in ("days", "mean", "ci95", "tier1", "r1_mean", "label_cost_missing"))
    assert "| london | market | 1m | 29 | not readable |" in R.render_report(rep)


def test_cells_are_never_pooled_across_epochs_sessions_kinds_or_timeframes(world):
    world.many(20)
    world.many(20, limits_epoch=None)
    world.many(20, at=NEWYORK)
    world.many(20, arm="RBR15")
    world.many(20, reason="time_exit")
    rep = _report(world.measure())
    assert not any(c["readable"] for c in _cells(rep, R.EXIT_SLIP))
    assert [c["n"] for c in _cells(rep, R.ENTRY_SLIP) if c["readable"]] == [40]       # two exits of one entry cell
    assert "cost per fill / capped" in rep["not_readable"] and "cost per fill / unlimited" not in rep["not_readable"]
    assert "neither a pass nor a fail" in R.render_report(rep)


def test_the_tier_1_column_and_r1_stand_beside_the_figure_and_never_replace_it(world):
    world.many(25, r1=0.0)
    world.many(5, at=LONDON + pd.Timedelta(hours=1), slip=0.50, in_blackout=True, blackout_kind="tier1")
    [c] = _cells(_report(world.measure()), R.ENTRY_SLIP)
    assert c["mean"] == pytest.approx((25 * 0.02 + 5 * 0.50) / 30)
    assert c["tier1"]["in"] == {"n": 5, "mean": pytest.approx(0.50)}
    assert c["tier1"]["out"] == {"n": 25, "mean": pytest.approx(0.02)} and c["tier1"]["unread"]["n"] == 0
    [g] = _cells(_report(world.measure()), R.GAP)
    assert g["r1_n"] == 25 and g["n"] == 30 and g["r1_mean"] is not None


def test_a_cell_on_one_day_has_no_interval(world):
    world.many(30, days=1)
    [c] = _cells(_report(world.measure()), R.COST)
    assert c["readable"] and c["days"] == 1 and c["ci95"] is None


def test_untrusted_broker_stops_are_reported_as_a_demo_artefact(world):
    world.many(30, reason="stop", over=0.0)
    assert R.stops_trusted(world.db) == R.StopTest(trusted=False, stop_exits=30)
    text = R.render_report(_report(world.measure(), trusted=False))
    assert "Demo artefact, not a measurement" in text and "overshoot part of these costs is a demo artefact" in text


def test_measured_broker_stops_are_trusted(world):
    world.many(30, reason="stop", over=0.2)
    assert R.stops_trusted(world.db) == R.StopTest(trusted=True, stop_exits=30)
    text = R.render_report(_report(world.measure()))
    assert "**trusted**, 41 stop exits" in text and "Demo artefact, not" not in text


def test_too_few_broker_stops_read_not_tested(world):
    assert R.stops_trusted(world.db) == R.StopTest(trusted=None, stop_exits=0)
    world.many(19, reason="stop", over=0.0)
    assert R.stops_trusted(world.db) == R.StopTest(trusted=None, stop_exits=19)
    text = R.render_report(_report(world.measure(), trusted=None))
    assert "**not tested**, 41 stop exits" in text and "Demo artefact, not" not in text


def test_the_interval_is_cost_of_records_day_clustered_t_on_unequal_days(world):
    for i in range(36):                                            # 1, 2, ... 8 fills a day over 8 trading days
        d = int((np.sqrt(8 * i + 1) - 1) // 2)
        world.fill(at=LONDON + pd.Timedelta(days=d + (2 if d >= 4 else 0), minutes=i), slip=0.01 * (i % 7) + 0.05 * d,
                   r1=0.01 * i)
    rep = _report(world.measure())
    assert rep["interval"] == {"method": "t(G-1) x max(CR1, CR2)", "cluster": "opportunity day 22:00 UTC", "level": 0.95}
    assert "bootstrap" not in rep
    for metric in (R.ENTRY_SLIP, R.GAP):
        rows = sorted(_rows(world.measure(), metric).values(), key=lambda r: r.ref)
        days = np.array([r.day for r in rows])
        assert sorted(np.unique(days, return_counts=True)[1]) == list(range(1, 9))
        [c] = _cells(rep, metric)
        assert c["ci95"] == pytest.approx(cor.day_clustered_ci(np.array([r.value for r in rows]), days)[1:])
        if metric == R.GAP:
            assert c["r1_ci95"] == pytest.approx(cor.day_clustered_ci(np.array([r.r1 for r in rows]), days)[1:])


def test_fills_with_no_commission_charged_are_counted_and_the_limit_is_stated(world):
    world.fill(commission=0.0)
    world.fill()
    world.fill(limits_epoch=None)
    m = world.measure()
    assert m.counts["fills_with_zero_commission"] == {"unlimited": 1, "capped": 0}
    assert "goldbot/execution/deals.py" in R.render_report(_report(m))


# ------------------------------------------------------------------------------------------------------- counts mode
def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+\.\d+", text))


def test_counts_mode_prints_counts_and_no_measured_value(world, capsys):
    world.many(31, slip=0.02)
    world.fill(reason="stop", over=0.25)
    args = world.save()
    assert R.main(args) == 0                                       # counts are the default
    text = capsys.readouterr().out
    assert _numbers(text) == set()
    body = [ln for ln in text.splitlines()[4:-1] if ln and not ln.startswith("[")]
    assert body and all(re.fullmatch(r" *\d+  [A-Za-z][A-Za-z0-9_ /-]*", ln) for ln in body)
    assert text.splitlines()[-1] == "read path ok"
    assert "     32  cost per fill/unlimited/london/market/5m" in text
    assert "      1  cost per fill/unlimited/readable" in text
    assert R.main([*args, "--counts-only"]) == 0 and capsys.readouterr().out == text


def test_counts_do_not_move_with_any_price_cost_or_label(tmp_path, capfd, caplog, recwarn):
    """The same rows with every value changed give the same stdout, stderr, log and warnings, the in-memory pass of the
    read path included: no value can be read back from any of them."""
    got = []
    other: dict[str, Any] = {"slip": -0.9, "exit_slip": 7.7, "sim_r": -3.3, "commission": 9.1, "swap": -4.4,
                             "spread_usd": 5.5}
    for i, kw in enumerate(({}, other)):
        w = World(tmp_path / str(i))
        w.many(31, **kw)
        args = w.save()
        with w.db.connection() as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
        capfd.readouterr()
        caplog.clear()
        recwarn.clear()
        assert R.main(args) == 0
        text = capfd.readouterr()
        assert text.err == "" and caplog.text == "" and not recwarn.list
        assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before
        got.append([ln for ln in text.out.splitlines() if "sha256" not in ln])
    assert got[0] == got[1] and got[0][-1] == "read path ok"


def test_whatever_the_read_path_prints_logs_or_warns_stays_inside_counts_mode(world, monkeypatch, capfd, caplog, recwarn):
    world.many(3)
    args = world.save()
    real, seen = R.render_report, []

    def loud(rep: dict[str, Any]) -> str:
        text = str(real(rep))
        seen.append(text)
        print("4123.77")
        print("4123.77", file=sys.stderr)
        logging.getLogger("goldbot.test").critical("4123.77")
        warnings.warn("4123.77", stacklevel=1)
        return text
    monkeypatch.setattr(R, "render_report", loud)
    recwarn.clear()
    assert R.main(args) == 0
    got = capfd.readouterr()
    assert seen and got.err == "" and got.out.endswith("\nread path ok\n")
    assert "4123" not in got.out + caplog.text and not recwarn.list


def _bad_probe(w: World) -> None:
    """A cost probe the counts only count by its columns."""
    with w.db.write() as conn:
        conn.execute("INSERT INTO cost_probes (client_order_id, account_id, agent_id, ts_ns, closed, body) "
                     "VALUES ('p', 'icm-probe', 'probe', ?, 1, '{\"side\": \"4123.77\"}')", (int(LONDON.value),))


def _bad_early_trade(w: World) -> None:
    """A trade sent before the window and closed inside it: the counts never read it."""
    cid = w.fill(at=pd.Timestamp("2026-11-23 20:00", tz="UTC"), exit_at=LONDON, leg=False)
    with w.db.write() as conn:
        conn.execute("UPDATE exploration_trades SET body = json_set(body, '$.side', '4123.77x') "
                     "WHERE client_order_id = ?", (cid,))


@pytest.mark.parametrize("plant", [_bad_probe, _bad_early_trade])
def test_a_bad_row_only_the_read_parses_fails_the_counts_and_never_shows_its_value(
        world, tmp_path, monkeypatch, capfd, caplog, plant):
    world.many(2)
    plant(world)
    args = world.save()
    capfd.readouterr()
    assert R.main(args) == 2
    got = capfd.readouterr()
    assert got.out.startswith("cohort execution read: counts only\n") and got.err == ""
    assert got.out.splitlines()[-1] == "read path failed: ValidationError"
    monkeypatch.setattr(R, "checkout_problem", lambda: None)
    monkeypatch.setattr(R, "REPORT_DIR", tmp_path / "r")
    assert _read(world, args, tmp_path / "r") == 2
    read = capfd.readouterr()
    assert read.out == "" and read.err == "failed: ValidationError\n"
    assert "4123" not in got.out + caplog.text and not (tmp_path / "r").exists()


def test_a_counts_pass_keeps_no_value_in_memory(world):
    world.many(31, r1=0.2)
    m = world.measure(keep=False)
    assert m.rows and all(r.value is None and r.r1 is None for r in m.rows)
    with pytest.raises(R.Refused):
        _report(m)


@pytest.mark.parametrize("bad", [{"t": {"a": 1.5}}, {"t": {"mean 4123.77": 1}}, {"t": {"a": -1}}, {"t": {"a": True}},
                                 {"mean": "4123.77"}, {"git_commit": "4123.77"}, {"t": [1]}, {"t": {"a": "1"}}])
def test_a_counts_tree_with_anything_but_counts_is_refused(bad):
    with pytest.raises(R.Refused):
        R.render_counts(bad)


def test_a_failure_in_counts_mode_prints_its_type_and_no_stored_value(world, capsys, caplog):
    cid = world.fill(kind="4123.77")
    args = world.save()
    assert R.main(args) == 0 and _numbers(capsys.readouterr().out) == set()          # a number as a kind is not echoed
    with world.db.write() as conn:
        conn.execute("UPDATE exploration_trades SET body = json_set(body, '$.side', '4123.77x', '$.new_4123.77', 1) "
                     "WHERE client_order_id = ?", (cid,))
    world.save()
    assert R.main(args) == 2
    got = capsys.readouterr()
    assert got.out == "" and got.err == "failed: ValidationError\n" and "4123" not in caplog.text


# ------------------------------------------------------------------------------------------- inputs and determinism
def test_the_inputs_are_hashed_and_never_written(world, capsys):
    world.many(3)
    args = world.save()
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for r in (world.state, world.data) for p in r.rglob("*") if p.is_file()}
    assert R.main(args) == 0
    after = {p: (p.read_bytes(), p.stat().st_mtime_ns) for r in (world.state, world.data) for p in r.rglob("*") if p.is_file()}
    assert before == after
    sums = R.hashes(R.input_files(world.state, world.data))
    assert set(sums) > {"aux.db"} and f"inputs_sha256 {R.combined(sums)}" in capsys.readouterr().out


def _sealed_leg(w: World, at: pd.Timestamp) -> None:
    w.leg("old", at=at, asked=4123.77, got=4123.77)


def _sealed_trade(w: World, at: pd.Timestamp) -> None:
    w.fill("old", at=at, leg=False)


@pytest.mark.parametrize("plant", [_sealed_leg, _sealed_trade])
@pytest.mark.parametrize(("at", "sealed"), [("2025-09-30 23:59", False), ("2025-10-01", True), ("2026-06-02 10:00", True),
                                            ("2026-09-30 23:59", True), ("2026-10-01", False)])
def test_a_row_inside_the_sealed_holdout_refuses_both_modes(world, tmp_path, monkeypatch, capsys, plant, at, sealed):
    """Every leg and every trade is checked, not only those the window keeps (it starts after the holdout)."""
    world.fill()
    plant(world, pd.Timestamp(at, tz="UTC"))
    args = world.save()
    monkeypatch.setattr(R, "checkout_problem", lambda: None)
    monkeypatch.setattr(R, "REPORT_DIR", tmp_path / "r")
    monkeypatch.setattr(R.tempfile, "tempdir", str(tmp_path / "t"))
    (tmp_path / "t").mkdir()
    assert R.main(args) == (2 if sealed else 0)
    counts = capsys.readouterr()
    assert _read(world, args, tmp_path / "r") == (2 if sealed else 0)
    read = capsys.readouterr()
    assert not list((tmp_path / "t").iterdir()) and (tmp_path / "r").exists() is not sealed
    if sealed:
        assert counts.out == read.out == "" and counts.err == read.err == "failed: HoldoutSealed\n"


def test_a_live_wal_is_refused(world, capsys):
    args = world.save()
    world.fill()
    world.save()
    (world.state / "aux.db-wal").write_bytes(b"x")
    assert R.main(args) == 2 and "live WAL" in capsys.readouterr().err


def _read(world: World, args: list[str], out: Path, now: str = "2027-01-05", sha: str | None = None) -> int:
    sha = sha or R.combined(R.hashes(R.input_files(world.state, world.data)))
    return R.run_read(Path(args[1]), Path(args[3]), out_dir=out, inputs_sha256=sha, now=pd.Timestamp(now, tz="UTC"))


NAMES = ("cohort-execution-read.md", "cohort-execution-read.json")


def test_the_read_is_deterministic_and_done_once(world, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(R, "checkout_problem", lambda: None)
    for i in range(40):
        world.fill(at=LONDON + pd.Timedelta(days=i % 3, minutes=i), slip=0.01 * i, r1=0.01 * i)
    args = world.save()
    first = _report(world.measure())
    world.legs.reverse()                                          # the order of the rows never matters
    assert _report(world.measure()) == first
    for d in ("a", "b"):
        monkeypatch.setattr(R, "REPORT_DIR", tmp_path / d)
        assert _read(world, args, tmp_path / d) == 0
        assert sorted(p.name for p in (tmp_path / d).iterdir()) == sorted(NAMES)
    assert all((tmp_path / "a" / n).read_bytes() == (tmp_path / "b" / n).read_bytes() for n in NAMES)
    rep = json.loads((tmp_path / "a" / NAMES[1]).read_text())
    assert re.fullmatch(r"[0-9a-f]{40}", rep["git_commit"]) and set(rep["inputs"]) > {"aux.db"}
    c = next(c for c in rep["cells"] if c["metric"] == R.ENTRY_SLIP)
    assert c["ci95"][0] < c["mean"] < c["ci95"][1]
    assert _numbers(capsys.readouterr().out) == set()             # the figures go to the report, not the terminal
    assert _read(world, args, tmp_path / "b") == 2 and "once" in capsys.readouterr().err


@pytest.mark.parametrize("dies_at", [0, 1])
def test_a_failed_write_leaves_no_file_and_the_rerun_works(world, tmp_path, monkeypatch, capsys, dies_at):
    monkeypatch.setattr(R, "checkout_problem", lambda: None)
    monkeypatch.setattr(R, "REPORT_DIR", tmp_path / "r")
    world.fill()
    args = world.save()
    real, calls = R.os.replace, []

    def replace(a: Path, b: Path) -> None:
        calls.append(b)
        if len(calls) == dies_at + 1:
            raise OSError("4123.77")
        real(a, b)
    monkeypatch.setattr(R.os, "replace", replace)
    assert _read(world, args, tmp_path / "r") == 2
    assert capsys.readouterr().err == "failed: OSError\n" and not list((tmp_path / "r").iterdir())
    monkeypatch.setattr(R.os, "replace", real)
    assert _read(world, args, tmp_path / "r") == 0
    assert sorted(p.name for p in (tmp_path / "r").iterdir()) == sorted(NAMES)


def test_a_crash_that_left_only_the_json_reruns_to_identical_bytes(world, tmp_path, monkeypatch):
    monkeypatch.setattr(R, "checkout_problem", lambda: None)
    out = tmp_path / "r"
    monkeypatch.setattr(R, "REPORT_DIR", out)
    world.many(31)
    args = world.save()
    assert _read(world, args, out) == 0
    want = {n: (out / n).read_bytes() for n in NAMES}
    (out / NAMES[0]).unlink()
    real, calls = R.os.replace, []

    def killed(a: Path, b: Path) -> None:                          # the process dies between the two files
        calls.append(b)
        if len(calls) == 2:
            raise KeyboardInterrupt
        real(a, b)
    monkeypatch.setattr(R.os, "replace", killed)
    with pytest.raises(KeyboardInterrupt):
        _read(world, args, out)
    assert [p.name for p in out.iterdir()] == [NAMES[1]]
    monkeypatch.setattr(R.os, "replace", real)
    assert _read(world, args, out) == 0
    assert {n: (out / n).read_bytes() for n in NAMES} == want


def test_a_failed_render_writes_nothing(world, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(R, "checkout_problem", lambda: None)
    monkeypatch.setattr(R, "REPORT_DIR", tmp_path / "r")
    monkeypatch.setattr(R, "render_report", lambda rep: 1 // 0)
    world.fill()
    assert _read(world, world.save(), tmp_path / "r") == 2
    assert capsys.readouterr().err == "failed: ZeroDivisionError\n" and not (tmp_path / "r").exists()


def test_the_read_is_refused_late_unmerged_elsewhere_or_on_other_inputs(world, tmp_path, monkeypatch, capsys):
    assert R.REPORT_DIR == ROOT / "docs" / "research"
    world.fill()
    args = world.save()
    monkeypatch.setattr(R, "checkout_problem", lambda: None)
    assert _read(world, args, tmp_path / "o") == 2 and "docs/research" in capsys.readouterr().err
    monkeypatch.setattr(R, "REPORT_DIR", tmp_path / "o")
    assert _read(world, args, tmp_path / "o", now="2027-01-15") == 2 and "not read" in capsys.readouterr().err
    assert _read(world, args, tmp_path / "o", sha="0" * 64) == 2 and "inputs" in capsys.readouterr().err
    monkeypatch.setattr(R, "checkout_problem", lambda: "HEAD is not on origin/main")
    assert _read(world, args, tmp_path / "o") == 2 and "origin/main" in capsys.readouterr().err
    assert not (tmp_path / "o").exists()
    with pytest.raises(SystemExit):
        R.main([*args, "--read"])                                 # never without the counted inputs' hash


def test_the_arms_epoch_and_window_are_the_cards():
    cards = (ROOT / "docs/research/prereg-amendment-2026-11-24-demo-learning-cohort.md").read_text()
    assert ", ".join(["RBR15", "Z3D", "Z1P", "Z9D", "Z10D", "S1A", "S1B", "F1A", "Z2P", "Z5P"]) in cards
    assert len(R.ARM_TF) == 10 and R.MIN_FILLS == 30 and (R.SINCE.isoformat(), R.UNTIL.isoformat()) == (
        "2026-11-24T00:00:00+00:00", "2027-01-15T00:00:00+00:00")
