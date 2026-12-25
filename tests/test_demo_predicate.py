"""The one demo predicate (`risk.gate.is_demo`, trading-safety requirement 2026-11-18) and what forward demo evidence
may never do: reach an account that is not demo."""
from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

import pytest

from goldbot.research.arms import Arm as SpecArm
from goldbot.research.arms import arm_hash, load_arms, qualification_refusal
from goldbot.risk.gate import LIVE_GATES, is_demo
from tests.test_exploration_engine import QUALIFIED, _arm, _engine


@pytest.mark.parametrize("mode,gates,terminal,probe_only",
                         list(itertools.product(["demo", "live"], [[], [next(iter(LIVE_GATES))]], ["demo", "real"],
                                                [True, False])))
def test_the_demo_predicate_passes_only_when_all_four_facts_say_demo(mode, gates, terminal, probe_only):
    want = mode == "demo" and gates == [] and terminal == "demo" and probe_only
    assert is_demo(mode, gates, terminal, probe_only) is want


@pytest.mark.parametrize("missing", range(4))
def test_the_demo_predicate_fails_closed_on_any_unknown_fact(missing):
    facts: list[Any] = ["demo", [], "demo", True]
    facts[missing] = None
    assert is_demo(*facts) is False


def _forward_qualified(tmp_path: Path) -> Path:
    q = {**QUALIFIED, "confirm": "forward:" + "a" * 12}
    a = SpecArm.model_validate({"id": "FQ1", "rule": "random_bracket", "timeframe": "15m", "max_open": 1,
                                "qualification": q, "params": {"minutes": [0], "window_utc": ["07:00", "19:50"],
                                                               "stop_usd": 3.0, "target_r": 1.0, "hold_bars": 4}})
    a = a.model_copy(update={"config_hash": arm_hash(a)})
    p = tmp_path / "fq.yaml"
    p.write_text("arms:\n  - " + a.model_dump_json(exclude={"entry_refused"}, exclude_defaults=True) + "\n")
    return p


def test_a_forward_qualified_arm_is_refused_on_any_account_that_is_not_demo(tmp_path):
    [live] = load_arms(_forward_qualified(tmp_path), check_hash=False, live_class=True)
    assert "never on an account that is not demo" in live.entry_refused
    assert "never on an account that is not demo" in str(qualification_refusal(live, live_class=True))
    [demo] = load_arms(_forward_qualified(tmp_path), check_hash=False)
    assert "never on an account that is not demo" not in demo.entry_refused


def test_a_forward_qualified_arm_in_a_real_accounts_config_places_no_order(tmp_path):
    """A live engine never builds an exploration block (refused at start), so no arm of any kind can send there."""
    from goldbot.engine.exploration import Exploration
    eng, _ = _engine(tmp_path, [_arm("peer")])
    eng.cfg = eng.cfg.model_copy(update={"mode": "live"})
    with pytest.raises(ValueError, match="demo probe_only accounts only"):
        Exploration.start(eng)
