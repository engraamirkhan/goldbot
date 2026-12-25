"""A discovered learning arm and its replay-only control, as docs/research/prereg-amendment-2026-11-18-discovered-arms.md
froze them (sections 3 and 4), for the tests of what reads such a pair: the nightly integrity read
(research/arm_integrity.py) and the lifecycle job.

No code writes such a pair any more: the registration into aux.db and the engine's hot-load are gone (ADR 0125 W3,
HOTLOAD-LEARNING-EVIDENCE, tests/test_no_hot_load.py). Here the pair is a config/spec_arms.yaml row pair, and the
engine is given it in its configuration at its start. Every file is a temp copy; no real K row is written."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, NamedTuple

import pandas as pd
import pytest

from goldbot.engine import exploration
from goldbot.research import arm_rules_spec as S
from goldbot.research import arms as ARMS
from goldbot.research.autodisc.gen_combine import family_spec
from goldbot.research.autodisc.spec import ExitTemplate, canonical_json, spec_hash
from goldbot.research.registry import TrialRegistry
from tests.pre_focus import PRE_FOCUS_ACCOUNTS  # config/accounts.yaml before the 2026-12-19 focus
from tests.test_exploration_engine import _arm, _engine, qualified

NOW = pd.Timestamp("2026-11-23 12:00", tz="UTC")           # after the amendment's effective time (2026-11-22 22:00)
SINCE, UNTIL = "2026-11-23", "2027-01-04"                  # section 3: since + 42 days
ARM_ID = "D2611-1"
SIGNAL_RATE = 4000 / 46000


class Pair(NamedTuple):
    arm_id: str
    k_id: str
    arm_row: dict[str, Any]
    control_row: dict[str, Any]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Temp accounts, trial registry, spec arms file and state dir, on a day inside the pair's learning window."""
    shutil.copy(PRE_FOCUS_ACCOUNTS, tmp_path / "accounts.yaml")
    registry, spec_arms, state = tmp_path / "research_registry.jsonl", tmp_path / "spec_arms.yaml", tmp_path / "state"
    spec_arms.write_text("arms: []\n")
    state.mkdir()
    monkeypatch.setattr(ARMS, "REGISTRY_PATH", registry)        # the registry learning_refusal resolves the K row in
    monkeypatch.setattr(ARMS, "_now", lambda: NOW)
    monkeypatch.setattr(exploration, "SPEC_ARMS_PATH", spec_arms)
    return {"accounts_path": tmp_path / "accounts.yaml", "spec_arms_path": spec_arms, "state_dir": state,
            "registry_path": registry}


def register(env: dict[str, Any], max_loss: float = 5.0) -> Pair:
    """The pair written to the env's spec arms file, its K row booked in the env's registry."""
    spec = family_spec("box_break_close", "1h", None, ExitTemplate(stop="atr_1.0", target="2R"))
    h = spec_hash(spec)
    same = {ARMS.PER_TRADE_KEY: S.bracket_key(h), "hold_bars": S.hold_bars(spec), "min_stop_usd": S.MIN_STOP_USD,
            "max_stop_usd": max_loss, "end_utc": f"{UNTIL}T22:00:00Z"}
    arm = ARMS.Arm(id=ARM_ID, rule=ARMS.SPEC_RULE, timeframe=spec.timeframe, max_open=1, forward_only=True,
                   params={"spec": canonical_json(spec), "spec_hash": h, "prereg": S.DISCOVERED_PREREG + "#5", **same})
    ctl = ARMS.Arm(id=ARM_ID + "C", rule=S.SPEC_CONTROL, timeframe=spec.timeframe, max_open=1, forward_only=True,
                   role="control", params={"spec": canonical_json(spec), "spec_hash": h,
                                           "control": "learning:" + ARM_ID, "signal_rate": SIGNAL_RATE, **same})
    k_id = ARMS.learning_k_id(ARM_ID, ARMS.arm_hash(arm), S.DISCOVERED_PREREG)
    common = {"timeframe": spec.timeframe, "max_open": 1, "forward_only": True, "status": "run"}
    arm_row = {"id": ARM_ID, "rule": ARMS.SPEC_RULE, "params": arm.params, **common,
               "config_hash": ARMS.arm_hash(arm), "role": "learning",
               "learning": {"prereg": S.DISCOVERED_PREREG, "k_id": k_id, "control": ctl.id, "loss_cap_gbp": 60.0,
                            "since": SINCE, "until": UNTIL}}
    control_row = {"id": ctl.id, "rule": S.SPEC_CONTROL, "params": ctl.params, **common,
                   "config_hash": ARMS.arm_hash(ctl), "role": "control"}
    row = TrialRegistry(env["registry_path"]).record(
        agent_id="test", family=ARMS.LEARNING_FAMILY, feature_version="n/a", status="learning", rationale="test",
        config=ARMS.learning_k_config(ARM_ID, ARMS.arm_hash(arm), S.DISCOVERED_PREREG), results={})
    assert row["config_hash"] == k_id
    env["spec_arms_path"].write_text("arms:\n" + "".join(f"  - {json.dumps(r)}\n" for r in (arm_row, control_row)))
    return Pair(arm_id=ARM_ID, k_id=k_id, arm_row=arm_row, control_row=control_row)


def engine_with(env: dict[str, Any], tmp_path: Path) -> tuple[Any, Any, Pair]:
    """The engine harness started with the pair in its configuration."""
    p = register(env)
    arms = [qualified(_arm("peer", tf="1h")),
            exploration.Arm(spec=exploration.spec_arm_row(p.arm_row), style="intraday"),
            exploration.Arm(spec=exploration.spec_arm_row(p.control_row), style="intraday", control_share=0.01)]
    eng, pb = _engine(tmp_path / "eng", arms, qualify=False)
    return eng, pb, p


def ex_of(eng: Any) -> exploration.Exploration:
    assert eng.exploration is not None
    return eng.exploration
