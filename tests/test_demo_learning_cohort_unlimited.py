"""The demo learning cohort (ADR 0095) on a demo account without limits (owner decision 2026-11-25, "allow absolutely
anything"; ADR 0097): the cohort's per-arm, weekly, daily and hourly caps and its one-open-per-arm rule no longer
refuse and its loss cap retires no member, while every fill keeps its `learning_cohort` evidence class. The weekly cap
is judged in shadow and ends the cohort once reached 3 consecutive weeks (prereg-amendment-2026-11-26)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.data.store import Store
from goldbot.engine import exploration, exploration_cohort
from goldbot.engine.runner import Engine
from tests import test_demo_learning_cohort as tc
from tests.test_demo_learning_cohort import (
    _rules,  # noqa: F401 - autouse: the fixed rule, stop loss and start day
)
from tests.test_exploration_engine import CLOSE, _actions, _at


def _free(tmp_path: Path, arms: tuple[str, ...] = ("Z1P", "Z2P"), **kw: Any) -> tuple[Engine, Any]:
    """An unlimited demo engine (ADR 0097) with its decisions journal in the store, as the production engine has it
    (`EngineConfig.data_root`): the shadow weeks are read from there."""
    eng, pb = tc._engine(tmp_path, [tc._arm(a, max_open=5) for a in arms], tc._cohort_cfg(arms, **kw))
    eng.gate.limits = eng.gate.limits.model_copy(update={"demo_unlimited": True})
    eng.store = Store(tmp_path / "data")
    return eng, pb


def test_with_the_flag_the_cohort_caps_no_longer_refuse_and_its_fills_stay_learning_cohort(tmp_path) -> None:
    tc._fill(tmp_path, "a", "Z1P", -14.0, pd.Timestamp("2025-03-03 10:00", tz="UTC"))     # 14 + 1 + 1 > 15: capped
    eng, pb = _free(tmp_path, ("Z1P",))
    for k in range(3):
        exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=15 * k)))
    assert tc._arms_sent(eng) == ["Z1P"] * 3, tc._refusals(eng, "Z1P")
    recs = exploration.trades(str(tmp_path), "icm-probe")
    assert {r.evidence_class for r in recs if r.fill_price is not None and r.pnl is None} == \
        {exploration_cohort.EVIDENCE_CLASS}


def test_with_the_flag_the_cohort_loss_cap_retires_no_member(tmp_path) -> None:
    tc._fill(tmp_path, "a", "Z1P", -20.0, pd.Timestamp("2025-03-03 10:00", tz="UTC"))
    eng, pb = _free(tmp_path, ("Z1P",))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert tc._arms_sent(eng) == ["Z1P"]
    assert _actions(eng, exploration_cohort.LOSS_CAP) == []


def test_with_the_flag_the_cohort_week_cap_is_journalled_in_shadow_when_it_would_bind(tmp_path) -> None:
    """prereg-amendment-2026-11-26-cohort-unlimited.md (quant F4): the weekly cap is lifted but judged in shadow once a
    week (`exploration_cohort_week_cap_shadow`); the real hold is never journalled and members keep trading."""
    tc._fill(tmp_path, "a", "Z1P", -60.0, pd.Timestamp("2025-03-03 10:00", tz="UTC"))     # GBP 60 > the GBP 50 cap
    eng, pb = _free(tmp_path, ("Z1P",))
    for k in range(2):
        exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=15 * k)))
    assert len(_actions(eng, exploration_cohort.WEEK_CAP_SHADOW)) == 1
    assert not [d for d in eng.decisions if d.get("action") == exploration_cohort.WEEK_CAP]     # no real hold
    assert tc._arms_sent(eng)


# ------------------------------------------------------------------------------------------------ the shadow end rule
# prereg-amendment-2026-11-26-cohort-unlimited.md: "The cohort ends early if that shadow cap is reached 3 consecutive
# weeks." The weeks are counted from the journal (`exploration_cohort_week_cap_shadow`), so a restart keeps them.
WEEKS = [pd.Timestamp(d, tz="UTC") for d in ("2025-03-03", "2025-03-10", "2025-03-17", "2025-03-24", "2025-03-31",
                                             "2025-04-07")]


def _week(tmp_path: Path, eng: Engine, monday: pd.Timestamp, *, lose: bool = True) -> None:
    """One cohort week: (when `lose`) a GBP 60 close on its Tuesday morning, then the cohort's read that afternoon."""
    tue = monday + pd.Timedelta(days=1, hours=10)
    if lose:
        tc._fill(tmp_path, f"w{monday.date()}", "Z1P", -60.0, tue)
    assert eng.exploration is not None
    exploration_cohort.refresh(eng, eng.exploration, tue + pd.Timedelta(hours=4))


def _ended(eng: Engine) -> list[str]:
    return sorted(d["arm"] for d in _actions(eng, exploration_cohort.SHADOW_END))


def test_the_shadow_cap_reached_three_consecutive_weeks_ends_the_cohort_and_members_record_replay_only(tmp_path):
    eng, _ = _free(tmp_path)
    for monday in WEEKS[:3]:
        _week(tmp_path, eng, monday)
    ex = eng.exploration
    assert ex is not None
    assert len(_actions(eng, exploration_cohort.WEEK_CAP_SHADOW)) == 3
    assert _ended(eng) == ["Z1P", "Z2P"]
    assert _actions(eng, exploration_cohort.SHADOW_END)[0]["weeks"] == [w.isoformat() for w in WEEKS[:3]]
    assert {"Z1P", "Z2P"} <= ex.retired and {"Z1P", "Z2P"} <= ex.recording      # stopped, still recording replay-only


def test_the_shadow_cap_reached_two_consecutive_weeks_does_not_end_the_cohort(tmp_path):
    eng, _ = _free(tmp_path)
    for monday in WEEKS[:2]:
        _week(tmp_path, eng, monday)
    _week(tmp_path, eng, WEEKS[2], lose=False)
    assert eng.exploration is not None
    assert len(_actions(eng, exploration_cohort.WEEK_CAP_SHADOW)) == 2
    assert _ended(eng) == [] and not ({"Z1P", "Z2P"} & eng.exploration.retired)


def test_a_week_below_the_shadow_cap_resets_the_consecutive_count(tmp_path):
    eng, _ = _free(tmp_path)
    for monday, lose in zip(WEEKS[:5], (True, True, False, True, True), strict=True):
        _week(tmp_path, eng, monday, lose=lose)
    assert len(_actions(eng, exploration_cohort.WEEK_CAP_SHADOW)) == 4
    assert _ended(eng) == []
    _week(tmp_path, eng, WEEKS[5])                           # the third week in a row since the reset
    assert _ended(eng) == ["Z1P", "Z2P"]


def test_a_restart_keeps_the_shadow_weeks_already_journalled(tmp_path):
    eng, _ = _free(tmp_path)
    for monday in WEEKS[:2]:
        _week(tmp_path, eng, monday)
    eng.flush_journal()
    again, _ = _free(tmp_path)                               # a restart in week 2: the week is not journalled again
    _week(tmp_path, again, WEEKS[1], lose=False)
    assert _actions(again, exploration_cohort.WEEK_CAP_SHADOW) == [] and _ended(again) == []
    _week(tmp_path, again, WEEKS[2])                         # the third consecutive week, counted across the restart
    assert _ended(again) == ["Z1P", "Z2P"]
    again.flush_journal()
    third, _ = _free(tmp_path)                               # once ended, a later start ends it again at its first read
    assert third.exploration is not None
    exploration_cohort.refresh(third, third.exploration, WEEKS[2] + pd.Timedelta(days=3))
    assert _ended(third) == ["Z1P", "Z2P"]


def test_an_unreadable_journal_refuses_every_cohort_entry_until_a_read_succeeds(tmp_path, monkeypatch):
    real = exploration_cohort.shadow_weeks

    def fail(*a: Any, **k: Any) -> Any:
        raise OSError("disk")

    monkeypatch.setattr(exploration_cohort, "shadow_weeks", fail)
    eng, pb = _free(tmp_path, ("Z1P",))
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=1)))
    assert tc._arms_sent(eng) == [] and set(tc._refusals(eng, "Z1P")) == {"cohort_shadow_unread"}
    assert len(_actions(eng, exploration_cohort.SHADOW_UNREAD)) == 1                 # said once until a read succeeds
    monkeypatch.setattr(exploration_cohort, "shadow_weeks", real)
    exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=15)))
    assert tc._arms_sent(eng) == ["Z1P"]


def test_an_engine_without_a_journal_store_refuses_cohort_entries(tmp_path):
    eng, pb = _free(tmp_path, ("Z1P",))
    eng.store = None
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert tc._arms_sent(eng) == [] and tc._refusals(eng, "Z1P") == ["cohort_shadow_unread"]


def test_the_shadow_end_never_closes_an_open_position(tmp_path):
    eng, _ = _free(tmp_path, ("Z1P",), since="2025-02-10", until="2025-04-10")
    for monday in (pd.Timestamp("2025-02-17", tz="UTC"), pd.Timestamp("2025-02-24", tz="UTC")):
        _week(tmp_path, eng, monday)
    eng.flush_journal()
    eng, pb = _free(tmp_path, ("Z1P",), since="2025-02-10", until="2025-04-10")
    exploration.on_pass(eng, _at(eng, pb, CLOSE))
    assert tc._arms_sent(eng) == ["Z1P"] and len(eng.open) == 1
    tc._fill(tmp_path, "big", "Z1P", -60.0, pd.Timestamp("2025-03-04 09:00", tz="UTC"))     # the third week
    exploration.on_pass(eng, _at(eng, pb, CLOSE + pd.Timedelta(minutes=1)))
    assert _ended(eng) == ["Z1P"]
    assert len(eng.open) == 1 and len(pb.positions()) == 1                             # still open, every exit kept


@pytest.mark.parametrize("weeks, run", [((), 0), (("2025-03-03",), 1), (("2025-03-03", "2025-03-17"), 1),
                                        (("2025-03-03", "2025-03-10", "2025-03-24", "2025-03-31", "2025-04-07"), 3)])
def test_the_longest_run_counts_only_iso_weeks_in_a_row(weeks, run) -> None:
    got = exploration_cohort.longest_run(frozenset(pd.Timestamp(w, tz="UTC") for w in weeks))
    assert len(got) == run
