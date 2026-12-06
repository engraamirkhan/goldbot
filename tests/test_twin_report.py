"""The nightly arm-vs-random-twin report (goldbot/research/twin_report.py): REPORT ONLY, K 0. Every arm that trades
today trades through the ADR 0095 demo learning cohort, and every one of them is spec-retired, so `arm_lifecycle.decided`
never reads it and arm_lifecycle_terms has had no row since 2026-11-19. This report measures each cohort arm against its
named or catalogue random control by the lifecycle's own matching (UTC hour, side cell, point in time, one row per
event) and never decides, retires or freezes anything. Synthetic labels only; nothing here is market data."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from goldbot.db import Database
from goldbot.research import arm_lifecycle as L
from goldbot.research import twin_report as T
from goldbot.research.arms import Arm

ROOT = Path(__file__).resolve().parents[1]
DAY = "2026-12-04"
NOW = pd.Timestamp("2026-12-05 06:40", tz="UTC")


def _retired(arm_id: str = "S1A") -> Arm:
    """A spec-retired arm, as every cohort member is (config/exploration_arms.yaml)."""
    return Arm(id=arm_id, rule="random_bracket", timeframe="5m", role="strategy",
               params={"stop_usd": 3.0, "target_r": 1.0, "hold_bars": 12}, retired_day="2026-11-13",
               retired_rule="control-thinning amendment 2026-11-06 point 4")


def _rows(arm_id: str, r: float, *, days: int, per_day: int, hours: tuple[int, ...], rng: np.random.Generator,
          end: str = DAY, account: str = "icm-probe") -> list[dict[str, Any]]:
    out = []
    for d in pd.date_range(end=end, periods=days, freq="D"):
        at = d.tz_localize("UTC")
        for i in range(per_day):
            h, side = hours[i % len(hours)], 1 if (i // len(hours)) % 2 == 0 else -1
            out.append({"arm_id": arm_id, "account_id": account, "taken": False, "label_fill_r": np.nan,
                        "label_sim_r": float(rng.normal(r, 1.0)), "side": side,
                        "decision_utc": at + pd.Timedelta(hours=h, minutes=5 + i), "session_day": f"{d:%Y-%m-%d}"})
    return out


def _obs(arm_r: float = 0.3, ctrl_r: float = 0.0, *, days: int = 20, per_day: int = 4, arm: str = "S1A",
         control: str | None = "S0", arm_hours: tuple[int, ...] = (9, 14),
         ctrl_hours: tuple[int, ...] = (9, 14), seed: int = 3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = _rows(arm, arm_r, days=days, per_day=per_day, hours=arm_hours, rng=rng)
    if control is not None:
        rows += _rows(control, ctrl_r, days=days, per_day=2 * per_day, hours=ctrl_hours, rng=rng)
    return pd.DataFrame(rows)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database.open(str(tmp_path), "aux")


def _report(db: Database, obs: dict[str, pd.DataFrame], *, arm: Arm | None = None,
            controls: dict[str, str] | None = None, catalogue: dict[str, str] | None = None) -> list[T.TwinRow]:
    a = arm or _retired()
    return T.run(db, members={b: {a.id: None} for b in obs}, arms={a.id: a},
                 named=controls if controls is not None else {}, catalogue=catalogue if catalogue is not None
                 else {a.id: "S0"}, accounts={b: {f"{b}-probe"} for b in obs}, day=DAY, now=NOW, obs=obs)


# ---------------------------------------------------------------- the gap: a spec-retired cohort arm gets a row
def test_a_spec_retired_cohort_arm_with_a_catalogue_control_gets_a_row_the_lifecycle_never_reads(db):
    arm = _retired()
    assert not L.decided(arm)                          # the gap this report closes: the lifecycle skips it
    [row] = _report(db, {"icm": _obs(0.3, 0.0)}, arm=arm)
    assert (row.broker, row.arm_id, row.control_arm, row.control_source) == ("icm", "S1A", "S0", "catalogue")
    assert row.n_arm == 80 and row.n_control == 160 and row.n_matched == 80 and row.n_days == 20
    assert row.unmatched_share == 0.0 and row.flags == []
    assert row.excess_r is not None and abs(row.excess_r - 0.3) < 0.35
    assert row.ci_lo is not None and row.ci_hi is not None and row.ci_lo <= row.excess_r <= row.ci_hi
    assert row.day_d is not None and np.isfinite(row.day_d)


def test_a_named_control_from_the_arm_spec_wins_over_the_catalogue_pairing(db):
    obs = _obs(control="LCS1A")
    [row] = _report(db, {"icm": obs}, controls={"S1A": "LCS1A"}, catalogue={"S1A": "S0"})
    assert (row.control_arm, row.control_source) == ("LCS1A", "named") and row.n_matched == 80


def test_a_learning_arm_without_a_named_or_catalogue_control_reads_its_learning_control(db):
    arm = Arm(id="Z1P", rule="random_bracket", timeframe="1m", role="learning",
              params={"stop_usd": 3.0, "target_r": 1.5, "hold_bars": 15}, retired_day="2026-11-13",
              retired_rule="H-90 amendment",
              learning={"prereg": "docs/research/learning-2026-11-02.md", "k_id": "e9181273c716", "control": "LCZ1P",
                        "loss_cap_gbp": 130.0, "until": "2026-12-17", "since": "2026-11-02"})
    [row] = _report(db, {"icm": _obs(arm="Z1P", control="LCZ1P")}, arm=arm, catalogue={})
    assert (row.control_arm, row.control_source) == ("LCZ1P", "learning") and row.n_matched > 0


def test_an_arm_with_no_control_anywhere_is_a_row_with_a_flag_not_a_silent_gap(db):
    [row] = _report(db, {"icm": _obs(control=None)}, catalogue={})
    assert row.control_arm is None and row.excess_r is None and row.n_arm == 80
    assert any("no control" in f for f in row.flags)


# ---------------------------------------------------------------- flags
def test_an_hour_mismatched_control_gives_unmatched_share_one_and_a_flag(db):
    """GD1-like: the arm decides at 00 UTC only, its control 07-13 UTC only; no (hour, side) cell is shared."""
    obs = _obs(arm_hours=(0,), ctrl_hours=(7, 8, 9, 10, 11, 12, 13))
    [row] = _report(db, {"icm": obs})
    assert row.unmatched_share == 1.0 and row.n_matched == 0 and row.excess_r is None and row.ci_lo is None
    assert any("unmatched 100%" in f and "hour" in f for f in row.flags), row.flags


def test_a_broker_with_no_control_rows_is_flagged_control_not_recorded_on_broker(db):
    obs = {"icm": _obs(), "vantage": _obs(control=None, seed=4)}
    rows = {r.broker: r for r in _report(db, obs)}
    assert rows["icm"].flags == [] and rows["icm"].n_matched == 80
    v = rows["vantage"]
    assert v.n_control == 0 and v.excess_r is None and "control not recorded on broker" in v.flags


def test_a_control_on_two_accounts_of_a_broker_counts_each_event_once(db):
    obs = _obs()
    twin = obs[obs["arm_id"] == "S0"].assign(account_id="icm-probe2")
    [row] = _report(db, {"icm": pd.concat([obs, twin], ignore_index=True)})
    assert row.n_control == 160


# ---------------------------------------------------------------- report only
def test_the_report_never_writes_lifecycle_terms_reads_or_arm_status_and_keeps_its_own_rows(db):
    _report(db, {"icm": _obs(-0.8)})                   # an arm far worse than its twin: still nothing decided
    with db.connection() as conn:
        for table in ("arm_lifecycle_terms", "arm_lifecycle_reads", "exploration_arm_status"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
    [row] = T.rows_of(db, DAY)
    assert row.arm_id == "S1A" and row.excess_r is not None and row.excess_r < 0


def test_a_rerun_of_the_day_replaces_its_rows(db):
    _report(db, {"icm": _obs()})
    _report(db, {"icm": _obs(seed=9)})
    assert len(T.rows_of(db, DAY)) == 1


def test_every_row_is_not_evidence_and_a_row_claiming_evidence_is_refused(db):
    rows = _report(db, {"icm": _obs(), "vantage": _obs(control=None)})
    assert rows and all(r.evidence is False for r in rows)
    assert all('"evidence":false' in r.model_dump_json() for r in T.rows_of(db, DAY))
    with pytest.raises(ValidationError):
        T.TwinRow(day=DAY, broker="icm", arm_id="S1A", evidence=True)  # type: ignore[arg-type]


def test_the_day_clustered_bootstrap_is_seeded_so_a_rerun_gives_the_same_interval(db):
    a = _report(db, {"icm": _obs()})[0]
    b = _report(db, {"icm": _obs()})[0]
    assert (a.ci_lo, a.ci_hi) == (b.ci_lo, b.ci_hi)


def test_the_bootstrap_resamples_whole_days_and_needs_two_of_them():
    terms = pd.DataFrame({"day": ["d1", "d2", "d3"], "term": [1.0, 1.0, 1.0], "n": [2, 3, 5]})
    assert T.day_bootstrap(terms) == (1.0, 1.0)        # every resample of identical days is the same mean
    assert T.day_bootstrap(terms.iloc[:1]) == (None, None)


def test_the_cohort_window_leaves_the_arms_candidates_before_its_start_out(db):
    a = _retired()
    rows = T.run(db, members={"icm": {"S1A": "2026-11-25"}}, arms={"S1A": a}, named={}, catalogue={"S1A": "S0"},
                 accounts={"icm": {"icm-probe"}}, day=DAY, now=NOW, obs={"icm": _obs()})
    assert rows[0].since == "2026-11-25" and rows[0].n_arm == 40 and rows[0].n_days == 10


# ---------------------------------------------------------------- GBP per R from the host ledger
def test_gbp_per_r_is_the_median_loss_at_the_stop_of_the_arms_filled_closed_trades_on_the_brokers_accounts(db):
    from goldbot.engine.exploration import LEDGER, ExplorationRecord
    at = pd.Timestamp("2026-12-01 09:00", tz="UTC")

    def rec(i: int, account: str, stop_loss: float, filled: bool = True) -> ExplorationRecord:
        return ExplorationRecord(client_order_id=f"c{i}", account_id=account, arm_id="S1A", family="S", tf="5m",
                                 side=1, lots=0.01, signal_utc=at, sent_utc=at, atr_usd=3.0, stop_usd=3.0,
                                 target_usd=3.0, hold_s=3600, fill_price=2650.0 if filled else None,
                                 stop_loss=stop_loss, exit_utc=at + pd.Timedelta(minutes=30), pnl=-1.0)
    with db.write() as conn:
        for i, (acc, sl, filled) in enumerate([("icm-probe", 2.0, True), ("icm-probe", 3.0, True),
                                               ("icm-probe", 4.0, True), ("icm-probe", 99.0, False),
                                               ("vantage-probe", 50.0, True)]):
            LEDGER.upsert(conn, rec(i, acc, sl, filled))
    assert T.gbp_per_r(db, "S1A", {"icm-probe"}, since=None) == (3.0, 3)


# ---------------------------------------------------------------- the nightly job
def test_the_job_reads_every_cohort_arm_per_broker_with_its_control_and_counts_recent_lifecycle_writes(
        tmp_path, monkeypatch):
    from goldbot.config import load_settings
    from goldbot.data.store import Store
    from goldbot.ops import jobs
    from goldbot.ops.accounts import load_accounts
    seen: dict[str, Any] = {}

    def run(db: Any, **kw: Any) -> list[T.TwinRow]:
        seen.update(kw)
        return [T.TwinRow(day=kw["day"], broker="icm", arm_id="S1A", flags=["control not recorded on broker"])]
    monkeypatch.setattr(T, "run", run)
    accounts = list(load_accounts(ROOT / "config" / "accounts.yaml", logins=False).values())
    ctx = type("Ctx", (), {"settings": load_settings(), "state_dir": tmp_path, "store": Store(tmp_path / "data"),
                           "accounts": accounts})()
    aux = Database.open(str(tmp_path), "aux")
    with aux.write() as conn:
        conn.execute("INSERT INTO arm_lifecycle_terms (broker, arm_id, day, term, n, n_unlabelled, void, recorded_ns) "
                     "VALUES ('icm', 'GD1P', '2026-11-18', 0.1, 3, 0, 0, ?)",
                     (int(pd.Timestamp("2026-11-19", tz="UTC").value),))
    out = jobs.twin_report(ctx, NOW)
    cohorts = {a.broker: set(a.exploration.cohort.arms) for a in accounts
               if a.exploration.cohort is not None and a.mode == "demo" and a.probe_only and a.exploration.enabled}
    assert cohorts and {b: set(m) for b, m in seen["members"].items()} == cohorts
    assert seen["day"] == "2026-12-04"
    assert seen["catalogue"]["S1A"] == "S0" and seen["catalogue"]["RBR15"] == "RBRC15"
    assert seen["named"]["Z1P"] == "LCZ1P"
    assert out["rows"] == 1 and out["flagged"] == 1 and out["evidence"] is False
    assert out["lifecycle_terms_7d"] == 0 and out["lifecycle_reads_7d"] == 0     # the 11-19 term is older than 7 days


def test_the_job_is_switched_off_by_its_setting(tmp_path):
    from goldbot.ops import jobs
    s = __import__("goldbot.config", fromlist=["load_settings"]).load_settings()
    off = s.model_copy(update={"research": s.research.model_copy(
        update={"twin_report": s.research.twin_report.model_copy(update={"enabled": False})})})
    ctx = type("Ctx", (), {"settings": off, "state_dir": tmp_path, "accounts": []})()
    assert jobs.twin_report(ctx, NOW) == {"skipped": "research.twin_report.enabled is false"}
