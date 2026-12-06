"""The scheduler's jobs end to end against a synthetic store: nightly cost table + classifier from logged ticks and
fills, the Saturday retrain's challenger -> shadow -> promotion cycle, and one bounded research month."""
import json
from pathlib import Path

import pandas as pd
import pytest

from goldbot.config import load_settings
from goldbot.data.quality import check_bars
from goldbot.data.resample import resample_bars, ticks_to_1m
from goldbot.data.store import Store
from goldbot.data.synthetic import synthetic_ticks
from goldbot.engine.shadow import ShadowBook
from goldbot.execution.costs import CostTable
from goldbot.ops.accounts import Account
from goldbot.ops.jobs import (
    JOBS,
    JobContext,
    attribution,
    build_scheduler,
    label_grid,
    make_trial_runner,
    nightly_costs,
    saturday_retrain,
)
from goldbot.research.model_registry import ModelRegistry
from goldbot.research.population import Population, founder_base
from goldbot.research.promotion import PerfStats
from goldbot.research.registry import TrialRegistry, quarter_of
from goldbot.specialists import SPECIALISTS
from goldbot.specialists.base import AgentIdentity

pytestmark = pytest.mark.integration

# the research cost treatment a row records: only then does its gate pass count (registry.gate_pass_counts)
COSTS = {"swap": {"long_usd_per_lot": -60.0, "short_usd_per_lot": 20.0}, "cost_source": "PRIORS ONLY: test"}
ACC = Account(account_id="icm-demo", broker="icm", mode="demo", server="ICMarketsSC-Demo", login=None, terminal_path="",
              server_tz="Europe/Athens", symbol="XAUUSD", magic_base=260100, enabled=True)


@pytest.fixture(scope="module")
def bars_store(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("data")
    store = Store(root)
    b1, _ = check_bars(ticks_to_1m(synthetic_ticks("2022-10-01", "2025-10-01", ticks_per_minute=1, seed=11)))
    store.append("bars_1m", b1, source="synthetic")
    for tf in ("15m", "1h", "4h", "1d"):
        store.append(f"bars_{tf}", resample_bars(b1, tf), source="synthetic")
    return root


def _ctx(root: Path, tmp_path: Path, **research) -> JobContext:
    s = load_settings()
    if research:
        s = s.model_copy(update={"research": s.research.model_copy(update=research)})
    return JobContext(settings=s, store=Store(root), state_dir=tmp_path, models=ModelRegistry(tmp_path / "models"),
                      trials=TrialRegistry(tmp_path / "trials.jsonl"), accounts=[ACC],
                      population=Population(tmp_path / "population.json"))


def test_nightly_costs_from_logged_ticks_and_fills(tmp_path):
    store = Store(tmp_path / "data")
    ticks = synthetic_ticks("2025-09-22", "2025-09-27", ticks_per_minute=4, seed=3)
    store.append("ticks", ticks[["ts_utc", "bid", "ask"]], source="icm-demo", dedupe=False)
    fills = pd.DataFrame({"ts_utc": pd.date_range("2025-09-23 09:00", periods=60, freq="3min", tz="UTC"),
                          "client_order_id": [f"o{i}" for i in range(60)], "side": 1, "requested": 2400.0, "filled": 2400.04,
                          "order_type": "market", "commission": 0.0})
    store.append("fills", fills, source="icm-demo", dedupe=False)
    ctx = _ctx(tmp_path / "data", tmp_path)
    friday = pd.Timestamp("2025-09-26 23:10", tz="UTC")
    out = nightly_costs(ctx, friday)
    row = out["icm-demo"]
    assert row["ticks"] == len(ticks) and row["fills"] == 60
    table = CostTable.load(tmp_path / "costs_icm-demo.json")
    assert table is not None and set(table.spread) >= {"london", "newyork"}
    assert not table.slippage["london:market"].from_prior and table.slippage["london:market"].mean == pytest.approx(0.04)
    assert table.commission_per_lot_side_usd == 4.0         # the settings prior for ICM (3.5 until 2026-11-07)
    # Friday's run also classifies the account (persisted for the engine and the dashboard)
    assert row["account_class"] in {"raw", "standard", "unknown"}
    assert json.loads((tmp_path / "classifier_icm-demo.json").read_text())["class"] == row["account_class"]


@pytest.fixture
def servable_refits(tmp_path, monkeypatch):
    """The Saturday refit records its run manifest from a clean checkout, and every seed reads a positive OOF edge:
    synthetic bars carry no edge by construction, so the seed_stability verdict would refuse every refit and there
    would be no lifecycle to test. The manifest, the verdict and the serving rule themselves run for real (the edge
    rule is covered by tests/test_ml_review_cleanup.py)."""
    from goldbot.ops import jobs
    from goldbot.research import run_manifest as rm
    from tests.test_run_manifest import git_repo
    monkeypatch.setattr(rm, "ROOT", git_repo(tmp_path / "repo"))
    monkeypatch.setattr(jobs, "_net_edge", lambda res: 0.1)


def test_retrain_challenger_shadow_promotion_cycle(bars_store, tmp_path, servable_refits):
    ctx = _ctx(bars_store, tmp_path, specialist_retrain=True)   # the retired retrain, switched on
    sat = pd.Timestamp("2025-09-27 06:00", tz="UTC")
    founder = AgentIdentity(family="session_open", config=dict(SPECIALISTS["session_open"].default_config)).agent_id
    first = saturday_retrain(ctx, sat)[founder]
    version = first["retrain"]["challenger"]
    entry = ctx.models.get(version)
    # PR #494 safety HIGH-1: the refit carries its run manifest, so the serving rule admits it whatever the date
    assert entry.status == "challenger" and entry.manifest_id == first["retrain"]["manifest"]
    assert ctx.models.serving_refusal(entry) is None and version in ctx.models.shadow_models()
    # a challenger in shadow blocks the next retrain from replacing it
    nxt = saturday_retrain(ctx, sat + pd.Timedelta(weeks=1))[founder]
    assert nxt["retrain"].startswith("skipped") and nxt["challengers"][0]["action"] == "waiting"
    # the shadow book reports a record that passes every gate -> automatic promotion; the engine can load it
    bt = PerfStats.model_validate(ctx.models.get(version).backtest)
    good = PerfStats(n_trades=max(bt.n_trades, 60), sharpe_ann=max(bt.sharpe_ann, 1.0), hit_rate=bt.hit_rate,
                     max_dd=bt.max_dd * 0.5, trades_per_week=bt.trades_per_week, weeks=6.0, n_clusters=60)
    (tmp_path / f"shadow_{version}.json").write_text(good.model_dump_json())
    third = saturday_retrain(ctx, sat + pd.Timedelta(weeks=6))[founder]
    # ADR 0106 decisions 2 and 6: a record that passes the shadow gates is not promoted until the job supplies the
    # paired read against the live model and the as-if real-money read; until then the challenger waits (fail closed,
    # never retired for evidence it has not been given)
    assert third["challengers"][0]["action"] == "waiting"
    assert ctx.models.get(version).status == "challenger"
    ctx.models.promote(version, now=sat + pd.Timedelta(weeks=6), note="test: promoted by hand")
    assert ModelRegistry(tmp_path / "models").champion_models()[founder].feature_names
    # the founder exists in the population and the dashboard's league table was written
    assert founder in ctx.population.members and (tmp_path / "agents.json").exists()
    fourth = saturday_retrain(ctx, sat + pd.Timedelta(weeks=7))[founder]
    assert "challenger" in fourth["retrain"]                # a fresh challenger starts its own shadow period


@pytest.fixture(scope="module")
def long_bars_store(tmp_path_factory) -> Path:
    """Six years of 4h and 1d bars: the 4h window trains on 48 months before its first 6-month test fold."""
    root = tmp_path_factory.mktemp("data_long")
    store = Store(root)
    b1, _ = check_bars(ticks_to_1m(synthetic_ticks("2019-09-01", "2025-10-01", ticks_per_minute=1, seed=11)))
    for tf in ("4h", "1d"):
        store.append(f"bars_{tf}", resample_bars(b1, tf), source="synthetic")
    return root


def test_a_4h_agent_retrains_into_a_challenger(long_bars_store, tmp_path, servable_refits):
    # settings.walkforward["4h"] (48/6/6, proposal P4): the Saturday retrain trains a 4h shadow agent into a challenger
    # on 4h bars with daily context, instead of skipping it as it did when only 15m and 1h had windows
    ctx = _ctx(long_bars_store, tmp_path, specialist_retrain=True)
    sat = pd.Timestamp("2025-09-27 06:00", tz="UTC")
    ctx.population.ensure_founders(sat - pd.Timedelta(days=30))
    for founder in ctx.population.members.values():
        founder.status = "retired"                    # this test trains only the 4h agent (15m/1h are covered above)
    m = ctx.population.spawn_founder("tsmom", founder_base("tsmom", "4h"), sat - pd.Timedelta(days=1),
                                     gap_id="uncovered_timeframe:tsmom:4h", origin="tsmom default on 4h")
    out = saturday_retrain(ctx, sat)
    assert set(out) - {"bars_synced"} == {m.agent_id}
    rt = out[m.agent_id]["retrain"]
    assert isinstance(rt, dict), rt
    entry = ctx.models.get(rt["challenger"])
    assert entry.status == "challenger" and entry.agent_id == m.agent_id and entry.family == "tsmom"
    folds = int(entry.notes[0].split()[1])            # "walk-forward N folds, M candidates"
    assert folds >= 1 and m.specialist().timeframe == "4h"
    # trained on 4h bars with daily context only (features.mtf.context_tfs("4h") == ["1d"]), as the engine serves it
    names = ctx.models.load(entry).feature_names
    assert any(f.startswith("d1_") for f in names) and not any(f.startswith(("h1_", "h4_")) for f in names)


def test_label_grid_is_the_26_neighbours_of_the_base():
    grid = label_grid({"target_atr": 1.5, "stop_atr": 1.0, "max_bars": 16}, 0.25)
    assert len(grid) == 26 and {"target_atr": 1.5, "stop_atr": 1.0, "max_bars": 16} not in grid
    assert {g["max_bars"] for g in grid} == {12, 16, 20}


def test_build_scheduler_registers_every_job(tmp_path):
    ctx = _ctx(tmp_path / "data", tmp_path)
    sch = build_scheduler(ctx, clock=lambda: pd.Timestamp("2026-10-02 12:00", tz="UTC"))
    nxt = {k: v["next_slot"] for k, v in sch.status()["jobs"].items()}
    assert nxt == {"nightly_costs": "2026-10-02T23:10:00+00:00", "cost_refresh_check": "2026-10-03T00:05:00+00:00",
                   "saturday_retrain": "2026-10-03T06:00:00+00:00",
                   "tournament": "2026-10-03T12:00:00+00:00", "research_director": "2026-10-03T12:30:00+00:00",
                   "model_watch": "2026-10-02T23:30:00+00:00",
                   "calendar_archive": "2026-10-03T06:10:00+00:00",
                   "recalibrate": "2026-10-03T11:30:00+00:00", "drift_watch": "2026-10-02T23:40:00+00:00",
                   "feed_reconcile": "2026-10-02T23:20:00+00:00", "broker_m1_copy": "2026-10-02T23:55:00+00:00",
                   "broker_ledger": "2026-10-02T23:25:00+00:00",
                   "backup": "2026-10-02T22:15:00+00:00", "restore_drill": "2026-10-04T10:00:00+00:00",
                   "attribution": "2026-10-02T23:50:00+00:00", "tick_record": "2026-10-02T21:10:00+00:00",
                   "tick_record_winter": "2026-10-02T22:10:00+00:00",
                   "calendar_archive_sunday": "2026-10-04T18:00:00+00:00",
                   "limits_job": "2026-10-02T23:05:00+00:00", "daily_review": "2026-10-03T06:15:00+00:00",
                   "loop_check": "2026-10-03T07:05:00+00:00", "registry_outbox": "2026-10-03T10:20:00+00:00",
                   "findings_check": "2026-10-03T07:15:00+00:00",
                   "tva_scores": "2026-10-02T23:35:00+00:00",
                   "har_days": "2026-10-02T22:05:00+00:00", "har_days_retry": "2026-10-02T22:35:00+00:00",
                   "journal_compact": "2026-10-03T03:40:00+00:00", "weekly_review": "2026-10-03T13:00:00+00:00",
                   "monthly_review": "2026-10-03T06:30:00+00:00", "swap_reconcile": "2026-10-02T23:45:00+00:00",
                   "news_coverage": "2026-10-03T06:05:00+00:00", "long_history_refresh": "2026-10-02T21:40:00+00:00",
                   "arm_lifecycle": "2026-10-03T06:25:00+00:00", "twin_report": "2026-10-03T06:40:00+00:00",
                   "discovery_nightly": "2026-10-03T01:00:00+00:00",
                   "self_retrain": "2026-10-04T15:00:00+00:00",
                   "monthly_walkforward": "2026-11-01T04:30:00+00:00",
                   "sr_v4_cost_inputs": "2026-10-04T21:05:00+00:00",
                   "sr_v4_cost_inputs_summer": "2026-10-04T20:05:00+00:00",
                   "sr_v4_harm": "2026-10-03T00:20:00+00:00",
                   "rl_update": "2026-10-02T21:15:00+00:00",
                   "rl_shadow": "2026-10-02T21:05:00+00:00",
                   "rl_targets": "2026-10-02T21:10:00+00:00"}


def test_build_scheduler_drops_the_state_of_a_job_no_longer_in_jobs(tmp_path):
    """A job retired with ADR 0066 (agents_daily, tv_reconcile) must not stay in health as job:<name> forever."""
    from goldbot.ops.scheduler import Schedule, Scheduler
    ctx = _ctx(tmp_path / "data", tmp_path)
    def clock() -> pd.Timestamp:
        return pd.Timestamp("2026-10-02 12:00", tz="UTC")
    old = Scheduler(ctx.state_dir / "scheduler.json", clock=clock)
    old.add("agents_daily", Schedule(kind="daily", at="06:00"), lambda slot: None)
    sch = build_scheduler(ctx, clock=clock)
    assert set(sch.state) == set(JOBS)


def test_research_analyst_trial_is_recorded_in_the_registry(bars_store, tmp_path):
    ctx = _ctx(bars_store, tmp_path)
    runner = make_trial_runner(ctx, now=lambda: pd.Timestamp("2025-09-30", tz="UTC"))
    # a looser filter keeps enough candidates for a fold on three synthetic years (a tighter one would not)
    out = runner("session_open", {"asia_range_max_atr_d": 1.2}, "research analyst, hypothesis abc: looser filter")
    assert out["trial"] == 1 and out["n_folds"] >= 1 and "model_filtered" in out
    assert "gates" in out and out["gates"]["passed"] is False and out["rule_only"]["gross"]["n"] > 0
    row = ctx.trials._rows()[0]
    assert row["config"]["asia_range_max_atr_d"] == 1.2 and row["rationale"].startswith("research analyst")
    assert row["budget_quarter"] == quarter_of()                     # rows are charged to the quarter they are written in
    # the quarter's pre-registered budget is enforced for the analyst too
    capped = make_trial_runner(_ctx(bars_store, tmp_path, trial_budget_quarter=1), now=lambda: pd.Timestamp("2025-09-30", tz="UTC"))
    assert "trial budget exceeded" in capped("session_open", {}, "one too many")["error"]


def test_attribution_job_writes_the_report_from_the_shadow_book_and_changes_nothing_else(bars_store, tmp_path,
                                                                                        monkeypatch):
    from goldbot.ops import jobs
    monkeypatch.setattr(jobs, "EVIDENCE_START_UTC", None)   # 2025 bars predate H-52's cut (tested in test_attribution)
    ctx = _ctx(bars_store, tmp_path)
    slot = pd.Timestamp("2025-09-30 23:50", tz="UTC")
    book = ShadowBook(tmp_path)
    book.track("tsmom-g0-0123456789-v1", slot - pd.Timedelta(days=30))
    for i in range(12):
        t = book.open_trade(version="tsmom-g0-0123456789-v1", agent_id="tsmom-g0-0123456789", side=1,
                            bar_ts=slot - pd.Timedelta(days=20 - i, hours=14), entry=2400.0, atr_usd=10.0,
                            target_atr=2.0, stop_atr=1.0, max_bars=4, p=0.6, timeframe="1h", threshold=0.55)
        assert t is not None
        t.exit_ts, t.exit, t.barrier, t.ret = t.entry_ts + pd.Timedelta(hours=2), 2410.0, "time", 10.0 / 2400.0
        book.books[t.version].open.remove(t)
        book.books[t.version].closed.append(t)
    book.save(slot)
    before = {p.name for p in tmp_path.iterdir()}
    out = attribution(ctx, slot)
    assert out["taken"] == 12 and out["verdict"] == "noise" and out["costs"].startswith("settings priors")
    assert {p.name for p in tmp_path.iterdir()} - before == {"attribution.json", "attribution.md"}
    report = json.loads((tmp_path / "attribution.json").read_text())
    assert set(report["breakdowns"]["regime"]) <= {"low", "mid", "high"}       # 1h bars in the store give a regime
    assert report["live"]["icm-demo"]["fills"] == 0
