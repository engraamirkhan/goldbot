"""An RL row's replay-only learning control runs for it while it records (ADR 0061 amendment 2026-11-02;
docs/research/prereg-2026-11-30-rl-v1.md amendment E4: "RBRC15, the replay-only learning control of RBR15RL ... never
reaches `_send`").

RBRC15 is retired for SENDING (its spec row carries `retired_day`: "replay-only recording from birth") yet records every
candidate (`Exploration.recording`), the matched null RBR15RL is read against. So neither the load
(`research.arms.learning_cross_refusals`) nor the engine's start (`exploration_learning.start`) may refuse the RL row for
that retirement. Everything else is unchanged: RBRC15 stays retired and is refused `replay_only` first in `_send`; a
non-RL learning arm with a retired control, an RL row whose retired control sends (control_mode broker) or is blocked,
and an RL row whose control the engine does not record (hash-refused, invalid, dark) are all still refused.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.config import load_settings
from goldbot.engine import Engine, EngineConfig, exploration
from goldbot.engine.exploration import ExplorationConfig, Pending
from goldbot.execution.broker import Tick
from goldbot.ops import accounts as acc_mod
from goldbot.ops.services.engine import engine_limits
from goldbot.research import arms
from goldbot.telegram.approvals import ApprovalCenter

# config/accounts.yaml before the 2026-12-19 focus de-registration (tests/pre_focus.py): the arms these tests
# read left the live file; the record keeps their mechanisms covered until removal waves W2/W3 delete them
from tests.pre_focus import PRE_FOCUS_ACCOUNTS
from tests.test_exploration_engine import CLOSE, _Terminal

RL, CTL = "RBR15RL", "RBRC15"
DAY = pd.Timestamp("2026-12-01", tz="UTC")          # inside RBR15RL's learning run (since 2026-12-01, until 12-31)
NOT_RUN = f"{arms.LEARNING_RULE}: control {CTL} does not run (retired or blocked)"
MAY_NOT_ENTER = f"{arms.LEARNING_RULE}: control {CTL} may not enter on icm-probe"


@pytest.fixture(autouse=True)
def _registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every learning row's K row resolves (RBR15RL's cca75a93a0b5 is booked at card step 4 on the brain, not yet):
    only the control can refuse."""
    rows = arms.load_arms(exploration.SPEC_PATH, check_hash=True)
    reg = tmp_path / "research_registry.jsonl"
    reg.write_text("".join(json.dumps({"config_hash": r.learning["k_id"], "family": arms.LEARNING_FAMILY}) + "\n"
                           for r in rows if r.role == "learning" and isinstance(r.learning, dict)))
    monkeypatch.setattr(arms, "REGISTRY_PATH", reg)
    monkeypatch.setattr(arms, "_now", lambda: DAY)


def _shipped_config() -> ExplorationConfig:
    cfg = exploration.config_for(acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)["icm-probe"])
    assert cfg is not None
    return cfg


def _probe_config() -> ExplorationConfig:
    """icm-probe's registration with RBR15RL's row as it stood while rl-v1 ran. The shipped row is retired 2026-12-07
    (rl-v1 closed by dependency, prereg-amendment-2026-12-07-rbr15-control-erratum.md section 3; unhashed), which
    would hold it at start before its control is looked at; the replay-only control rule stays the engine's for any
    RL row, so it is proven on the un-retired row."""
    return _changed(_shipped_config(), RL, retired_day=None, retired_rule="")


def _changed(cfg: ExplorationConfig, arm_id: str, **change: Any) -> ExplorationConfig:
    """`cfg` with `arm_id`'s spec row changed after the load's stamp: what the engine's start alone must catch."""
    return cfg.model_copy(update={"arms": tuple(
        a.model_copy(update={"spec": a.spec.model_copy(update=change)}) if a.arm_id == arm_id else a
        for a in cfg.arms)})


def _start(tmp_path: Path, cfg: ExplorationConfig, **eng_kw: Any) -> Engine:
    acc = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)["icm-probe"]
    return Engine(EngineConfig(account_id=acc.account_id, broker_name=acc.broker, mode=acc.mode,
                               approval_mode=acc.approval_mode, declared_class="raw", state_dir=str(tmp_path),
                               owner_user_id=111, probe_only=acc.probe_only, magic_base=acc.magic_base,
                               exploration_config=cfg, **eng_kw),
                  _Terminal(equity=10_000, adverse_slip_points=0.0), [], {}, ApprovalCenter({111}),
                  limits=engine_limits(load_settings(), acc), live_shares={})


def _refusal(eng: Engine) -> str | None:
    ex = eng.exploration
    assert ex is not None
    return ex.unqualified.get(RL)


# ------------------------------------------------------------------------------------------------ the engine's start
def test_the_shipped_rbr15rl_is_retired_and_held_at_start_while_rbrc15_still_records(tmp_path):
    cfg = _shipped_config()
    by_id = {a.arm_id: a for a in cfg.arms}
    assert str(by_id[RL].spec.retired_day) == "2026-12-07"
    ex = _start(tmp_path, cfg).exploration
    assert ex is not None and RL in ex.retired and CTL in ex.retired and CTL in ex.recording


def test_rbr15rl_is_not_stopped_at_start_by_its_replay_only_control(tmp_path):
    """The shipped spec and icm-probe's registration: RBRC15 is retired in its row and replay-only, so it records and
    never sends; RBR15RL is neither unqualified nor retired at start (rl-v1 can serve once Phase B names a variant)."""
    cfg = _probe_config()
    by_id = {a.arm_id: a for a in cfg.arms}
    assert by_id[CTL].spec.retired and by_id[CTL].spec.control_mode == "replay_only"
    assert by_id[RL].spec.entry_refused == ""                         # the load counts the recording control as run
    eng = _start(tmp_path, cfg)
    ex = eng.exploration
    assert ex is not None
    assert _refusal(eng) is None and RL not in ex.retired
    assert CTL in ex.retired and CTL in ex.recording                 # still retired for sending, still recording


def test_rbrc15_stays_retired_and_is_refused_replay_only_before_any_check_in_send(tmp_path):
    eng = _start(tmp_path, _probe_config())
    ex = eng.exploration
    assert ex is not None
    checked: list[Any] = []

    def spy(*a: Any, **k: Any) -> Any:
        checked.append(a)
        raise AssertionError("a replay-only control reached the RiskGate")

    eng.gate.check = spy                                             # type: ignore[method-assign]
    tick = Tick(ts_utc=CLOSE + pd.Timedelta(seconds=2), bid=2000.0, ask=2000.2)
    s = Pending(arm_id=CTL, side=1, bar_ts=CLOSE, stop_usd=5.0, target_usd=10.0, hold_bars=4)
    got = exploration._send(eng, ex, exploration._Pass(eng, ex, tick.ts_utc), ex.arms[CTL], s, tick.ts_utc, tick)
    assert got == "refused" and checked == []
    assert [d["action"] for d in eng.decisions if d.get("arm") == CTL and "proposal" in d] == [
        "exploration_refused:replay_only"]


def test_a_non_rl_learning_arm_with_a_retired_replay_only_control_is_still_stopped_at_start(tmp_path):
    eng = _start(tmp_path, _changed(_probe_config(), RL, rl_policy=False, base_arm=None))
    assert _refusal(eng) == MAY_NOT_ENTER


def test_an_rl_row_whose_retired_control_sends_is_still_stopped_at_start(tmp_path):
    eng = _start(tmp_path, _changed(_probe_config(), CTL, control_mode="broker"))
    assert eng.exploration is not None and CTL not in eng.exploration.recording
    assert _refusal(eng) == MAY_NOT_ENTER


@pytest.mark.parametrize("why", ["hash_refused", "invalid"])
def test_an_rl_row_whose_replay_only_control_the_engine_does_not_record_is_stopped_at_start(tmp_path, why):
    """Hash-refused (row edited after it was frozen) or invalid (kept from its last good row): configured, never
    recorded, so no matched null runs."""
    update: dict[str, Any] = {"hash_refused": (CTL,)} if why == "hash_refused" else {"invalid": {CTL: "bad row"}}
    eng = _start(tmp_path, _probe_config().model_copy(update=update))
    assert eng.exploration is not None and CTL not in eng.exploration.recording
    assert _refusal(eng) is not None and RL in eng.exploration.retired


def test_an_rl_row_whose_control_is_dark_never_enters(tmp_path):
    """A matched control shares its arm's timeframe, so a dark 15m darkens both: RBRC15 is not recorded, RBR15RL is
    held from the start."""
    eng = _start(tmp_path, _probe_config(), timeframes_live=("1h", "4h"))
    ex = eng.exploration
    assert ex is not None and CTL not in ex.recording and RL in ex.retired


# ------------------------------------------------------------------------------------------------ the load
def _cross(rl: dict[str, Any] | None = None, **ctl: Any) -> str | None:
    rows = []
    for r in arms.load_arms(exploration.SPEC_PATH, check_hash=True):
        if r.id == CTL:
            r = r.model_copy(update=ctl)
        elif r.id == RL:
            r = r.model_copy(update={"entry_refused": "", **(rl or {})})
        rows.append(r)
    return arms.learning_cross_refusals(rows).get(RL)


def test_the_load_counts_a_retired_replay_only_control_as_running_for_its_rl_row():
    assert _cross() is None


def test_the_load_refuses_a_non_rl_learning_arm_whose_control_is_retired_even_when_replay_only():
    assert _cross(rl={"rl_policy": False}) == NOT_RUN


def test_the_load_refuses_an_rl_row_whose_retired_control_sends():
    assert _cross(control_mode="broker") == NOT_RUN


def test_the_load_refuses_an_rl_row_whose_replay_only_control_is_blocked():
    assert _cross(status="blocked") == NOT_RUN
