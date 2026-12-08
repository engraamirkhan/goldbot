"""The G3 read kit (scripts/research/g3_read.py; docs/research/prereg-2026-11-26-g3-read.md). Synthetic aux.db written
the way the nightly jobs write it (tests/test_self_retrain.py helpers); the route-A statistics on pure frames."""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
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
from tests.test_self_retrain import (
    DAYS,
    PER_DAY,
    START,
    _ctx,
    _feats,
    _populate,
    _signal_r,
    _Trials,
    _write,
)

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
FP = {"git_head": "g", **{k: f"h-{k}" for k in g3.FROZEN_KEYS}}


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


def _set(*arms: dict[str, Any]) -> Any:
    return g3.RouteASet.model_validate({"closed_on": "2026-12-06", "arms": list(arms)})


def _factory(tmp_path: Path) -> Any:
    return lambda _state, _root: _ctx(tmp_path, _Trials())


def _walk(tree: Any, path: str = "") -> list[tuple[str, Any]]:
    if isinstance(tree, dict):
        return [x for k, v in tree.items() for x in [(f"{path}/{k}", k), *_walk(v, f"{path}/{k}")]]
    if isinstance(tree, list):
        return [x for i, v in enumerate(tree) for x in _walk(v, f"{path}[{i}]")]
    return [(path, tree)]


def _read(db: Database, tmp_path: Path, ras: Any, snapshot: dict[str, Any], **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"now": g3.READ_AT, "fp": FP, "route_a_sha256": "ra", "snapshot_problem": None}
    return g3.read(db, _ctx(tmp_path, _Trials()), route_a_set=ras, snapshot=snapshot, **(args | kw))


def _snapshot(db: Database, tmp_path: Path, ras: Any) -> dict[str, Any]:
    return g3.counts(db, _ctx(tmp_path, _Trials()), cutoff=g3.READ_CUTOFF, route_a_set=ras, fp=FP,
                     route_a_sha256="ra")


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
    assert out["rows_before_2026_10_01"] == {"icm": 0} and out["route_a_ids"] == ["A"]
    assert set(out["fingerprint"]) == {"git_head", *g3.FROZEN_KEYS}
    assert out["fingerprint"]["db_sha256"] == "live aux.db, not frozen"
    b = out["route_b"]["icm"]["arms"]["A"]
    assert b["n_rows"] == DAYS * PER_DAY and b["n_oos"] > 0 and b["prenamed"] is True
    proj = b["projected"][f"{cut + pd.Timedelta(days=7):%Y-%m-%d}"]
    assert proj["n_oos"] >= b["n_oos"] and isinstance(proj["meets_floors"], bool)


def test_counts_mode_route_a_rows_carry_no_r_column(db):
    _populate(db, days=2)
    a, t = g3.route_a_rows(db, g3.TwinnedArm.model_validate(_arm()), cutoff=START + pd.Timedelta(days=3), held=(),
                           capped=(), with_r=False)
    assert len(a) and len(t) and "r" not in a.columns and "r" not in t.columns


def test_counts_refuse_any_float_outcome_key_or_unlisted_string_before_printing():
    g3.assert_counts_only({"a": {"n_oos": 3, "ok": True, "day": "2026-12-04", "x": None, "id": "RBR15",
                                 "why": "n_oos 0 < 200", "ts": "2026-11-27T21:00:00+00:00", "sha": "ab12" * 16,
                                 "e": "not eligible: retired 2026-11-24 on or before the 2026-12-06 close"}})
    for bad, match in (({"a": [1, 2.5]}, "float"), ({"a": {"mean_kept": 1}}, "outcome key"),
                       ({"a": np.float64(0.1)}, "float"), ({"a": "0.9"}, "allowlisted"),
                       ({"a": "mean 21 R today"}, "allowlisted"), ({"a": "edge=+0"}, "allowlisted")):
        with pytest.raises(ValueError, match=match):
            g3.assert_counts_only(bad)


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
    assert g3.sealed_rows(db, "icm") == 1
    with pytest.raises(G.HoldoutSealed, match="refused"):
        g3.counts(db, ctx, cutoff=START + pd.Timedelta(days=5), route_a_set=None)
    with pytest.raises(G.HoldoutSealed, match="refused"):
        g3.route_a_rows(db, g3.TwinnedArm.model_validate(_arm()), cutoff=START + pd.Timedelta(days=5), held=(),
                        capped=())


# ---------------------------------------------------------------------------------------------- the closed set
def test_an_arm_whose_card_merged_after_the_close_loads_and_is_not_eligible():
    late = g3.TwinnedArm.model_validate(_arm(merged_utc="2026-12-07T00:00:00Z"))
    why, _ = g3.arm_eligibility(late, {})
    assert why is not None and why.startswith("not eligible") and "after the 2026-12-06 close" in why
    assert g3.arm_eligibility(g3.TwinnedArm.model_validate(_arm(merged_utc="2026-12-06T23:59:00Z")), {}) == \
        (None, False)


def test_a_spec_retired_day_after_the_close_is_retired_and_on_or_before_it_never_eligible():
    arm = g3.TwinnedArm.model_validate(_arm())
    assert g3.arm_eligibility(arm, {"A": {"retired_day": "2026-12-20"}}) == (None, True)
    why, _ = g3.arm_eligibility(arm, {"A": {"retired_day": "2026-12-06"}})
    assert why is not None and "on or before" in why
    assert g3.arm_eligibility(g3.TwinnedArm.model_validate(_arm(retired_after_close=True)), {}) == (None, True)


def test_the_closed_set_refuses_an_arm_named_twice():
    with pytest.raises(ValueError, match="names an arm twice"):
        _set(_arm(), _arm())


def test_the_committed_route_a_set_is_the_evaluators_empty_set_closed_2026_12_06():
    ras = g3.load_route_a(g3.ROUTE_A_DEFAULT)
    assert ras is not None and ras.closed_on == g3.SET_CLOSED and ras.arms == ()


# ---------------------------------------------------------------------------------------------- route A truncation
def test_a_label_resolved_after_the_cutoff_is_excluded(db):
    rng = np.random.default_rng(6)
    _write(db, arm="A", day=0, k=0, r=0.5, x=_feats(rng))
    _write(db, arm="A", day=0, k=1, r=0.5, x=_feats(rng), exit_after=pd.Timedelta(days=3), hold_s=4 * 86_400)
    a, _ = g3.route_a_rows(db, g3.TwinnedArm.model_validate(_arm()), cutoff=START + pd.Timedelta(days=1), held=(),
                           capped=())
    assert len(a) == 1


def test_a_label_resolved_before_the_cutoff_whose_horizon_ends_after_it_is_excluded(db):
    rng = np.random.default_rng(7)
    _write(db, arm="A", day=0, k=0, r=0.5, x=_feats(rng))
    _write(db, arm="A", day=0, k=1, r=0.5, x=_feats(rng), hold_s=3 * 86_400)        # label exits at 2 h
    a, _ = g3.route_a_rows(db, g3.TwinnedArm.model_validate(_arm()), cutoff=START + pd.Timedelta(days=1), held=(),
                           capped=())
    assert len(a) == 1


def test_rows_before_the_cards_merge_are_excluded_for_arm_and_twin(db):
    _populate(db, days=4)
    merged = START + pd.Timedelta(days=2)
    a, t = g3.route_a_rows(db, g3.TwinnedArm.model_validate(_arm(merged_utc=merged.isoformat())),
                           cutoff=START + pd.Timedelta(days=5), held=(), capped=())
    assert len(a) == len(t) == 2 * PER_DAY
    assert (a["decision_utc"] >= merged).all() and (t["decision_utc"] >= merged).all()


def test_another_brokers_rows_never_enter_route_a(db):
    _populate(db, days=2)
    with db.write() as conn:
        conn.execute("UPDATE exploration_obs SET broker = 'vantage' WHERE candidate_id LIKE 'A-0-%' OR "
                     "candidate_id LIKE 'C-0-%'")
    a, t = g3.route_a_rows(db, g3.TwinnedArm.model_validate(_arm()), cutoff=START + pd.Timedelta(days=3), held=(),
                           capped=())
    assert len(a) == len(t) == PER_DAY and set(a["session_day"]) == set(t["session_day"])


def test_route_a_rows_are_clipped_at_ten_r_and_kept_in(db):
    rng = np.random.default_rng(5)
    for k in range(3):
        _write(db, arm="A", day=0, k=k, r=25.0 if k == 0 else -30.0 if k == 1 else 0.5, x=_feats(rng))
    a, _ = g3.route_a_rows(db, g3.TwinnedArm.model_validate(_arm()), cutoff=START + pd.Timedelta(days=2), held=(),
                           capped=())
    assert sorted(a["r"].tolist()) == [-10.0, 0.5, 10.0]


# ---------------------------------------------------------------------------------------------- route A statistics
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


def test_a_retired_arm_below_the_floors_stays_in_the_holm_family_at_p_one():
    rng = np.random.default_rng(8)
    units = {"A": _units(rng, days=40, shift=1.0), "R": _units(rng, days=5, shift=1.0)}
    snap = _snap(units)
    assert g3.insufficient_a(snap["R"]) is not None
    out = g3.route_a(units, snapshot=snap, retired={"R"}, boot=2000)
    assert out["k"] == 2 and out["arms"]["R"]["status"] == "fail" and out["arms"]["R"]["p_holm"] == 1.0
    assert out["arms"]["A"]["p_holm"] == pytest.approx(2 * out["arms"]["A"]["p_raw"])


def test_a_not_eligible_arm_books_no_k_and_reads_nothing():
    units = {"A": (pd.DataFrame(), pd.DataFrame())}
    out = g3.route_a(units, snapshot={}, ineligible={"A": "not eligible: x"})
    assert out == {"arms": {"A": {"status": "not_eligible", "reason": "not eligible: x", "k": 0}}, "k": 0,
                   "passed": []}


def test_beating_a_losing_twin_while_losing_is_not_a_pass():
    units = {"A": _units(np.random.default_rng(3), days=40, shift=1.0, arm_mean=-0.3)}
    out = g3.route_a(units, snapshot=_snap(units), boot=2000)
    assert out["passed"] == [] and "arm mean net R" in out["arms"]["A"]["reason"]
    assert out["arms"]["A"]["p_holm"] <= g3.ALPHA_A


# ---------------------------------------------------------------------------------------------- the verdict
def test_exactly_one_verdict_and_both_routes_passing_reads_continue_b():
    assert [g3.verdict(a, b) for a, b in [(True, True), (True, False), (False, True), (False, False)]] == \
        ["CONTINUE-B", "CONTINUE-A", "CONTINUE-B", "MAINTENANCE"]
    assert set(g3.VERDICTS) == {"CONTINUE-A", "CONTINUE-B", "MAINTENANCE"}


def test_exit_three_iff_maintenance_and_four_only_to_adjudicate_a_verdict_sr_v3_could_change():
    assert g3.exit_code({"verdict": "MAINTENANCE", "errors": {}}) == 3
    assert g3.exit_code({"verdict": "CONTINUE-B", "errors": {"route_a": "boom"}}) == 0
    assert g3.exit_code({"verdict": "CONTINUE-A", "errors": {"route_b": "boom"}}) == 0
    assert g3.exit_code({"verdict": "MAINTENANCE", "adjudicate": "x"}) == 4
    assert g3.exit_code({"verdict": "CONTINUE-B", "adjudicate": "x"}) == 0


def test_the_verdict_is_refused_before_2027_01_15_12_00_utc_and_computes_nothing(db, tmp_path, monkeypatch):
    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("an outcome was computed before the read")
    monkeypatch.setattr(g3, "route_a", boom)
    monkeypatch.setattr(g3, "route_b", boom)
    monkeypatch.setattr(g3, "copy_ro", boom)
    with pytest.raises(PermissionError, match="refused"):
        _read(db, tmp_path, _set(), {}, now=g3.READ_AT - pd.Timedelta(minutes=1))
    rc = g3.main(["--verdict", "--state-dir", str(tmp_path), "--db", "x", "--snapshot", "y"],
                 clock=lambda: g3.READ_AT - pd.Timedelta(minutes=1))
    assert rc == 2 and not (tmp_path / g3.VERDICT_FILE).exists()
    with pytest.raises(SystemExit):                                      # the CLI: the card fixes the cutoff
        g3.main(["--verdict", "--state-dir", str(tmp_path), "--db", "x", "--snapshot", "y", "--cutoff", "2026-12-04"])


def test_any_failure_after_the_checks_prints_maintenance_exits_three_and_the_read_is_once(tmp_path, monkeypatch,
                                                                                         capsys):
    bad = tmp_path / "dup.yaml"
    bad.write_text(yaml.safe_dump({"closed_on": "2026-12-06", "arms": [_arm(), _arm()]}))
    rc, path = _cli(tmp_path, monkeypatch, route_a=bad)
    out = json.loads(capsys.readouterr().out)
    assert rc == 3 and out["verdict"] == "MAINTENANCE" and "setup" in out["errors"]
    assert json.loads(path.read_text())["verdict"] == "MAINTENANCE"
    rc2, _ = _cli(tmp_path, monkeypatch)
    assert rc2 == 2 and "once" in capsys.readouterr().out


def test_a_fingerprint_that_differs_from_the_snapshot_reads_maintenance_before_either_route(db, tmp_path,
                                                                                             monkeypatch):
    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a route ran on unfrozen inputs")
    monkeypatch.setattr(g3, "route_b", boom)
    snap = {"fingerprint": FP | {"exploration_arms_sha256": "other"}}
    out = _read(db, tmp_path, _set(), snap)
    assert out["verdict"] == "MAINTENANCE" and "exploration_arms_sha256" in out["errors"]["freeze"]
    out = _read(db, tmp_path, _set(), {"fingerprint": FP | {"db_sha256": "live aux.db, not frozen"}},
                fp=FP | {"db_sha256": "live aux.db, not frozen"})
    assert "no frozen copy" in out["errors"]["freeze"]
    assert _read(db, tmp_path, _set(), {"fingerprint": FP | {"git_head": "other"}})["git_head_matches_snapshot"] \
        is False


@pytest.mark.parametrize(("change", "match"), [
    ({"snapshot_problem": "the counts snapshot was not committed to git by 2027-01-11"}, "not committed"),
    ({"snapshot_problem": "the counts snapshot differs from its commit of 2027-01-10"}, "differs from its commit"),
    ({"route_a_sha256": "changed"}, "route-A file changed"),
    ({"route_a_set": "other-ids"}, "not the closed set"),
], ids=["untracked-or-late", "edited", "file-changed", "ids-differ"])
def test_route_a_refuses_a_snapshot_that_is_not_the_closed_sets(db, tmp_path, change, match):
    _populate(db, days=2)
    snap = _snapshot(db, tmp_path, _set())
    ras = _set(_arm()) if change.pop("route_a_set", None) else _set()
    out = _read(db, tmp_path, ras, snap, **change)
    assert match in out["errors"]["route_a"] and out["verdict"] == "MAINTENANCE"


def _git(repo: Path, *args: str, when: str = "2027-01-10T20:00:00+00:00") -> None:
    env = os.environ | {"GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when}
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                   check=True, env=env, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    return repo


def test_a_snapshot_added_on_time_and_edited_later_is_refused(tmp_path):
    repo = _repo(tmp_path)
    snap = repo / "snap.json"
    snap.write_text('{"a": 1}')
    assert "not committed" in str(g3.snapshot_git_problem(snap))              # untracked
    _git(repo, "add", "snap.json")
    _git(repo, "commit", "-q", "-m", "s")
    assert g3.snapshot_git_problem(snap) is None                              # added 2027-01-10 20:00 UTC
    snap.write_text('{"a": 2}')
    assert "uncommitted" in str(g3.snapshot_git_problem(snap))                # edited, not committed
    _git(repo, "commit", "-q", "-am", "edit", when="2027-01-12T09:00:00+00:00")
    assert "differs from its commit" in str(g3.snapshot_git_problem(snap))    # edited and committed late


def test_a_snapshot_first_committed_after_the_deadline_is_refused(tmp_path):
    repo = _repo(tmp_path)
    (repo / "snap.json").write_text("{}")
    _git(repo, "add", "snap.json")
    _git(repo, "commit", "-q", "-m", "s", when="2027-01-11T00:00:00+00:00")
    assert "not committed" in str(g3.snapshot_git_problem(repo / "snap.json"))


def test_code_drift_from_the_snapshot_head_in_goldbot_config_or_the_script_is_refused(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    for p in ("goldbot/m.py", "config/c.yaml", "scripts/research/g3_read.py", "docs/d.md"):
        (repo / p).parent.mkdir(parents=True, exist_ok=True)
        (repo / p).write_text("v1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()
    monkeypatch.setattr(g3, "REPO_ROOT", repo)
    assert g3.code_drift(base) is None
    (repo / "docs/d.md").write_text("v2\n")
    _git(repo, "commit", "-q", "-am", "docs only")
    assert g3.code_drift(base) is None                                        # a docs change is not code drift
    (repo / "config/c.yaml").write_text("v2\n")
    assert "uncommitted" in str(g3.code_drift(base))
    _git(repo, "commit", "-q", "-am", "config")
    assert "differs from the snapshot head" in str(g3.code_drift(base))
    (repo / "pyproject.toml").write_text("v1\n")
    _git(repo, "add", "pyproject.toml")
    _git(repo, "commit", "-q", "-m", "deps")
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD~1"], capture_output=True, text=True,
                          check=True).stdout.strip()
    assert "differs from the snapshot head" in str(g3.code_drift(head))       # uv.lock / pyproject.toml count too
    assert set(g3.CODE_PATHS) >= {"uv.lock", "pyproject.toml"}
    assert g3.code_drift("0" * 40) is not None                                # an unknown head refuses too


def test_a_snapshot_head_that_is_not_a_full_sha_is_refused_and_git_never_sees_it(tmp_path, monkeypatch):
    """Security 2026-11-30: `git_head` comes from the snapshot JSON; an option-shaped value (`--output=<path>`) would
    make `git diff` write a file and compare HEAD with itself. Only a 40-hex sha reaches git."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(g3, "_git", lambda *a, **k: (_ for _ in ()).throw(AssertionError("git called")))
    for bad in ("--output=x", "HEAD", "abc123", "0" * 39, "G" * 40, ""):
        assert "not a full commit sha" in str(g3.code_drift(bad))
    assert not (tmp_path / "x").exists()


def test_a_frozen_copy_opens_from_a_read_only_directory(db, tmp_path):
    _populate(db, days=1)
    frozen = tmp_path / "frozen"
    frozen.mkdir()
    g3.copy_ro(db.path, frozen)
    frozen.chmod(0o555)
    try:
        (tmp_path / "work").mkdir()
        out = g3.copy_ro(frozen / "aux.db", tmp_path / "work")
        with sqlite3.connect(out) as conn:
            assert conn.execute("SELECT COUNT(*) FROM exploration_obs").fetchone()[0] == 3 * PER_DAY
    finally:
        frozen.chmod(0o755)


def test_pre_run_active_reads_an_active_model_whatever_its_activation(db):
    rng = np.random.default_rng(9)
    X = pd.DataFrame({c: rng.normal(size=200) for c in sr.FEATURES}).assign(side=1.0)
    text = sr.fit_logit(X[list(sr.INPUTS)], (rng.random(200) > 0.5).astype(int)).model_dump_json()
    slot = pd.Timestamp("2027-01-10 15:00", tz="UTC")
    with db.write() as conn:
        conn.execute("INSERT INTO self_retrain_models (model_version, run_id, broker, arm_id, spec_version, status, "
                     "status_reason, gate_pass, cutoff_ns, activation_ns, n_train, n_features, n_weights, model, oos, "
                     "recorded_ns, status_ns) VALUES ('m', 'r0', 'icm', 'A', 'sr-v2', 'active', 'x', 1, ?, ?, 200, 40, "
                     "41, ?, '{}', 0, 0)", (int((slot - pd.Timedelta(days=1)).value), int(slot.value), text))
    got = g3.pre_run_active(db, "icm", run_id="r1", run_ns=int(slot.value) + 1)
    assert list(got) == ["A"]


# ---------------------------------------------------------------------------------------------- refuse before burn
def _frozen_db(tmp_path: Path) -> Path:
    """A migrated aux.db copied the way the freeze copies it (rollback-journal mode)."""
    live = tmp_path / "live"
    live.mkdir(exist_ok=True)
    src = Database.open(live, "aux").path
    frozen = tmp_path / "frozen"
    frozen.mkdir(exist_ok=True)
    return g3.copy_ro(src, frozen)


def _cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, snapshot: Any = "good",
         fp: dict[str, str] | None = None, drift: str | None = None, state: Path | None = None,
         route_a: Path | None = None, mode: str = "--verdict", db_path: Path | None = None,
         clock: pd.Timestamp = g3.READ_AT) -> tuple[int, Path]:
    monkeypatch.setattr(g3, "fingerprint", lambda _db: dict(fp or FP))
    monkeypatch.setattr(g3, "code_drift", lambda _base: drift)
    snap = tmp_path / "snap.json"
    good = {"card": g3.CARD, "cutoff": g3.READ_CUTOFF.isoformat(), "fingerprint": FP}
    snap.write_text("{not json" if snapshot is None else json.dumps(good if snapshot == "good" else snapshot))
    state = state or tmp_path
    dbp = db_path or (tmp_path / "frozen" / "aux.db" if (tmp_path / "frozen" / "aux.db").exists()
                      else _frozen_db(tmp_path))
    argv = [mode, "--state-dir", str(state), "--db", str(dbp), "--snapshot", str(snap)]
    rc = g3.main([*argv, *(["--route-a", str(route_a)] if route_a else [])], clock=lambda: clock,
                 ctx_factory=_factory(tmp_path))
    return rc, state / g3.VERDICT_FILE


def test_preflight_mode_runs_at_any_time_reads_no_outcome_and_exits_0_or_2(tmp_path, monkeypatch, capsys):
    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("preflight read an outcome")
    for name in ("read", "route_a", "route_b", "route_a_rows", "_verdict"):
        monkeypatch.setattr(g3, name, boom)
    early = pd.Timestamp("2026-12-13 10:00", tz="UTC")
    rc, out = _cli(tmp_path, monkeypatch, mode="--preflight", clock=early)
    assert rc == 0 and json.loads(capsys.readouterr().out) == {"preflight": "ok"} and not out.exists()
    rc, out = _cli(tmp_path, monkeypatch, mode="--preflight", clock=early, drift="goldbot/ differs")
    assert rc == 2 and "refused" in capsys.readouterr().out and not out.exists()


def test_preflight_refuses_a_wal_mode_freeze_in_a_read_only_directory(tmp_path, monkeypatch, capsys):
    wal = tmp_path / "walfreeze"
    wal.mkdir()
    (tmp_path / "walsrc").mkdir()
    src = Database.open(tmp_path / "walsrc", "aux").path
    with sqlite3.connect(src) as s, sqlite3.connect(wal / "aux.db") as d:     # a plain backup: keeps WAL mode
        s.backup(d)
    with sqlite3.connect(wal / "aux.db") as d:
        assert d.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    wal.chmod(0o555)
    try:
        rc, out = _cli(tmp_path, monkeypatch, db_path=wal / "aux.db")
    finally:
        wal.chmod(0o755)
    assert rc == 2 and "frozen aux.db" in capsys.readouterr().out and not out.exists()


def test_preflight_refuses_a_frozen_copy_of_another_schema_version(tmp_path, monkeypatch, capsys):
    dbp = _frozen_db(tmp_path)
    with sqlite3.connect(dbp) as conn:
        conn.execute("DELETE FROM schema_version WHERE version = (SELECT MAX(version) FROM schema_version)")
    rc, out = _cli(tmp_path, monkeypatch, db_path=dbp)
    assert rc == 2 and "schema version" in capsys.readouterr().out and not out.exists()


def test_a_verdict_in_progress_marker_is_written_first_and_refuses_a_second_run(tmp_path, monkeypatch, capsys):
    seen: list[dict[str, Any]] = []

    def peek(*_a: Any, **_k: Any) -> dict[str, Any]:
        seen.append(json.loads((tmp_path / g3.VERDICT_FILE).read_text()))
        return {"verdict": "MAINTENANCE", "errors": {}}
    monkeypatch.setattr(g3, "_verdict", peek)
    rc, path = _cli(tmp_path, monkeypatch)
    assert rc == 3 and list(seen[0]) == ["in_progress"] and json.loads(path.read_text())["verdict"] == "MAINTENANCE"
    capsys.readouterr()
    path.write_text(json.dumps({"in_progress": g3.READ_AT.isoformat()}))
    rc, _ = _cli(tmp_path, monkeypatch)
    assert rc == 2 and "in progress" in capsys.readouterr().out


@pytest.mark.parametrize(("head", "dirty"), [("unknown", None), ("abc", "uncommitted change in goldbot/")],
                         ids=["no-git-head", "dirty"])
def test_counts_with_a_frozen_db_refuses_an_unknown_head_or_dirty_code(tmp_path, monkeypatch, capsys, head, dirty):
    monkeypatch.setattr(g3, "fingerprint", lambda _db: FP | {"git_head": head})
    monkeypatch.setattr(g3, "code_dirty", lambda: dirty)
    rc = g3.main(["--counts", "--state-dir", str(tmp_path), "--db", str(_frozen_db(tmp_path))],
                 ctx_factory=_factory(tmp_path))
    assert rc == 2 and "refused" in capsys.readouterr().out


@pytest.mark.parametrize("case", ["no-state-dir", "fingerprint", "card", "cutoff", "drift", "bad-json"])
def test_a_mismatch_is_refused_before_the_verdict_file_is_created(tmp_path, monkeypatch, capsys, case):
    good = {"card": g3.CARD, "cutoff": g3.READ_CUTOFF.isoformat(), "fingerprint": FP}
    kw: dict[str, Any] = {
        "no-state-dir": {"state": tmp_path / "nope"},
        "fingerprint": {"fp": FP | {"module_sha256": "other"}},
        "card": {"snapshot": good | {"card": "docs/other.md"}},
        "cutoff": {"snapshot": good | {"cutoff": "2027-01-01T21:00:00+00:00"}},
        "drift": {"drift": "goldbot/ differs from the snapshot head"},
        "bad-json": {"snapshot": None},
    }[case]
    rc, out = _cli(tmp_path, monkeypatch, **kw)
    assert rc == 2 and not out.exists() and "refused" in capsys.readouterr().out


def test_an_empty_or_invalid_verdict_file_reads_maintenance_and_a_valid_one_refuses(tmp_path, monkeypatch, capsys):
    (tmp_path / g3.VERDICT_FILE).write_text("")
    rc, _ = _cli(tmp_path, monkeypatch)
    assert rc == 3 and json.loads(capsys.readouterr().out)["verdict"] == "MAINTENANCE"
    (tmp_path / g3.VERDICT_FILE).write_text(json.dumps({"verdict": "CONTINUE-B"}))
    rc, _ = _cli(tmp_path, monkeypatch)
    assert rc == 2 and "once" in capsys.readouterr().out


def test_an_insufficient_arm_in_the_snapshot_never_reads_its_rows(db, tmp_path, monkeypatch):
    _populate(db, days=3)                                         # 3 paired days: insufficient
    ras = _set(_arm())
    snap = _snapshot(db, tmp_path, ras)

    def spy(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("route_a_rows read an insufficient arm")
    monkeypatch.setattr(g3, "route_a_rows", spy)
    out = _read(db, tmp_path, ras, snap)
    assert out["route_a"]["arms"]["A"]["status"] == "insufficient" and "route_a" not in out["errors"]


def test_a_carded_arm_beating_its_twin_reads_continue_a_and_a_missed_route_b_run_does_not_count(db, tmp_path):
    _populate(db)                                  # arm A: +0.21 R a candidate; control C: -0.1 R (twin here)
    ras = _set(_arm())
    out = _read(db, tmp_path, ras, _snapshot(db, tmp_path, ras))
    assert out["route_a"]["passed"] == ["A"] and out["route_a"]["k"] == 1
    assert out["route_b"]["passed"] is False and "no sr-v2 run" in out["route_b"]["reason"]
    assert out["verdict"] == "CONTINUE-A" and out["errors"] == {} and g3.exit_code(out) == 0
    assert out["sr_v3"] == {"counted": False, "why": "no sr-v3 record given"} and "adjudicate" not in out


def test_a_missed_route_b_run_alone_reads_maintenance_and_exits_three(db, tmp_path):
    _populate(db, days=2)
    out = _read(db, tmp_path, _set(), _snapshot(db, tmp_path, _set()))
    assert out["verdict"] == "MAINTENANCE" and g3.exit_code(out) == 3


# ---------------------------------------------------------------------------------------------- sr-v3
def test_sr_v3_counts_only_when_all_three_dates_were_met():
    ok = g3.SrV3Record(quant_signed="2026-12-06", spec_merged="2026-12-18", first_run="2026-12-20")
    assert g3.sr_v3_status(ok)["counted"] is True
    late = g3.SrV3Record(quant_signed="2026-12-07", spec_merged="2026-12-18", first_run=None)
    st = g3.sr_v3_status(late)
    assert st["counted"] is False and "quant_signed" in st["why"] and "first_run" in st["why"]


def test_an_active_model_of_another_spec_without_a_record_asks_to_adjudicate(db, tmp_path, monkeypatch):
    monkeypatch.setattr(g3, "route_b", lambda *_a, **_k: {"passed": False, "active_other_spec": 1})
    out = _read(db, tmp_path, _set(), {"fingerprint": FP})
    assert "adjudicate" in out and g3.exit_code(out) == 4
    late = g3.SrV3Record(quant_signed="2026-12-07")
    out = _read(db, tmp_path, _set(), {"fingerprint": FP}, sr_v3=late)
    assert "adjudicate" not in out and out["sr_v3"]["counted"] is False and g3.exit_code(out) == 3


# ---------------------------------------------------------------------------------------------- route B
def _two_runs(tmp_path: Path, db: Database) -> pd.Timestamp:
    """Arm A passes in two consecutive weekly job runs (sr-v2): ACTIVE after the second. Returns its cutoff."""
    from goldbot.ops.jobs import self_retrain
    _populate(db)
    slot1 = START + pd.Timedelta(days=DAYS + 6, hours=7)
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
    assert res["passed"] is True and [a["arm"] for a in res["reproduced"]] == ["A"] and res["missing"] == []
    assert res["runs"]["icm"] == {"run_id": res["runs"]["icm"]["run_id"], "status": "ok", "k_ok": True}
    real = sr.decide                                   # the re-derived decision differs: the stored one does not count
    seen: list[bool] = []

    def shadow(reads: Any, *, serve: bool) -> Any:
        seen.append(serve)
        return {k: v | {"status": "shadow"} for k, v in real(reads, serve=serve).items()}
    monkeypatch.setattr(sr, "decide", shadow)
    res = g3.route_b(db, ctx, cutoff=cut)
    assert res["passed"] is False and res["active"] and res["reproduced"] == [] and seen == [True]
    monkeypatch.setattr(sr, "decide", real)
    ctx_v = _ctx(tmp_path, _Trials())                  # a configured broker with no run at the cutoff
    ctx_v.accounts = [SimpleNamespace(broker="vantage", account_id="v", symbol="XAUUSD+")]
    res = g3.route_b(db, ctx_v, cutoff=cut)
    assert res["passed"] is False and res["missing"] == ["vantage"] and "vantage: no run" in res["reason"]
    with db.write() as conn:                           # a failed broker read of the run: fail closed
        conn.execute("UPDATE self_retrain_runs SET status = 'error' WHERE cutoff_ns = ?", (int(cut.value),))
    res = g3.route_b(db, ctx, cutoff=cut)
    assert res["passed"] is False and "fail closed" in res["reason"]


def test_g3_route_b_reproduction_reads_vantage_pairs_count_only_like_the_job(db, tmp_path, monkeypatch):
    """Quant C2 on prereg-amendment-2026-12-07-rbr15-control-erratum.md: the route-B reproduction and the counts call
    `read_arms` with the job's own `count_only` (`self_retrain.count_only_arms(ctx.accounts)` per broker), so a pair the
    job counts and never judges is never re-derived as judged."""
    cut = _two_runs(tmp_path, db)
    ctx = _ctx(tmp_path, _Trials())
    assert sr.count_only_arms(ctx.accounts) == {"vantage": frozenset(sr_rl_vantage())}
    monkeypatch.setattr(sr, "count_only_arms", lambda accounts: {"icm": frozenset({"A"})})
    seen: list[frozenset[str]] = []
    real = sr.read_arms

    def spy(*a: Any, **k: Any) -> Any:
        seen.append(frozenset(k.get("count_only", ())))
        return real(*a, **k)
    monkeypatch.setattr(sr, "read_arms", spy)
    g3.route_b(db, ctx, cutoff=cut)
    assert seen and all(s == {"A"} for s in seen)
    seen.clear()
    g3.counts(db, ctx, cutoff=cut, route_a_set=None)
    assert seen and all(s == {"A"} for s in seen)


def sr_rl_vantage() -> tuple[str, ...]:
    from goldbot.research.rl_update import ARMS
    return tuple(ARMS["vantage"])


def test_route_b_names_a_broker_skipped_for_no_labels_instead_of_counting_it_a_clean_run(db, tmp_path):
    """Code review of df017896 (LOW): a skip row is stored `ok` with detail["skip"] (prereg section 3 note 2026-12-02:
    no horizon-complete candidate, none of its pairs read). It does not fail route B, but the verdict names it."""
    cut = _two_runs(tmp_path, db)
    with db.write() as conn:                           # vantage's skip row of the same run
        conn.execute("INSERT INTO self_retrain_runs SELECT 'sr-v2-vantage', 'vantage', spec_version, slot_ns, "
                     "cutoff_ns, run_ns, status, 0, 0, n_features, 0, 0, 0, 0, 0, ? FROM self_retrain_runs WHERE "
                     "cutoff_ns = ? AND broker = 'icm'", (json.dumps({"skip": "no labels", "k_ok": True}),
                                                          int(cut.value)))
    ctx = _ctx(tmp_path, _Trials())
    res = g3.route_b(db, ctx, cutoff=cut)
    assert res["passed"] is True and res["skipped"] == ["vantage"]
    assert res["runs"]["vantage"]["skip"] == "no labels" and "skip" not in res["runs"]["icm"]
    assert "vantage skipped (no labels)" in res["reason"]


def _week(db: Database, days: range, *, a_sign: float, per_day: int = PER_DAY, seed: int = 11) -> None:
    """Arm A's net R is the signal times `a_sign` (-1: the frozen filter now keeps the losers); N noise; C control."""
    rng = np.random.default_rng(seed)
    for day in days:
        for k in range(per_day):
            x = _feats(rng)
            _write(db, arm="A", day=day, k=k, r=a_sign * _signal_r(x) - 0.1, x=x)
            _write(db, arm="N", day=day, k=k, r=float(rng.choice([1.0, -1.0])) - 0.1, x=_feats(rng))
            _write(db, arm="C", day=day, k=k, r=float(rng.choice([1.0, -1.0])) - 0.1, x=_feats(rng), is_control=True)


def test_the_rerun_reads_the_active_set_before_the_run_so_a_decayed_model_is_shadowed_even_if_tampered(db, tmp_path):
    """Quant 1-3: A is ACTIVE from the second run; its forward record then decays (>= MIN_FORWARD rows below 0 R)
    while the gap rows keep its confirmation positive, so the third run forces A to shadow. A tampered row saying
    ACTIVE must not reproduce, though a re-run on the read-time ACTIVE set would say ACTIVE."""
    from goldbot.ops.jobs import self_retrain
    sun = START + pd.Timedelta(days=41, hours=7)                  # 2026-12-06, a Sunday, 15:00
    assert sun.dayofweek == 6
    _populate(db)                                                 # days 0..39
    self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: sun), sun)
    _populate(db, day_from=DAYS, days=7)                          # days 40..46
    s2 = sun + pd.Timedelta(days=7)
    self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: s2), s2)
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM self_retrain_models WHERE arm_id = 'A' AND status = 'active'"
                            ).fetchone()[0] == 1
    _week(db, range(47, 48), a_sign=1.0, per_day=48)             # after run 2's cutoff, before its activation:
    _week(db, range(48, 49), a_sign=1.0, per_day=28, seed=13)     # 76 winning rows (12-12 08:00 .. 12-13 21:30)
    _week(db, range(49, 53), a_sign=-1.0, seed=12)                # after the activation: 64 losing forward rows
    s3 = s2 + pd.Timedelta(days=7)
    self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: s3), s3)
    cut3 = model_cutoff(s3)[0]
    with db.write() as conn:
        run3 = conn.execute("SELECT run_id FROM self_retrain_runs WHERE cutoff_ns = ?", (int(cut3.value),)).fetchone()[0]
        status, reason = conn.execute("SELECT status, status_reason FROM self_retrain_models WHERE run_id = ? AND "
                                      "arm_id = 'A'", (run3,)).fetchone()
        assert status == "shadow" and reason.startswith("forced shadow")
        conn.execute("UPDATE self_retrain_models SET status = 'active' WHERE run_id = ? AND arm_id = 'A'", (run3,))
    ctx = _ctx(tmp_path, _Trials())
    naive = sr.decide([sr.compute_broker(db, broker="icm", cutoff=cut3, holdout=None, named_controls={},
                                         rules=sr.arm_rules())], serve=True)
    assert naive[("icm", "A")]["status"] == "active"              # what the read-time ACTIVE set would reproduce
    res = g3.route_b(db, ctx, cutoff=cut3)
    assert [a["arm"] for a in res["active"]] == ["A"] and res["reproduced"] == [] and res["passed"] is False
