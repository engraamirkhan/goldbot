"""A BXL fill never counts toward qualification or promotion (docs/research/ruling-2026-12-16-bxl-evidence.md sections
2.2, 2.8 and 5: "nothing reads it as qualification, ranking or promotion evidence", "fills stay out of every promotion
path, in code"; card box-learn-v1 A4: "They are data arms, and their fills are never promotion evidence").

Every path that could turn a good week of BXL15/BXL1H/BXL4H fills into more trust is exercised with fills that win every
time: the qualification record, the nightly share of the pot, the style models' training rows, the lifecycle decision,
the agent population (shadow -> live), the closed-trade record and the phase gate."""
from __future__ import annotations

from pathlib import Path
from typing import Any, get_args

import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.engine import cost_probe, exploration
from goldbot.engine.shadow import ShadowBook
from goldbot.ops.gates_phase import load_closed_trades, phase_record
from goldbot.research import arm_lifecycle as L
from goldbot.research import arms as A
from goldbot.research import exploration_data as ex
from goldbot.research import review_actions
from goldbot.research.population import agent_trades
from tests.test_box_level_break import ARMS, _rows
from tests.test_learning_class import QUALIFIED

T0 = pd.Timestamp("2026-12-21 08:00", tz="UTC")
AS_OF = T0 + pd.Timedelta(days=30)


def _winners(db: Database, n: int = 40) -> None:
    """n winning fills of each BXL arm, labelled +1 R, and a losing qualified arm of the same style beside them."""
    for i in range(n):
        at = T0 + pd.Timedelta(hours=6 * i)
        for arm, r in (*((a, 1.0) for a in ARMS), ("Z3V", -1.0)):
            cid = f"{arm}-{i}"
            assert ex.record_candidate(db, candidate_id=cid, account_id="icm-probe", broker="icm", arm_id=arm,
                                       family="box_level", style="intraday", tf=ARMS.get(arm, "15m"), side=1,
                                       decision_utc=at, stop_dist=10.0, target_dist=10.0, max_hold_s=3600, taken=True,
                                       mu=0.5, branch="random", u=0.1)
            assert ex.record_fill(db, candidate_id=cid, entry_utc=at, exit_utc=at + pd.Timedelta(hours=1),
                                  entry_price=2000.0, exit_price=2000.0 + 10.0 * r, cost_per_oz=0.0, censored=False)
            with db.write() as conn:
                conn.execute("UPDATE exploration_obs SET label_sim_r = ?, label_mid_r = ?, label_exit_ns = ?, "
                             "label_barrier = 'target' WHERE candidate_id = ?",
                             (r, r, int((at + pd.Timedelta(hours=1)).value), cid))


@pytest.mark.parametrize("arm_id", sorted(ARMS))
def test_a_bxl_row_can_never_carry_a_qualification_and_its_k_row_never_qualifies_another_arm(
        arm_id: str, monkeypatch: Any) -> None:
    arm = A.Arm(**_rows()[arm_id])
    k_id = arm.learning["k_id"]
    q = {**QUALIFIED, "confirm": f"registry:{k_id}"}
    why = A.learning_refusal(arm.model_copy(update={"qualification": q}))
    assert why is not None and "carries no qualification block" in why
    # any other arm citing the booked K row as its confirm pass, in an otherwise valid qualification
    monkeypatch.setattr(A, "_registry_hashes", lambda p: {k_id})
    monkeypatch.setattr(A, "_learning_hashes", lambda p: {k_id})
    other = arm.model_copy(update={"id": "Z9", "role": "strategy", "learning": None, "qualification": q})
    refused = A.qualification_refusal(other)
    assert refused is not None and "learning K row (never a qualification)" in refused


@pytest.mark.parametrize("arm_id", sorted(ARMS))
def test_a_bxl_fill_is_booked_as_learning_evidence_never_as_qualified(arm_id: str) -> None:
    arm = A.Arm(**_rows()[arm_id])
    assert arm.role == "learning" and exploration.EVIDENCE_CLASS.get(arm.role, arm.role) == "learning"
    assert A.EVIDENCE_REF.match(arm.evidence.strip()) is None          # never the text of a history or confirm pass


def test_winning_bxl_fills_never_move_the_nightly_shares_or_reach_a_style_models_training_rows(
        tmp_path: Path, monkeypatch: Any) -> None:
    db = Database.open(tmp_path, "aux")
    _winners(db)
    bxl = {f"{a}-{i}" for a in ARMS for i in range(40)}
    held: list[set[str]] = []

    def table(db: Database, *, held_out: Any, **k: Any) -> pd.DataFrame:
        held.append(set(held_out))
        raise ValueError("no fit in this test")                        # the rows it may not read are what is checked

    monkeypatch.setattr(ex, "training_table", table)
    monkeypatch.setattr(ex, "retrain_due", lambda *a, **k: (True, 1, 1))
    for allocator in ("equal", "thompson"):
        rep = ex.learn(db, broker="icm", as_of=AS_OF, arms={"Z3V": "intraday", **dict.fromkeys(ARMS, "intraday")},
                       allocator=allocator, retrain=True, models_dir=tmp_path / "models",
                       instruments={a: "XAUUSD" for a in (*ARMS, "Z3V")})
        assert not set(ARMS) & set(rep["weights"] or {})
    assert held and all(bxl <= h for h in held)


def test_the_lifecycle_read_can_retire_or_hold_a_bxl_arm_and_has_no_way_to_promote_it() -> None:
    base = dict(day="2027-01-20", broker="icm", arm_id="BXL15", role="learning", tf="15m", control_arm="BXLC15",
                fixed_window=False, n_trades=300, net_gbp=500.0, kill=None, validated=True, e_worse=0.0)
    for e_better in (0.0, 1e9):                                       # however strong the better stream
        r = L.decide(L.ArmRead(**base, e_better=e_better))            # type: ignore[arg-type]
        assert r.decision == "HOLD" and "not evidence" in r.reason
    assert set(get_args(L.ArmRead.model_fields["decision"].annotation)) <= {"HOLD", "RETIRE"}
    assert not {k for k in get_args(review_actions.ActionKind) if "promot" in k or "qualif" in k}


def test_winning_bxl_fills_never_reach_the_agent_population_the_closed_trades_or_the_phase_gate(tmp_path: Path) -> None:
    _winners(Database.open(tmp_path, "aux"))
    book = ShadowBook(tmp_path, evidence_start=None)
    assert book.books == {} and agent_trades(book) == {}
    assert load_closed_trades(tmp_path) == ([], None)
    assert cost_probe.probes(tmp_path) == []
    empty = tmp_path / "empty"
    empty.mkdir()
    assert phase_record(tmp_path) == phase_record(empty)
