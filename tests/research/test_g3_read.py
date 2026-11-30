"""The G3 read kit (scripts/research/g3_read.py; docs/research/prereg-2026-11-26-g3-read.md). Synthetic aux.db written
the way the nightly jobs write it (tests/test_self_retrain.py helpers); the route-A statistics on pure frames."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import pandas as pd
import pytest
import yaml

from goldbot.data import holdout_guard as G
from goldbot.db.connection import Database
from goldbot.research import self_retrain as sr
from goldbot.research.autodisc.stats import stationary_bootstrap_indices
from goldbot.research.exploration_data import model_cutoff
from tests.test_self_retrain import DAYS, PER_DAY, START, _ctx, _feats, _populate, _Trials, _write

pytestmark = pytest.mark.usefixtures("unknown_arms_are_gold", "_test_arms_prenamed")
ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("g3_read", ROOT / "scripts" / "research" / "g3_read.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["g3_read"] = mod            # pydantic resolves the records' annotations through sys.modules
    spec.loader.exec_module(mod)
    return mod


g3 = _load()


@pytest.fixture
def _test_arms_prenamed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sr, "PRENAMED", (*sr.PRENAMED, "A", "N"))


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database.open(tmp_path, "aux")


def _route_a_file(tmp_path: Path, *arms: dict[str, Any], closed_on: str = "2026-12-06") -> Path:
    p = tmp_path / "route_a.yaml"
    p.write_text(yaml.safe_dump({"closed_on": closed_on, "arms": list(arms)}))
    return p


def _arm(arm_id: str = "A", twin: str = "C", **kw: Any) -> dict[str, Any]:
    return {"arm_id": arm_id, "broker": "icm", "card": "docs/research/x.md", "merge_sha": "abc123",
            "merged_utc": START.isoformat(), "twin_id": twin, **kw}


def _factory(tmp_path: Path) -> Any:
    return lambda _state, _root: _ctx(tmp_path, _Trials())


def _walk(tree: Any, path: str = "") -> list[tuple[str, Any]]:
    if isinstance(tree, dict):
        return [x for k, v in tree.items() for x in [(f"{path}/{k}", k), *_walk(v, f"{path}/{k}")]]
    if isinstance(tree, list):
        return [x for i, v in enumerate(tree) for x in _walk(v, f"{path}[{i}]")]
    return [(path, tree)]


# ---------------------------------------------------------------------------------------------- counts mode
def test_counts_mode_prints_per_arm_counts_against_the_floors_and_never_an_outcome(db, tmp_path, capsys):
    _populate(db)
    cut = START + pd.Timedelta(days=DAYS + 1)
    rc = g3.main(["--counts", "--state-dir", str(tmp_path), "--cutoff", cut.isoformat(), "--route-a",
                  str(_route_a_file(tmp_path, _arm())), "--project", (cut + pd.Timedelta(days=7)).isoformat()],
                 ctx_factory=_factory(tmp_path))
    text = capsys.readouterr().out
    out = json.loads(text)
    assert rc == 0
    leaves = _walk(out)
    assert not [p for p, v in leaves if isinstance(v, float)], "a float is never printed in counts mode"
    assert not [p for p, v in leaves if str(v) in g3.OUTCOME_KEYS], "no outcome key is printed in counts mode"
    for label in ("0.9", "-1.1", "1.0", "-0.1"):          # the synthetic r2 values (+-1 - 0.1) and the r1 offset
        assert label not in text
    a = out["route_a"]["A"]
    assert (a["n_arm_candidates"], a["n_twin_candidates"], a["n_paired_days"]) == (DAYS * PER_DAY, DAYS * PER_DAY,
                                                                                   DAYS)
    assert a["insufficient"] is None and out["floors_route_a"] == {"n_arm_candidates": 100, "n_paired_days": 30}
    assert out["floors_route_b"] == {"n_oos": 200, "n_kept": 100, "n_days": 10, "n_control": 50}
    b = out["route_b"]["icm"]["arms"]["A"]
    assert b["n_rows"] == DAYS * PER_DAY and b["n_oos"] > 0 and b["prenamed"] is True
    proj = b["projected"][f"{cut + pd.Timedelta(days=7):%Y-%m-%d}"]
    assert proj["n_oos"] >= b["n_oos"] and isinstance(proj["meets_floors"], bool)


def test_counts_refuse_any_float_or_outcome_key_before_printing():
    g3.assert_counts_only({"a": {"n_oos": 3, "ok": True, "day": "2026-12-04", "x": None}})
    with pytest.raises(ValueError, match="float"):
        g3.assert_counts_only({"a": [1, 2.5]})
    with pytest.raises(ValueError, match="outcome key"):
        g3.assert_counts_only({"a": {"mean_kept": 1}})
    with pytest.raises(ValueError, match="float"):
        g3.assert_counts_only({"a": np.float64(0.1)})


def test_counts_after_the_reads_data_cutoff_are_refused(db, tmp_path):
    with pytest.raises(ValueError, match="after the read's data cutoff"):
        g3.counts(db, _ctx(tmp_path, _Trials()), cutoff=g3.READ_CUTOFF + pd.Timedelta(minutes=1), route_a_set=None)


def test_the_projection_is_linear_in_the_last_ten_days_rate_and_stops_at_the_arms_end():
    now = {"n_oos": 100, "n_kept": 60, "n_days": 8, "n_control": 20}
    rate = {"rows": 50, "days": 10, "control": 30}
    cut = pd.Timestamp("2026-12-04 21:00", tz="UTC")
    p = g3.project_counts(now, rate, cutoff=cut, target=cut + pd.Timedelta(days=20), end=None)
    assert p == {"n_oos": 200, "n_kept": 120, "n_days": 28, "n_control": 80, "meets_floors": True}
    q = g3.project_counts(now, rate, cutoff=cut, target=cut + pd.Timedelta(days=20), end=cut + pd.Timedelta(days=10))
    assert q["n_oos"] == 150 and q["meets_floors"] is False


# ---------------------------------------------------------------------------------------------- the holdout
@pytest.mark.parametrize("start", [pd.Timestamp("2026-03-02 08:00", tz="UTC"),       # inside the holdout
                                   pd.Timestamp("2025-06-02 08:00", tz="UTC"),       # the confirm window
                                   pd.Timestamp("2026-09-30 23:30", tz="UTC")],      # its last minutes
                         ids=["holdout", "confirm-window", "holdout-last-day"])
def test_a_row_decided_before_2026_10_01_is_refused_never_read(db, tmp_path, start):
    _populate(db, days=3)
    _write(db, arm="A", day=0, k=PER_DAY, r=1.0, x=_feats(np.random.default_rng(0)),    # a fresh id, decided at `start`
           start=start - pd.Timedelta(minutes=30 * PER_DAY))
    ctx = _ctx(tmp_path, _Trials())
    with pytest.raises(G.HoldoutSealed, match="refused"):
        g3.counts(db, ctx, cutoff=START + pd.Timedelta(days=5), route_a_set=None)
    with pytest.raises(G.HoldoutSealed, match="refused"):
        g3.route_a_rows(db, g3.TwinnedArm.model_validate(_arm()), cutoff=START + pd.Timedelta(days=5), held=(),
                        capped=())


def test_an_arm_whose_card_merged_after_the_close_is_not_eligible():
    with pytest.raises(ValueError, match="after the 2026-12-06 close"):
        g3.TwinnedArm.model_validate(_arm(merged_utc="2026-12-07T00:00:00Z"))
    g3.TwinnedArm.model_validate(_arm(merged_utc="2026-12-06T23:59:00Z"))


# ---------------------------------------------------------------------------------------------- route A
def _units(rng: np.random.Generator, *, days: int, shift: float, arm_mean: float = 0.2, per_day: int = 5
           ) -> tuple[pd.DataFrame, pd.DataFrame]:
    sd = [f"2026-11-{1 + d // 30:02d}-{d % 30:02d}" for d in range(days)]       # ordered, distinct ids
    a = pd.DataFrame({"session_day": np.repeat(sd, per_day), "r": rng.normal(arm_mean, 0.5, days * per_day)})
    t = pd.DataFrame({"session_day": np.repeat(sd, per_day), "r": rng.normal(arm_mean - shift, 0.5, days * per_day)})
    return a, t


def _snap(units: dict[str, tuple[pd.DataFrame, pd.DataFrame]]) -> dict[str, Any]:
    return {k: g3.route_a_counts(a, t) for k, (a, t) in units.items()}


def test_the_stationary_bootstrap_is_the_autodisc_walk_on_one_stream_seeded_20270115():
    d = np.random.default_rng(1).normal(size=37)
    want = d[stationary_bootstrap_indices(37, 500, 5.0, g3.SEED_A)].mean(axis=1)
    got = g3.stationary_means(d, np.random.default_rng(g3.SEED_A), boot=500)
    assert np.allclose(got, want)
    assert (g3.SEED_A, g3.MEAN_BLOCK, g3.BOOT_A, g3.ALPHA_A, g3.CLIP_R) == (20270115, 5.0, 10_000, 0.025, 10.0)


def test_d_t_is_the_arm_minus_twin_day_mean_on_shared_days_only_in_day_order():
    a = pd.DataFrame({"session_day": ["d2", "d1", "d1", "d3"], "r": [3.0, 1.0, 2.0, 9.0]})
    t = pd.DataFrame({"session_day": ["d1", "d2", "d4"], "r": [0.5, 1.0, 7.0]})
    assert g3.paired_days(a, t).tolist() == [1.0, 2.0]


def test_a_clear_excess_passes_and_its_p_is_one_over_b_plus_one_when_no_draw_is_at_or_below_zero():
    units = {"A": _units(np.random.default_rng(2), days=40, shift=1.0)}
    out = g3.route_a(units, snapshot=_snap(units), boot=2000)
    assert out["passed"] == ["A"] and out["arms"]["A"]["p_raw"] == pytest.approx(1 / 2001)
    assert g3.route_a(units, snapshot=_snap(units), boot=2000) == out          # deterministic


def test_insufficient_is_decided_from_the_snapshot_books_no_k_and_computes_no_outcome():
    units = {"A": _units(np.random.default_rng(2), days=40, shift=1.0)}
    snap = {"A": {"n_arm_candidates": 200, "n_paired_days": 29}}
    out = g3.route_a(units, snapshot=snap)
    assert out["arms"]["A"] == {"status": "insufficient", "reason": "n_paired_days 29 < 30", "k": 0}
    assert out["k"] == 0 and out["passed"] == []
    assert g3.route_a(units, snapshot={})["arms"]["A"]["reason"] == "not in the 01-10 counts snapshot"


def test_beating_a_losing_twin_while_losing_is_not_a_pass():
    units = {"A": _units(np.random.default_rng(3), days=40, shift=1.0, arm_mean=-0.3)}
    out = g3.route_a(units, snapshot=_snap(units), boot=2000)
    assert out["passed"] == [] and "arm mean net R" in out["arms"]["A"]["reason"]
    assert out["arms"]["A"]["p_holm"] <= g3.ALPHA_A


def test_holm_runs_across_the_eligible_arms_and_a_retired_arm_stays_in_the_family_as_a_fail():
    rng = np.random.default_rng(4)
    units = {"A": _units(rng, days=40, shift=0.15), "B": _units(rng, days=40, shift=1.0)}
    alone = g3.route_a({"A": units["A"]}, snapshot=_snap(units), boot=2000)["arms"]["A"]
    both = g3.route_a({**units, "R": units["B"]}, snapshot=_snap({**units, "R": units["B"]}), retired={"R"},
                      boot=2000)
    assert both["k"] == 3 and both["arms"]["R"]["status"] == "fail"
    assert both["arms"]["A"]["p_holm"] >= 2 * alone["p_raw"] - 1e-12 or both["arms"]["A"]["p_holm"] == 1.0
    assert "R" not in both["passed"]


def test_route_a_rows_are_clipped_at_ten_r_and_kept_in(db):
    rng = np.random.default_rng(5)
    for k in range(3):
        _write(db, arm="A", day=0, k=k, r=25.0 if k == 0 else -30.0 if k == 1 else 0.5, x=_feats(rng))
    a, _ = g3.route_a_rows(db, g3.TwinnedArm.model_validate(_arm()), cutoff=START + pd.Timedelta(days=2), held=(),
                           capped=())
    assert sorted(a["r"].tolist()) == [-10.0, 0.5, 10.0]


# ---------------------------------------------------------------------------------------------- the verdict
def test_exactly_one_verdict_and_both_routes_passing_reads_continue_b():
    assert [g3.verdict(a, b) for a, b in [(True, True), (True, False), (False, True), (False, False)]] == \
        ["CONTINUE-B", "CONTINUE-A", "CONTINUE-B", "MAINTENANCE"]
    assert set(g3.VERDICTS) == {"CONTINUE-A", "CONTINUE-B", "MAINTENANCE"}


def test_the_verdict_is_refused_before_2027_01_15_12_00_utc_and_computes_nothing(db, tmp_path, monkeypatch):
    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("an outcome was computed before the read")
    monkeypatch.setattr(g3, "route_a", boom)
    monkeypatch.setattr(g3, "route_b", boom)
    with pytest.raises(PermissionError, match="refused"):
        g3.read(db, _ctx(tmp_path, _Trials()), route_a_set=g3.RouteASet(closed_on="2026-12-06"), snapshot={},
                now=g3.READ_AT - pd.Timedelta(minutes=1))
    with pytest.raises(SystemExit):                                      # the CLI: the card fixes the cutoff
        g3.main(["--verdict", "--state-dir", str(tmp_path), "--cutoff", "2026-12-04"])


def test_a_carded_arm_beating_its_twin_reads_continue_a_and_a_missed_route_b_run_does_not_count(db, tmp_path):
    _populate(db)                                  # arm A: +0.21 R a candidate; control C: -0.1 R (twin here)
    ctx = _ctx(tmp_path, _Trials())
    ras = g3.RouteASet.model_validate({"closed_on": "2026-12-06", "arms": [_arm()]})
    snap = g3.counts(db, ctx, cutoff=g3.READ_CUTOFF, route_a_set=ras)
    out = g3.read(db, ctx, route_a_set=ras, snapshot=snap, now=g3.READ_AT)
    assert out["route_a"]["passed"] == ["A"] and out["route_a"]["k"] == 1
    assert out["route_b"]["passed"] is False and "no sr-v2 run" in out["route_b"]["reason"]
    assert out["verdict"] == "CONTINUE-A" and out["errors"] == {}


def test_evidence_that_cannot_be_produced_reads_maintenance(db, tmp_path):
    _populate(db, days=3)
    ras = g3.RouteASet.model_validate({"closed_on": "2026-12-06", "arms": [_arm()]})
    out = g3.read(db, _ctx(tmp_path, _Trials()), route_a_set=ras, snapshot={"cutoff": "wrong"}, now=g3.READ_AT)
    assert out["verdict"] == "MAINTENANCE" and "snapshot" in out["errors"]["route_a"]


def _two_runs(tmp_path: Path, db: Database) -> pd.Timestamp:
    """Arm A passes in two consecutive weekly job runs (sr-v2): ACTIVE after the second. Returns its cutoff."""
    from goldbot.ops.jobs import self_retrain
    _populate(db)
    slot1 = START + pd.Timedelta(days=DAYS + 6, hours=7)          # a Sunday 15:00 after the data
    self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: slot1), slot1)
    _populate(db, day_from=DAYS, days=7)
    slot2 = slot1 + pd.Timedelta(days=7)
    self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: slot2), slot2)
    return model_cutoff(slot2)[0]


def test_route_b_passes_only_when_the_stored_active_model_reproduces_and_fails_closed_on_a_failed_run(
        db, tmp_path, monkeypatch):
    cut = _two_runs(tmp_path, db)
    ctx = _ctx(tmp_path, _Trials())
    res = g3.route_b(db, ctx, cutoff=cut)
    assert res["passed"] is True and [a["arm"] for a in res["reproduced"]] == ["A"]
    assert res["runs"]["icm"] == {"run_id": res["runs"]["icm"]["run_id"], "status": "ok", "k_ok": True}
    real = sr.decide                                   # the re-derived decision differs: the stored one does not count
    monkeypatch.setattr(sr, "decide", lambda reads, *, serve: {k: v | {"status": "shadow"}
                                                               for k, v in real(reads, serve=serve).items()})
    res = g3.route_b(db, ctx, cutoff=cut)
    assert res["passed"] is False and res["active"] and res["reproduced"] == []
    monkeypatch.setattr(sr, "decide", real)
    with db.write() as conn:                           # a failed broker read of the run: fail closed
        conn.execute("UPDATE self_retrain_runs SET status = 'error' WHERE cutoff_ns = ?", (int(cut.value),))
    res = g3.route_b(db, ctx, cutoff=cut)
    assert res["passed"] is False and "fail closed" in res["reason"]


def test_route_b_refuses_a_module_that_is_not_the_signed_sr_v2(db, tmp_path, monkeypatch):
    monkeypatch.setattr(sr, "SPEC_VERSION", "sr-v9")
    with pytest.raises(RuntimeError, match="not the signed sr-v2"):
        g3.route_b(db, _ctx(tmp_path, _Trials()))
