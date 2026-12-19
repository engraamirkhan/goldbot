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

# config/accounts.yaml before the 2026-12-19 focus de-registration (tests/pre_focus.py): the arms these tests
# read left the live file; the record keeps their mechanisms covered until removal waves W2/W3 delete them
from tests.pre_focus import PRE_FOCUS_ACCOUNTS

ROOT = Path(__file__).resolve().parents[1]
DAY = "2026-12-04"
NOW = pd.Timestamp("2026-12-05 06:40", tz="UTC")


def _retired(arm_id: str = "S1A") -> Arm:
    """A spec-retired arm, as every cohort member is (config/exploration_arms.yaml)."""
    return Arm(id=arm_id, rule="random_bracket", timeframe="5m", role="strategy",
               params={"stop_usd": 3.0, "target_r": 1.0, "hold_bars": 12}, retired_day="2026-11-13",
               retired_rule="control-thinning amendment 2026-11-06 point 4")


def _rows(arm_id: str, r: float, *, days: int, per_day: int, hours: tuple[int, ...], rng: np.random.Generator,
          end: str = DAY, account: str = "icm-probe", sd: float = 1.0) -> list[dict[str, Any]]:
    out = []
    for d in pd.date_range(end=end, periods=days, freq="D"):
        at = d.tz_localize("UTC")
        for i in range(per_day):
            h, side = hours[i % len(hours)], 1 if (i // len(hours)) % 2 == 0 else -1
            out.append({"arm_id": arm_id, "account_id": account, "taken": False, "label_fill_r": np.nan,
                        "label_sim_r": float(rng.normal(r, sd)) if sd else r, "side": side,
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


def _const(arm_id: str, day: str, r: float, per_day: int = 4) -> list[dict[str, Any]]:
    """One session day of `arm_id` with every label exactly `r` (hours 9 and 14, both sides, per_day / 4 per cell)."""
    return _rows(arm_id, r, days=1, per_day=per_day, hours=(9, 14), rng=np.random.default_rng(0), end=day, sd=0.0)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database.open(str(tmp_path), "aux")


def _report(db: Database, obs: dict[str, pd.DataFrame], *, arm: Arm | None = None,
            controls: dict[str, str] | None = None, catalogue: dict[str, str] | None = None) -> list[T.TwinRow]:
    a = arm or _retired()
    return T.run(db, members={b: {a.id: None} for b in obs}, arms={a.id: a},
                 named=controls if controls is not None else {}, catalogue=catalogue if catalogue is not None
                 else {a.id: "S0"}, accounts={b: {a.id: {f"{b}-probe"}} for b in obs}, day=DAY, now=NOW, obs=obs)


# ---------------------------------------------------------------- the gap: a spec-retired cohort arm gets a row
def test_a_spec_retired_cohort_arm_with_a_catalogue_control_gets_a_row_the_lifecycle_never_reads(db):
    arm = _retired()
    assert not L.decided(arm)                          # the gap this report closes: the lifecycle skips it
    [row] = _report(db, {"icm": _obs(0.3, 0.0)}, arm=arm)
    assert (row.broker, row.arm_id, row.control_arm, row.control_source) == ("icm", "S1A", "S0", "catalogue")
    # 2026-12-04, a Friday, settles after the weekend: counted in n_arm, never in the figures
    assert row.n_arm == 80 and row.n_control == 160 and row.n_matched == 76 and row.n_days == 19
    assert row.n_unsettled_days == 1 and row.n_unlabelled == 0
    assert row.unmatched_share == 0.0 and row.flags == []
    assert row.excess_r is not None and abs(row.excess_r - 0.3) < 0.35
    assert row.ci_lo is not None and row.ci_hi is not None and row.ci_lo <= row.excess_r <= row.ci_hi
    assert row.day_d is not None and np.isfinite(row.day_d)


def test_a_named_control_from_the_arm_spec_wins_over_the_catalogue_pairing(db):
    obs = _obs(control="LCS1A")
    [row] = _report(db, {"icm": obs}, controls={"S1A": "LCS1A"}, catalogue={"S1A": "S0"})
    assert (row.control_arm, row.control_source) == ("LCS1A", "named") and row.n_matched == 76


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
    assert row.control_arm is None and row.excess_r is None and row.n_arm == 80 and row.n_unsettled_days == 1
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
    assert rows["icm"].flags == [] and rows["icm"].n_matched == 76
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


def test_a_row_a_newer_or_older_release_wrote_still_reads(db):
    """ADR 0010 / AGENT_STANDARDS S12: a body with a field from a newer release, and one from the release before
    the 2026-12-06 review fixes (no same-day, settle or currency fields), both read; the missing fields default."""
    import json
    row = T.TwinRow(day=DAY, broker="icm", arm_id="S1A", excess_r=0.1, n_unsettled_days=2, gbp_per_r_currency="GBP")
    newer = {**json.loads(row.model_dump_json()), "a_field_from_a_newer_release": 1}
    older = {k: v for k, v in json.loads(row.model_dump_json()).items()
             if k not in {"n_unlabelled", "n_unsettled_days", "excess_day_mean_r", "excess_same_day_r", "n_same_days",
                          "arm_mean_r", "twin_mean_r", "gbp_per_r_currency"}} | {"arm_id": "S2A"}
    with db.write() as conn:
        conn.executemany("INSERT INTO twin_report (day, broker, arm_id, recorded_ns, body) VALUES (?, ?, ?, 0, ?)",
                         [(DAY, "icm", b["arm_id"], json.dumps(b)) for b in (newer, older)])
    a, b = T.rows_of(db, DAY)
    assert a == row and b.arm_id == "S2A" and b.n_unsettled_days == 0 and b.gbp_per_r_currency is None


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
                 accounts={"icm": {"S1A": {"icm-probe"}}}, day=DAY, now=NOW, obs={"icm": _obs()})
    assert rows[0].since == "2026-11-25" and rows[0].n_arm == 40 and rows[0].n_days == 9


def test_a_control_label_before_the_cohort_since_never_enters_a_twin(db):
    """Quant F2: the cohort's `since` bounds the control's rows too; a +5 R control history before it is no twin."""
    since = "2026-12-01"
    rows = [x for d in ("2026-11-27", "2026-11-28", "2026-11-30") for x in _const("S0", d, 5.0, per_day=8)]
    rows += [x for d in ("2026-12-01", "2026-12-02", "2026-12-03") for x in _const("S0", d, 0.0, per_day=8)]
    rows += [x for d in ("2026-12-01", "2026-12-02", "2026-12-03") for x in _const("S1A", d, 0.0)]
    [row] = T.run(db, members={"icm": {"S1A": since}}, arms={"S1A": _retired()}, named={}, catalogue={"S1A": "S0"},
                  accounts={"icm": {"S1A": {"icm-probe"}}}, day=DAY, now=NOW, obs={"icm": pd.DataFrame(rows)})
    assert row.n_control == 24 and row.n_control_rows == 24
    assert row.excess_r == 0.0 and row.twin_mean_r == 0.0 and row.excess_same_day_r == 0.0


def test_a_day_where_arm_and_control_both_gain_1R_gives_a_same_day_term_of_0(db):
    """The same-day statistic compares the arm with its control on the same session day; the cumulative twin of the
    second day still carries the first day's 0 R, so excess_r reads +0.5 R on it where the same-day term reads 0."""
    rows = _const("S0", "2026-12-02", 0.0) + _const("S0", "2026-12-03", 1.0)
    rows += _const("S1A", "2026-12-02", 0.0, per_day=8) + _const("S1A", "2026-12-03", 1.0)
    [row] = T.run(db, members={"icm": {"S1A": None}}, arms={"S1A": _retired()}, named={}, catalogue={"S1A": "S0"},
                  accounts={"icm": {"S1A": {"icm-probe"}}}, day=DAY, now=NOW, obs={"icm": pd.DataFrame(rows)})
    assert row.excess_same_day_r == 0.0 and row.n_same_days == 2
    # quant F6: day terms 0 (8 candidates) and +0.5 (4): candidate-weighted 1/6, unweighted 1/4
    assert row.excess_r == pytest.approx(1 / 6, abs=1e-4) and row.excess_day_mean_r == pytest.approx(0.25, abs=1e-4)


def test_the_arm_and_twin_mean_r_are_the_matched_candidates_means_and_their_difference_is_the_excess(db):
    """Quant F4: an excess near 0 from two good sides reads differently from one between two losing sides."""
    rows = _const("S0", "2026-12-02", 0.0) + _const("S0", "2026-12-03", 1.0)
    rows += _const("S1A", "2026-12-02", 0.0, per_day=8) + _const("S1A", "2026-12-03", 1.0)
    [row] = T.run(db, members={"icm": {"S1A": None}}, arms={"S1A": _retired()}, named={}, catalogue={"S1A": "S0"},
                  accounts={"icm": {"S1A": {"icm-probe"}}}, day=DAY, now=NOW, obs={"icm": pd.DataFrame(rows)})
    assert row.arm_mean_r == pytest.approx(4 / 12, abs=1e-4) and row.twin_mean_r == pytest.approx(2 / 12, abs=1e-4)
    assert row.excess_r is not None and row.arm_mean_r is not None and row.twin_mean_r is not None
    assert row.excess_r == pytest.approx(row.arm_mean_r - row.twin_mean_r, abs=1e-3)


def test_a_day_not_yet_settled_is_counted_but_never_enters_excess_or_ci(db):
    """Quant F3: 2026-12-04 (a Friday) settles after the weekend, so at NOW its labels may still move; whatever its
    labels read, the excess, d and CI are those of the settled days."""
    def with_last_day(r: float) -> pd.DataFrame:
        obs = _obs()
        last = (obs["arm_id"] == "S1A") & (obs["session_day"] == DAY)
        obs.loc[last, "label_sim_r"] = r
        return obs
    up = _report(db, {"icm": with_last_day(50.0)})[0]
    down = _report(db, {"icm": with_last_day(-50.0)})[0]
    assert up.n_arm == down.n_arm == 80 and up.n_unsettled_days == 1
    for f in ("excess_r", "excess_day_mean_r", "excess_same_day_r", "day_d", "ci_lo", "ci_hi", "arm_mean_r"):
        assert getattr(up, f) == getattr(down, f), f
    later = T.run(db, members={"icm": {"S1A": None}}, arms={"S1A": _retired()}, named={}, catalogue={"S1A": "S0"},
                  accounts={"icm": {"S1A": {"icm-probe"}}}, day=DAY, now=NOW + pd.Timedelta(days=5),
                  obs={"icm": with_last_day(50.0)})[0]
    assert later.n_unsettled_days == 0 and later.n_days == 20 and later.excess_r is not None
    assert up.excess_r is not None and later.excess_r > up.excess_r + 1


def test_unlabelled_arm_candidates_are_counted(db):
    obs = _obs()
    obs.loc[obs.index[(obs["arm_id"] == "S1A")][:3], "label_sim_r"] = np.nan
    [row] = _report(db, {"icm": obs})
    assert row.n_unlabelled == 3 and row.n_arm == 77


def test_a_broker_whose_candidate_read_raises_gets_a_flagged_row_per_arm_and_the_others_are_still_read(
        db, monkeypatch):
    def boom(db: Any, broker: str) -> pd.DataFrame:
        raise RuntimeError(f"{broker} store unreadable")
    monkeypatch.setattr(T, "lifecycle_obs", boom)
    rows = T.run(db, members={"icm": {"S1A": None}, "vantage": {"S1A": "2026-11-20", "S2A": None}},
                 arms={"S1A": _retired(), "S2A": _retired("S2A")}, named={}, catalogue={"S1A": "S0"},
                 accounts={"icm": {"S1A": {"icm-probe"}}}, day=DAY, now=NOW, obs={"icm": _obs()})
    by = {(r.broker, r.arm_id): r for r in rows}
    assert by["icm", "S1A"].flags == [] and by["icm", "S1A"].excess_r is not None
    for arm_id in ("S1A", "S2A"):
        v = by["vantage", arm_id]
        assert v.flags == ["read raised RuntimeError"] and v.excess_r is None
    assert by["vantage", "S1A"].since == "2026-11-20"
    assert len(T.rows_of(db, DAY)) == 3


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
    assert T.gbp_per_r(db, "S1A", {"icm-probe"}, since=None, day=DAY) == (3.0, 3)


def test_gbp_per_r_never_counts_a_fill_sent_after_the_report_days_end(db):
    """A re-run of an old day reads the same money: a fill sent after the day (here the next one) never enters."""
    from goldbot.engine.exploration import LEDGER, ExplorationRecord

    def rec(i: int, at: pd.Timestamp, stop_loss: float) -> ExplorationRecord:
        return ExplorationRecord(client_order_id=f"c{i}", account_id="icm-probe", arm_id="S1A", family="S", tf="5m",
                                 side=1, lots=0.01, signal_utc=at, sent_utc=at, atr_usd=3.0, stop_usd=3.0,
                                 target_usd=3.0, hold_s=3600, fill_price=2650.0, stop_loss=stop_loss,
                                 exit_utc=at + pd.Timedelta(minutes=30), pnl=-1.0)
    day = pd.Timestamp("2026-12-01 09:00", tz="UTC")
    with db.write() as conn:
        for i, sl in enumerate([2.0, 3.0, 4.0]):
            LEDGER.upsert(conn, rec(i, day, sl))
        LEDGER.upsert(conn, rec(9, pd.Timestamp("2026-12-04 22:00", tz="UTC"), 100.0))   # 12-05's first instant
    assert T.gbp_per_r(db, "S1A", {"icm-probe"}, since=None, day=DAY) == (3.0, 3)
    assert T.gbp_per_r(db, "S1A", {"icm-probe"}, since=None, day="2026-12-05") == (3.5, 4)


def test_gbp_per_r_names_the_account_currency_of_the_brokers_cohort_accounts(db):
    rows = T.run(db, members={"icm": {"S1A": None}, "vantage": {"S1A": None}}, arms={"S1A": _retired()}, named={},
                 catalogue={"S1A": "S0"}, accounts={"icm": {"S1A": {"icm-probe"}}, "vantage": {"S1A": {"vantage-probe"}}}, day=DAY,
                 now=NOW, obs={"icm": _obs(), "vantage": _obs(seed=4)}, currency={"icm": "GBP"})
    by = {r.broker: r for r in rows}
    assert by["icm"].gbp_per_r_currency == "GBP" and by["vantage"].gbp_per_r_currency is None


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
    accounts = list(load_accounts(PRE_FOCUS_ACCOUNTS, logins=False).values())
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
    # the running learning arms (GD1D, GD1P) join too: tested below
    assert cohorts and {b: set(m) - {"GD1D", "GD1P", "BXL15", "BXL1H", "BXL4H"}
                        for b, m in seen["members"].items()} == cohorts
    assert seen["day"] == "2026-12-04"
    declared = {b: {a.currency for a in accounts if any(a.account_id in on for on in seen["accounts"][b].values())}
                for b in cohorts}
    assert seen["currency"] == {b: next(iter(c)) if len(c) == 1 else None for b, c in declared.items()}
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


# ---------------------------------------------------------------- replay-only controls (lane 1, 2026-12-11 amendment)
def _replay_control(arm_id: str = "S0") -> Arm:
    return Arm(id=arm_id, rule="random_bracket", timeframe="5m", role="control", control_mode="replay_only",
               params={"stop_usd": 3.0, "target_r": 1.0, "hold_bars": 12})


def test_a_replay_only_control_flags_control_replay_and_the_label_delta_decides_not_the_fills(db):
    """prereg-amendment-2026-12-11-vantage-replay-controls.md quant conditions 2/4: the decisive delta is arm r2 label
    vs control r2 label; the fill-based delta is reported alongside and never changes the decisive figures."""
    obs = _obs(0.3, 0.0)
    plain = T.run(db, members={"vantage": {"S1A": None}}, arms={"S1A": _retired()}, named={},
                  catalogue={"S1A": "S0"}, accounts={"vantage": {"S1A": {"vantage-demo"}}}, day=DAY, now=NOW,
                  obs={"vantage": obs})[0]
    assert not plain.control_replay and "control=replay" not in " ".join(plain.flags)
    filled = obs.copy()
    arm_rows = (filled["arm_id"] == "S1A").to_numpy()
    filled.loc[arm_rows, "taken"] = True
    filled.loc[arm_rows, "label_fill_r"] = filled.loc[arm_rows, "label_sim_r"] - 0.5      # fills 0.5 R under labels
    [row] = T.run(db, members={"vantage": {"S1A": None}}, arms={"S1A": _retired(), "S0": _replay_control()},
                  named={}, catalogue={"S1A": "S0"}, accounts={"vantage": {"S1A": {"vantage-demo"}}}, day=DAY, now=NOW,
                  obs={"vantage": filled})
    assert row.control_replay and any(f.startswith("control=replay") for f in row.flags)
    assert (row.excess_r, row.ci_lo, row.ci_hi) == (plain.excess_r, plain.ci_lo, plain.ci_hi)    # labels decide
    assert row.n_fill == row.n_matched and row.excess_r is not None and row.fill_excess_r is not None
    assert row.fill_excess_r == pytest.approx(row.excess_r - 0.5, abs=1e-3)                    # reported only


def test_control_rows_are_keyed_by_account_and_an_event_on_two_brokers_counts_once(db):
    """Quant condition 5: the row names the accounts its control rows came from; one event (arm, decision, side)
    recorded under two brokers' accounts counts once."""
    obs = _obs().assign(broker="icm")
    twin = obs[obs["arm_id"] == "S0"].assign(account_id="vantage-demo", broker="vantage")
    [row] = _report(db, {"icm": pd.concat([obs, twin], ignore_index=True)})
    assert row.n_control == 160 and row.control_accounts == ["icm-probe", "vantage-demo"]


# ---------------------------------------------------------------- GD-1: the only sending arm (scorecard 2026-12-15)
GD1_PREREG = "docs/research/prereg-amendment-2026-11-20-gd1-asia-learning.md"


def _gd1(arm_id: str = "GD1D", control: str = "GD1CD") -> Arm:
    """GD1D/GD1P as config/exploration_arms.yaml registers them: a running learning arm, 1h, 00:00 UTC long."""
    return Arm(id=arm_id, rule="clock_hold", timeframe="1h", role="learning",
               params={"entry_utc": "00:00", "weekdays": [0, 1, 2, 3, 4], "side": 1, "stop_usd": 48.0,
                       "target_r": 50.0, "hold_bars": 7},
               learning={"prereg": GD1_PREREG, "k_id": "1fc498509f07", "control": control, "loss_cap_gbp": 800.0,
                         "until": "2027-01-04", "since": "2026-11-22"})


def _gd1_control(arm_id: str = "GD1CD", arm: str = "GD1D") -> Arm:
    return Arm(id=arm_id, rule="clock_hold_control", timeframe="1h", role="control", control_mode="replay_only",
               params={"entry_hours_utc": [7, 8, 9, 10, 11, 12, 13], "weekdays": [0, 1, 2, 3, 4], "side": 1,
                       "stop_usd": 48.0, "target_r": 50.0, "hold_bars": 7, "control": f"learning:{arm}"})


def _gd1_obs(arm_r: float = 0.3, ctrl_r: float = 0.0, *, days: int = 12, ctrl_days: int | None = None,
             arm: str = "GD1D", control: str = "GD1CD", account: str = "icm-demo") -> pd.DataFrame:
    """One long candidate a day per arm (12 days: 2026-11-23..12-04, inside GD-1's learning `since`): the arm at 00
    UTC, its control at one hour of 07-13 UTC (never the arm's)."""
    rng = np.random.default_rng(11)
    rows = _rows(arm, arm_r, days=days, per_day=1, hours=(0,), rng=rng, account=account)
    rows += _rows(control, ctrl_r, days=ctrl_days or days, per_day=1, hours=(9,), rng=rng, account=account)
    return pd.DataFrame(rows)


def _gd1_report(db: Database, obs: pd.DataFrame, *, named: dict[str, str] | None = None) -> T.TwinRow:
    [row] = T.run(db, members={"icm": {"GD1D": "2026-11-22"}}, arms={"GD1D": _gd1(), "GD1CD": _gd1_control()},
                  named=named if named is not None else {"GD1D": "GD1CD"}, catalogue={},
                  accounts={"icm": {"GD1D": {"icm-demo"}}}, day=DAY, now=NOW, obs={"icm": obs})
    return row


def test_gd1_reads_its_excess_over_its_western_window_control_by_side_not_by_utc_hour(db):
    """prereg-amendment-2026-11-20-gd1-asia-learning.md section 4: "Arm minus control is the Asia window's excess over
    the same 7 hours of the western day"; the (UTC hour, side) cell never meets (00 vs 07-13), so GD-1's twin is the
    control's r2 labels on the same side, point in time, the table's own day-clustered CI."""
    row = _gd1_report(db, _gd1_obs(0.3, 0.0))
    assert (row.arm_id, row.control_arm, row.control_source) == ("GD1D", "GD1CD", "named")
    assert row.unmatched_share == 0.0 and row.n_matched == 11 and row.n_days == 11
    assert row.excess_r is not None and abs(row.excess_r - 0.3) < 0.6
    assert row.ci_lo is not None and row.ci_hi is not None and row.ci_lo <= row.excess_r <= row.ci_hi
    assert row.excess_same_day_r is not None and row.n_same_days == 11
    assert not any(f.startswith("unmatched") for f in row.flags), row.flags


def test_the_gd1_row_is_labelled_report_only_and_names_its_prereg_and_the_kill_rule_that_decides(db):
    row = _gd1_report(db, _gd1_obs())
    assert row.evidence is False and row.window_twin
    [flag] = [f for f in row.flags if f.startswith("window twin")]
    assert "prereg-amendment-2026-11-20-gd1-asia-learning.md" in flag and "decides nothing" in flag
    assert "section 5" in flag                         # the arm's own kill rule decides, never this row
    assert "net of the modelled costs" in flag and "never broker fills" in flag    # cost basis stated (r2 sim_r)
    # quant RF1-RF2 (2026-12-15): the statistic and what the excess is (and is not) are on the row
    assert "same-day pair: arm day minus the control's same session day" in flag
    assert "not a random twin" in flag and "never pooled" in flag and "arm_mean_r" in flag


def test_gd1_never_reports_a_fill_delta_because_its_prereg_never_compares_fills_with_the_control(db):
    """Prereg section 6: "It never compares the arm's fills with the control: the fills are the HAR-selected days"."""
    obs = _gd1_obs()
    arm_rows = (obs["arm_id"] == "GD1D").to_numpy()
    obs.loc[arm_rows, "taken"] = True
    obs.loc[arm_rows, "label_fill_r"] = obs.loc[arm_rows, "label_sim_r"] - 0.5
    row = _gd1_report(db, obs)
    assert row.control_replay and row.fill_excess_r is None and row.n_fill == 0
    assert any("fill delta not reported" in f for f in row.flags), row.flags


def test_gd1_days_before_its_control_has_any_label_are_unmatched_and_flagged_as_such(db):
    """GD1CD recorded its first replay control on 2026-12-15 (scorecard): an arm day before the control's first label
    has no point-in-time twin; the flag says so rather than blaming the hour cells."""
    row = _gd1_report(db, _gd1_obs(ctrl_days=4))
    assert row.unmatched_share == pytest.approx(8 / 12) and row.n_matched == 3
    [flag] = [f for f in row.flags if f.startswith("unmatched")]
    assert "no control label on the candidate's session day" in flag and "hour" not in flag


def test_a_learning_arm_with_another_prereg_keeps_the_hour_and_side_cell(db):
    """Only GD-1's prereg defines a window twin; every other arm keeps the lifecycle's (UTC hour, side) matching."""
    other = _gd1().model_copy(update={"learning": {**(_gd1().learning or {}),
                                                   "prereg": "docs/research/learning-2026-11-02.md"}})
    [row] = T.run(db, members={"icm": {"GD1D": None}}, arms={"GD1D": other}, named={"GD1D": "GD1CD"}, catalogue={},
                  accounts={"icm": {"GD1D": {"icm-demo"}}}, day=DAY, now=NOW, obs={"icm": _gd1_obs()})
    assert not row.window_twin and row.unmatched_share == 1.0 and row.excess_r is None


def test_the_spec_rows_of_gd1d_and_gd1p_read_as_window_twins_against_their_own_named_controls():
    from goldbot.engine import exploration as X
    from goldbot.ops.jobs import named_controls
    from goldbot.research.arms import load_arms
    arms = {a.id: a for a in load_arms(X.SPEC_PATH, check_hash=False)}
    named = named_controls()
    for arm_id, control in (("GD1D", "GD1CD"), ("GD1P", "GD1CP")):
        assert T.control_for(arms[arm_id], named, {}) == (control, "named")
        assert T.window_twin(arms[arm_id]) and arms[control].control_mode == "replay_only"


def _spec_before_focus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The job reads the spec as it stood before the focus ruling retired GD-1 on 2026-12-15 (the job left the
    scheduler that day; docs/research/ruling-2026-12-15-focus.md): only the two unhashed retirement keys go."""
    import yaml

    from goldbot.engine import exploration as X
    rows = [{k: v for k, v in r.items() if r.get("retired_day") != "2026-12-15" or k not in ("retired_day",
                                                                                            "retired_rule")}
            for r in yaml.safe_load(X.SPEC_PATH.read_text())["arms"]]
    path = tmp_path / "exploration_arms.yaml"
    path.write_text(yaml.safe_dump({"arms": rows}))
    monkeypatch.setattr(X, "SPEC_PATH", path)


def test_the_job_adds_every_running_learning_arm_registered_on_a_demo_probe_account_with_or_without_a_cohort(
        tmp_path, monkeypatch):
    """Scorecard 2026-12-15: GD-1 is the only arm that can send, and twin_report had no row for it (members were the
    cohorts' arms only; icm-demo has no cohort, GD1P is not in icm-probe's). Each GD-1 arm is now a member of its
    broker from its learning `since`, and its account's fills feed gbp_per_r; the cohort members are unchanged."""
    _spec_before_focus(tmp_path, monkeypatch)
    from goldbot.config import load_settings
    from goldbot.data.store import Store
    from goldbot.ops import jobs
    from goldbot.ops.accounts import load_accounts
    seen: dict[str, Any] = {}

    def run(db: Any, **kw: Any) -> list[T.TwinRow]:
        seen.update(kw)
        return []
    monkeypatch.setattr(T, "run", run)
    accounts = list(load_accounts(PRE_FOCUS_ACCOUNTS, logins=False).values())
    ctx = type("Ctx", (), {"settings": load_settings(), "state_dir": tmp_path, "store": Store(tmp_path / "data"),
                           "accounts": accounts})()
    jobs.twin_report(ctx, NOW)
    assert seen["members"]["icm"]["GD1D"] == "2026-11-22" and seen["members"]["icm"]["GD1P"] == "2026-11-22"
    assert seen["accounts"]["icm"]["GD1D"] == {"icm-demo"} and seen["accounts"]["icm"]["GD1P"] == {"icm-probe"}
    learning = {k for m in seen["members"].values() for k in m
                if (a := seen["arms"].get(k)) is not None and a.role == "learning" and not a.retired}
    # box-learn-v1 A4: the BXL take-all arms on icm-probe join from their learning `since`, their twins never
    assert seen["members"]["icm"]["BXL15"] == "2026-12-19" and seen["accounts"]["icm"]["BXL1H"] == {"icm-probe"}
    assert not {"BXLC15", "BXLC1H", "BXLC4H"} & set(seen["members"]["icm"])
    assert learning == {"GD1D", "GD1P", "BXL15", "BXL1H", "BXL4H"}   # retired learning arms enter only via a cohort
    assert "GD1CD" not in seen["members"]["icm"] and "GD1CP" not in seen["members"]["icm"]


def _gd1_days(arm: list[float], ctrl: list[float], *, end: str = "2026-12-04") -> pd.DataFrame:
    """One long candidate a day each, the arm at 00:05 UTC and its control at 09:05 UTC, labels given per day (the
    last day is not settled at NOW, so it is in no figure)."""
    rows = []
    for d, ra, rc in zip(pd.date_range(end=end, periods=len(arm), freq="D"), arm, ctrl, strict=True):
        at = d.tz_localize("UTC")
        for arm_id, h, r in (("GD1D", 0, ra), ("GD1CD", 9, rc)):
            rows.append({"arm_id": arm_id, "account_id": "icm-demo", "taken": False, "label_fill_r": np.nan,
                         "label_sim_r": r, "side": 1, "decision_utc": at + pd.Timedelta(hours=h, minutes=5),
                         "session_day": f"{d:%Y-%m-%d}"})
    return pd.DataFrame(rows)


def _gd1_since(since: str) -> Arm:
    return _gd1().model_copy(update={"learning": {**(_gd1().learning or {}), "since": since}})


def test_gd1_headline_is_the_same_day_paired_difference(db):
    """Quant RF1 (2026-12-15): a window twin's day term is the arm's day minus the control's SAME session day, never
    a cumulative control mean. Control +1.0 R on the first 3 days then 0.0, arm 0.0 throughout, 12 settled paired
    days: the paired excess is -3/12 = -0.25 R (a cumulative twin would decay the early +1.0 over every later day)."""
    obs = _gd1_days([0.0] * 13, [1.0] * 3 + [0.0] * 10)
    row = _gd1_report(db, obs)
    assert row.n_days == 12 and row.n_matched == 12 and row.unmatched_share == 0.0
    assert row.excess_r == pytest.approx(-0.25) and row.excess_day_mean_r == pytest.approx(-0.25)
    assert row.arm_mean_r == pytest.approx(0.0) and row.twin_mean_r == pytest.approx(0.25)
    assert row.excess_same_day_r == pytest.approx(-0.25) and row.n_same_days == 12


def test_gd1_ci_carries_the_control_variance(db):
    """Quant RF1: arm constant 0, control iid N(0, 0.4) over 30 days (seeded). The same-day pair puts the control's
    day-to-day variance in every term, so the day bootstrap's 95 % interval is wide (about 2 x 1.96 x 0.4 / sqrt(29));
    a cumulative twin held fixed would shrink it to the running mean's drift."""
    ctrl = list(np.random.default_rng(20261215).normal(0.0, 0.4, 31))
    [row] = T.run(db, members={"icm": {"GD1D": "2026-11-01"}}, arms={"GD1D": _gd1_since("2026-11-01"),
                                                                     "GD1CD": _gd1_control()},
                  named={"GD1D": "GD1CD"}, catalogue={}, accounts={"icm": {"GD1D": {"icm-demo"}}}, day=DAY, now=NOW,
                  obs={"icm": _gd1_days([0.0] * 31, ctrl)})
    assert row.n_days == 30
    assert row.ci_lo is not None and row.ci_hi is not None and row.ci_hi - row.ci_lo > 0.15


def test_gbp_per_r_counts_only_the_fills_of_accounts_whose_cohort_or_learning_set_names_the_arm(db):
    """Quant RF3 (2026-12-15): the arm's 1 R in money comes from the accounts that run it for this read (their cohort
    or learning set names it), never every account of the broker: a fill of the same arm id on icm-demo is not
    icm-probe's cohort arm's money."""
    from goldbot.engine.exploration import LEDGER, ExplorationRecord
    at = pd.Timestamp("2026-12-01 09:00", tz="UTC")

    def rec(i: int, account: str, stop_loss: float) -> ExplorationRecord:
        return ExplorationRecord(client_order_id=f"c{i}", account_id=account, arm_id="S1A", family="S", tf="5m",
                                 side=1, lots=0.01, signal_utc=at, sent_utc=at, atr_usd=3.0, stop_usd=3.0,
                                 target_usd=3.0, hold_s=3600, fill_price=2650.0, stop_loss=stop_loss,
                                 exit_utc=at + pd.Timedelta(minutes=30), pnl=-1.0)
    with db.write() as conn:
        for i, (acc, sl) in enumerate([("icm-probe", 2.0), ("icm-probe", 4.0), ("icm-demo", 40.0), ("icm-demo", 60.0),
                                       ("icm-demo", 80.0)]):
            LEDGER.upsert(conn, rec(i, acc, sl))
    [row] = T.run(db, members={"icm": {"S1A": None}}, arms={"S1A": _retired()}, named={}, catalogue={"S1A": "S0"},
                  accounts={"icm": {"S1A": {"icm-probe"}, "GD1D": {"icm-demo"}}}, day=DAY, now=NOW,
                  obs={"icm": _obs()})
    assert (row.gbp_per_r, row.n_gbp_per_r) == (3.0, 2)


def test_the_job_names_per_broker_and_arm_only_the_accounts_whose_cohort_or_learning_set_names_the_arm(
        tmp_path, monkeypatch):
    """Quant RF3, the job side: icm-probe's cohort arms read money from icm-probe only, GD1D from icm-demo only."""
    _spec_before_focus(tmp_path, monkeypatch)
    from goldbot.config import load_settings
    from goldbot.data.store import Store
    from goldbot.ops import jobs
    from goldbot.ops.accounts import load_accounts
    seen: dict[str, Any] = {}

    def run(db: Any, **kw: Any) -> list[T.TwinRow]:
        seen.update(kw)
        return []
    monkeypatch.setattr(T, "run", run)
    accounts = list(load_accounts(PRE_FOCUS_ACCOUNTS, logins=False).values())
    ctx = type("Ctx", (), {"settings": load_settings(), "state_dir": tmp_path, "store": Store(tmp_path / "data"),
                           "accounts": accounts})()
    jobs.twin_report(ctx, NOW)
    by_id = {a.account_id: a for a in accounts}
    probe = by_id["icm-probe"].exploration.cohort
    assert probe is not None
    for arm_id in probe.arms:
        named = {a.account_id for a in accounts if a.broker == "icm" and a.mode == "demo" and a.probe_only
                 and a.exploration.enabled and a.exploration.cohort is not None and arm_id in a.exploration.cohort.arms}
        assert seen["accounts"]["icm"][arm_id] >= named and "icm-demo" not in seen["accounts"]["icm"][arm_id]
    assert seen["accounts"]["icm"]["GD1D"] == {"icm-demo"}
