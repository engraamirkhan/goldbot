"""rl-v1 daily update (H-112, R201 slice B1; goldbot/research/rl_update.py).

Card rules (prereg-2026-11-30-rl-v1.md): "Daily update. 21:15 UTC on every candidate of that broker resolved by 21:00
UTC" (section 3); "The trainer reads only replay targets; `policy_rewards.reward` never enters a posterior" (section
2); "Perturbing any label not resolved by the 21:00 UTC cutoff leaves that day's posterior unchanged (bit for bit)"
(section 5); "The daily update builds and publishes no posterior for an account that fails the same predicate" (7a
R1); "Pre-serve check ... p_TS take share on the last 4 weeks of candidates <= 0.30", else the parent stays (section
7); "Every account shadow-scores every variant" (section 4)."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.db import connection
from goldbot.db.connection import Database
from goldbot.research import rl_posterior as P
from goldbot.research import rl_update as U
from goldbot.research.exploration_data import record_candidate
from goldbot.research.history_rows import WindowBreach
from goldbot.research.rl_log import event_key

BROKER = "icm"
NOW = pd.Timestamp("2026-12-01 21:15", tz="UTC")
CUTOFF = pd.Timestamp("2026-12-01 21:00", tz="UTC")
DAY0 = pd.Timestamp("2026-11-10", tz="UTC")
ARMS = U.ARMS[BROKER]


def _acct(aid: str, *, variant: str | None, mode: str = "demo", probe_only: bool = True, enabled: bool = True,
          broker: str = BROKER) -> Any:
    return SimpleNamespace(account_id=aid, broker=broker, mode=mode, probe_only=probe_only, enabled=enabled,
                           rl_policy=None if variant is None else SimpleNamespace(variant=variant))


ACCOUNTS = [_acct("icm-demo", variant="B"), _acct("icm-probe", variant="A")]


class Inputs:
    """The dp-v1 side the update reads: per-candidate contexts, the history prior rows, the parity-kept slopes."""

    def __init__(self, contexts: dict[str, U.Context] | None = None, history: Sequence[U.HistoryRow] | None = None,
                 slopes: tuple[str, ...] | None = ("pc1", "side_pc1"), parity: bool = True) -> None:
        self.ctx = contexts or {}
        self.hist = list(history if history is not None else _history())
        self._slopes, self._parity = slopes, parity

    def contexts(self, db: Database, broker: str, candidate_ids: Sequence[str]) -> dict[str, U.Context]:
        return {c: self.ctx[c] for c in candidate_ids if c in self.ctx}

    def history(self, broker: str) -> Sequence[U.HistoryRow]:
        return self.hist

    def slopes(self, broker: str) -> tuple[str, ...] | None:
        return self._slopes

    def parity_ok(self, broker: str) -> bool:
        return self._parity

    def gap(self, broker: str, arm: str, as_of: pd.Timestamp) -> float:
        return 0.0


def _history(n: int = 40, net: float = -0.05) -> list[U.HistoryRow]:
    out = []
    for i in range(n):
        dec = pd.Timestamp("2015-03-02 10:00", tz="UTC") + pd.Timedelta(days=i)
        out.append(U.HistoryRow(decision_utc=dec, max_hold_s=3600, horizon_end_utc=dec + pd.Timedelta(hours=2),
                                label_exit_utc=dec + pd.Timedelta(hours=1), arm_id=ARMS[i % len(ARMS)],
                                side=1 if i % 2 else -1, pcs={"pc1": 0.1 * (i % 5 - 2)}, cost_r=0.07, net_r=net,
                                overshoot_r=0.0, weight=1.0))
    return out


def _db(tmp_path: Path) -> Database:
    return Database.open(tmp_path, "aux")


def _cand(db: Database, cid: str, *, at: pd.Timestamp, account: str = "icm-probe", arm: str = "RBR15",
          side: int = 1, feasibility: bool = True) -> None:
    """One base candidate; with `feasibility` its engine-logged feasibility too (d_cap $50 > its $5 stop: feasible;
    quant C2 on slice A: a candidate with no feasibility row is masked in shadow)."""
    assert record_candidate(db, candidate_id=cid, account_id=account, broker=BROKER, arm_id=arm, family="fam",
                            style="intraday", tf="15m", side=side, decision_utc=at, stop_dist=5.0, target_dist=10.0,
                            max_hold_s=86400, taken=False, blocked_reason="control_thinned", mu=0.0)
    if feasibility:
        from goldbot.research.rl_log import Feasibility, record_feasibility
        record_feasibility(db, candidate_id=cid, account_id=account, broker=BROKER, base_arm=arm, decision_close=at,
                           side=side, f=Feasibility(d_cap=50.0, min_lot=0.01, lot_cap=0.01))


def _target(db: Database, cid: str, *, variant: str, at: pd.Timestamp, net: float, over: float = 0.0,
            written: pd.Timestamp | None = None, exit_at: pd.Timestamp | None = None, arm: str = "RBR15",
            side: int = 1) -> None:
    """One replay target row per size f (the trainer's only input)."""
    ek = event_key(BROKER, arm, at, side)
    exit_at = exit_at or at + pd.Timedelta(hours=2)
    written = written or exit_at + pd.Timedelta(hours=3)
    with db.write() as conn:
        for f in (0.25, 0.5, 1.0):
            conn.execute("INSERT INTO policy_replay_targets (candidate_id, event_key, reward_version, variant_id, "
                         "account_id, broker, size_f, target, net_r, overshoot_r, drawdown_r, components, risk_day, "
                         "label_exit_ns, decision_ns, written_ns) VALUES (?, ?, 'rl-v1', ?, 'icm-probe', ?, ?, ?, ?, "
                         "?, 0, '{}', ?, ?, ?, ?)",
                         (cid, ek, variant, BROKER, f, f * net - f * over, net, over, str(exit_at.date()),
                          int(exit_at.value), int(at.value), int(written.value)))


def _stream(db: Database, n: int, *, net: float, start: pd.Timestamp = DAY0, prefix: str = "c",
            variants: Sequence[str] = ("A", "B", "C"), step: pd.Timedelta = pd.Timedelta(hours=1)
            ) -> dict[str, U.Context]:
    """n resolved candidates of icm-probe, one every `step` from `start`, and their targets for every variant."""
    ctx: dict[str, U.Context] = {}
    for i in range(n):
        cid, at = f"{prefix}-{i}", start + i * step
        arm = ARMS[i % len(ARMS)]
        _cand(db, cid, at=at, arm=arm)
        for v in variants:
            _target(db, cid, variant=v, at=at, net=net, arm=arm)
        ctx[cid] = U.Context(arm_id=arm, side=1, cost_r=0.07, pcs={"pc1": 0.1 * (i % 5 - 2)})
    return ctx


def _posteriors(db: Database) -> list[dict[str, Any]]:
    with db.connection() as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM rl_posteriors ORDER BY account_id, variant_id, "
                                              "published_ns")]


# ------------------------------------------------------------------------------------------- R1
def test_rl_update_refuses_non_demo(tmp_path):
    """Only an enabled demo probe_only account gets a posterior: a live account, a demo account that is not
    probe_only and a disabled one on the same broker get none, and no shadow decision is written for them."""
    db = _db(tmp_path)
    ctx = _stream(db, 60, net=-0.2)
    accounts = [*ACCOUNTS, _acct("icm-live", variant=None, mode="live", probe_only=False),
                _acct("icm-plain", variant=None, probe_only=False), _acct("icm-off", variant=None, enabled=False)]
    out = U.update_and_publish(db, NOW, accounts=accounts, inputs=Inputs(ctx))
    rows = _posteriors(db)
    assert {(r["account_id"], r["variant_id"]) for r in rows} == {
        (a, v) for a in ("icm-demo", "icm-probe") for v in ("A", "B", "C")}
    assert sorted(out["refused"]) == ["icm-live", "icm-off", "icm-plain"]
    with db.connection() as conn:
        assert {r[0] for r in conn.execute("SELECT DISTINCT account_id FROM rl_decisions")} <= {"icm-demo",
                                                                                              "icm-probe"}


def test_rl_update_publishes_nothing_while_dp_v1_is_not_served_or_the_prior_is_missing(tmp_path):
    """Card section 3: "If dp-v1 v0 does not exist, rl-v1 does not start"; the prior is the history replay."""
    db = _db(tmp_path)
    ctx = _stream(db, 30, net=-0.2)
    assert U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=U.DpV1Unserved())["published"] == 0
    assert U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=Inputs(ctx, slopes=None))["published"] == 0
    assert U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=Inputs(ctx, history=[]))["published"] == 0
    assert _posteriors(db) == []


def test_rl_history_prior_outside_2010_2017_raises(tmp_path):
    """Card section 5: a history row whose horizon reaches 2018 raises WindowBreach (fixture 2017-12-29 ->
    2018-01-02), never an assert."""
    db = _db(tmp_path)
    ctx = _stream(db, 10, net=-0.2)
    dec = pd.Timestamp("2017-12-29 10:00", tz="UTC")
    bad = U.HistoryRow(decision_utc=dec, max_hold_s=3600, horizon_end_utc=pd.Timestamp("2018-01-02", tz="UTC"),
                       label_exit_utc=dec + pd.Timedelta(hours=1), arm_id="RBR15", side=1, pcs={"pc1": 0.0},
                       cost_r=0.07, net_r=0.0, overshoot_r=0.0, weight=1.0)
    with pytest.raises(WindowBreach):
        U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=Inputs(ctx, history=[*_history(), bad]))


# ------------------------------------------------------------------------------------------- truncation
def _bodies(db: Database) -> dict[tuple[str, str], str]:
    return {(r["account_id"], r["variant_id"]): r["sha"] for r in _posteriors(db)}


def test_rl_update_truncation_bit_identical(tmp_path):
    """A target written after the 21:00 cutoff, or whose label exits after it, never moves that day's posterior:
    perturbing it leaves every published sha identical, bit for bit."""
    shas = []
    for k, late in enumerate((5.0, -9.0)):
        db = _db(tmp_path / str(k))
        ctx = _stream(db, 80, net=-0.1)
        at = CUTOFF - pd.Timedelta(hours=5)
        for cid, kw in (("late-written", {"written": CUTOFF + pd.Timedelta(minutes=1)}),
                        ("late-exit", {"exit_at": CUTOFF + pd.Timedelta(minutes=5),
                                       "written": CUTOFF - pd.Timedelta(minutes=1)})):
            _cand(db, cid, at=at)
            for v in ("A", "B", "C"):
                _target(db, cid, variant=v, at=at, net=late, **kw)  # type: ignore[arg-type]
            ctx[cid] = U.Context(arm_id="RBR15", side=1, cost_r=0.07, pcs={"pc1": 0.0})
            at += pd.Timedelta(minutes=1)
        U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=Inputs(ctx))
        shas.append(_bodies(db))
    assert shas[0] == shas[1] and len(shas[0]) == 6


def test_rl_update_is_deterministic_and_publishes_once_per_cutoff(tmp_path):
    db = _db(tmp_path)
    inp = Inputs(_stream(db, 50, net=-0.1))
    first = U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=inp)
    again = U.update_and_publish(db, NOW + pd.Timedelta(hours=2), accounts=ACCOUNTS, inputs=inp)
    assert first["published"] == 6 and again["published"] == 0
    other = _db(tmp_path / "other")
    U.update_and_publish(other, NOW, accounts=ACCOUNTS, inputs=Inputs(_stream(other, 50, net=-0.1)))
    assert _bodies(db) == _bodies(other)


# ------------------------------------------------------------------------------------------- replay only
# the decision-time columns; stop_dist is the rule's stop at the decision (the shadow row's feasibility mask reads it)
_DECISION_TIME = {"candidate_id", "account_id", "broker", "arm_id", "side", "decision_ns", "stop_dist"}


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> Iterator[set[tuple[str, str]]]:
    """Every (table, column) any connection reads while the fixture is active (sqlite authorizer)."""
    seen: set[tuple[str, str]] = set()
    real = connection.connect

    def auth(action: int, table: str | None, column: str | None, *_: Any) -> int:
        if action == sqlite3.SQLITE_READ and table:
            seen.add((table, column or ""))
        return sqlite3.SQLITE_OK

    def connect(*a: Any, **k: Any) -> sqlite3.Connection:
        conn = real(*a, **k)
        conn.set_authorizer(auth)
        return conn

    monkeypatch.setattr(connection, "connect", connect)
    yield seen


def test_rl_trainer_reads_no_reward_or_fill_column(tmp_path, reads):
    """The update reads its targets from policy_replay_targets only: never policy_rewards, the exploration ledger or
    any outcome column of exploration_obs (only its decision-time columns: which candidate, arm, side and when)."""
    db = _db(tmp_path)
    inp = Inputs(_stream(db, 60, net=-0.1))
    with db.write() as conn:      # a reward row exists: the trainer must not look at it
        conn.execute("INSERT INTO policy_rewards VALUES ('c-1', 'rl-v1', 'icm-probe', 'icm', 'A', 'skipped', 0.0, "
                     "'{}', NULL, NULL, 0, 1.0, '[]', 1, 1)")
    reads.clear()
    assert U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=inp)["published"] == 6
    tables = {t for t, _ in reads}
    assert "policy_replay_targets" in tables
    assert not tables & {"policy_rewards", "exploration_trades", "exploration_replay"}
    assert {c for t, c in reads if t == "exploration_obs"} <= _DECISION_TIME


# ------------------------------------------------------------------------------------------- the fit
def test_rl_update_learns_to_skip_a_losing_stream_and_b_carries_its_expected_shortfall(tmp_path):
    db = _db(tmp_path)
    ctx = _stream(db, 300, net=-0.3)
    U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=Inputs(ctx))
    a = P.read_served(db, "icm-probe", "A", now=NOW)
    b = P.read_served(db, "icm-demo", "B", now=NOW)
    assert a is not None and b is not None
    assert a.columns == (*(f"arm:{x}" for x in ARMS), "pc1", "side_pc1")
    assert all(act.n_rows == 300 and act.prior_rows == pytest.approx(0.25 * 40) for act in a.actions)
    assert all(act.es is None for act in a.actions)
    # ES on f (net - o), the worst 10 % of the trailing rows: every row is -0.3 f
    assert [act.es for act in b.actions] == pytest.approx([-0.075, -0.15, -0.3])
    x = P.design(a.columns, arm="RBR15", side=1, pcs={"pc1": 0.0})
    cid = next(c for c in (f"q-{i}" for i in range(500)) if P.explore_u(c, "A") >= P.EPSILON["A"])
    assert P.thompson(a, x, 0.07, 0.0, "A", cid).p_ts[0] > 0.95                      # skip almost everything


def test_rl_update_writes_shadow_decisions_for_variants_an_account_does_not_serve(tmp_path):
    """One row per (event, variant) (quant M4 on slice A): a variant no account of the broker serves gets its
    shadow-sampled decision (served 0) on the lowest account at the first cutoff after the decision; a serving variant
    gets a row only one cutoff later, and only for an event its engine never decided (`rl_gate:not_reached`, served
    0) on the serving account's candidate; from the posterior served at the decision, never before the first one,
    once."""
    db = _db(tmp_path)
    ctx = _stream(db, 40, net=-0.1)
    U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=Inputs(ctx))       # day 1: posteriors, no candidates after
    day2, day3 = NOW + pd.Timedelta(days=1), NOW + pd.Timedelta(days=2)
    for i in range(6):
        at = NOW + pd.Timedelta(hours=1 + i)
        for acct in ("icm-probe", "icm-demo"):
            cid = f"{acct}-n{i}"
            _cand(db, cid, at=at, account=acct)
            ctx[cid] = U.Context(arm_id="RBR15", side=1, cost_r=0.07, pcs={"pc1": 0.0})

    def rows() -> list[tuple[Any, ...]]:
        with db.connection() as conn:
            return conn.execute("SELECT account_id, variant_id, served, posterior_sha, event_key, gate FROM "
                                "rl_decisions").fetchall()

    out = U.update_and_publish(db, day2, accounts=ACCOUNTS, inputs=Inputs(ctx))
    assert sorted({(a, v) for a, v, *_ in rows()}) == [("icm-demo", "C")] and out["shadow"] == 6
    out = U.update_and_publish(db, day3, accounts=ACCOUNTS, inputs=Inputs(ctx))
    got = rows()
    assert sorted({(a, v) for a, v, *_ in got}) == [("icm-demo", "B"), ("icm-demo", "C"), ("icm-probe", "A")]
    assert len(got) == 18 and all(r[2] == 0 for r in got) and out["shadow"] == 12
    assert {r[5] for r in got if r[1] in ("A", "B")} == {U.NOT_REACHED}
    assert len({(r[1], r[4]) for r in got}) == 18
    served = {(r["account_id"], r["variant_id"]): r["sha"] for r in _posteriors(db) if r["published_ns"] < day2.value}
    assert all(sha == served[(a, v)] for a, v, _, sha, _, _ in got)
    assert U.update_and_publish(db, day3 + pd.Timedelta(hours=1), accounts=ACCOUNTS, inputs=Inputs(ctx))["shadow"] == 0


def test_rl_shadow_decision_skips_an_event_the_serving_engine_already_decided(tmp_path):
    db = _db(tmp_path)
    ctx = _stream(db, 40, net=-0.1)
    U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=Inputs(ctx))
    at = NOW + pd.Timedelta(hours=1)
    for acct in ("icm-probe", "icm-demo"):
        _cand(db, f"{acct}-e", at=at, account=acct)
        ctx[f"{acct}-e"] = U.Context(arm_id="RBR15", side=1, cost_r=0.07, pcs={"pc1": 0.0})
    from goldbot.research.rl_log import RlDecision, record_decision
    record_decision(db, RlDecision(candidate_id="icm-probe-e", variant_id="A", account_id="icm-probe", broker=BROKER,
                                   arm_id="RBR15RL", base_arm_id="RBR15", side=1, decision_close_utc=at,
                                   action="skip", f_a=0.0, served=True, explore=False, p_ts_skip=1.0, p_ts_f025=0.0,
                                   p_ts_f050=0.0, p_ts_f100=0.0, epsilon=0.1, explore_u=0.5, posterior_sha="x",
                                   mu=0.9, decided_utc=at))
    U.update_and_publish(db, NOW + pd.Timedelta(days=1), accounts=ACCOUNTS, inputs=Inputs(ctx))
    with db.connection() as conn:
        a_rows = conn.execute("SELECT account_id, served FROM rl_decisions WHERE variant_id = 'A'").fetchall()
    assert a_rows == [("icm-probe", 1)]                                  # the engine's row stands alone


# ------------------------------------------------------------------------------------------- pre-serve check
def test_rl_preserve_take_share_above_030_keeps_parent(tmp_path):
    """A posterior whose p_TS take share on the last four weeks of candidates exceeds 0.30 is recorded with
    preserve_ok 0 and its parent stays served."""
    db = _db(tmp_path)
    ctx = _stream(db, 200, net=-0.3)
    U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=Inputs(ctx))
    parent = P.read_served(db, "icm-probe", "A", now=NOW)
    assert parent is not None
    day2 = NOW + pd.Timedelta(days=1)
    # after the variant's activation (its first posterior, published at NOW): quant HIGH 3, the fit reads only those
    ctx.update(_stream(db, 600, net=1.5, start=NOW + pd.Timedelta(minutes=5), prefix="w",
                       step=pd.Timedelta(minutes=1)))
    U.update_and_publish(db, day2, accounts=ACCOUNTS, inputs=Inputs(ctx))
    newest = [r for r in _posteriors(db) if r["account_id"] == "icm-probe" and r["variant_id"] == "A"][-1]
    assert newest["preserve_ok"] == 0 and newest["parent_sha"] == parent.sha
    assert json.loads(newest["body"])["as_of_utc"].startswith("2026-12-02T21:00")
    assert P.read_served(db, "icm-probe", "A", now=day2) == parent


def test_rl_preserve_parity_failure_keeps_parent(tmp_path):
    db = _db(tmp_path)
    ctx = _stream(db, 60, net=-0.3)
    U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=Inputs(ctx, parity=False))
    assert {r["preserve_ok"] for r in _posteriors(db)} == {0}
    assert P.read_served(db, "icm-probe", "A", now=NOW) is None                     # nothing to keep: fail closed


# ------------------------------------------------------------------------------------------- the schedule
def test_rl_update_runs_daily_at_2115_utc_on_the_scheduler_and_starts_nothing_without_dp_v1(tmp_path):
    from goldbot.config import load_settings
    from goldbot.ops import jobs
    sch = load_settings().scheduler.rl_update
    assert jobs.JOBS["rl_update"] is jobs.rl_update and (sch.kind, sch.at) == ("daily", "21:15")
    ctx: Any = SimpleNamespace(state_dir=tmp_path, clock=lambda: NOW, accounts=ACCOUNTS)
    assert jobs.rl_update(ctx, NOW) == {}                                          # no aux.db: nothing
    _db(tmp_path)
    out = jobs.rl_update(ctx, NOW)
    assert out["published"] == 0 and out["not_started"] == ["icm:dp_v1_unserved"]


def test_rl_update_with_no_targets_yet_starts_a_and_c_from_the_prior_and_b_waits_for_its_expected_shortfall(tmp_path):
    db = _db(tmp_path)
    # quant P1: the pre-serve take share needs candidates with a p_TS in its window (none at all: undefined, nothing
    # publishes), so a few unresolved candidates with vectors and no targets
    ctx: dict[str, U.Context] = {}
    for i in range(3):
        _cand(db, f"u{i}", at=CUTOFF - pd.Timedelta(hours=1 + i))
        ctx[f"u{i}"] = U.Context(arm_id="RBR15", side=1, cost_r=0.07, pcs={"pc1": 0.0})
    out = U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=Inputs(ctx))
    assert {(r["account_id"], r["variant_id"]) for r in _posteriors(db)} == {
        (a, v) for a in ("icm-demo", "icm-probe") for v in ("A", "C")}
    assert {r["why"] for r in out["rows"] if not r.get("published", True)} == {"no_expected_shortfall"}
    a = P.read_served(db, "icm-probe", "A", now=NOW)
    assert a is not None and all(act.n_rows == 0 and act.prior_rows > 0 for act in a.actions)


def test_rl_inputs_gap_equals_rl_gap_estimate_at_the_posteriors_as_of(tmp_path):
    """Quant G3 / trading-safety G2 (engine-update parity): the update reads the fill gap as `gap(broker, arm,
    as_of)` at the as_of of the posterior served at each shadow decision (and of the posterior under the pre-serve
    check in its take share); `rl_update.LedgerGap` answers it with `rl_gap.estimate` at that as_of, the engine's
    estimator; each shadow row logs the gap its Thompson draw used (gap_r), the same value the engine would use."""
    from goldbot.research import rl_gap as G
    from tests.test_rl_gap import _mark as gap_mark
    from tests.test_rl_gap import _rl_fill
    db = _db(tmp_path)
    ctx = _stream(db, 40, net=-0.1)
    fill_at = CUTOFF - pd.Timedelta(days=3, hours=1, minutes=7)
    _rl_fill(db, "rl-fill", f=1.0, p_take=1.0, fill_net=0.8, r2_net=-0.1, at=fill_at, base="RBR15", arm="RBR15RL",
             written=CUTOFF)
    gap_mark(db, CUTOFF)
    calls: list[tuple[str, str, pd.Timestamp]] = []

    class GapInputs(Inputs):
        def __init__(self, contexts: dict[str, U.Context]) -> None:
            super().__init__(contexts)
            self.ledger = U.LedgerGap(db)

        def gap(self, broker: str, arm: str, as_of: pd.Timestamp) -> float:
            calls.append((broker, arm, pd.Timestamp(as_of)))
            return self.ledger.gap(broker, arm, as_of)

    U.update_and_publish(db, NOW, accounts=ACCOUNTS, inputs=GapInputs(ctx))
    day2 = NOW + pd.Timedelta(days=1)
    for i in range(6):
        cid = f"n{i}"
        _cand(db, cid, at=NOW + pd.Timedelta(hours=1 + i), account="icm-demo")
        ctx[cid] = U.Context(arm_id="RBR15", side=1, cost_r=0.07, pcs={"pc1": 0.0})
    U.update_and_publish(db, day2, accounts=ACCOUNTS, inputs=GapInputs(ctx))
    as_ofs = {pd.Timestamp(json.loads(r["body"])["as_of_utc"]) for r in _posteriors(db)}
    assert calls and {c[2] for c in calls} <= as_ofs
    expected = G.estimate(db, broker=BROKER, arm="RBR15", as_of=CUTOFF).gap_r
    assert expected != 0.0
    with db.connection() as conn:
        rows = conn.execute("SELECT base_arm_id, gap_r, gate, posterior_sha FROM rl_decisions WHERE served = 0"
                            ).fetchall()
    scored = [r for r in rows if r[2] is None or r[2] == U.NOT_REACHED]
    assert scored and all(r[0] == "RBR15" and r[1] == pytest.approx(expected) for r in scored)
    assert U.DpV1Unserved().gap(BROKER, "RBR15", CUTOFF) == 0.0


def _take_all_post() -> P.Posterior:
    """A degenerate posterior over (arm:RBR15, pc1) that takes f 1 on every candidate (zero covariance)."""
    zero = ((0.0, 0.0), (0.0, 0.0))
    acts = tuple(P.ActionPosterior(f=f, mean=(5.0 * f, 0.0), cov=zero, sigma2=1.0, n_rows=10, prior_rows=5.0)
                 for f in (0.25, 0.5, 1.0))
    return P.Posterior(account_id="icm-probe", broker=BROKER, variant_id="A", as_of_utc=CUTOFF,
                       columns=("arm:RBR15", "pc1"), actions=acts)


def test_take_share_excludes_rows_without_p_ts_from_the_denominator(tmp_path):
    """Quant P1 (consistent with E3): the pre-serve take share counts only candidates with both a vector and a
    readable gap, in the numerator and the denominator; candidates without a vector or with an unreadable gap leave
    it unchanged. With no such candidate the share is undefined (None) and the pre-serve check fails."""
    db = _db(tmp_path)
    ctx: dict[str, U.Context] = {}
    for i in range(4):
        cid = f"v{i}"
        _cand(db, cid, at=CUTOFF - pd.Timedelta(days=1, hours=i))
        ctx[cid] = U.Context(arm_id="RBR15", side=1, cost_r=0.07, pcs={"pc1": 0.0})
    for i in range(4):
        _cand(db, f"novec{i}", at=CUTOFF - pd.Timedelta(days=2, hours=i))       # no dp-v1 vector

    class Unread(Inputs):
        def gap(self, broker: str, arm: str, as_of: pd.Timestamp) -> float:
            raise OSError("locked")

    post = _take_all_post()
    kw: dict[str, Any] = dict(broker=BROKER, accounts=["icm-probe"], cutoff_ns=int(CUTOFF.value))
    assert U._take_share(db, post, inputs=Inputs(ctx), **kw) == pytest.approx(1.0)
    assert U._take_share(db, post, inputs=Unread(ctx), **kw) is None
    assert U._take_share(db, post, inputs=Inputs({}), **kw) is None
    assert "take_share:undefined" in U.preserve_problems(post, post, account_id="icm-probe", take_share=None,
                                                         parity_ok=True)


def test_rl_broker_fill_reads_count_an_icm_event_once(tmp_path):
    """prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md section 3 (quant C1 (a), C2): one icm event served
    by A on icm-probe and B on icm-demo is two RL fills, both kept (none dropped by account), but the §6.2 fill check's
    100 counts distinct event keys and its standard error is clustered by event key."""
    from goldbot.research import rl_reward as R
    keys = [f"e{i}" for i in range(60)]
    gaps = [(-1) ** i * 0.2 + 0.01 * (i % 7) for i in range(60)]
    one = pd.DataFrame({"event_key": keys, "gap_r": gaps})
    two = pd.concat([one, one], ignore_index=True)                    # every event filled on both icm accounts
    a, b = R.fill_check(one, broker="icm"), R.fill_check(two, broker="icm")
    assert (b.n_fills, b.n_events) == (120, 60)
    assert b.status == a.status == "snips_needed"                     # 120 fills are 60 events: below 100
    assert b.se_r == pytest.approx(a.se_r) and b.mean_gap_r == pytest.approx(a.mean_gap_r)
    many = pd.DataFrame({"event_key": [f"e{i}" for i in range(120)], "gap_r": gaps * 2})
    assert R.fill_check(many, broker="icm").status == "pass"           # 120 distinct events: read
    assert R.fill_check(many.assign(gap_r=many["gap_r"] - 0.2), broker="icm").status == "fail"
    # the reader: every served RL take of the broker, each account's, keyed by the decision log's event key
    db = _db(tmp_path)
    at = DAY0 + pd.Timedelta(hours=10)
    for cid, account, variant in (("p1", "icm-probe", "A"), ("d1", "icm-demo", "B")):
        _cand(db, cid, at=at, account=account, arm="RBR15RL")
        assert R.record_decision(db, R.RlDecision(
            candidate_id=cid, variant_id=variant, account_id=account, broker="icm", arm_id="RBR15RL",
            base_arm_id="RBR15", side=1, decision_close_utc=at, action="take", f_a=1.0, served=True, explore=False,
            decided_utc=at, p_ts_skip=0.4, p_ts_f025=0.2, p_ts_f050=0.2, p_ts_f100=0.2, epsilon=0.1, explore_u=0.5,
            posterior_sha="sha", mu=R.mu_of(1.0, (0.4, 0.2, 0.2, 0.2), 0.1)))
        assert R.record_reward(db, R.PolicyReward(
            candidate_id=cid, account_id=account, broker="icm", variant_id=variant, action="taken", reward=-0.3,
            components={"net_r": -0.3}, counterfactual=-0.2, counterfactual_version="r2", size_f=1.0,
            decision_ns=int(at.value)))
    got = R.rl_fill_gaps(db, broker="icm")
    assert sorted(got["account_id"]) == ["icm-demo", "icm-probe"] and got["event_key"].nunique() == 1
    assert got["gap_r"].tolist() == [pytest.approx(-0.1)] * 2
    assert (R.fill_check(got, broker="icm").n_fills, R.fill_check(got, broker="icm").n_events) == (2, 1)
