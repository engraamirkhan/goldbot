"""Weekly self-retrain of the per-arm meta-label filter (goldbot/research/self_retrain.py, spec sr-v2;
docs/research/prereg-2026-11-24-self-retrain.md). Synthetic aux.db: candidates, r1 and r2 replay labels and snapshots
written the way the nightly jobs write them; the gate and the null rate on pure frames."""
from __future__ import annotations

import ast
import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.db.migrations import AUX, compat_back_to
from goldbot.research import exploration_data as ex
from goldbot.research import self_retrain as sr

pytestmark = pytest.mark.usefixtures("unknown_arms_are_gold", "_test_arms_prenamed")
PRENAMED_REAL = sr.PRENAMED                          # the card's list, before the fixture adds the made-up test arms


@pytest.fixture
def _test_arms_prenamed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The made-up arm ids of these tests are judged like the card's pre-named arms."""
    monkeypatch.setattr(sr, "PRENAMED", (*PRENAMED_REAL, "A", "N", "B", *(f"A{i}" for i in range(10))))
START = pd.Timestamp("2026-10-26 08:00", tz="UTC")
DAYS = 40
PER_DAY = 16


def _write(db: Database, *, arm: str, day: int, k: int, r: float, x: dict[str, float], side: int = 1,
           is_control: bool = False, exit_after: pd.Timedelta = pd.Timedelta(hours=2), pit: str = "written",
           start: pd.Timestamp = START, hold_s: int = 7200, snapshot: str = "ok") -> str:
    at = start + pd.Timedelta(days=day, minutes=30 * k)
    cid = f"{arm}-{day}-{k}"
    ex.record_candidate(db, candidate_id=cid, account_id="icm-probe", broker="icm", arm_id=arm, family="fam",
                        style="intraday", tf="15m", side=side, decision_utc=at, stop_dist=3.0, target_dist=3.0,
                        max_hold_s=hold_s, taken=False, mu=0.0, branch="blocked", u=0.5, blocked_reason="cap",
                        is_control=is_control)
    body = json.dumps(x, sort_keys=True)
    sha = hashlib.sha256(f"f-test|{cid}|{body}".encode()).hexdigest()
    ext = int((at + exit_after).value)
    with db.write() as conn:
        conn.execute("UPDATE exploration_obs SET label_exit_ns = ?, label_sim_r = ?, label_mid_r = ?, "
                     "cost_model_version = 'costs:test', cost_effective_ns = ?, labelled_ns = ? WHERE candidate_id = ?",
                     (ext, r + 0.02, r + 0.1, int(start.value), ext, cid))
        conn.execute("INSERT INTO exploration_replay (candidate_id, replay_version, label_exit_ns, sim_r, mid_r, "
                     "barrier, entry_price, exit_price, entry_charge_usd, exit_charge_usd, cost_model_version, "
                     "cost_effective_ns, labelled_ns) VALUES (?, 'r2', ?, ?, ?, 'target', 2000, 2003, 0.2, 0.2, "
                     "'r2:test', ?, ?)", (cid, ext, r, r + 0.1, int(start.value), ext))
        if snapshot != "ok":       # none yet, or a failed one (the snapshot tables are append-only)
            if snapshot != "none":
                conn.execute("INSERT INTO exploration_feature_snapshots (candidate_id, status, decision_ns, "
                             "bars_as_of_ns, recorded_ns) VALUES (?, ?, ?, ?, 0)",
                             (cid, snapshot, int(at.value), int(at.value)))
            return cid
        conn.execute("INSERT INTO exploration_feature_vectors (sha256, feature_version, n_columns, features, "
                     "recorded_ns) VALUES (?, 'f-test', ?, ?, 0)", (sha, len(x), body))
        conn.execute("INSERT INTO exploration_feature_snapshots (candidate_id, status, vector_sha256, decision_ns, "
                     "available_utc_max_ns, bars_as_of_ns, pit, nominal_minutes, recorded_ns) VALUES "
                     "(?, 'ok', ?, ?, ?, ?, ?, ?, 0)", (cid, sha, int(at.value), int(at.value), int(at.value), pit,
                                                        0 if pit == "written" else 5))
    return cid


def _feats(rng: np.random.Generator) -> dict[str, float]:
    return {c: float(rng.normal()) for c in sr.FEATURES}


def _signal_r(x: dict[str, float]) -> float:
    return 1.0 if x["em_atr_cost"] > -0.4 else -1.0


def _populate(db: Database, *, day_from: int = 0, days: int = DAYS, seed: int = 1, signal: bool = True,
              arms: tuple[str, ...] = ("A", "N")) -> None:
    """Arm A: net R driven by em_atr_cost (when `signal`); arm N: noise; control C: random, -0.1 R."""
    rng = np.random.default_rng(seed + day_from)
    for day in range(day_from, day_from + days):
        for k in range(PER_DAY):
            for arm in arms:
                x = _feats(rng)
                r = _signal_r(x) if (arm == "A" and signal) else float(rng.choice([1.0, -1.0]))
                _write(db, arm=arm, day=day, k=k, r=r - 0.1, x=x)
            _write(db, arm="C", day=day, k=k, r=float(rng.choice([1.0, -1.0])) - 0.1, x=_feats(rng), is_control=True)


def _run(db: Database, *, days: int = DAYS, serve: bool = True, holdout: Any = None,
         rules: dict[str, dict[str, Any]] | None = None) -> dict:
    cutoff = START + pd.Timedelta(days=days + 1)
    return sr.run_broker(db, broker="icm", slot=cutoff + pd.Timedelta(days=2), cutoff=cutoff,
                         activation=cutoff + pd.Timedelta(days=2), holdout=holdout, serve=serve, named_controls={},
                         rules=rules)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database.open(tmp_path, "aux")


def _models(db: Database) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {}
    with db.connection() as conn:
        for arm, v, st in conn.execute("SELECT arm_id, model_version, status FROM self_retrain_models "
                                       "ORDER BY cutoff_ns, model_version"):
            out.setdefault(arm, []).append((v, st))
    return out


def _detail(db: Database) -> dict[str, Any]:
    with db.connection() as conn:
        return json.loads(conn.execute("SELECT detail FROM self_retrain_runs ORDER BY cutoff_ns DESC").fetchone()[0])


# ---------------------------------------------------------------------------------------------- pure frames
def _frame(rng: np.random.Generator, *, arms: int, days: int, per_day: int, ctrl_per_day: int,
           day_sd: float = 0.6, sd: float = 1.2, start: pd.Timestamp = START) -> pd.DataFrame:
    """A null broker: every arm's and the control's net R = a shared day effect + noise (total sd `sd`) - 0.1."""
    eps_sd = float(np.sqrt(sd ** 2 - day_sd ** 2))
    rows = []
    for d in range(days):
        eff = rng.normal(0, day_sd)
        for a in [*(f"A{i}" for i in range(arms)), "CTRL"]:
            for k in range(ctrl_per_day if a == "CTRL" else per_day):
                at = start + pd.Timedelta(days=d, minutes=20 * k)
                r = eff + rng.normal(0, eps_sd) - 0.1
                rows.append({"candidate_id": f"{a}-{d}-{k}", "arm_id": a, "style": "intraday",
                             "is_control": a == "CTRL", "decision_utc": at, "label_exit_utc": at + pd.Timedelta(hours=1),
                             "session_day": ex.session_day(at), "side": int(rng.choice([1, -1])), "max_hold_s": 3600,
                             "label_sim_r": r, "label_mid_r": r + 0.1, "label_r1": r, "stop_dist": 3.0,
                             "tf": "15m", **_feats(rng)})
    return pd.DataFrame(rows)


def _passing_read(broker: str, p: float, **extra: Any) -> dict[str, Any]:
    m = {"n_oos": 400, "n_kept": 260, "n_days": 20, "n_control": 200, "n_rows": 800, "edge_vs_nomodel": 0.2,
         "edge_vs_control": 0.3, "edge_gross": 0.2, "mean_kept": 0.1, "p_nomodel": p, "p_control": p}
    m.update(extra.pop("metrics", {}))
    arm = {"metrics": m, "model": object(), "active": None, "forward": None,
           "first_pass": {"model_version": "x"}, "confirm": None, **extra}
    return {"broker": broker, "arms": {"A": arm}, "counts": {}, "active": {}}


# ---------------------------------------------------------------------------------------------- spec
def test_the_model_reads_at_most_forty_inputs_side_included_and_every_signed_column_is_an_input():
    assert len(sr.INPUTS) <= 40 and sr.INPUTS[-1] == "side"
    assert set(sr.SIGNED) <= set(sr.FEATURES) and len(set(sr.FEATURES)) == len(sr.FEATURES)


def test_the_migration_adds_both_tables_additively_so_a_rollback_still_opens_aux_db(tmp_path):
    mig = next(m for m in AUX if m.name == "self_retrain")      # not AUX[-1]: later migrations follow it
    assert mig.additive
    assert compat_back_to(AUX, mig.version) < mig.version
    Database.open(tmp_path, "aux")
    con = sqlite3.connect(tmp_path / "aux.db")
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"self_retrain_runs", "self_retrain_models"} <= names


def test_the_pre_registered_constants_are_the_cards():
    """docs/research/prereg-2026-11-24-self-retrain.md sections 2-5: a change is a new SPEC_VERSION and card."""
    assert sr.SPEC_VERSION == "sr-v2" and len(sr.FEATURES) == 39 and len(sr.SIGNED) == 11
    assert (sr.C_REG, sr.DROP_SHARE, sr.N_BLOCKS, sr.EMBARGO, sr.MIN_TRAIN, sr.MAX_SEND_DELAY) == (
        0.1, 1 / 3, 4, pd.Timedelta(days=1), 100, pd.Timedelta(seconds=60))
    assert (sr.MIN_OOS, sr.MIN_KEPT, sr.MIN_OOS_DAYS, sr.MIN_CONTROL, sr.MIN_EDGE_R, sr.ALPHA, sr.BOOT, sr.SEED) == (
        200, 100, 10, 50, 0.05, 0.10, 10_000, 20261124)
    assert (sr.DEMOTE_EDGE_R, sr.MIN_FORWARD, sr.MIN_CONFIRM, sr.MAX_JUDGED, sr.STOP_MATCH) == (0.0, 60, 30, 10, 0.10)
    assert PRENAMED_REAL == ("RBR15", "Z3D", "Z1P", "Z9D", "Z10D", "S1A", "S1B", "F1A", "Z2P", "Z5P")
    assert not {"RBR1H", "RBR4H", "G1A", "RB15"} & set(PRENAMED_REAL) and sr.HISTORY_OF == {"RB15": "RBR15"}
    assert sr.NOMINAL_FROM == pd.Timestamp("2026-11-15", tz="UTC")
    assert (Path(__file__).resolve().parents[1] / sr.PREREG).exists()


# ---------------------------------------------------------------------------------------------- gate (store)
def test_a_predictive_arm_becomes_active_only_after_two_consecutive_passes_and_noise_stays_shadow(db):
    _populate(db)
    out = _run(db)
    assert out["labels"] == DAYS * PER_DAY * 3 and out["with_features"] == out["labels"]
    assert out["features"] == 40 and out["weights"] == 2 * 41
    assert {a: v[-1][1] for a, v in _models(db).items()} == {"A": "shadow", "N": "shadow"}   # control: no model
    first = _detail(db)["decisions"]["A"]
    assert first["reason"].startswith("passed; awaiting") and first["edge_vs_nomodel"] >= sr.MIN_EDGE_R
    assert first["edge_r1"] is not None and first["boot_no_kept"] == 0
    _populate(db, day_from=DAYS, days=7)
    _run(db, days=DAYS + 7)
    assert {a: v[-1][1] for a, v in _models(db).items()} == {"A": "active", "N": "shadow"}
    second = _detail(db)["decisions"]["A"]
    assert second["confirm"]["n"] >= sr.MIN_CONFIRM and second["confirm"]["edge_vs_nomodel"] >= 0


def test_shuffled_labels_never_pass(db):
    rng = np.random.default_rng(5)
    for day in range(DAYS):
        for k in range(PER_DAY):
            for arm in ("A", "B", "N"):
                _write(db, arm=arm, day=day, k=k, r=float(rng.choice([1.0, -1.0])) - 0.1, x=_feats(rng))
            _write(db, arm="C", day=day, k=k, r=float(rng.choice([1.0, -1.0])) - 0.1, x=_feats(rng), is_control=True)
    _run(db)
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM self_retrain_models WHERE gate_pass = 1").fetchone()[0] == 0


def test_too_few_candidates_is_insufficient_and_stays_shadow(db):
    _populate(db, days=12)
    _run(db, days=12)
    d = _detail(db)["decisions"]["A"]
    assert d["decision"] == "shadow" and d["reason"].startswith("insufficient")


def test_serving_switched_off_keeps_a_twice_passing_model_in_shadow(db):
    _populate(db)
    _run(db, serve=False)
    _populate(db, day_from=DAYS, days=7)
    _run(db, days=DAYS + 7, serve=False)
    assert _models(db)["A"][-1][1] == "shadow"


def test_an_active_model_whose_edge_decays_is_demoted_and_nothing_is_left_active(db):
    _populate(db)
    _run(db)
    _populate(db, day_from=DAYS, days=7)
    _run(db, days=DAYS + 7)
    assert _models(db)["A"][-1][1] == "active"
    _populate(db, day_from=DAYS + 7, days=60, signal=False, arms=("A",))
    _run(db, days=DAYS + 67)
    hist = _models(db)["A"]
    assert hist[1][1] == "demoted" and hist[-1][1] == "shadow"
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM self_retrain_models WHERE status = 'active'").fetchone()[0] == 0


def test_an_active_model_whose_arm_has_no_rows_in_a_run_is_demoted_and_health_counts_the_table(db, monkeypatch):
    _populate(db)
    _run(db)
    _populate(db, day_from=DAYS, days=7)
    _run(db, days=DAYS + 7)
    with db.connection() as conn:
        assert sr.latest_runs(conn)[0]["n_active"] == 1
    monkeypatch.setattr(sr, "PRENAMED", ("N",))           # A leaves the list and is retired: no rows this run
    _run(db, days=DAYS + 8, rules={"A": {"retired_day": "2026-12-01", "control_mode": "broker", "role": "strategy"}})
    assert _models(db)["A"][-1][1] == "demoted"
    assert _detail(db)["decisions"]["A"]["reason"] == "no rows in run"
    with db.connection() as conn:
        assert sr.latest_runs(conn)[0]["n_active"] == 0


# ---------------------------------------------------------------------------------------------- gate (pure, R1-R4, R7)
def test_holm_runs_over_the_whole_run_so_two_brokers_at_p_006_both_fail_and_one_alone_passes():
    both = sr.decide([_passing_read("icm", 0.06), _passing_read("vantage", 0.06)], serve=True)
    assert not any(d["gate_pass"] for d in both.values())
    assert all(d["p_holm"] == pytest.approx(0.12) for d in both.values())
    alone = sr.decide([_passing_read("icm", 0.06)], serve=True)
    assert alone[("icm", "A")]["gate_pass"] and alone[("icm", "A")]["status"] == "active"


def test_the_gate_reads_the_larger_of_the_two_p_values():
    d = sr.decide([_passing_read("icm", 0.01, metrics={"p_control": 0.2})], serve=True)[("icm", "A")]
    assert not d["gate_pass"] and d["p_holm"] == pytest.approx(0.2)


def test_a_bootstrap_p_is_never_zero_and_a_draw_with_no_kept_row_counts_against():
    assert sr._p_value(np.full(10_000, 0.3)) == pytest.approx(1 / 10_001)
    assert sr._p_value(np.array([np.nan, 0.3, 0.3])) == pytest.approx(2 / 4)


def test_a_filter_that_only_loses_less_fails_the_gate():
    """Quant S2: arm -0.30, control -0.20, kept -0.12 R: both edges clear +0.05 R, but kept candidates still lose."""
    rd = _passing_read("icm", 0.001, metrics={"mean_all": -0.30, "mean_control": -0.20, "mean_kept": -0.12,
                                              "edge_vs_nomodel": 0.18, "edge_vs_control": 0.08})
    d = sr.decide([rd], serve=True)[("icm", "A")]
    assert not d["gate_pass"] and "kept mean -0.12 R <= 0" in d["reason"]


def test_a_held_run_activates_nothing(db):
    """Quant (a): a broker read failed, so the run's Holm family is incomplete: a passer stays shadow."""
    _populate(db)
    _run(db)
    _populate(db, day_from=DAYS, days=7)
    cutoff = START + pd.Timedelta(days=DAYS + 8)
    read = sr.compute_broker(db, broker="icm", cutoff=cutoff, holdout=None, named_controls={}, rules={})
    dec = sr.decide([read], serve=True)
    assert dec[("icm", "A")]["status"] == "active"
    sr.apply(db, read, dec, slot=cutoff, cutoff=cutoff, activation=cutoff + pd.Timedelta(days=2), k_ok=True,
             hold="broker read failed this run (vantage)")
    assert _models(db)["A"][-1][1] == "shadow"


def test_a_pass_needs_the_run_exactly_one_week_before(db):
    """Quant (b): two passes a fortnight apart are not consecutive."""
    _populate(db)
    _run(db)
    _populate(db, day_from=DAYS, days=14)
    _run(db, days=DAYS + 14)
    assert _models(db)["A"][-1][1] == "shadow"
    assert _detail(db)["decisions"]["A"]["reason"].startswith("passed; awaiting")


def test_a_negative_gross_edge_fails_the_gate():
    d = sr.decide([_passing_read("icm", 0.001, metrics={"edge_gross": -0.01})], serve=True)[("icm", "A")]
    assert not d["gate_pass"] and "gross edge" in d["reason"]


def test_a_first_pass_whose_forward_edge_turned_negative_never_activates():
    rd = _passing_read("icm", 0.001, confirm={"n": 40, "n_kept": 25, "edge_vs_nomodel": -0.02})
    d = sr.decide([rd], serve=True)[("icm", "A")]
    assert d["gate_pass"] and d["status"] == "shadow"
    rd = _passing_read("icm", 0.001, confirm={"n": 20, "n_kept": 12, "edge_vs_nomodel": -0.5})
    assert sr.decide([rd], serve=True)[("icm", "A")]["status"] == "active"      # under MIN_CONFIRM: not read


def test_a_decayed_active_model_is_demoted_first_and_forces_the_new_passer_to_shadow():
    rd = _passing_read("icm", 0.001, active={"model_version": "old"},
                       forward={"n": 80, "n_kept": 50, "edge_vs_nomodel": -0.05})
    d = sr.decide([rd], serve=True)[("icm", "A")]
    assert d["status"] == "shadow" and d["reason"].startswith("forced shadow")
    assert d["previous"][0] == "demoted"


def test_at_most_max_judged_pairs_are_judged_ranked_by_candidate_count():
    reads = [_passing_read(f"b{i:02d}", 0.001, metrics={"n_rows": 1000 + i}) for i in range(12)]
    d = sr.decide(reads, serve=True)
    judged = sorted(k[0] for k, v in d.items() if v["judged"])
    assert judged == [f"b{i:02d}" for i in range(2, 12)]
    assert d[("b00", "A")]["reason"].startswith("not judged")


# ---------------------------------------------------------------------------------------------- point in time
def test_walk_forward_trains_only_on_horizons_and_labels_ended_before_each_test_block(monkeypatch):
    tab = _frame(np.random.default_rng(3), arms=1, days=DAYS, per_day=PER_DAY, ctrl_per_day=0)
    tab = tab[tab["arm_id"] == "A0"].reset_index(drop=True)
    tab["label_exit_utc"] = tab["decision_utc"] + pd.Timedelta(days=3)
    seen: list[pd.Timestamp] = []
    real_fit = sr.fit_logit

    def spy(X: pd.DataFrame, y: np.ndarray) -> sr.LogitModel:
        seen.append(pd.Timestamp(tab["label_exit_utc"].to_numpy()[X.index.to_numpy(dtype=int)].max()))
        return real_fit(X, y)
    monkeypatch.setattr(sr, "fit_logit", spy)
    oos = sr.walk_forward(tab)
    starts = oos.groupby("block")["decision_utc"].min().sort_index().tolist()
    assert len(seen) == sr.N_BLOCKS == len(starts)
    assert all(s < t0 for s, t0 in zip(seen, starts, strict=True))


def test_a_fold_is_invariant_to_every_label_resolved_or_decided_at_or_after_its_start():
    tab = _frame(np.random.default_rng(4), arms=1, days=DAYS, per_day=PER_DAY, ctrl_per_day=0)
    tab = tab[tab["arm_id"] == "A0"].reset_index(drop=True)
    tab["label_exit_utc"] = tab["decision_utc"] + pd.Timedelta(hours=5)
    base = sr.walk_forward(tab)
    for block in range(sr.N_BLOCKS):
        t0 = base.loc[base["block"] == block, "decision_utc"].min()
        later = (tab["decision_utc"] >= t0) | (tab["label_exit_utc"] >= t0)
        pert = tab.copy()
        pert.loc[later, "label_sim_r"] = -pert.loc[later, "label_sim_r"] * 3
        got = sr.walk_forward(pert)
        a, b = base[base["block"] == block], got[got["block"] == block]
        assert np.allclose(a["p"].to_numpy(), b["p"].to_numpy()) and (a["kept"].to_numpy() == b["kept"].to_numpy()).all()


def test_a_label_resolved_before_the_cutoff_whose_horizon_ends_after_it_is_never_read(db):
    _populate(db, days=3)
    cutoff = START + pd.Timedelta(days=4)
    cid = _write(db, arm="D1", day=3, k=0, r=1.0, x=_feats(np.random.default_rng(0)),
                 exit_after=pd.Timedelta(minutes=30), hold_s=86_400, start=START + pd.Timedelta(hours=8))
    rows, counts = sr.load_rows(db, broker="icm", cutoff=cutoff, holdout=None)
    assert cid not in set(rows["candidate_id"]) and counts["open_horizon"] >= 1


def test_a_label_exiting_after_the_cutoff_is_excluded_as_unresolved(db):
    _populate(db, days=3)
    cid = _write(db, arm="A", day=2, k=99, r=5.0, x=_feats(np.random.default_rng(0)), exit_after=pd.Timedelta(days=9))
    rows, _ = sr.load_rows(db, broker="icm", cutoff=START + pd.Timedelta(days=4), holdout=None)
    assert cid not in set(rows["candidate_id"])


def test_nominal_snapshots_are_admitted_only_from_nominal_from_and_only_when_audited_clean(db):
    late = sr.NOMINAL_FROM + pd.Timedelta(hours=8)
    early_id = _write(db, arm="A", day=0, k=0, r=1.0, x=_feats(np.random.default_rng(0)), pit="nominal")
    late_id = _write(db, arm="A", day=0, k=1, r=1.0, x=_feats(np.random.default_rng(1)), pit="nominal", start=late)
    cut = late + pd.Timedelta(days=2)
    rows, counts = sr.load_rows(db, broker="icm", cutoff=cut, holdout=None)
    assert rows.empty and counts["nominal_not_audited_clean"] == 1          # quant S5: no audit, no nominal row
    rows, counts = sr.load_rows(db, broker="icm", cutoff=cut, holdout=None, nominal_ok={late_id, early_id})
    assert set(rows["candidate_id"]) == {late_id} and early_id not in set(rows["candidate_id"])
    # the early row is inadmissible by the spec's decision-time floor, never a missing snapshot (coverage 2026-11-29)
    assert counts["nominal"] == 1 and counts["no_snapshot"] == 0 and counts["pre_nominal_from"] == 1


def test_the_funnel_separates_rows_the_spec_cannot_admit_from_rows_missing_a_snapshot(db):
    """Coverage 2026-11-29 (run of 11-24: 812 of 9,289): `no_snapshot` mixed rows decided before the spec's
    NOMINAL_FROM (no point-in-time snapshot can exist for them: write stamps began 2026-11-13, and the 11-25
    minute-revision audit failed) with rows whose snapshot is merely missing or failed (plumbing, fixable). Each row
    lands in exactly one bucket, per timeframe too, and `admissible` is what the spec could ever train on."""
    late = sr.NOMINAL_FROM + pd.Timedelta(hours=8)
    rng = np.random.default_rng(0)
    early = _write(db, arm="A", day=0, k=0, r=1.0, x=_feats(rng), pit="nominal")              # pre-floor, snapshot
    _write(db, arm="A", day=0, k=1, r=1.0, x=_feats(rng), snapshot="none")                     # pre-floor, none
    _write(db, arm="A", day=0, k=2, r=1.0, x=_feats(rng), start=late, snapshot="none")          # post-floor, none
    _write(db, arm="A", day=0, k=3, r=1.0, x=_feats(rng), start=late, snapshot="insufficient_bars")   # failed
    ok = _write(db, arm="A", day=0, k=4, r=1.0, x=_feats(rng), pit="nominal", start=late)
    cut = late + pd.Timedelta(days=2)
    rows, c = sr.load_rows(db, broker="icm", cutoff=cut, holdout=None, nominal_ok={ok, early})
    assert set(rows["candidate_id"]) == {ok} and early not in set(rows["candidate_id"])
    assert c["labels"] == 5 and c["pre_nominal_from"] == 2 and c["no_snapshot"] == 1 and c["snapshot_failed"] == 1
    assert c["admissible"] == 3 and c["with_features"] == 1
    assert c["strategy_admissible"] == 3 and c["strategy_with_features"] == 1      # quant C6 on #533
    assert c["labels"] == (c["capped_day"] + c["open_horizon"] + c["pre_nominal_from"] + c["no_snapshot"]
                           + c["snapshot_failed"] + c["nominal_not_audited_clean"] + c["with_features"])
    t = c["by_tf"]["15m"]
    assert (t["pre_nominal_from"], t["no_snapshot"], t["snapshot_failed"], t["admissible"]) == (2, 1, 1, 3)


def test_the_audit_excludes_a_nominal_snapshot_with_any_unstamped_minute_in_its_last_day(db, monkeypatch):
    from goldbot.research import snapshot_audit as sa
    at = sr.NOMINAL_FROM + pd.Timedelta(days=2)
    a = _write(db, arm="A", day=0, k=0, r=1.0, x=_feats(np.random.default_rng(0)), pit="nominal", start=at)
    b = _write(db, arm="A", day=0, k=1, r=1.0, x=_feats(np.random.default_rng(1)), pit="nominal", start=at)
    ts = pd.date_range(at - pd.Timedelta(days=2), at + pd.Timedelta(hours=1), freq="1min", tz="UTC")
    written = np.ones(len(ts), dtype=bool)
    written[(ts > at + pd.Timedelta(minutes=5)) & (ts <= at + pd.Timedelta(minutes=20))] = False   # only b reads it
    written[ts < at - pd.Timedelta(days=1, hours=1)] = False                                        # outside a's day
    v = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1), "written": written, "rank": 0})
    monkeypatch.setattr(sa, "minute_versions", lambda store, **kw: v)
    got = sa.audit(db, object(), since=sr.NOMINAL_FROM)
    assert got["clean"] == {a} and got["excluded"] == {b} and got["counts"]["nominal"] == 2


def test_every_row_of_a_capped_book_day_is_dropped(db):
    _populate(db, days=3)
    day = (START + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    cut = START + pd.Timedelta(days=4)
    rows, counts = sr.load_rows(db, broker="icm", cutoff=cut, holdout=None, capped={("icm-probe", day)})
    days = pd.to_datetime(rows["decision_utc"], utc=True).dt.strftime("%Y-%m-%d")
    assert day not in set(days) and counts["capped_day"] == PER_DAY * 3
    journal = pd.DataFrame({"ts_utc": [START + pd.Timedelta(days=1, hours=9)], "action": [sr.CAP_ACTION],
                            "detail": [json.dumps({"day": day, "cap": 200})], "agent_id": [None]})
    assert sr.capped_days(_Store(journal), {"icm-probe"}, start=START, end=cut) == {("icm-probe", day)}


def test_a_candidate_inside_the_sealed_holdout_fails_the_run(db):
    _populate(db, days=2)
    with pytest.raises(ValueError, match="holdout"):
        _run(db, days=2, holdout=(START - pd.Timedelta(days=1), START + pd.Timedelta(days=1)))


def test_retired_replay_only_arms_are_neither_judged_nor_baseline():
    """Quant C1 (review of #435): a retired arm that is NOT pre-named (S2A, retired 2026-10-30) trains nothing and is
    no judged arm; a retired control's rows after its retired_day are no baseline."""
    rules = sr.arm_rules()
    assert rules["S2A"]["retired_day"] is not None and rules["I0"]["role"] == "control"
    assert "S2A" not in PRENAMED_REAL
    rng = np.random.default_rng(8)
    f = _frame(rng, arms=1, days=30, per_day=10, ctrl_per_day=10, start=pd.Timestamp("2026-11-14 08:00", tz="UTC"))
    f.loc[f["arm_id"] == "A0", "arm_id"] = "S2A"
    f.loc[f["arm_id"] == "CTRL", "arm_id"] = "I0"
    assert int((f["arm_id"] == "S2A").sum()) == 300
    got = sr.read_arms(f, named_controls={}, rules=rules, cutoff=pd.Timestamp("2026-12-20", tz="UTC"), boot=200)
    assert "S2A" not in got
    f.loc[f["arm_id"] == "I0", "is_control"] = True
    f2 = pd.concat([f, f[f["arm_id"] == "S2A"].assign(arm_id="LIVE1", candidate_id=lambda d: "L" + d["candidate_id"])])
    ctrl = sr.control_rows(f2, "LIVE1", named={}, since=pd.Timestamp("2026-11-01", tz="UTC"), rules=rules)
    assert ctrl.empty                                          # I0 retired 2026-11-06: every row after it is out


def test_a_pre_named_retired_arm_is_judged_out_of_sample_only_after_its_retired_day():
    """PD + research-director 2026-11-24: S1A (retired 2026-11-13) is pre-named; its rows before the retirement were
    already read, so they only train; every OOS row is decided after its retired_day."""
    rules = sr.arm_rules()
    assert rules["S1A"]["retired_day"] == "2026-11-13" and "S1A" in PRENAMED_REAL
    f = _frame(np.random.default_rng(11), arms=1, days=40, per_day=20, ctrl_per_day=10,
               start=pd.Timestamp("2026-10-27 08:00", tz="UTC"))
    f.loc[f["arm_id"] == "A0", "arm_id"] = "S1A"
    f.loc[f["arm_id"] == "CTRL", "arm_id"] = "LIVECTRL"
    got = sr.read_arms(f, named_controls={"S1A": "LIVECTRL"}, rules=rules, cutoff=pd.Timestamp("2026-12-20", tz="UTC"),
                       boot=200)
    assert "S1A" in got and got["S1A"]["metrics"]["n_oos"] > 0
    oos = sr.walk_forward(f[f["arm_id"] == "S1A"], oos_from=pd.Timestamp("2026-11-14", tz="UTC"))
    assert (oos["decision_utc"] >= pd.Timestamp("2026-11-14", tz="UTC")).all()
    assert 0 in set(oos["block"])                  # the first block trains on the pre-retirement rows alone
    pre = f[(f["arm_id"] == "S1A") & (f["decision_utc"] < pd.Timestamp("2026-11-14", tz="UTC"))]
    assert not set(pre["candidate_id"]) & set(oos["candidate_id"])


def test_rb15_rows_are_rbr15_history_that_trains_and_is_never_out_of_sample():
    """RB15 is hard-stopped at its end_utc 2026-11-22; its successor RBR15 (PR #435) records the forward rows. RB15's
    rows train RBR15's filter only: every OOS row is RBR15's own and decided after the last RB15 row."""
    f = _frame(np.random.default_rng(13), arms=1, days=40, per_day=20, ctrl_per_day=10,
               start=pd.Timestamp("2026-10-20 08:00", tz="UTC"))
    a0 = f["arm_id"] == "A0"
    f.loc[a0 & (f["decision_utc"] < pd.Timestamp("2026-11-22", tz="UTC")), "arm_id"] = "RB15"
    f.loc[a0 & (f["decision_utc"] >= pd.Timestamp("2026-11-24", tz="UTC")), "arm_id"] = "RBR15"
    f = f[f["arm_id"] != "A0"]
    rules = {"RB15": {"retired_day": "2026-11-22", "control_mode": "broker", "role": "learning"}}   # RBR15 unknown yet
    got = sr.read_arms(f, named_controls={"RBR15": "CTRL"}, rules=rules,
                       cutoff=pd.Timestamp("2026-12-20", tz="UTC"), boot=200)
    assert set(got) == {"RBR15"}
    assert got["RBR15"]["metrics"]["n_rows"] == int(f["arm_id"].isin(["RB15", "RBR15"]).sum())
    own = f[f["arm_id"] == "RBR15"]
    assert 0 < got["RBR15"]["metrics"]["n_oos"] <= len(own)


def test_the_baseline_is_the_named_or_a_matched_stop_control_never_a_style_fallback():
    f = _frame(np.random.default_rng(12), arms=1, days=5, per_day=5, ctrl_per_day=5)
    since = START - pd.Timedelta(days=1)
    f.loc[f["arm_id"] == "CTRL", "stop_dist"] = 1.0                   # a small-stop control of the same style
    assert sr.control_rows(f, "A0", named={}, since=since).empty
    f.loc[f["arm_id"] == "CTRL", "stop_dist"] = 3.2                   # within 10 % of the arm's 3.0
    assert len(sr.control_rows(f, "A0", named={}, since=since)) == 25
    f.loc[f["arm_id"] == "CTRL", "tf"] = "1h"                          # another timeframe: no match
    assert sr.control_rows(f, "A0", named={}, since=since).empty


def test_the_stored_model_is_numbers_only_and_scores_the_same_after_a_round_trip(db):
    _populate(db)
    _run(db)
    with db.connection() as conn:
        m = sr.LogitModel.model_validate_json(conn.execute(
            "SELECT model FROM self_retrain_models WHERE arm_id = 'A'").fetchone()[0])
    X = sr.design(pd.DataFrame([{**_feats(np.random.default_rng(2)), "side": -1}]))
    assert np.allclose(m.score(X), sr.LogitModel.model_validate_json(m.model_dump_json()).score(X))


# ---------------------------------------------------------------------------------------------- the null rate (R9)
def _null_single(seed: int) -> tuple[bool, bool]:
    """Quant S4, m = 1: one broker, one pre-named arm with oos_from, 20 pre-retirement days (training only), 16 then 21
    post-retirement days at 13 rows a day, a named control at 13 a day; every label null (mean 0, day-clustered sd
    1.2 R: the strictest null for the kept-mean condition). (pass at 16 days, pass at 16 and at 21 days)."""
    rng = np.random.default_rng(seed)
    f = _frame(rng, arms=1, days=41, per_day=13, ctrl_per_day=13, start=pd.Timestamp("2026-10-23 08:00", tz="UTC"))
    f[["label_sim_r", "label_mid_r", "label_r1"]] += 0.1                       # mean 0 instead of -0.1
    f = f.replace({"arm_id": {"A0": "Z3D", "CTRL": "ZC"}})
    rules = {"Z3D": {"retired_day": "2026-11-12", "control_mode": "replay_only", "role": "learning"}}
    out = []
    for post_days in (16, 21):
        end = pd.Timestamp("2026-11-13", tz="UTC") + pd.Timedelta(days=post_days)
        fr = f[f["decision_utc"] < end]
        arms = sr.read_arms(fr, named_controls={"Z3D": "ZC"}, rules=rules, cutoff=end)
        out.append(any(d["gate_pass"] for d in sr.decide([{"broker": "b0", "counts": {}, "active": {},
                                                             "arms": arms}], serve=True).values()))
    return out[0], out[0] and out[1]


@pytest.mark.selftest  # minutes of Monte Carlo: run by selftest.yml, not the 20-min integration shards
def test_m1_null_single_run_pass_rate_is_at_most_ten_percent():
    """Quant S4: measured 2026-11-24 (card section 3)."""
    import multiprocessing as mp
    sims = 200
    with mp.get_context("fork").Pool(4) as pool:
        got = pool.map(_null_single, range(7000, 7000 + sims))
    assert sum(a for a, _ in got) / sims <= 0.10, got


def _null_run(seed: int) -> int:
    """One null run (4 brokers x 10 arms, 20 days, day-clustered noise sd 1.2 R): its number of gate passes."""
    rng = np.random.default_rng(seed)
    reads = []
    for b in range(4):
        f = _frame(rng, arms=10, days=20, per_day=25, ctrl_per_day=10)
        reads.append({"broker": f"b{b}", "counts": {}, "active": {},
                      "arms": sr.read_arms(f, named_controls={}, rules={}, cutoff=START + pd.Timedelta(days=30))})
    return sum(bool(d["gate_pass"]) for d in sr.decide(reads, serve=True).values())


@pytest.mark.selftest  # minutes of Monte Carlo: run by selftest.yml, not the 20-min integration shards
def test_under_the_null_a_run_passes_the_gate_at_most_twelve_percent_of_the_time():
    """Quant R9: ~200 null runs; measured 2026-11-24 on seeds 1000-1199: 0 runs with a pass (card section 3)."""
    import multiprocessing as mp
    sims = 200
    with mp.get_context("fork").Pool(4) as pool:
        got = pool.map(_null_run, range(20261124, 20261124 + sims))
    assert sum(g > 0 for g in got) / sims <= 0.12, got


# ---------------------------------------------------------------------------------------------- health, job, scope
def test_health_warns_when_off_missed_failed_or_empty_and_reports_counts_when_ok():
    now = pd.Timestamp("2026-11-30 12:00", tz="UTC")
    run = {"broker": "icm", "status": "ok", "run_ns": int((now - pd.Timedelta(days=1)).value), "n_labels": 900,
           "n_with_features": 800, "n_weights": 82, "n_active": 1, "n_arms": 2}
    assert sr.health([run], now, enabled=False)[0] == "warn"
    assert sr.health([], now, enabled=True)[0] == "warn"
    assert sr.health([run | {"run_ns": int((now - pd.Timedelta(days=9)).value)}], now, enabled=True)[0] == "warn"
    assert sr.health([run | {"status": "error"}], now, enabled=True)[0] == "warn"
    assert sr.health([run | {"n_labels": 0, "n_with_features": 0}], now, enabled=True)[0] == "warn"
    status, reason = sr.health([run], now, enabled=True)
    assert status == "ok" and "900 labels" in reason and "82 weights" in reason and "1 active" in reason


def test_the_job_slot_is_on_sunday_and_the_focus_ruling_unscheduled_it():
    from goldbot.config import load_settings
    from goldbot.ops.jobs import JOBS
    s = load_settings()
    assert "self_retrain" not in JOBS  # focus ruling 2026-12-15; slot kept to W4
    assert s.scheduler.self_retrain.kind == "weekly" and s.scheduler.self_retrain.weekday == 6
    assert s.research.self_retrain.enabled and s.research.self_retrain.serve


class _Trials:
    def __init__(self, fail: bool = False) -> None:
        self.rows: list[dict[str, Any]] = []
        self.fail = fail

    def record(self, **kw: Any) -> dict[str, Any]:
        from goldbot.research.registry import config_hash
        if self.fail:
            raise PermissionError("read-only mirror")
        self.rows.append({**kw, "config_hash": config_hash(kw["config"])})
        return {"trial": len(self.rows)}

    def by_family(self, family: str) -> list[dict[str, Any]]:
        return [r for r in self.rows if r["family"] == family]


def _account(account_id: str, broker: str, *, exploration: bool = True) -> Any:
    """An enabled account as `enabled_accounts()` hands it to the scheduler (the job context's accounts)."""
    return SimpleNamespace(account_id=account_id, broker=broker, symbol="XAUUSD",
                           exploration=SimpleNamespace(enabled=exploration))


def _ctx(tmp_path: Path, trials: _Trials, *, enabled: bool = True, clock: Any = None, accounts: Any = None,
         store: Any = None, retired: list[str] | None = None) -> Any:
    """settings.yaml (research.self_retrain.retired_brokers: [], every enabled exploring broker learns) unless
    `retired` is given."""
    from goldbot.config import load_settings
    s = load_settings()
    srs = s.research.self_retrain.model_copy(update={"enabled": enabled, **({} if retired is None else
                                                                           {"retired_brokers": retired})})
    s = s.model_copy(update={"research": s.research.model_copy(update={"self_retrain": srs})})
    return SimpleNamespace(settings=s, state_dir=tmp_path, trials=trials, clock=clock, store=store or _Store(),
                           accounts=[_account("icm-probe", "icm")] if accounts is None else accounts)


class _Store:
    """No journal rows and no minutes: no capped day, no nominal snapshot audited. A source in `unreadable` reads
    None (its journal cannot be read: `capped_days` fails closed on it)."""

    def __init__(self, decisions: pd.DataFrame | None = None, unreadable: frozenset[str] = frozenset()) -> None:
        self.decisions = decisions
        self.unreadable = unreadable

    def read(self, table: str, **kw: Any) -> pd.DataFrame | None:
        if kw.get("source") in self.unreadable:
            return None
        return self.decisions if (table == "decisions" and self.decisions is not None) else pd.DataFrame()


def test_the_job_books_one_k_row_per_judged_pair_and_fails_closed_when_it_cannot(tmp_path, db):
    from goldbot.ops.jobs import self_retrain
    _populate(db)
    t1 = _Trials()
    slot1 = START + pd.Timedelta(days=DAYS + 6, hours=7)          # a Sunday 15:00 after the data
    out = self_retrain(_ctx(tmp_path, t1, clock=lambda: slot1), slot1)
    assert out["k_ok"] and out["n_judged"] == len(t1.rows) == out["k_rows"] >= 1
    assert all(r["results"]["n_judged"] == out["n_judged"] for r in t1.rows)
    _populate(db, day_from=DAYS, days=7)
    slot2 = slot1 + pd.Timedelta(days=7)
    out2 = self_retrain(_ctx(tmp_path, _Trials(fail=True), clock=lambda: slot2), slot2)
    assert out2["k_ok"] is False
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM self_retrain_models WHERE status = 'active'").fetchone()[0] == 0
    assert _detail(db)["k_ok"] is False
    with db.connection() as conn:                  # a look not booked in K is never a first pass (quant, low)
        assert conn.execute("SELECT COUNT(*) FROM self_retrain_models WHERE run_id LIKE ? AND gate_pass = 1",
                            (f"%{slot2:%Y%m%d}%",)).fetchone()[0] == 0


def test_a_rerun_of_the_same_slot_books_no_second_k_row(tmp_path, db):
    """Code review L4: K rows are keyed by the run's cutoff and the pair."""
    from goldbot.ops.jobs import self_retrain
    _populate(db)
    trials = _Trials()
    slot = START + pd.Timedelta(days=DAYS + 6, hours=7)
    self_retrain(_ctx(tmp_path, trials, clock=lambda: slot), slot)
    n = len(trials.rows)
    assert n >= 1
    self_retrain(_ctx(tmp_path, trials, clock=lambda: slot), slot)
    assert len(trials.rows) == n


def test_a_broker_whose_read_fails_has_its_active_models_demoted_and_nothing_of_it_stays_active(
        tmp_path, db, monkeypatch):
    """Code review L1: fail closed on a failed broker read (its models demoted). F4 (2026-11-30) replaced quant (a)'s
    run-wide hold: the failed broker's pre-named arms complete the Holm family at p = 1 instead."""
    from goldbot.ops.jobs import self_retrain
    _populate(db)
    _run(db)
    _populate(db, day_from=DAYS, days=7)
    _run(db, days=DAYS + 7)
    assert _models(db)["A"][-1][1] == "active"

    def boom(*_a: Any, **_k: Any) -> Any:
        raise OSError("store unreadable")
    monkeypatch.setattr(sr, "compute_broker", boom)
    slot = pd.Timestamp("2027-01-03 15:00", tz="UTC")
    out = self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: slot), slot)
    assert out["hold"] is None and out["brokers"]["icm"]["demoted"] == 1
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM self_retrain_models WHERE status = 'active'").fetchone()[0] == 0


def test_a_catch_up_run_activates_at_the_next_sunday_open_after_now(tmp_path, db):
    from goldbot.ops.jobs import self_retrain
    slot = pd.Timestamp("2026-11-22 15:00", tz="UTC")
    now = pd.Timestamp("2026-11-24 22:30", tz="UTC")
    out = self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: now), slot)
    assert out["activation"] == pd.Timestamp("2026-11-29 22:00", tz="UTC").isoformat()


def test_switched_off_the_job_records_a_disabled_run_and_demotes_every_active_model(tmp_path, db):
    from goldbot.ops.jobs import self_retrain
    _populate(db)
    _run(db)
    _populate(db, day_from=DAYS, days=7)
    _run(db, days=DAYS + 7)
    slot = pd.Timestamp("2027-01-03 15:00", tz="UTC")
    out = self_retrain(_ctx(tmp_path, _Trials(), enabled=False, clock=lambda: slot), slot)
    assert out["enabled"] is False and out["demoted"] == 1
    with db.connection() as conn:
        runs = sr.latest_runs(conn)
    assert runs and runs[0]["status"] == "disabled"
    assert sr.health(runs, slot, enabled=False)[0] == "warn"


def test_a_model_row_a_newer_release_wrote_with_an_extra_field_still_reads():
    """AGENT_STANDARDS S12 / ADR 0010: a stored model with a field this release does not know is read, not refused."""
    m = sr.fit_logit(sr.design(_frame(np.random.default_rng(14), arms=1, days=8, per_day=20, ctrl_per_day=0)),
                     np.r_[np.zeros(80), np.ones(80)].astype(int))
    newer = json.dumps({**json.loads(m.model_dump_json()), "calibrator": {"kind": "platt"}})
    assert sr._model(newer) == m


def test_no_engine_or_execution_module_reads_the_self_retrain_tables_except_the_shadow_scorer():
    """ADR 0101: engine/shadow_scoring.py is the one engine module that reads `self_retrain_models` (scores logged;
    a gate only on a demo account whose flag is on, with a spec in its GATE_SPECS). No other engine, execution or risk
    module names the tables or imports the trainer."""
    root = Path(__file__).resolve().parents[1] / "goldbot"
    for sub in ("engine", "execution", "risk"):
        for f in (root / sub).rglob("*.py"):
            text = f.read_text()
            ast.parse(text)
            if f.name == "shadow_scoring.py":
                continue
            assert "self_retrain_models" not in text and "self_retrain_runs" not in text, f
            assert "import self_retrain" not in text and "research.self_retrain import" not in text, f


def test_the_run_counts_the_candidates_voided_for_a_stop_inside_the_spread(db):
    """Quant review of #442 (LOW 3): prereg amendment, excluded rows: "candidates whose stop is below min_label_stop
    (never labelled; counted in the run detail)"."""
    _populate(db, days=3)
    ex.record_candidate(db, candidate_id="tiny", account_id="icm-probe", broker="icm", arm_id="D1", family="fam",
                        style="intraday", tf="15m", side=1, decision_utc=START + pd.Timedelta(days=1, minutes=7),
                        stop_dist=0.0002, target_dist=0.0002, max_hold_s=7200, taken=False, mu=0.0, branch="blocked",
                        u=0.5, blocked_reason="cap")
    ex.void_inside_spread(db, ["tiny"])
    _, counts = sr.load_rows(db, broker="icm", cutoff=START + pd.Timedelta(days=4), holdout=None)
    assert counts["stop_inside_spread"] == 1


def test_the_trainer_records_each_models_sha256_and_training_feature_versions(db):
    """Provenance for the shadow scorer (engine/shadow_scoring.py, ADR 0101): each model row carries the sha256 of its
    stored JSON text and the feature versions of the snapshots it trained on, and passes the scorer's load checks."""
    from goldbot.engine import shadow_scoring
    _populate(db)
    _run(db)
    with db.connection() as conn:
        rows = conn.execute("SELECT model, model_sha256, feature_versions FROM self_retrain_models").fetchall()
    assert rows
    for body, sha, fvs in rows:
        assert sha == sr.model_sha256(body) == hashlib.sha256(body.encode()).hexdigest()
        assert json.loads(fvs) == ["f-test"]
    got, problems = shadow_scoring.load_models(db, "icm")
    assert got and not problems


def test_the_coverage_census_buckets_agree_with_the_jobs_funnel(db, tmp_path):
    """scripts/research/self_retrain_coverage.py (coverage 2026-11-29): its per-label buckets, read on a backup-API copy
    of aux.db, add up to the job's own funnel counts (so the brain census and the run's detail tell one story)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "sr_coverage", Path(__file__).parents[1] / "scripts" / "research" / "self_retrain_coverage.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    late = sr.NOMINAL_FROM + pd.Timedelta(hours=8)
    rng = np.random.default_rng(3)
    early = _write(db, arm="A", day=0, k=0, r=1.0, x=_feats(rng), pit="nominal")
    _write(db, arm="A", day=0, k=1, r=1.0, x=_feats(rng), snapshot="none")
    _write(db, arm="A", day=0, k=2, r=1.0, x=_feats(rng), start=late, snapshot="none")
    _write(db, arm="A", day=0, k=3, r=1.0, x=_feats(rng), start=late, snapshot="error")
    ok = _write(db, arm="A", day=0, k=4, r=1.0, x=_feats(rng), pit="nominal", start=late)
    _write(db, arm="A", day=0, k=5, r=1.0, x=_feats(rng), pit="nominal", start=late)       # not audited clean
    _write(db, arm="A", day=1, k=0, r=1.0, x=_feats(rng), start=late, hold_s=30 * 86_400)  # open horizon
    (tmp_path / "copy").mkdir()
    cdb = Database(mod.copy_ro(db.path, tmp_path / "copy"), "aux", migrate=False)
    cut = late + pd.Timedelta(days=2)
    rows, c = sr.load_rows(cdb, broker="icm", cutoff=cut, holdout=None, nominal_ok={ok, early})
    obs = ex.read_obs(cdb, broker="icm", as_of=cut, evidence="posterior", instrument=ex.GOLD,
                      replay_version=ex.REPLAY_V2)
    obs = obs[obs["label_sim_r"].notna()].reset_index(drop=True)
    keys = ("open_horizon", "pre_nominal_from", "no_snapshot", "snapshot_failed", "nominal_not_audited_clean",
            "with_features")
    got = mod.buckets(cdb, obs, rows, cutoff=cut, capped=set(), nominal_ok={ok, early},
                      broker="icm").value_counts().to_dict()
    want = {k: c[k] for k in keys if c[k]}
    assert got == want and sum(got.values()) == c["labels"] == 7
    # code review LOW on #533: a broker in the spec's nominal_early_brokers skips the floor, as load_rows does
    v3 = sr.SR_V3.model_copy(update={"nominal_early_brokers": ("icm",)})
    rows3, c3 = sr.load_rows(cdb, broker="icm", cutoff=cut, holdout=None, nominal_ok={ok, early}, spec=v3)
    got3 = mod.buckets(cdb, obs, rows3, cutoff=cut, capped=set(), nominal_ok={ok, early}, broker="icm",
                       spec=v3).value_counts().to_dict()
    assert c3["pre_nominal_from"] == 0 and "pre_nominal_from" not in got3
    assert got3 == {k: c3[k] for k in keys if c3[k]}


def test_a_broker_with_only_control_rows_reads_no_arms_instead_of_failing() -> None:
    """Brain 2026-11-29 15:03: vantage-demo is replay-only (controls only, no strategy rows), and `strat[[]]` dropped
    every column, so `groupby("arm_id")` raised KeyError and the weekly run recorded vantage:error."""
    f = _frame(np.random.default_rng(3), arms=1, days=5, per_day=4, ctrl_per_day=4)
    only_ctrl = f[f["is_control"].astype(bool)].reset_index(drop=True)
    assert sr.read_arms(only_ctrl, named_controls={}, rules={}, cutoff=START + pd.Timedelta(days=30)) == {}
    f.loc[f["arm_id"] == "A0", "arm_id"] = "VX"         # not pre-named (the module fixture pre-names A0..A9)
    rules = {"VX": {"control_mode": "replay_only"}}      # the vantage rule: strategy rows exist, every one excluded
    assert "VX" not in sr.PRENAMED and sr.strategy_excluded("VX", rules)
    assert sr.read_arms(f, named_controls={}, rules=rules, cutoff=START + pd.Timedelta(days=30)) == {}


# ------------------------------------------------------------------------------- learning brokers (failure isolation)
def _foreign_row(db: Database, *, account_id: str, broker: str, arm: str = "A", at: pd.Timestamp = START,
                 hold_s: int = 7200) -> None:
    """One exploration candidate of another broker ("oldco": a broker whose accounts no longer learn; its rows stay
    on the brain), never labelled."""
    ex.record_candidate(db, candidate_id=f"{broker}-1" if arm == "A" else f"{broker}-{arm}", account_id=account_id,
                        broker=broker, arm_id=arm,
                        family="fam", style="intraday", tf="15m", side=1, decision_utc=at, stop_dist=3.0,
                        target_dist=3.0, max_hold_s=hold_s, taken=False, mu=0.0, branch="blocked", u=0.5,
                        blocked_reason="cap", is_control=False)


def _spy_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    called: list[str] = []
    real = sr.compute_broker

    def spy(db: Database, **kw: Any) -> Any:
        called.append(kw["broker"])
        return real(db, **kw)
    monkeypatch.setattr(sr, "compute_broker", spy)
    return called


@pytest.mark.parametrize("oldco_accounts", [[], [_account("oldco-demo", "oldco", exploration=False)]],
                         ids=["account-disabled", "exploration-off"])
def test_a_broker_with_no_enabled_exploring_account_is_never_read_and_never_holds_the_enabled_brokers(
        tmp_path, monkeypatch, oldco_accounts):
    """Failure isolation (2026-11-30; on 2026-11-29 vantage's failed read held icm): the run list is the brokers of
    the enabled accounts with exploration on. oldco's rows stay in exploration_obs, but it is not read (its journal
    is unreadable here), gets no run row, holds nothing, adds no judged pair to the Holm family and, listed in
    retired_brokers, does not WARN health."""
    from goldbot.ops.jobs import self_retrain
    slot = START + pd.Timedelta(days=DAYS + 6, hours=7)
    base_db = Database.open(tmp_path / "base", "aux")              # the same icm data without any oldco row
    _populate(base_db)
    base_trials = _Trials()
    base = self_retrain(_ctx(tmp_path / "base", base_trials, clock=lambda: slot), slot)

    db = Database.open(tmp_path, "aux")
    _populate(db)
    _foreign_row(db, account_id="oldco-demo", broker="oldco")
    sr.record_failure(db, broker="oldco", slot=slot - pd.Timedelta(days=7), cutoff=slot - pd.Timedelta(days=8),
                      status="error", error="KeyError: 'arm_id'")      # its last (failed) run before retirement
    called = _spy_reads(monkeypatch)
    trials = _Trials()
    store = _Store(unreadable=frozenset({"oldco-demo"}))
    out = self_retrain(_ctx(tmp_path, trials, clock=lambda: slot, store=store, retired=["oldco"],
                            accounts=[_account("icm-probe", "icm"), *oldco_accounts]), slot)

    assert called == ["icm"]                                                     # (a) oldco never read
    with db.connection() as conn:
        brokers = {b for (b,) in conn.execute("SELECT broker FROM self_retrain_runs WHERE slot_ns = ?",
                                              (int(slot.value),))}
    assert brokers == {"icm"}                                                    # (b) no run row for oldco
    assert out["hold"] is None and "error" not in out and "oldco" not in out["brokers"]   # (c) icm unheld
    with db.connection() as conn:                  # (f) read at the run's wall clock (the fixture's slot is ahead)
        runs = sr.latest_runs(conn)
    assert [r["broker"] for r in runs] == ["icm"]
    assert sr.health(runs, pd.Timestamp(runs[0]["run_ns"], unit="ns", tz="UTC"), enabled=True)[0] == "ok"
    assert "oldco" not in out["health"]
    assert out["n_judged"] == base["n_judged"] >= 1                              # (g) the Holm family is icm's
    assert {r["config"]["broker"] for r in trials.rows} == {"icm"}
    assert [r["results"] for r in trials.rows] == [r["results"] for r in base_trials.rows]


def test_an_active_model_of_a_retired_broker_is_demoted_fail_closed(tmp_path, db):
    """A broker in exploration_obs with no enabled account cannot be watched, so its active models are demoted
    with the reason "broker retired: no enabled account"; it gets no run row."""
    from goldbot.ops.jobs import self_retrain
    _populate(db)
    _run(db)
    _populate(db, day_from=DAYS, days=7)
    _run(db, days=DAYS + 7)
    _foreign_row(db, account_id="oldco-demo", broker="oldco")
    with db.write() as conn:                       # the active model belongs to oldco (as if trained on its rows)
        conn.execute("UPDATE self_retrain_models SET broker = 'oldco' WHERE status = 'active'")
    slot = pd.Timestamp("2027-01-03 15:00", tz="UTC")
    out = self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: slot, retired=["oldco"]), slot)
    assert out["retired"] == {"oldco": {"demoted": 1, "listed": True}}
    with db.connection() as conn:
        assert conn.execute("SELECT status, status_reason FROM self_retrain_models WHERE broker = 'oldco'"
                            ).fetchall() == [("demoted", "broker retired: no enabled account")]
        assert conn.execute("SELECT COUNT(*) FROM self_retrain_runs WHERE broker = 'oldco'").fetchone()[0] == 0


def _second_pass_ready(state_dir: Path) -> pd.Timestamp:
    """icm's arm A passed once (the job's Sunday run of 2026-12-06, icm alone) and has a week of confirmation rows:
    the job's run at the returned slot is its second consecutive pass."""
    from goldbot.ops.jobs import self_retrain
    db = Database.open(state_dir, "aux")
    _populate(db)
    first = pd.Timestamp("2026-12-06 15:00", tz="UTC")
    self_retrain(_ctx(state_dir, _Trials(), clock=lambda: first), first)
    _populate(db, day_from=DAYS, days=7)
    return pd.Timestamp("2026-12-13 15:00", tz="UTC")


def _active_model_of(db: Database, *, broker: str, arm: str) -> None:
    """An active model of `broker`/`arm` (a copy of any stored model row under that broker and arm)."""
    with db.write() as conn:
        cols = [c[1] for c in conn.execute("PRAGMA table_info(self_retrain_models)")]
        sel = ", ".join({"model_version": f"'{broker}-{arm}-m'", "broker": f"'{broker}'", "arm_id": f"'{arm}'",
                         "status": "'active'"}.get(c, c) for c in cols)
        conn.execute(f"INSERT INTO self_retrain_models ({', '.join(cols)}) SELECT {sel} FROM self_retrain_models "
                     "LIMIT 1")


def _boom_on(monkeypatch: pytest.MonkeyPatch, broker: str) -> None:
    real = sr.compute_broker

    def boom(db_: Database, **kw: Any) -> Any:
        if kw["broker"] == broker:
            raise KeyError("arm_id")
        return real(db_, **kw)
    monkeypatch.setattr(sr, "compute_broker", boom)


def test_a_failed_broker_read_enters_its_prenamed_arms_at_p_one_and_never_holds_the_others(tmp_path, monkeypatch):
    """F4 (quant ruling 2026-11-30, prereg section 3 amendment): "when a run broker's read fails, every pre-named arm
    registered on that broker enters the run's Holm family at p = 1 (m may exceed MAX_JUDGED); its unread pairs book
    no K and its active models are demoted. Other brokers' pairs may activate." A failing vantage read beside icm's
    passing arm A: icm's A activates under the enlarged m, vantage's active model is demoted, no vantage K row."""
    from goldbot.ops.jobs import self_retrain
    accounts = [_account("icm-probe", "icm"), _account("vantage-demo", "vantage")]
    slot = _second_pass_ready(tmp_path / "base")                     # the same icm data, no vantage failure
    base_trials = _Trials()
    base = self_retrain(_ctx(tmp_path / "base", base_trials, clock=lambda: slot), slot)

    _second_pass_ready(tmp_path)
    db = Database.open(tmp_path, "aux")
    for arm in ("A1", "A2", "VX"):                                  # two pre-named arms on vantage, one not
        _foreign_row(db, account_id="vantage-demo", broker="vantage", arm=arm)
    _active_model_of(db, broker="vantage", arm="A1")
    _boom_on(monkeypatch, "vantage")
    trials = _Trials()
    out = self_retrain(_ctx(tmp_path, trials, clock=lambda: slot, accounts=accounts), slot)

    assert out["hold"] is None and out["brokers"]["vantage"]["error"] == "KeyError"
    assert out["holm_unread"] == {"vantage": ["A1", "A2"]}
    assert out["holm_m"] == base["holm_m"] + 2
    assert _models(db)["A"][-1][1] == "active" and "icm:A" in out["reactivation_candidates"]   # icm activates
    with db.connection() as conn:
        assert conn.execute("SELECT status FROM self_retrain_models WHERE broker = 'vantage'").fetchall() == [
            ("demoted",)]
    assert {r["config"]["broker"] for r in trials.rows} == {"icm"}                 # no K for the unread pairs
    assert all(r["results"]["holm_m"] == out["holm_m"] for r in trials.rows)      # K rows record holm_m (quant F4)
    p_base = {r["config"]["arm"]: r["results"]["p_holm"] for r in base_trials.rows}
    p_now = {r["config"]["arm"]: r["results"]["p_holm"] for r in trials.rows}
    assert p_base["A"] <= p_now["A"] <= sr.ALPHA                   # the larger m costs; A still passes


# ------------------------------------------------------------------------- a broker with no labels is a skip (11-29)
def _void_r2(db: Database, candidate_id: str) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO exploration_label_void (candidate_id, replay_version, reason, decided_ns) "
                     "VALUES (?, 'r2', 'test', 0)", (candidate_id,))


@pytest.mark.parametrize("vantage_row", ["open_horizon", "voided_r2_label"])
def test_a_broker_with_no_labels_is_recorded_as_a_skip_and_the_run_still_trains_the_others(tmp_path, vantage_row):
    """Brain 2026-11-29: vantage had 0 labels and the run recorded vantage:error, so health read "self-retrain run
    failed". Prereg section 3 note 2026-12-02: "A run broker whose read finds no gold candidate with a full horizon by
    the cutoff (r2 voids excluded) is a skip: none of its pairs is read or enters the Holm family, and its active
    models are demoted." Here its only candidate, on the pre-named RBR15, has an open horizon or a voided r2 label."""
    from goldbot.ops.jobs import self_retrain
    from goldbot.research.exploration_data import model_cutoff
    accounts = [_account("icm-probe", "icm"), _account("vantage-demo", "vantage")]
    slot = _second_pass_ready(tmp_path)
    db = Database.open(tmp_path, "aux")
    if vantage_row == "open_horizon":                  # decided an hour before the cutoff, 2 h horizon: not complete
        _foreign_row(db, account_id="vantage-demo", broker="vantage", arm="RBR15",
                     at=model_cutoff(slot)[0] - pd.Timedelta(hours=1))
    else:                                              # horizon complete, but its r2 label is void
        _foreign_row(db, account_id="vantage-demo", broker="vantage", arm="RBR15")
        _void_r2(db, "vantage-RBR15")
    _active_model_of(db, broker="vantage", arm="RBR15")
    out = self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: slot, accounts=accounts), slot)

    assert out["brokers"]["vantage"]["skipped"] == "no labels" and "error" not in out["brokers"]["vantage"]
    assert out["holm_unread"] == {}         # a skip is no failed read: RBR15 (pre-named) enters no Holm family (F4)
    assert "icm:A" in out["reactivation_candidates"]        # the run still trains and activates icm
    with db.connection() as conn:
        runs = {r["broker"]: r for r in sr.latest_runs(conn)}
        assert conn.execute("SELECT status FROM self_retrain_models WHERE broker = 'vantage'").fetchall() == [
            ("demoted",)]
    assert runs["vantage"]["status"] == "skipped" and runs["icm"]["status"] == "ok"
    assert json.loads(runs["vantage"]["detail"])["skip"] == "no labels"
    assert "failed" not in out["health"] and "vantage skipped (no labels)" in out["health"]
    at = pd.Timestamp(max(r["run_ns"] for r in runs.values()), unit="ns", tz="UTC")   # the fixture's slot is ahead
    assert sr.health(list(runs.values()), at, enabled=True)[0] == "ok"


def test_a_genuine_exception_on_a_broker_read_is_still_an_error_not_a_skip(tmp_path, monkeypatch):
    from goldbot.ops.jobs import self_retrain
    accounts = [_account("icm-probe", "icm"), _account("vantage-demo", "vantage")]
    slot = _second_pass_ready(tmp_path)
    _boom_on(monkeypatch, "vantage")
    out = self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: slot, accounts=accounts), slot)
    assert out["brokers"]["vantage"]["error"] == "KeyError" and "skipped" not in out["brokers"]["vantage"]
    with Database.open(tmp_path, "aux").connection() as conn:
        runs = {r["broker"]: r for r in sr.latest_runs(conn)}
    assert runs["vantage"]["status"] == "error"
    at = pd.Timestamp(max(r["run_ns"] for r in runs.values()), unit="ns", tz="UTC")   # the fixture's slot is ahead
    status, reason = sr.health(list(runs.values()), at, enabled=True)
    assert status == "warn" and "self-retrain run failed (vantage:error)" in reason


def test_horizon_complete_candidates_with_no_r2_label_are_a_failed_read_never_a_quiet_skip(tmp_path):
    """Quant F1 on df017896 (prereg section 3 note 2026-12-02): "A broker with at least one such candidate and 0 r2
    labels is a failed read under F4" (the replay labeller stalled): an error row, its pre-named RBR15 enters the
    Holm family at p = 1, its active models are demoted and health says "run failed"."""
    from goldbot.ops.jobs import self_retrain
    accounts = [_account("icm-probe", "icm"), _account("vantage-demo", "vantage")]
    slot = _second_pass_ready(tmp_path)
    db = Database.open(tmp_path, "aux")
    _foreign_row(db, account_id="vantage-demo", broker="vantage", arm="RBR15")     # complete horizon, no r2 label
    _active_model_of(db, broker="vantage", arm="RBR15")
    out = self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: slot, accounts=accounts), slot)

    assert out["brokers"]["vantage"]["error"] == "LabelsMissing" and "skipped" not in out["brokers"]["vantage"]
    assert "RBR15" in out["holm_unread"]["vantage"]
    assert out["holm_m"] == out["n_judged"] + len(out["holm_unread"]["vantage"])
    with db.connection() as conn:
        runs = {r["broker"]: r for r in sr.latest_runs(conn)}
        assert conn.execute("SELECT status FROM self_retrain_models WHERE broker = 'vantage'").fetchall() == [
            ("demoted",)]
    assert runs["vantage"]["status"] == "labels_missing"         # its own status, not a generic error (diag 12-02)
    assert "1 horizon-complete candidates" in json.loads(runs["vantage"]["detail"])["error"]
    at = pd.Timestamp(max(r["run_ns"] for r in runs.values()), unit="ns", tz="UTC")
    status, reason = sr.health(list(runs.values()), at, enabled=True)
    assert status == "warn" and "self-retrain run failed (vantage:labels_missing" in reason
    assert "labels missing" in reason


def test_a_failed_run_row_reads_its_counts_as_unknown_not_zero(db):
    """Diagnostics 2026-12-02: an error row read as "0 labels". A row of `record_failure` has no counts: they read
    None (the table's NOT NULL columns keep a 0 on disk, migration 43, so no table rebuild); an ok row keeps its own."""
    slot = START + pd.Timedelta(days=9)
    sr.record_failure(db, broker="icm", slot=slot, cutoff=slot - pd.Timedelta(days=1), status="error",
                      error="KeyError: 'arm_id'")
    sr.record_failure(db, broker="vantage", slot=slot, cutoff=slot - pd.Timedelta(days=1), status="labels_missing",
                      error="vantage: 3 horizon-complete candidates by the cutoff and 0 r2 labels")
    with db.connection() as conn:
        runs = {r["broker"]: r for r in sr.latest_runs(conn)}
    assert runs["icm"]["status"] == "error" and runs["vantage"]["status"] == "labels_missing"
    for r in runs.values():
        assert all(r[c] is None for c in ("n_labels", "n_with_features", "n_weights", "n_arms", "n_shadow",
                                          "n_demoted")), r
    status, reason = sr.health(list(runs.values()), pd.Timestamp(max(r["run_ns"] for r in runs.values()),
                                                                 unit="ns", tz="UTC"), enabled=True)
    assert status == "warn" and "icm:error" in reason and "vantage:labels_missing" in reason


def test_load_rows_counts_horizon_complete_unlabelled_candidates_without_r2_voids(db):
    """The skip/fail line (prereg section 3 note 2026-12-02) and label_coverage = labels / (labels + unlabelled)."""
    _populate(db, days=3)
    cutoff = START + pd.Timedelta(days=4)
    _foreign_row(db, account_id="icm-probe", broker="icm", arm="RBR15")                      # complete, unlabelled
    _foreign_row(db, account_id="icm-probe", broker="icm", arm="A1")
    _void_r2(db, "icm-A1")                                                                   # complete, r2 void
    _foreign_row(db, account_id="icm-probe", broker="icm", arm="A2", at=cutoff - pd.Timedelta(hours=1))   # open
    _, counts = sr.load_rows(db, broker="icm", cutoff=cutoff, holdout=None)
    assert counts["unlabelled_complete"] == 1
    assert counts["label_coverage"] == pytest.approx(counts["labels"] / (counts["labels"] + 1))


def test_health_reads_a_skipped_broker_as_no_failure_but_an_all_skipped_run_still_warns():
    now = pd.Timestamp("2026-11-30 12:00", tz="UTC")
    run = {"broker": "icm", "status": "ok", "run_ns": int((now - pd.Timedelta(days=1)).value), "n_labels": 900,
           "n_with_features": 800, "n_weights": 82, "n_active": 1, "n_arms": 2}
    skip = run | {"broker": "vantage", "status": "skipped", "n_labels": 0, "n_with_features": 0, "n_weights": 0,
                  "n_active": 0, "n_arms": 0}
    status, reason = sr.health([run, skip], now, enabled=True)
    assert status == "ok" and "failed" not in reason and "vantage skipped (no labels)" in reason
    status, reason = sr.health([skip], now, enabled=True)       # learning must never be silently off
    assert status == "warn" and "0 labels" in reason and "failed" not in reason


def test_holm_counts_unread_pairs_at_p_one_beyond_the_judged_cap():
    """F4: the unread pairs join the family at p = 1, so m is the judged pairs plus the unread ones (it may exceed
    MAX_JUDGED); they get no decision of their own."""
    assert sr.holm({"a": 0.01}) == {"a": 0.01}
    assert sr.holm({"a": 0.01, ("v", "A1"): 1.0, ("v", "A2"): 1.0})["a"] == pytest.approx(0.03)
    assert sr.decide([], serve=True, unread=[("v", "A1")]) == {}


def _icm_active_model(db: Database) -> None:
    _populate(db)
    _run(db)
    _populate(db, day_from=DAYS, days=7)
    _run(db, days=DAYS + 7)
    assert _models(db)["A"][-1][1] == "active"


def test_exploration_off_on_every_icm_account_warns_not_silently_retires(tmp_path, db):
    """Quant C1 on 023727d2: a broker dropped from the run without a retirement record (research.self_retrain.
    retired_brokers) is still demoted (fail closed) but under its own reason, and the run WARNs; a run
    with no broker at all WARNs that learning is off."""
    from goldbot.ops.jobs import self_retrain
    _icm_active_model(db)
    slot = pd.Timestamp("2027-01-03 15:00", tz="UTC")
    out = self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: slot,
                            accounts=[_account("icm-probe", "icm", exploration=False)]), slot)
    assert out["retired"]["icm"] == {"demoted": 1, "listed": False}
    with db.connection() as conn:
        assert conn.execute("SELECT DISTINCT status_reason FROM self_retrain_models WHERE broker = 'icm' AND "
                            "status = 'demoted' AND status_reason LIKE 'broker%'").fetchall() == [
            ("broker dropped: not retired by ADR (exploration off?)",)]
    assert out["health"].startswith("WARN: ")
    assert "broker(s) icm dropped from self-retrain without a retirement record" in out["health"]
    assert "learning off: no enabled exploring broker" in out["health"]


def test_listed_retired_broker_is_ok(tmp_path, db):
    """oldco is in retired_brokers, so its rows drop out quietly (demoted under the retirement reason, no
    WARN about it); the same rows with an empty list are a dropped broker and WARN."""
    from goldbot.ops.jobs import self_retrain
    _populate(db)
    _foreign_row(db, account_id="oldco-demo", broker="oldco")
    slot = START + pd.Timedelta(days=DAYS + 6, hours=7)
    out = self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: slot, retired=["oldco"]), slot)
    assert out["retired"] == {"oldco": {"demoted": 0, "listed": True}}
    assert "dropped" not in out["health"] and "learning off" not in out["health"]
    out2 = self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: slot, retired=[]), slot)
    assert out2["retired"] == {"oldco": {"demoted": 0, "listed": False}}
    assert "broker(s) oldco dropped from self-retrain without a retirement record" in out2["health"]


def test_a_failed_demotion_of_a_retired_broker_never_holds_an_enabled_broker(tmp_path, db, monkeypatch):
    """Quant L2 on 023727d2: the retired broker's demotion is logged and skipped on error; icm still runs unheld."""
    from goldbot.ops.jobs import self_retrain
    _populate(db)
    _foreign_row(db, account_id="oldco-demo", broker="oldco")
    real = sr.demote_broker

    def boom_on_oldco(db_: Database, broker: str, reason: str) -> int:
        if broker == "oldco":
            raise sqlite3.OperationalError("database is locked")
        return real(db_, broker, reason)
    monkeypatch.setattr(sr, "demote_broker", boom_on_oldco)
    slot = START + pd.Timedelta(days=DAYS + 6, hours=7)
    out = self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: slot, retired=["oldco"]), slot)
    assert "error" not in out and out["hold"] is None and "icm" in out["brokers"]
    assert out["retired"]["oldco"] == {"demoted": None, "listed": True, "error": "OperationalError"}


def test_the_snapshot_audit_never_reads_a_retired_brokers_minutes(tmp_path, db, monkeypatch):
    """Quant L1 on 023727d2: the nominal-snapshot audit reads only the run's brokers."""
    from goldbot.ops.jobs import self_retrain
    from goldbot.research import snapshot_audit
    _write(db, arm="A", day=25, k=0, r=0.5, x=_feats(np.random.default_rng(3)), pit="nominal")   # icm, after 11-15
    _foreign_row(db, account_id="oldco-demo", broker="oldco")
    at = START + pd.Timedelta(days=25)
    with db.write() as conn:
        conn.execute("UPDATE exploration_obs SET decision_ns = ? WHERE candidate_id = 'oldco-1'", (int(at.value),))
        conn.execute("INSERT INTO exploration_feature_vectors (sha256, feature_version, n_columns, features, "
                     "recorded_ns) VALUES ('x', 'f-test', 0, '{}', 0)")
        conn.execute("INSERT INTO exploration_feature_snapshots (candidate_id, status, vector_sha256, decision_ns, "
                     "available_utc_max_ns, bars_as_of_ns, pit, nominal_minutes, recorded_ns) VALUES "
                     "('oldco-1', 'ok', 'x', ?, ?, ?, 'nominal', 5, 0)", (int(at.value),) * 3)
    read: list[str] = []

    def spy(store: Any, *, account_id: str, **_: Any) -> pd.DataFrame:
        read.append(account_id)
        raise OSError("no minutes in the test store")
    monkeypatch.setattr(snapshot_audit, "minute_versions", spy)
    slot = START + pd.Timedelta(days=DAYS + 6, hours=7)
    self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: slot, retired=["oldco"]), slot)
    assert "icm-probe" in read and "oldco-demo" not in read


def test_settings_ship_no_retired_broker_and_both_demo_brokers_learn():
    """2026-11-30 (vantage-demo is kept, gold only): research.self_retrain.retired_brokers ships empty, so the brokers
    of the shipped enabled accounts with exploration on all learn, vantage beside icm."""
    from goldbot.config import load_settings
    from goldbot.ops import jobs
    from goldbot.ops.accounts import enabled_accounts
    s = load_settings()
    assert s.research.self_retrain.retired_brokers == []
    ctx: Any = SimpleNamespace(settings=s, accounts=enabled_accounts(logins=False))
    assert {"icm", "vantage"} <= set(jobs.learning_brokers(ctx))


def test_shared_control_rows_on_two_accounts_of_a_broker_count_once():
    """Quant C1 (b) on the rl-v1 account amendments: a control registered on two accounts of one broker (RBRC15 on
    icm-probe and icm-demo) records one candidate per account for each event; the baseline counts each event (broker,
    arm, decision close, side) once, the lowest account id's row, before any count or mean."""
    f = _frame(np.random.default_rng(31), arms=1, days=12, per_day=5, ctrl_per_day=5).assign(account_id="icm-probe",
                                                                                            broker="icm")
    since = START - pd.Timedelta(days=1)
    one = sr.control_rows(f, "A0", named={"A0": "CTRL"}, since=since)
    ctrl = f[f["arm_id"] == "CTRL"]
    twin = ctrl.iloc[: len(ctrl) // 2].assign(account_id="icm-demo", candidate_id=lambda d: d["candidate_id"] + "-d")
    both = sr.control_rows(pd.concat([f, twin], ignore_index=True), "A0", named={"A0": "CTRL"}, since=since)
    assert len(both) == len(one) == 60
    assert sorted(both["r"]) == sorted(one["r"])


def test_vantage_pairs_of_the_cohort_are_counted_never_judged(monkeypatch, tmp_path):
    """prereg-amendment-2026-12-01-vantage-learning-cohort.md section 5 (quant C7, decided pre-data): while the vantage
    cohort or rl-v1 C runs, sr-v2 reports the vantage pairs of rl_update.ARMS["vantage"] with counts only and never
    judges them: they book no K and cannot become ACTIVE. The same arm on icm is judged as before."""
    from goldbot.ops.jobs import self_retrain
    from goldbot.research.rl_update import ARMS
    seven = frozenset(ARMS["vantage"])
    cohort = SimpleNamespace(arms=("RBR15", "S1A"))
    vantage = SimpleNamespace(account_id="vantage-demo", broker="vantage", symbol="XAUUSD+", rl_policy=None,
                              exploration=SimpleNamespace(enabled=True, cohort=cohort))
    serving_c = SimpleNamespace(account_id="vantage-demo", broker="vantage", rl_policy=SimpleNamespace(variant="C"),
                                exploration=SimpleNamespace(enabled=True, cohort=None))
    icm = _account("icm-probe", "icm")
    assert sr.count_only_arms([icm, vantage]) == {"vantage": seven}
    assert sr.count_only_arms([icm, serving_c]) == {"vantage": seven}
    # the read: counts only, flagged
    f = _frame(np.random.default_rng(5), arms=1, days=30, per_day=12, ctrl_per_day=12)
    f.loc[f["arm_id"] == "A0", "arm_id"] = "RBR15"
    got = sr.read_arms(f, named_controls={"RBR15": "CTRL"}, rules={}, cutoff=START + pd.Timedelta(days=31),
                       boot=200, count_only={"RBR15"})
    assert got["RBR15"]["count_only"] is True and "_oos" not in got["RBR15"]
    assert set(got["RBR15"]["metrics"]) <= set(sr.COUNT_KEYS)
    # the gate: a passing vantage read flagged count-only is never judged; the icm one is
    flagged = _passing_read("vantage", 0.001, count_only=True)
    flagged["arms"] = {"RBR15": flagged["arms"].pop("A")}
    plain = _passing_read("icm", 0.001)
    plain["arms"] = {"RBR15": plain["arms"].pop("A")}
    assert sr.judged_pairs([flagged, plain]) == [("icm", "RBR15")]
    d = sr.decide([flagged, plain], serve=True)
    assert d[("vantage", "RBR15")]["judged"] is False and d[("vantage", "RBR15")]["status"] == "shadow"
    assert "never judged" in d[("vantage", "RBR15")]["reason"] and d[("icm", "RBR15")]["judged"] is True
    # the job hands each broker its count-only arms
    seen: dict[str, Any] = {}

    def spy(db: Database, **kw: Any) -> Any:
        seen[kw["broker"]] = frozenset(kw.get("count_only", ()))
        return {"broker": kw["broker"], "counts": {}, "arms": {}, "active": {}}
    monkeypatch.setattr(sr, "compute_broker", spy)
    slot = pd.Timestamp("2026-12-06 15:00", tz="UTC")
    self_retrain(_ctx(tmp_path, _Trials(), clock=lambda: slot, accounts=[icm, vantage]), slot)
    assert seen == {"icm": frozenset(), "vantage": seven}


def test_a_count_only_vantage_pair_has_no_fitted_model():
    """Quant condition on #588: a count-only pair (`count_only_arms`) is never fitted, so no sr-v2 shadow filter of it
    exists to gate the vantage cohort's sends on vantage-demo (`model_gate: true`). The same rows without the flag
    are fitted as before."""
    f = _frame(np.random.default_rng(5), arms=1, days=30, per_day=12, ctrl_per_day=12)
    f.loc[f["arm_id"] == "A0", "arm_id"] = "RBR15"
    kw: dict[str, Any] = {"named_controls": {"RBR15": "CTRL"}, "rules": {}, "cutoff": START + pd.Timedelta(days=31),
                          "boot": 200}
    assert sr.read_arms(f, **kw)["RBR15"]["model"] is not None
    got = sr.read_arms(f, **kw, count_only={"RBR15"})["RBR15"]
    assert got["model"] is None and got["count_only"] is True
    d = sr.decide([{"broker": "vantage", "counts": {}, "active": {}, "arms": {"RBR15": got}}], serve=True)
    assert d[("vantage", "RBR15")]["gate_pass"] is False and "never judged" in d[("vantage", "RBR15")]["reason"]


def test_health_sums_counts_over_ok_rows_only_and_says_failed_counts_are_unknown(db):
    """Quant LOW-1 on d8d1e14a: two failed brokers' counts are unknown, not 0; the summary counts the ok rows and says
    so."""
    slot = START + pd.Timedelta(days=9)
    for broker in ("icm", "vantage"):
        sr.record_failure(db, broker=broker, slot=slot, cutoff=slot - pd.Timedelta(days=1), status="error",
                          error="KeyError: 'arm_id'")
    with db.connection() as conn:
        runs = sr.latest_runs(conn)
    at = pd.Timestamp(max(r["run_ns"] for r in runs), unit="ns", tz="UTC")
    status, reason = sr.health(runs, at, enabled=True)
    assert status == "warn" and "0 labels (2 broker(s) failed: counts unknown, not 0)" in reason
    ok = {"broker": "x", "status": "ok", "run_ns": runs[0]["run_ns"], "n_labels": 900, "n_with_features": 850,
          "n_weights": 82, "n_arms": 3, "n_active": 1}
    assert "900 labels (2 broker(s) failed: counts unknown, not 0), 850 with features" in sr.health(
        [ok, *runs], at, enabled=True)[1]
    assert "counts unknown" not in sr.health([ok], at, enabled=True)[1]


# ---------------------------------------------------------------------------------------------- named controls (ARM-SPEC)
def _spec(tmp_path: Path, rows: list[dict[str, Any]]) -> Path:
    import yaml
    p = tmp_path / "arms.yaml"
    p.write_text(yaml.safe_dump({"arms": rows}))
    return p


def test_a_replay_control_row_is_the_named_control_of_the_arm_it_twins(tmp_path):
    """Self-retrain card (prereg-2026-11-24-self-retrain.md): "RBRC15 is RBR15's named control"; RBRC15's row says
    params.control "replay:RBR15" (erratum prereg-amendment-2026-12-07-rbr15-control-erratum.md)."""
    from goldbot.ops.jobs import named_controls
    p = _spec(tmp_path, [{"id": "X15", "role": "strategy", "params": {}},
                         {"id": "XC15", "role": "control", "params": {"control": "replay:X15"}}])
    assert named_controls(p) == {"X15": "XC15"}


def test_a_learning_blocks_control_wins_over_a_replay_twin_naming_the_same_arm(tmp_path):
    from goldbot.ops.jobs import named_controls
    p = _spec(tmp_path, [{"id": "XC15", "role": "control", "params": {"control": "replay:X15"}},
                         {"id": "X15", "role": "learning", "params": {}, "learning": {"control": "LX"}}])
    assert named_controls(p) == {"X15": "LX"}


def test_a_hash_rule_a_bare_id_or_a_non_control_row_names_no_arm(tmp_path):
    from goldbot.ops.jobs import named_controls
    p = _spec(tmp_path, [{"id": "F1C", "role": "control", "params": {"control": "hash_side_at_F1A_decision_times"}},
                         {"id": "GS1C", "role": "control", "params": {"control": "GS1"}},
                         {"id": "S0", "role": "strategy", "params": {"control": "replay:S1A"}}])
    assert named_controls(p) == {}


def test_the_arm_spec_names_rbrc15_as_rbr15s_control_as_the_signed_card_says():
    from goldbot.ops.jobs import named_controls
    got = named_controls()
    assert (got["RBR15"], got["RBR15RL"]) == ("RBRC15", "RBRC15")


def test_every_named_control_agrees_with_the_strategy_catalogues_pairing():
    """One arm, one twin: the self-retrain baseline and the twin report (catalogue fallback) never disagree."""
    from goldbot.api.strategy_labels import load_catalog
    from goldbot.ops.jobs import named_controls
    cat = {k: v.control_arm for k, v in load_catalog().arms.items() if v.control_arm}
    assert {k: (v, cat[k]) for k, v in named_controls().items() if k in cat and cat[k] != v} == {}


def test_count_only_arms_holds_after_the_vantage_cohort_until_passes_or_is_removed():
    """Quant C3 on prereg-amendment-2026-12-07-rbr15-control-erratum.md: "For the life of sr-v2, the seven vantage pairs
    (rl_update.ARMS["vantage"]) stay counts-only and never judged, whatever the cohort's until and whether or not the
    cohort block exists." Their rows from 2026-12-02 were outcome-read, so they are never pre-data evidence."""
    from goldbot.ops.accounts import load_accounts
    from goldbot.research.rl_update import ARMS
    seven = {"vantage": frozenset(ARMS["vantage"])}
    ended = SimpleNamespace(account_id="vantage-demo", broker="vantage", rl_policy=None,
                            exploration=SimpleNamespace(enabled=True, cohort=SimpleNamespace(
                                arms=tuple(ARMS["vantage"]), until="2026-12-06")))
    icm = _account("icm-probe", "icm")
    assert sr.count_only_arms([icm, ended]) == seven
    assert sr.count_only_arms([icm, _account("vantage-demo", "vantage")]) == seven       # no cohort block
    assert sr.count_only_arms([icm]) == seven                                            # no vantage account
    assert sr.count_only_arms([a for a in load_accounts(logins=False).values() if a.enabled]) == seven
