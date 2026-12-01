"""The rl-v1 fill-gap estimator (H-112, prereg-2026-11-30-rl-v1.md section 3 "Fill-gap term"; R201 Phase B entry
gate; goldbot/research/rl_gap.py) and its wiring in the engine's rl-v1 decision (goldbot/engine/rl_serve.py).

"gap uses RL fills only; fills of sr-v4/DP senders are excluded. gap_l = r_l^fill - r2 net, with r^fill normalised to
the intended f_a ...; weight 1/mu_l(a | x) of the RL logger that sent it. Hajek mean, shrunk to 0 with 30 pseudo-rows:
gap = (sum w)/(sum w + 30) . sum w gap / sum w" (card section 3). The engine fixtures are tests/test_rl_serving.py's.
"""
from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from pydantic import ValidationError

from goldbot.db.connection import Database
from goldbot.engine import exploration, rl_serve
from goldbot.engine.exploration import ExplorationRecord
from goldbot.research import arms
from goldbot.research import rl_gap as G
from goldbot.research import rl_posterior as P
from goldbot.research.rl_log import RlDecision, event_key, record_decision
from tests import test_exploration_demo_limits as tl
from tests.test_dp_serving_guarantees import _refused
from tests.test_exploration_demo_limits import (
    _rules as _rules,  # noqa: F401  (autouse: the test rules, £1 at a stop)
)
from tests.test_exploration_engine import CLOSE, _at
from tests.test_rl_serving import BASE, OTHER, RL, _decisions, _engine, _post, _rl, _rl_sent

CUTOFF = pd.Timestamp("2026-11-29 21:00", tz="UTC")
EPS = 0.1                                       # variant A's floor (card section 11 EPSILON)


@pytest.fixture(autouse=True)
def _registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(arms, "_now", lambda: tl.LOAD_DAY)
    reg = tmp_path / "research_registry.jsonl"
    reg.write_text("".join(json.dumps({"config_hash": arms.learning_k_id(i, arms.arm_hash(tl._spec(i)), tl.PREREG),
                                       "family": arms.LEARNING_FAMILY}) + "\n" for i in (BASE, RL, OTHER)))
    monkeypatch.setattr(arms, "REGISTRY_PATH", reg)


@pytest.fixture(autouse=True)
def _no_explore_and_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(P, "explore_u", lambda cid, variant: 0.99)
    monkeypatch.setattr(rl_serve, "live_cost", lambda *a, **k: rl_serve.CostRead(
        cost_r=0.05, model_version="sr-v4-test", base_columns=()))


# ---------------------------------------------------------------------------------------------- fixtures
def _db(tmp_path: Path) -> Database:
    return exploration.ledger_db(str(tmp_path))


def _fill(db: Database, cid: str, *, net_r: float, exit_utc: pd.Timestamp, arm_id: str = RL,
          commission: float | None = 0.0, swap: float | None = 0.0,
          hold: pd.Timedelta = pd.Timedelta(hours=1)) -> None:
    """A closed long fill of 0.01 lot on a $5 stop held `hold`, whose `label_fill_r_v2` fill R is `net_r` (no
    commission, fx 1, booked swap `swap`), unless `commission` is None (the label is then NULL)."""
    entry = 2400.0
    rec = ExplorationRecord(
        client_order_id=cid, account_id="icm-probe", arm_id=arm_id, family="x", tf="15m", side=1, lots=0.01,
        signal_utc=exit_utc - hold, sent_utc=exit_utc - hold, atr_usd=5.0,
        stop_usd=5.0, target_usd=10.0, hold_s=3600, fill_price=entry, position_id=abs(hash(cid)) % 10**6,
        stop_loss=5.0, cost=0.5, exit_utc=exit_utc, exit_price=entry + 5.0 * net_r, exit_reason="target",
        pnl=net_r * 5.0, swap=swap, commission=commission, fx_acct_per_usd=1.0)
    with db.write() as conn:
        exploration.LEDGER.upsert(conn, rec)


def _decided(db: Database, cid: str, *, f: float, p_take: float, at: pd.Timestamp, explore: bool = False,
             variant: str = "A", broker: str = "icm", base: str = BASE, arm: str = RL,
             p_none: float | None = 1.0) -> None:
    """The served RL take that sent fill `cid`: mu = (1 - eps) p_TS(f) + eps / 3 (an explore take: p_TS(f) 0), and
    P(no higher sender sent) `p_none` (1: no higher sender decided the candidate)."""
    p = [p_take if f == size else 0.0 for size in (0.25, 0.5, 1.0)]
    record_decision(db, RlDecision(
        candidate_id=cid, variant_id=variant, account_id="icm-probe", broker=broker, arm_id=arm, base_arm_id=base,
        side=1, decision_close_utc=at, action="take", f_a=f, served=True, explore=explore, p_ts_skip=1.0 - p_take,
        p_ts_f025=p[0], p_ts_f050=p[1], p_ts_f100=p[2], epsilon=EPS,
        explore_u=0.01 if explore else 0.99, posterior_sha="s", mu=(1 - EPS) * p_take + EPS / 3, decided_utc=at,
        p_none=p_none))


def _target(db: Database, cid: str, *, net_r: float, at: pd.Timestamp, written: pd.Timestamp,
            variant: str = "A", broker: str = "icm", base: str = BASE) -> None:
    """The r2 replay target rows of the event (`net_r` is the unit r2 net, the same at every size f)."""
    with db.write() as conn:
        for f in (0.25, 0.5, 1.0):
            conn.execute(
                "INSERT INTO policy_replay_targets (candidate_id, event_key, reward_version, variant_id, account_id, "
                "broker, size_f, target, net_r, overshoot_r, drawdown_r, components, risk_day, label_exit_ns, "
                "decision_ns, written_ns) VALUES (?, ?, 'rl-v1', ?, 'icm-probe', ?, ?, ?, ?, 0, 0, '{}', ?, ?, ?, ?)",
                (cid, event_key(broker, base, at, 1), variant, broker, f, f * net_r, net_r,
                 str(at.date()), int(at.value) + 3600 * 10**9, int(at.value), int(written.value)))


def _mark(db: Database, cutoff: pd.Timestamp = CUTOFF, *, broker: str = "icm",
          written: pd.Timestamp | None = None) -> None:
    w = written if written is not None else cutoff + pd.Timedelta(minutes=10)
    with db.write() as conn:
        conn.execute("INSERT INTO rl_job_marks (job, broker, cutoff_ns, written_ns) VALUES ('targets', ?, ?, ?)",
                     (broker, int(cutoff.value), int(w.value)))


def _rl_fill(db: Database, cid: str, *, f: float, p_take: float, fill_net: float, r2_net: float,
             at: pd.Timestamp, explore: bool = False, written: pd.Timestamp | None = None,
             p_none: float | None = 1.0, base: str = BASE, arm: str = RL) -> None:
    """One RL fill end to end: its served decision at `at`, the fill closed an hour later, its replay target."""
    _decided(db, cid, f=f, p_take=p_take, at=at, explore=explore, p_none=p_none, base=base, arm=arm)
    _fill(db, cid, net_r=fill_net, exit_utc=at + pd.Timedelta(hours=1), arm_id=arm)
    _target(db, cid, net_r=r2_net, at=at, written=written if written is not None else CUTOFF + pd.Timedelta(minutes=5),
            base=base)


# ---------------------------------------------------------------------------------------------- the estimator
def test_gap_hajek_matches_hand_computation(tmp_path):
    """Three RL fills (mu 0.9333, 0.4833, an explore take at eps/3 = 0.0333), per-unit gaps -0.1, -0.2, +0.1:
    gap = sum(w g) / (sum w + 30), w = 1/mu. A fill closed after the cutoff, a fill whose replay target landed after
    the cutoff's targets mark, an sr-v4 fill of the base arm and a shadow decision never enter."""
    db = _db(tmp_path)
    t0 = CUTOFF - pd.Timedelta(days=2)
    _rl_fill(db, "f1", f=1.0, p_take=1.0, fill_net=0.4, r2_net=0.5, at=t0)
    _rl_fill(db, "f2", f=0.5, p_take=0.5, fill_net=-1.0, r2_net=-0.8, at=t0 + pd.Timedelta(hours=2))
    _rl_fill(db, "f3", f=0.25, p_take=0.0, fill_net=0.2, r2_net=0.1, at=t0 + pd.Timedelta(hours=4), explore=True)
    _rl_fill(db, "late", f=1.0, p_take=1.0, fill_net=3.0, r2_net=0.0, at=CUTOFF + pd.Timedelta(minutes=1))
    _rl_fill(db, "pending", f=1.0, p_take=1.0, fill_net=3.0, r2_net=0.0, at=t0 + pd.Timedelta(hours=6),
             written=CUTOFF + pd.Timedelta(days=1))
    _fill(db, "base", net_r=5.0, exit_utc=t0 + pd.Timedelta(hours=8), arm_id=BASE)       # sr-v4 sender: excluded
    _mark(db)
    est = G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF)
    mus = [(1 - EPS) * 1.0 + EPS / 3, (1 - EPS) * 0.5 + EPS / 3, EPS / 3]
    gaps = [0.4 - 0.5, -1.0 - (-0.8), 0.2 - 0.1]
    w = [1.0 / m for m in mus]
    hand = sum(wi * g for wi, g in zip(w, gaps)) / (sum(w) + 30.0)
    assert hand == pytest.approx(0.039263, abs=1e-6)
    assert est.gap_r == pytest.approx(hand, rel=1e-12)
    assert est.n_fills == 3 and est.pending == 1 and est.sum_w == pytest.approx(sum(w))
    assert est.cutoff_utc == CUTOFF and G.PSEUDO_ROWS == 30.0
    # the shrink of the card, (sum w)/(sum w + 30) times the Hajek mean, is the same number
    hajek = sum(wi * g for wi, g in zip(w, gaps)) / sum(w)
    assert est.gap_r == pytest.approx(sum(w) / (sum(w) + 30.0) * hajek, rel=1e-12)


def test_gap_counts_distinct_events_beside_fills_so_two_loggers_of_one_signal_are_one_event(tmp_path):
    """Quant condition on #588: `n_events` is the number of distinct event keys among the averaged fills; one signal
    sent by variant A and by variant B is two fills but one event, so n_fills is never a sample size."""
    db = _db(tmp_path)
    t0 = CUTOFF - pd.Timedelta(days=2)
    _rl_fill(db, "f1", f=1.0, p_take=1.0, fill_net=0.4, r2_net=0.5, at=t0)
    _decided(db, "f1b", f=1.0, p_take=1.0, at=t0, variant="B")                 # the same event, B's logger
    _fill(db, "f1b", net_r=0.3, exit_utc=t0 + pd.Timedelta(hours=1))
    _target(db, "f1b", net_r=0.5, at=t0, written=CUTOFF + pd.Timedelta(minutes=5), variant="B")
    _rl_fill(db, "f2", f=0.5, p_take=0.5, fill_net=-1.0, r2_net=-0.8, at=t0 + pd.Timedelta(hours=2))
    _mark(db)
    est = G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF)
    assert (est.n_fills, est.n_events) == (3, 2)
    assert "never" in (G.GapEstimate.__doc__ or "") and "sample size" in (G.GapEstimate.__doc__ or "")
    assert G.estimate(_db(tmp_path / "empty"), broker="icm", arm=BASE, as_of=CUTOFF).n_events == 0


def test_gap_shrinks_with_few_fills(tmp_path):
    """One fill with a +0.5 R gap moves gap by under 0.02 R (w 1.07 against 30 pseudo-rows); a hundred such fills
    move it most of the way (to w/(w + 30) x 0.5), never past the raw mean."""
    db = _db(tmp_path)
    t0 = CUTOFF - pd.Timedelta(days=3)
    _rl_fill(db, "g0", f=1.0, p_take=1.0, fill_net=0.5, r2_net=0.0, at=t0)
    _mark(db)
    w1 = 1.0 / ((1 - EPS) + EPS / 3)
    one = G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF)
    assert one.gap_r == pytest.approx(w1 / (w1 + 30.0) * 0.5) and one.gap_r < 0.02
    for k in range(1, 100):
        _rl_fill(db, f"g{k}", f=1.0, p_take=1.0, fill_net=0.5, r2_net=0.0, at=t0 + pd.Timedelta(minutes=10 * k))
    many = G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF)
    assert many.n_fills == 100
    assert many.gap_r == pytest.approx(100 * w1 / (100 * w1 + 30.0) * 0.5)
    assert one.gap_r < many.gap_r < 0.5


def test_gap_zero_without_rl_fills(tmp_path):
    """No closed RL fill of (broker, arm): gap 0 with or without a targets mark (an sr-v4 fill, a decision with no
    fill and another broker's RL fill do not count), and the engine decides with gap 0 logged on its row."""
    db = _db(tmp_path)
    t0 = CUTOFF - pd.Timedelta(days=1)
    _fill(db, "base", net_r=2.0, exit_utc=t0, arm_id=BASE)
    _decided(db, "open", f=1.0, p_take=1.0, at=t0)
    assert G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF).gap_r == 0.0
    _mark(db)
    est = G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF)
    assert (est.gap_r, est.n_fills, est.sum_w) == (0.0, 0, 0.0)
    assert G.estimate(db, broker="vantage", arm=BASE, as_of=CUTOFF).gap_r == 0.0

    eng, pb = _engine(tmp_path / "e", [_rl()], post=_post())
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert len(_rl_sent(eng)) == 1
    [row] = _decisions(tmp_path / "e")
    assert row["gate"] is None and row["gap_r"] == 0.0


def test_gap_reads_only_rl_fills_with_their_logged_propensity(tmp_path):
    """A closed fill of an RL arm with no served take row (no logged mu) cannot be weighted: the estimate is
    unreadable, never the fill dropped. RL fills with no targets mark at or before the cutoff are unreadable too."""
    db = _db(tmp_path)
    t0 = CUTOFF - pd.Timedelta(days=1)
    _rl_fill(db, "ok", f=1.0, p_take=1.0, fill_net=0.1, r2_net=0.0, at=t0)
    with pytest.raises(G.GapUnreadable, match="no targets mark"):
        G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF)
    _mark(db)
    assert G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF).n_fills == 1
    _fill(db, "orphan", net_r=0.3, exit_utc=t0 + pd.Timedelta(hours=2))
    from goldbot.research.exploration_data import record_candidate
    record_candidate(db, candidate_id="orphan", account_id="icm-probe", broker="icm", arm_id=RL, family="x",
                     style="intraday", tf="15m", side=1, decision_utc=t0, stop_dist=5.0, target_dist=10.0,
                     max_hold_s=3600, taken=True, mu=1.0)
    with pytest.raises(G.GapUnreadable, match="orphan"):
        G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF, rl_arm_ids=(RL,))


def test_gap_nonfinite_input_is_unreadable_and_the_estimate_is_always_finite(tmp_path):
    """A non-finite r2 net or a NULL fill label (a missing commission) makes the estimate unreadable (the engine
    then fails closed, rl_gate:stale); a GapEstimate never carries a non-finite gap."""
    db = _db(tmp_path)
    t0 = CUTOFF - pd.Timedelta(days=1)
    _mark(db)
    _rl_fill(db, "inf", f=1.0, p_take=1.0, fill_net=0.1, r2_net=math.inf, at=t0)
    with pytest.raises(G.GapUnreadable, match="not finite"):
        G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF)
    db2 = _db(tmp_path / "b")
    _mark(db2)
    _decided(db2, "null", f=1.0, p_take=1.0, at=t0)
    _fill(db2, "null", net_r=0.1, exit_utc=t0 + pd.Timedelta(hours=1), commission=None)
    _target(db2, "null", net_r=0.0, at=t0, written=CUTOFF)
    with pytest.raises(G.GapUnreadable, match="commission_missing"):
        G.estimate(db2, broker="icm", arm=BASE, as_of=CUTOFF)
    with pytest.raises(ValidationError):
        G.GapEstimate(broker="icm", arm=BASE, as_of_utc=CUTOFF, gap_r=math.nan, n_fills=0, sum_w=0.0, pending=0)


# ---------------------------------------------------------------------------------------------- the engine
def _engine_with_fill(tmp_path: Path, *, r2_net: float = 0.0, fill_net: float = 0.6,
                      take: bool = True) -> tuple[Any, Any, Database]:
    """An engine serving A, and one closed RL fill of (icm, L1) resolved by the served posterior's cutoff."""
    post = _post(take=take)
    eng, pb = _engine(tmp_path, [_rl()], post=post)
    db = eng.exploration.db
    at = post.as_of_utc - pd.Timedelta(days=1)
    _decided(db, "f-old", f=1.0, p_take=1.0, at=at)
    _fill(db, "f-old", net_r=fill_net, exit_utc=at + pd.Timedelta(hours=1))
    _target(db, "f-old", net_r=r2_net, at=at, written=post.as_of_utc)
    _mark(db, post.as_of_utc)
    return eng, pb, db


def test_gap_unreadable_is_stale(tmp_path, monkeypatch):
    """An estimator that cannot be read (a locked store): the decision is rl_gate:stale (p_TS skip 1, mu 1, no gap
    logged) and nothing is sent (test_gap_logged_on_decision_row sends the same candidate with it readable)."""
    eng, pb, _ = _engine_with_fill(tmp_path)

    def locked(*a: Any, **k: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(G, "estimate", locked)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.STALE]
    [row] = [r for r in _decisions(tmp_path) if r["candidate_id"] != "f-old"]
    assert row["gate"] == rl_serve.STALE and row["p_ts_skip"] == 1.0 and row["mu"] == 1.0 and row["gap_r"] is None


def test_gap_nonfinite_is_stale(tmp_path):
    """A non-finite input to the estimator (an infinite r2 net on the fill's replay target): rl_gate:stale, no send."""
    eng, pb, _ = _engine_with_fill(tmp_path, r2_net=math.inf)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.STALE]
    [row] = [r for r in _decisions(tmp_path) if r["candidate_id"] != "f-old"]
    assert row["gate"] == rl_serve.STALE and row["gap_r"] is None


def test_gap_logged_on_decision_row(tmp_path, monkeypatch):
    """With a closed RL fill (fill +0.6 R, r2 +0.1 R, mu 0.9333) the decision runs on gap = w 0.5 / (w + 30), as of
    the served posterior's cutoff: the same value reaches Thompson and is logged on the decision row (gap_r)."""
    eng, pb, db = _engine_with_fill(tmp_path, r2_net=0.1)
    seen: list[float] = []
    real = P.thompson

    def spy(post: Any, x: Any, cost: float, gap: float, *a: Any, **k: Any) -> Any:
        seen.append(gap)
        return real(post, x, cost, gap, *a, **k)

    monkeypatch.setattr(P, "thompson", spy)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    w = 1.0 / ((1 - EPS) + EPS / 3)
    expected = w * 0.5 / (w + 30.0)
    assert seen == [pytest.approx(expected)]
    [row] = [r for r in _decisions(tmp_path) if r["candidate_id"] != "f-old"]
    assert row["gate"] is None and row["gap_r"] == pytest.approx(expected)
    assert G.estimate(db, broker="icm", arm=BASE, as_of=_post().as_of_utc).gap_r == pytest.approx(row["gap_r"])


# ---------------------------------------------------------------------------------------------- quant G1-G4, E5
def test_gap_truncation_fill_or_target_after_the_mark_leaves_the_gap_unchanged(tmp_path):
    """Quant G1: the estimate and `pending` at one as_of are bit-identical after a fill closed after the mark's cutoff
    is added, changed and NULLed (an orphan one too), a target is written after the mark's written_ns, and a later
    mark lands: nothing past the frontier reaches the gap."""
    db = _db(tmp_path)
    t0 = CUTOFF - pd.Timedelta(days=2)
    _rl_fill(db, "f1", f=1.0, p_take=1.0, fill_net=0.4, r2_net=0.5, at=t0)
    _rl_fill(db, "f2", f=0.5, p_take=0.5, fill_net=-1.0, r2_net=-0.3, at=t0 + pd.Timedelta(hours=2), p_none=0.8)
    _rl_fill(db, "pend", f=1.0, p_take=1.0, fill_net=2.0, r2_net=0.0, at=t0 + pd.Timedelta(hours=4),
             written=CUTOFF + pd.Timedelta(days=1))
    _mark(db)
    before = G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF)
    assert before.n_fills == 2 and before.pending == 1
    late = CUTOFF + pd.Timedelta(minutes=1)
    _rl_fill(db, "late", f=1.0, p_take=1.0, fill_net=3.0, r2_net=0.0, at=late - pd.Timedelta(hours=1),
             written=CUTOFF + pd.Timedelta(minutes=5))
    _fill(db, "late", net_r=-7.0, exit_utc=late)                         # changed
    _fill(db, "late", net_r=-7.0, exit_utc=late, commission=None)        # NULLed
    _fill(db, "orphan-late", net_r=1.0, exit_utc=late)                   # no logged propensity, after the cutoff
    _target(db, "pend", net_r=0.0, at=t0 + pd.Timedelta(hours=4), written=CUTOFF + pd.Timedelta(hours=2),
            variant="B")                                                 # after the mark's written_ns
    _mark(db, CUTOFF + pd.Timedelta(days=1))
    after = G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF, rl_arm_ids=(RL,))
    assert after.model_dump() == before.model_dump()
    assert after.gap_r.hex() == before.gap_r.hex() and after.pending == before.pending


def test_gap_weight_is_the_product_propensity_under_a_higher_sender(tmp_path, monkeypatch):
    """Quant G2: a lower sender's fill was sent with probability mu x P(no higher sender sent), so its weight is
    1/(mu p_none); a fill with no logged p_none cannot be weighted (unreadable). The engine logs p_none on the RL
    decision row: 1 - the base row's logged P(send) when the base row decided the candidate first."""
    db = _db(tmp_path)
    _mark(db)
    _rl_fill(db, "p", f=1.0, p_take=1.0, fill_net=0.5, r2_net=0.0, at=CUTOFF - pd.Timedelta(days=1), p_none=0.6)
    mu = (1 - EPS) + EPS / 3
    w = 1.0 / (mu * 0.6)
    est = G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF)
    assert est.sum_w == pytest.approx(w) and est.gap_r == pytest.approx(w * 0.5 / (w + 30.0))
    db2 = _db(tmp_path / "b")
    _mark(db2)
    _rl_fill(db2, "q", f=1.0, p_take=1.0, fill_net=0.5, r2_net=0.0, at=CUTOFF - pd.Timedelta(days=1), p_none=None)
    with pytest.raises(G.GapUnreadable, match="p_none"):
        G.estimate(db2, broker="icm", arm=BASE, as_of=CUTOFF)

    from goldbot.engine import shadow_scoring
    from tests.test_candidate_claim import REJECTED, _gate_for
    from tests.test_dp_serving_guarantees import _learn
    eng, pb = _engine(tmp_path / "e", [_learn(BASE), _rl()], post=_post())
    monkeypatch.setattr(shadow_scoring, "gate", _gate_for(BASE, REJECTED))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [book] = list(eng.exploration.family_decided.values())
    p_send, sent = book[BASE]
    assert not sent and 0.0 < p_send < 1.0
    [row] = _decisions(tmp_path / "e")
    assert row["p_none"] == pytest.approx(1.0 - p_send)


def test_gap_reports_unresolvable_fills(tmp_path):
    """Quant G4: an RL fill closed by the cutoff whose replay target has not landed is pending; one that closed more
    than 8 days (LABEL_WAIT 7 d + 1 d) before the frontier's cutoff is also reported unresolvable."""
    db = _db(tmp_path)
    _mark(db)
    _rl_fill(db, "ok", f=1.0, p_take=1.0, fill_net=0.1, r2_net=0.0, at=CUTOFF - pd.Timedelta(days=1))
    for cid, days in (("old", 9), ("young", 2)):
        at = CUTOFF - pd.Timedelta(days=days)
        _decided(db, cid, f=1.0, p_take=1.0, at=at)
        _fill(db, cid, net_r=0.1, exit_utc=at + pd.Timedelta(hours=1))
    est = G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF)
    assert (est.n_fills, est.pending, est.unresolvable) == (1, 2, 1)
    assert G.UNRESOLVABLE_AFTER == pd.Timedelta(days=8)


def test_gap_rows_are_clipped_at_clip_r(tmp_path):
    """Erratum E5: each fill's gap row is a row in the sense of section 2, clipped at +-CLIP_R: rows of exactly +10 R
    and -10 R are kept at their value (the clip binds at the boundary), and the gap is their shrunk Hajek mean."""
    db = _db(tmp_path)
    _mark(db)
    _rl_fill(db, "hi", f=1.0, p_take=1.0, fill_net=rl_serve.CLIP_R, r2_net=0.0, at=CUTOFF - pd.Timedelta(days=1))
    _rl_fill(db, "lo", f=1.0, p_take=1.0, fill_net=-rl_serve.CLIP_R, r2_net=0.0, at=CUTOFF - pd.Timedelta(days=2))
    _rl_fill(db, "hi2", f=1.0, p_take=1.0, fill_net=rl_serve.CLIP_R, r2_net=0.0, at=CUTOFF - pd.Timedelta(days=3))
    w = 1.0 / ((1 - EPS) + EPS / 3)
    est = G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF)
    assert est.n_fills == 3 and est.gap_r == pytest.approx(w * rl_serve.CLIP_R / (3 * w + 30.0))


def test_gap_row_beyond_clip_r_is_unreconciled_and_stale(tmp_path):
    """Erratum E5: a fill whose unclipped gap row is beyond CLIP_R (+40 R) has not reconciled: the gap is unreadable
    and the engine's decision is rl_gate:stale, never a large gap."""
    db = _db(tmp_path)
    _mark(db)
    _rl_fill(db, "big", f=1.0, p_take=1.0, fill_net=40.0, r2_net=0.0, at=CUTOFF - pd.Timedelta(days=1))
    with pytest.raises(G.GapUnreadable, match="unreconciled"):
        G.estimate(db, broker="icm", arm=BASE, as_of=CUTOFF)
    eng, pb, _ = _engine_with_fill(tmp_path / "e", fill_net=40.0)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.STALE]
    [row] = [r for r in _decisions(tmp_path / "e") if r["candidate_id"] != "f-old"]
    assert row["gate"] == rl_serve.STALE and row["gap_r"] is None


# ---------------------------------------------------------------------------------------------- trading-safety G1
def test_gap_fill_query_never_scans_exploration_obs(tmp_path):
    """TS-G1: the RL fills' select finds an RL fill's broker by a correlated lookup on exploration_obs' key, never a
    SCAN of exploration_obs (the engine runs it in the pass that also runs exits)."""
    db = _db(tmp_path)
    where, params = G.fills_where(["L1RL", "L2RL"], broker="icm", horizon_ns=1)
    with db.connection() as conn:
        plan = [str(r[-1]) for r in conn.execute(f"EXPLAIN QUERY PLAN SELECT body FROM exploration_trades WHERE "
                                                 f"{where}", params)]
    assert plan and not any("SCAN exploration_obs" in d or d.startswith("SCAN o") for d in plan), plan


def test_gap_estimated_once_per_posterior_and_arm(tmp_path, monkeypatch):
    """TS-G1: the engine caches the estimate per (broker, base arm, as_of, targets mark, swap spec), exact by the
    determinism of the frontier: two RL decisions under one posterior read the estimator once."""
    eng, pb, _ = _engine_with_fill(tmp_path, take=False)
    calls: list[Any] = []
    real = G.estimate

    def counted(*a: Any, **k: Any) -> Any:
        calls.append(k.get("arm"))
        return real(*a, **k)

    monkeypatch.setattr(G, "estimate", counted)
    for k in range(2):
        exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=15 * k)))
    rows = [r for r in _decisions(tmp_path) if r["candidate_id"] != "f-old"]
    assert len(rows) == 2 and all(r["gate"] is None for r in rows)
    assert calls == [BASE]


# ---------------------------------------------------------------------------------------------- trading-safety Low
def test_gap_cache_is_invalidated_by_a_fill_row_landing_after_the_first_estimate(tmp_path):
    """TS Low on a217285f: the cache key carries a fingerprint of the RL arm's closed fills (count, latest exit, body
    size), so a fill record that lands after the first estimate (closed before the cutoff, recorded late) changes the
    next decision's gap at once under the same posterior; an unreconciled one landing then makes it stale."""
    eng, pb, db = _engine_with_fill(tmp_path, take=False, r2_net=0.1)
    as_of = _post().as_of_utc
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    at = as_of - pd.Timedelta(days=2)
    _decided(db, "f-late", f=1.0, p_take=1.0, at=at)
    _target(db, "f-late", net_r=0.0, at=at, written=as_of)
    _fill(db, "f-late", net_r=-0.9, exit_utc=at + pd.Timedelta(hours=1))
    exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=15)))
    first, second = [r for r in _decisions(tmp_path) if r["candidate_id"] not in ("f-old", "f-late")]
    assert first["gap_r"] != pytest.approx(second["gap_r"])
    assert second["gap_r"] == pytest.approx(G.estimate(db, broker="icm", arm=BASE, as_of=as_of).gap_r)
    at2 = as_of - pd.Timedelta(days=3)
    _decided(db, "f-bad", f=1.0, p_take=1.0, at=at2)
    _target(db, "f-bad", net_r=0.0, at=at2, written=as_of)
    _fill(db, "f-bad", net_r=40.0, exit_utc=at2 + pd.Timedelta(hours=1))
    exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=30)))
    third = [r for r in _decisions(tmp_path) if not str(r["candidate_id"]).startswith("f-")][-1]
    assert third["gate"] == rl_serve.STALE and third["gap_r"] is None


def test_gap_fill_fingerprint_reads_the_arm_closed_exit_index(tmp_path):
    """TS Low: the fingerprint is a range read of exploration_trades(arm_id, closed, exit_ns) (aux migration 52)."""
    db = _db(tmp_path)
    sql, params = G.fingerprint_sql(["L1RL"])
    with db.connection() as conn:
        plan = " | ".join(str(r[-1]) for r in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params))
    assert "exploration_trades_arm_closed" in plan and "SCAN exploration_trades" not in plan, plan


# ---------------------------------------------------------------------------------------------- quant P2, (a)
def test_update_and_engine_gap_agree_on_an_overnight_fill_without_booked_swap(tmp_path):
    """Quant P2: an RL fill held over a server midnight whose swap the deals did not book is imputed from the swap
    spec. The engine's gap and the update's production `LedgerGap` (built by `rl_update.ledger_gap_for` from the
    account's state dir, server clock and swap prior, as the engine's `_swap_spec` is) agree; without the spec the
    update would read that fill unreadable where the engine did not."""
    from goldbot.research import rl_update as U
    post = _post(take=False)
    eng, pb = _engine(tmp_path, [_rl()], post=post)
    db = eng.exploration.db
    exit_at = post.as_of_utc - pd.Timedelta(hours=17)                 # 01:00 UTC: the hold spans the server midnight
    at = exit_at - pd.Timedelta(hours=6)
    _decided(db, "f-night", f=1.0, p_take=1.0, at=at)
    _fill(db, "f-night", net_r=0.4, exit_utc=exit_at, swap=None, hold=pd.Timedelta(hours=6))
    _target(db, "f-night", net_r=0.0, at=at, written=post.as_of_utc)
    _mark(db, post.as_of_utc)
    cfg = eng.cfg
    assert G.engine_swap_spec(cfg.state_dir, cfg.account_id, cfg.server_tz, cfg.swap_prior) == rl_serve._swap_spec(eng)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    [row] = [r for r in _decisions(tmp_path) if r["candidate_id"] != "f-night"]
    assert row["gate"] is None and row["gap_r"] is not None
    ledger = U.ledger_gap_for(db, state_dir=cfg.state_dir, account_id=cfg.account_id, server_tz=cfg.server_tz,
                              prior=cfg.swap_prior)
    assert ledger.gap("icm", BASE, post.as_of_utc) == pytest.approx(row["gap_r"])
    with pytest.raises(G.GapUnreadable, match="swap_missing"):
        U.LedgerGap(db).gap("icm", BASE, post.as_of_utc)


def test_rl_kill_row_with_an_unreadable_gap_is_recorded_stale(tmp_path):
    """Quant allowance (a): a kill-latched decision whose gap cannot be read has no p_TS, so its row is recorded
    rl_gate:stale (p_TS skip 1, excluded from d_i by E3); the refusal is still the kill."""
    eng, pb, db = _engine_with_fill(tmp_path, fill_net=40.0)                # an unreconciled fill: gap unreadable
    P.latch_kill(db, "icm-probe", "A", "KR2", "test", now=CLOSE)
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert not _rl_sent(eng) and _refused(eng, RL) == [rl_serve.KILLED]
    [row] = [r for r in _decisions(tmp_path) if r["candidate_id"] != "f-old"]
    assert row["gate"] == rl_serve.STALE and row["p_ts_skip"] == 1.0 and row["gap_r"] is None
