"""geo-v1 serving wiring (goldbot/engine/geo_wiring.py, slice S4) and the S3 carry-overs in shadow_scoring: S2's store
and S1's model behind S3's protocols, attached only to a demo icm geo_policy account, the GEO vector build lane and
the gate-eligible count without GEO rows. Synthetic artifacts only; nothing is sent."""
from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.engine import exploration, geo_serve, geo_wiring, shadow_scoring
from goldbot.engine.geo_serve import GeoDecision
from goldbot.research import geo_store as gs
from goldbot.research import self_retrain as sr
from tests.test_geo_serve import _geo_arm, _learn
from tests.test_geo_train import NOW, _artifact, _history, _trainer

CLOSE = pd.Timestamp("2026-12-14 10:15", tz="UTC")


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database(tmp_path / "aux.db", "aux")


def _served(db: Database) -> gs.GeoModel:
    hist = _history()
    t = _trainer(hist)
    m = _artifact(db, t, hist, t.fit(hist, np.ones(len(hist)), init=None, params=None, seed=1))
    gs.promote(db, m.model_sha, reason="test", now=NOW)
    return m


def _decision(cid: str = "c1", **kw: Any) -> GeoDecision:
    base = dict(candidate_id=cid, account_id="icm-probe", arm_id="Z9DGEO", base_arm="Z9D", model_sha="a" * 64,
                branch="model", template=1, stop_usd=3.0, target_usd=4.5, size_scale=0.5, keep=True, sends=True,
                explored=False, p_send=1.0, p_action=0.78, shadow=True, decision_ns=1, written_ns=2)
    return GeoDecision(**{**base, **kw})


# ---------------------------------------------------------------------------------------------- shadow_scoring
def test_a_geo_row_is_never_model_gated_nor_counted_gate_eligible() -> None:
    assert not shadow_scoring.arm_gateable(_geo_arm())
    assert shadow_scoring.arm_gateable(_learn("L1"))


def test_the_geo_lane_builds_a_vector_for_a_base_arm_no_filter_gates(tmp_path: Path) -> None:
    sc = shadow_scoring.ShadowScorer(exploration.ledger_db(str(tmp_path)), "icm", start=False)
    sc.loaded_at = 1.0                                     # models loaded: none gates arm "Z9D"
    assert sc.prewarm("Z9D", "15m", CLOSE, pd.DataFrame()) is False
    assert sc.prewarm("Z9D", "15m", CLOSE, pd.DataFrame(), geo=True) is True          # queued on the build lane
    assert (("15m", int(CLOSE.value)) in sc.warming)


# ---------------------------------------------------------------------------------------------- the store
def test_serving_reads_the_pointer_and_sends_only_under_the_history_pass(db: Database) -> None:
    m = _served(db)
    gate = {"ok": False}
    store = geo_wiring.AuxGeoStore(db, gate=lambda: (gate["ok"], "t"), psi_capped=lambda: False)
    p = store.serving()
    assert p is not None and p.model_sha == m.model_sha and p.verdict is None          # shadow before the PASS
    gate["ok"] = True
    assert store.serving().verdict == geo_serve.PASS_VERDICT                          # type: ignore[union-attr]
    broken = geo_wiring.AuxGeoStore(db, gate=lambda: 1 / 0, psi_capped=lambda: False)  # type: ignore[arg-type,return-value]
    assert broken.serving().verdict is None                                           # type: ignore[union-attr]


def test_no_pointer_serves_nothing(db: Database) -> None:
    assert geo_wiring.AuxGeoStore(db, gate=lambda: (True, "t")).serving() is None


def test_the_served_model_scores_every_template_from_one_vector(db: Database) -> None:
    m = _served(db)
    model = geo_wiring.AuxGeoStore(db, gate=lambda: (True, "t")).load(m.model_sha)
    assert model.model_sha == m.model_sha and len(model.columns) == 40 and model.sigma_ref > 0
    vec = {c: 0.1 for c in sr.FEATURES} | {"atr14": 3.0}
    got = model.score(vec, arm_id="Z9D", tf="5m", side=1, templates=(0, 1, 3))
    assert [s.template for s in got] == [0, 1, 3]
    assert all(math.isfinite(v) for s in got for v in (s.mean, s.q20, s.q80))


def test_a_corrupt_or_missing_artifact_does_not_load(db: Database) -> None:
    store = geo_wiring.AuxGeoStore(db, gate=lambda: (True, "t"))
    with pytest.raises(gs.GeoArtifactError):
        store.load("f" * 64)


def test_decisions_are_written_once_and_replayed(db: Database) -> None:
    store = geo_wiring.AuxGeoStore(db, gate=lambda: (True, "t"))
    first = store.put_decision(_decision())
    again = store.put_decision(_decision(template=3, size_scale=1.0))
    assert again == first and store.decision("c1") == first and store.decision("nope") is None
    with db.connection() as conn:
        assert conn.execute("SELECT role FROM geo_decisions").fetchone()[0] == "shadow"
    store.put_decision(_decision("c2", shadow=False, explored=True, keep=False))
    with db.connection() as conn:
        assert conn.execute("SELECT role FROM geo_decisions WHERE candidate_id = 'c2'").fetchone()[0] == "pass_through"


def test_a_decision_a_newer_release_wrote_with_an_extra_field_still_reads(db: Database) -> None:
    store = geo_wiring.AuxGeoStore(db, gate=lambda: (True, "t"))
    d = _decision()
    with db.write() as conn:
        conn.execute("INSERT INTO geo_decisions (candidate_id, account_id, arm_id, model_sha, role, template, "
                     "size_scale, propensity, written_ns, body) VALUES (?, ?, ?, ?, 'shadow', 1, 0.5, 0.78, 2, ?)",
                     (d.candidate_id, d.account_id, d.arm_id, d.model_sha,
                      json.dumps({**d.model_dump(mode="json"), "newer_field": 1})))
    assert store.decision("c1") == d


def test_a_latched_kill_suspends_and_an_unreadable_latch_raises(db: Database, tmp_path: Path) -> None:
    store = geo_wiring.AuxGeoStore(db, gate=lambda: (True, "t"))
    assert store.suspended("a" * 64) is False
    gs.suspend(db, "a" * 64, rule="e_process", detail="t", now=NOW)
    assert store.suspended("b" * 64) is True                          # the kill closes the spec, not one sha
    with db.write() as conn:
        conn.execute("ALTER TABLE geo_suspended RENAME TO gone")
    with pytest.raises(sqlite3.Error):
        store.suspended("a" * 64)


def test_psi_capped_follows_the_last_fine_tunes_psi_read(db: Database) -> None:
    assert geo_wiring.last_psi_capped(db) is False
    with db.write() as conn:
        conn.execute("INSERT INTO scheduler_jobs (name, body) VALUES (?, ?)",
                     ("geo_finetune", json.dumps({"last_result": {"max_psi": 0.31}})))
    assert geo_wiring.last_psi_capped(db) is True


# ---------------------------------------------------------------------------------------------- wiring
def _eng(arms: list[Any]) -> Any:
    ex = SimpleNamespace(arms={a.arm_id: a for a in arms}, geo=None, geo_store=None)
    return SimpleNamespace(exploration=ex)


def _acc(**kw: Any) -> Any:
    return SimpleNamespace(**{"account_id": "icm-probe", "mode": "demo", "broker": "icm", "geo_policy": True, **kw})


def test_a_demo_icm_geo_policy_account_gets_the_serving_object_and_the_store(tmp_path: Path) -> None:
    eng = _eng([_geo_arm(), _learn("L1")])
    geo_wiring.wire(eng, _acc(), state_dir=tmp_path, registry=tmp_path / "r.jsonl", ledger=tmp_path / "w.jsonl")
    assert isinstance(eng.exploration.geo, geo_serve.GeoServe)
    assert isinstance(eng.exploration.geo_store, geo_wiring.AuxGeoStore)
    assert eng.exploration.geo.state()[2] == "no_pointer"                # nothing promoted: GEO rows send nothing


@pytest.mark.parametrize("acc", [_acc(geo_policy=False), _acc(mode="live", geo_policy=True)])
def test_no_geo_policy_or_real_money_wires_no_serving(tmp_path: Path, acc: Any) -> None:
    eng = _eng([_geo_arm()])
    geo_wiring.wire(eng, acc, state_dir=tmp_path, registry=tmp_path / "r.jsonl", ledger=tmp_path / "w.jsonl")
    assert eng.exploration.geo is None


def test_an_account_without_geo_rows_is_left_alone(tmp_path: Path) -> None:
    eng = _eng([_learn("L1")])
    geo_wiring.wire(eng, _acc(), state_dir=tmp_path, registry=tmp_path / "r.jsonl", ledger=tmp_path / "w.jsonl")
    assert eng.exploration.geo is None and eng.exploration.geo_store is None


# ---------------------------------------------------------------------------------------------- config
GEO_ROWS = {"Z9DGEO": "Z9D", "Z10DGEO": "Z10D", "Z5PGEO": "Z5P", "Z3DGEO": "Z3D", "RBR15GEO": "RBR15"}


def test_the_geo_rows_are_their_bases_rule_bodies_with_their_own_hash_and_learning_k() -> None:
    from goldbot.research import arms
    spec = {a.id: a for a in arms.load_arms(arms.REPO_ROOT / "config" / "exploration_arms.yaml")}
    for gid, base in GEO_ROWS.items():
        g, b = spec[gid], spec[base]
        assert g.geo_policy and g.base_arm == base and g.role == "learning" and not g.retired
        assert (g.rule, g.timeframe, g.params, g.max_open) == (b.rule, b.timeframe, b.params, b.max_open)
        assert g.config_hash == arms.arm_hash(g)
        assert g.learning is not None and g.learning["k_id"] == arms.learning_k_id(
            gid, arms.arm_hash(g), g.learning["prereg"])
    assert "Z2PGEO" not in spec                                  # no new 1m arm (ruling 2026-11-13)


def test_geo_rows_load_only_on_demo_icm_geo_policy_accounts_and_every_engine_still_starts() -> None:
    from goldbot.ops import accounts as acc_mod
    accs = acc_mod.load_accounts(logins=False)
    assert sorted(aid for aid, a in accs.items() if a.geo_policy) == ["icm-probe"]
    for aid, a in accs.items():
        on = set(GEO_ROWS) & set(a.exploration.arms) if a.exploration is not None else set()
        if on:
            assert a.mode == "demo" and a.broker == "icm" and a.geo_policy, aid
        cfg = exploration.config_for(a)                          # raises if a GEO row sits on a wrong account
        if aid == "icm-probe":
            assert cfg is not None and set(GEO_ROWS) <= {x.arm_id for x in cfg.arms}
