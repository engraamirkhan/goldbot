"""ML review 2026-11-13 (docs/research/ml-review-2026-11-13.md), lane ML1, items 1 and 2: the Thompson bandit (H-61)
gives way to equal shares among the enterable arms inside the same floor and caps, the H-62 online meta-labeller and
the specialists' Saturday LightGBM retrain are retired (code and data kept, switched off in settings)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.config import load_settings
from goldbot.db.connection import Database
from goldbot.ops import jobs
from goldbot.research import exploration_data as ex

pytestmark = pytest.mark.usefixtures("unknown_arms_are_gold")     # made-up arm ids read as gold (tests/conftest.py)
T0 = pd.Timestamp("2026-10-05 08:00", tz="UTC")


def _db(tmp_path: Path) -> Database:
    return Database.open(tmp_path, "aux")


def _evidence(db: Database, arm: str, r: float, n: int = 20) -> None:
    for i in range(n):
        cid = f"{arm}-{i}"
        ex.record_candidate(db, candidate_id=cid, account_id="icm-probe", broker="icm", arm_id=arm, family="vwap",
                            style="intraday", tf="15m", side=1, decision_utc=T0 + pd.Timedelta(hours=i), stop_dist=2.0,
                            target_dist=2.0, max_hold_s=3600, taken=True, mu=0.5, branch="random", u=0.9)
        with db.write() as conn:
            dec = conn.execute("SELECT decision_ns FROM exploration_obs WHERE candidate_id = ?", (cid,)).fetchone()[0]
            conn.execute("UPDATE exploration_obs SET label_sim_r = ?, label_mid_r = ?, label_exit_ns = ?, "
                         "cost_model_version = 'c1' WHERE candidate_id = ?",
                         (r + (0.2 if i % 2 else -0.2), r, dec + 600 * 10**9, cid))


def _detail(db: Database, arm: str) -> dict[str, Any]:
    with db.connection() as conn:
        return dict(json.loads(conn.execute("SELECT detail FROM exploration_broker_weights WHERE arm_id = ?",
                                            (arm,)).fetchone()[0]))


# ---------------------------------------------------------------------------------------------- item 1: allocator
def test_the_learner_gives_every_enterable_arm_an_equal_share_whatever_its_results_by_default(tmp_path):
    """Review section 2 row 3: weighted next-day R +0.085 against equal +0.086, rank correlation 0.003 over 24
    broker-days. A winner, a loser and a flat arm share alike; a cold arm (no fill yet) holds the cold-start floor
    (quant ruling 2026-11-06 Q2, unchanged); an arm not on the broker still gets 0."""
    db = _db(tmp_path)
    for arm, r in (("W", 0.6), ("L", -0.6), ("F", 0.0), ("GONE", 0.4)):
        _evidence(db, arm, r)
    arms = {a: "intraday" for a in ("W", "L", "F", "COLD")}
    out = ex.learn(db, broker="icm", as_of=T0 + pd.Timedelta(days=3), arms=arms, learning=(), spec_paths=())
    w = out["weights"]
    assert w["GONE"] == 0.0
    assert w["W"] == w["L"] == w["F"] == pytest.approx(ex.CAP_SHARE)
    assert w["COLD"] == pytest.approx(ex.FLOOR_SHARE)          # no fill yet: the cold-start floor, as under the bandit
    assert _detail(db, "W")["method"] == ex.ALLOCATOR_EQUAL == "equal"
    assert ex.weights(db, ["W", "L", "F", "COLD"], broker="icm", now=T0 + pd.Timedelta(days=3)) == pytest.approx(
        {k: v for k, v in w.items() if k != "GONE"})


def test_equal_shares_stay_inside_the_thirty_percent_cap_and_an_arms_own_ceiling():
    """The caps are unchanged: two enterable arms hold 30 % each (the rest of the style's pot is unspent, never moved
    onto another arm), and an arm's own ceiling below the cap binds."""
    shares = ex.allocate({"A": [0.1], "B": [-0.1]}, {"A": "scalp", "B": "scalp"}, allocator="equal")
    assert shares == pytest.approx({"A": ex.CAP_SHARE, "B": ex.CAP_SHARE})
    capped = ex.allocate({"A": [0.1], "B": [0.1], "C": [], "D": [0.2]}, dict.fromkeys("ABCD", "scalp"),
                         allocator="equal", ceilings={"A": 0.1}, cold={"C"})
    assert capped["A"] == pytest.approx(0.1) and all(capped[a] == pytest.approx(ex.CAP_SHARE) for a in "BD")
    assert capped["C"] == pytest.approx(ex.FLOOR_SHARE)            # cold: the cold-start floor
    assert sum(capped.values()) <= 1 + 1e-9


@pytest.mark.parametrize("seed", range(25))
def test_equal_shares_never_spend_more_of_a_style_than_the_bandit_or_the_weights_reader_allow(seed):
    """Quant LOW: equal shares change who gets the pot, never how much of it is spent."""
    import numpy as np
    rng = np.random.default_rng(seed)
    n = int(rng.integers(1, 12))
    arms = [f"a{i}" for i in range(n)]
    r = {a: list(rng.normal(0, 1, int(rng.integers(0, 6)))) for a in arms}
    style = {a: str(rng.choice(["scalp", "intraday"])) for a in arms}
    ceilings = {a: float(rng.uniform(0.02, 0.4)) for a in arms if rng.random() < 0.3}
    cold = {a for a, v in r.items() if not v}
    eq = ex.allocate(r, style, allocator="equal", ceilings=ceilings, cold=cold)
    th = ex.allocate(r, style, allocator="thompson", ceilings=ceilings, cold=cold, seed=seed)
    for s in set(style.values()):
        mine = [a for a in arms if style[a] == s]
        assert sum(eq[a] for a in mine) <= sum(th[a] for a in mine) + 1e-9
        assert sum(eq[a] for a in mine) <= sum(ex.equal_shares(mine, ceilings).values()) + 1e-9 <= 1 + 2e-9
        assert all(eq[a] <= min(ex.CAP_SHARE, ceilings.get(a, 1.0)) + 1e-9 for a in mine)


def test_the_thompson_bandit_stays_selectable_and_still_favours_the_winner(tmp_path):
    db = _db(tmp_path)
    results = {"W": 0.6, "L": -0.6, "F1": 0.0, "F2": 0.0, "F3": 0.0, "F4": 0.0}
    for arm, r in results.items():
        _evidence(db, arm, r)
    out = ex.learn(db, broker="icm", as_of=T0 + pd.Timedelta(days=3), arms=dict.fromkeys(results, "intraday"),
                   learning=(), spec_paths=(), allocator="thompson")
    w = out["weights"]
    assert w["W"] == pytest.approx(ex.CAP_SHARE) and w["W"] > w["L"]
    assert _detail(db, "W")["method"] == "thompson_nig_net_r_within_style"


def test_an_unknown_allocator_is_refused():
    with pytest.raises(ValueError, match="allocator"):
        ex.allocate({"A": [0.1]}, {"A": "scalp"}, allocator="greedy")      # type: ignore[arg-type]


def test_settings_ship_thompson_shares_with_the_meta_labeller_and_the_specialist_retrain_off():
    r = load_settings().research
    assert r.exploration.allocator == "thompson"     # ADR 0111 (2026-11-29): demo learns live; was equal
    assert r.exploration.meta_labeller is False
    assert r.specialist_retrain is False
    assert r.exploration.feature_snapshots is True and r.exploration.snapshot_max_decisions > 0


# ---------------------------------------------------------------------------------------------- item 2: H-62
@pytest.mark.parametrize(("allocator", "meta", "day", "retrain"), [
    ("equal", False, "2026-10-11", False),        # a Sunday, the meta-labeller retired: no retrain
    ("equal", True, "2026-10-11", True),          # switched back on: Sundays only, as before
    ("thompson", True, "2026-10-12", False),
])
def test_the_nightly_learner_reads_the_allocator_and_the_meta_labeller_switch_from_settings(allocator, meta, day,
                                                                                           retrain):
    s = load_settings()
    s = s.model_copy(update={"research": s.research.model_copy(update={
        "exploration": s.research.exploration.model_copy(update={"allocator": allocator, "meta_labeller": meta})})})
    opts = jobs.learner_options(s, pd.Timestamp(f"{day} 23:10", tz="UTC"))
    assert opts == {"allocator": allocator, "retrain": retrain}


# ---------------------------------------------------------------------------------------------- item 2: specialists
class _Pop:
    def __init__(self, member: Any) -> None:
        self.member, self.saved = member, False

    def ensure_founders(self, slot: Any) -> None:
        pass

    def active(self, *kinds: str) -> list[Any]:
        return [self.member]

    def save(self, path: Any) -> None:
        self.saved = True


def _retrain_ctx(tmp_path: Path, enabled: bool) -> Any:
    s = load_settings()
    s = s.model_copy(update={"research": s.research.model_copy(update={"specialist_retrain": enabled})})
    spec = SimpleNamespace(timeframe="1h", barriers_on_1m=False)
    member = SimpleNamespace(agent_id="tsmom-1h", family="tsmom", specialist=lambda: spec)
    return SimpleNamespace(settings=s, sync_bars=None, population=_Pop(member), state_dir=tmp_path,
                           models=SimpleNamespace(by_agent=lambda agent, kind: []))


def test_the_saturday_job_trains_no_new_challenger_once_the_specialist_retrain_is_retired(tmp_path, monkeypatch):
    """Review section 2 row 1: shadow AUC 0.44 on 145 closed trades, Brier 0.206 against 0.197 for the base rate, 0
    live agents, retrain stalled 25 days. The job still judges challengers already in shadow and saves the
    population; it fits nothing new."""
    decided: list[str] = []

    def decide(ctx: Any, agent: str, slot: Any) -> list[Any]:
        decided.append(agent)
        return []
    monkeypatch.setattr(jobs, "_decide_challengers", decide)

    def no_fit(*a: Any, **k: Any) -> None:
        raise AssertionError("a retired retrain must not walk forward")
    monkeypatch.setattr(jobs, "_walk_forward", no_fit)
    monkeypatch.setattr(jobs, "_walk_forward_seeds", no_fit)
    ctx = _retrain_ctx(tmp_path, enabled=False)
    out = jobs.saturday_retrain(ctx, pd.Timestamp("2026-11-14 06:00", tz="UTC"))
    assert out["tsmom-1h"]["retrain"].startswith("skipped: specialist retrain retired")
    assert decided == ["tsmom-1h"] and ctx.population.saved


def test_the_saturday_job_still_walks_forward_when_the_retrain_is_switched_back_on(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "_decide_challengers", lambda ctx, agent, slot: [])
    calls: list[Any] = []
    monkeypatch.setattr(jobs, "_walk_forward_seeds", lambda ctx, spec, slot, months, seeds: calls.append(spec))
    out = jobs.saturday_retrain(_retrain_ctx(tmp_path, enabled=True), pd.Timestamp("2026-11-14 06:00", tz="UTC"))
    assert len(calls) == 1 and out["tsmom-1h"]["retrain"] == "no model: not enough bars or candidates"


# ---------------------------------------------------------------------------------------------- PR #494 safety HIGH-1
def _seeded_results(edges: list[float]) -> list[Any]:
    """One ResearchResult per seed: four OOF rows, all taken, each seed's net R per row equal to its edge."""
    from goldbot.research.model import MetaLabelModel
    from goldbot.research.pipeline import ResearchResult
    ts = pd.date_range("2026-09-01", periods=4, freq="1D", tz="UTC")
    out = []
    for e in edges:
        oof = pd.DataFrame({"ts_utc": ts, "ts_exit": ts + pd.Timedelta(hours=6), "p_raw": 0.6, "p": 0.6,
                            "taken": True, "ret": e * 0.01, "risk": 0.01})
        out.append(ResearchResult(agent_id="tsmom-1h", n_candidates=4, n_folds=2, oof=oof, importance=None,
                                  feature_version="fv", model=MetaLabelModel(feature_names=["x"], feature_version="fv"),
                                  metrics={"fold_test_sizes": [2, 2], "walkforward": {"train_months": 12},
                                           "extra_cost_usd": 0.1}))
    return out


def _registry_retrain_ctx(tmp_path: Path, monkeypatch: Any, edges: list[float]) -> Any:
    from goldbot.research import run_manifest as rm
    from goldbot.research.model_registry import ModelRegistry
    from tests.test_run_manifest import git_repo
    monkeypatch.setattr(rm, "ROOT", git_repo(tmp_path / "repo"))       # a clean checkout: the trainer's code state
    monkeypatch.setattr(jobs, "_decide_challengers", lambda ctx, agent, slot: [])
    bars = pd.DataFrame({"ts_utc": pd.date_range("2026-09-01", periods=8, freq="1D", tz="UTC"), "close": 1.0})
    seen: list[list[int]] = []

    def seeded(ctx: Any, spec: Any, end: Any, months: int, seeds: list[int]) -> tuple[list[Any], pd.DataFrame, dict]:
        seen.append(list(seeds))
        return _seeded_results(edges), bars, {"d1": bars.iloc[:2]}
    monkeypatch.setattr(jobs, "_walk_forward_seeds", seeded)
    ctx = _retrain_ctx(tmp_path, enabled=True)
    ctx.models = ModelRegistry(tmp_path / "models")
    ctx.seen = seen
    return ctx


SAT_AFTER_CUTOFF = pd.Timestamp("2026-11-28 06:00", tz="UTC")


def test_a_saturday_retrain_challenger_carries_a_run_manifest_and_is_servable(tmp_path, monkeypatch):
    """PR #494 safety HIGH-1: from MANIFEST_REQUIRED_FROM a fitted challenger without a manifest is refused, so the
    retrain records one (seeds = seed_list(key), seed 0 served, a seed_stability verdict on the OOF rows)."""
    from goldbot.research import model_quality as mq
    assert SAT_AFTER_CUTOFF >= mq.MANIFEST_REQUIRED_FROM
    ctx = _registry_retrain_ctx(tmp_path, monkeypatch, [0.2, 0.1, 0.3, 0.15, 0.25])
    out = jobs.saturday_retrain(ctx, SAT_AFTER_CUTOFF)["tsmom-1h"]["retrain"]
    entry = ctx.models.get(out["challenger"])
    assert entry.manifest_id == out["manifest"] and entry.model_family == "C"
    assert ctx.models.serving_refusal(entry) is None
    assert set(ctx.models.shadow_models()) == {entry.version}       # it shadow-trades
    key = f"saturday_retrain|tsmom-1h|{SAT_AFTER_CUTOFF.isoformat()}"
    assert ctx.seen == [mq.seed_list(key)]


def test_a_saturday_retrain_whose_seeds_disagree_registers_no_challenger_and_says_why(tmp_path, monkeypatch):
    """A challenger the serving rule refuses would block every later retrain ("a challenger is still in shadow")
    without ever shadow-trading; the retrain reports the refusal instead and tries again next week."""
    ctx = _registry_retrain_ctx(tmp_path, monkeypatch, [0.2, 0.1, -0.3, 0.15, 0.25])
    out = jobs.saturday_retrain(ctx, SAT_AFTER_CUTOFF)["tsmom-1h"]["retrain"]
    assert out.startswith("no challenger: the serving rule refuses it") and "seed_stability failed" in out
    assert ctx.models.entries == []


def test_a_saturday_retrain_that_cannot_record_its_manifest_says_so(tmp_path, monkeypatch):
    from goldbot.research import run_manifest as rm
    ctx = _registry_retrain_ctx(tmp_path, monkeypatch, [0.2, 0.1, 0.3, 0.15, 0.25])
    monkeypatch.setattr(rm, "ROOT", tmp_path / "not-a-checkout")
    out = jobs.saturday_retrain(ctx, SAT_AFTER_CUTOFF)["tsmom-1h"]["retrain"]
    assert out.startswith("no challenger: the run manifest could not be recorded")
    assert ctx.models.entries == []


def test_the_retrain_edge_counts_untaken_rows_as_zero():
    """Quant LOW (round 3): mean net R per scored OOF row, 0 where the model does not trade."""
    from goldbot.research.pipeline import ResearchResult
    oof = pd.DataFrame({"p_raw": [0.6, 0.6, 0.4, 0.4], "taken": [True, True, False, False],
                        "ret": [0.01, 0.01, -0.01, -0.01], "risk": [0.01] * 4})
    res = ResearchResult(agent_id="a", n_candidates=4, n_folds=1, oof=oof, metrics={}, feature_version="fv",
                         importance=None)
    assert jobs._net_edge(res) == pytest.approx(0.5)


def test_the_retrain_data_version_covers_the_context_bars_in_a_fixed_order():
    """Quant LOW (round 3): the fit reads the decision bars and its context timeframes; all of them are hashed."""
    ts = pd.date_range("2026-09-01", periods=4, freq="1h", tz="UTC")
    dec = pd.DataFrame({"ts_utc": ts, "close": [1.0, 2.0, 3.0, 4.0]})
    h4 = pd.DataFrame({"ts_utc": ts[:2], "close": [1.0, 2.0]})
    d1 = pd.DataFrame({"ts_utc": ts[:1], "close": [1.0]})
    v = jobs._data_version("1h", dec, {"h4": h4, "d1": d1})
    assert v.startswith("store:bars_1h+d1+h4:")
    assert v == jobs._data_version("1h", dec, {"d1": d1, "h4": h4})                 # key order does not matter
    assert v != jobs._data_version("1h", dec, {"h4": h4, "d1": d1.assign(close=[9.0])})
    assert v != jobs._data_version("1h", dec, {"h4": h4})
