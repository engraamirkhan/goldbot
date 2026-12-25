"""ENG-LEARNING-SINCE: a learning arm loaded before its `since` day starts on that day, without an engine restart.

The load refuses it (`research.arms.learning_refusal`: "starts on ..., not yet"; with a run of LEARNING_MAX_DAYS "more
than 45 days away") and its dedicated control with it. Only that refusal is read again at the day change
(`exploration_learning.refresh`); every other refusal, retirement and kill stays as it is."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import yaml

from goldbot.db import Database
from goldbot.engine import data_arm_kills, exploration, exploration_learning, level_touch
from goldbot.ops import accounts as acc_mod
from goldbot.ops.services.engine import engine_limits
from goldbot.research import arm_rules_redbox as X
from goldbot.research import arms as A
from goldbot.risk.gate import RiskGate
from tests.test_box_level_break import _boxes_at_last_close, _minute, _through
from tests.test_data_arm_kills import DAYS, _close
from tests.test_exploration_demo_limits import _engine
from tests.test_exploration_engine import CLOSE, _actions, _at, _sent

SPEC = Path(__file__).resolve().parents[1] / "config" / "exploration_arms.yaml"
DAY = pd.Timedelta(days=1)
SINCE = CLOSE.normalize()                                  # Tuesday 2025-03-04
EVE = SINCE - pd.Timedelta(minutes=15)                     # Monday's 23:45 close: the day before
UNTIL = str((SINCE + 45 * DAY).date())                     # the longest run: the real rows' 2026-12-19..2027-02-02
PAIR = {"BXL15", "BXLC15"}
STARTED = exploration_learning.STARTED
DOC = "docs/research/prereg-2026-12-15-box-learn-v1.md"


@pytest.fixture(autouse=True)
def _booked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _registry(tmp_path, monkeypatch, *A.EVIDENCE_EXEMPT_DATA_ARMS.values())
    _clock(monkeypatch, EVE)


def _registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *k_ids: str) -> None:
    reg = tmp_path / "research_registry.jsonl"
    reg.write_text("".join(json.dumps({"config_hash": k, "family": A.LEARNING_FAMILY}) + "\n" for k in k_ids))
    monkeypatch.setattr(A, "REGISTRY_PATH", reg)


def _clock(monkeypatch: pytest.MonkeyPatch, now: pd.Timestamp) -> None:
    monkeypatch.setattr(A, "_now", lambda: now)


def _probe(**kw: Any) -> acc_mod.Account:
    acc = acc_mod.load_accounts(logins=False)["icm-probe"]
    ex = acc.exploration
    return acc.model_copy(update={"exploration": ex.model_copy(update={
        "arms": {k: v for k, v in ex.arms.items() if k in PAIR}, "cohort": None, **kw})})


def _config(tmp_path: Path, acc: acc_mod.Account | None = None, **edits: dict[str, Any]
            ) -> exploration.ExplorationConfig:
    """icm-probe's block with the real BXL15 pair, its run moved to `SINCE`..45 days and the arm
    sending (`control_mode: broker`); `edits`: row updates by id."""
    rows = [r for r in yaml.safe_load(SPEC.read_text())["arms"] if r["id"] in PAIR]
    for r in rows:
        if r["id"] == "BXL15":
            r["learning"] = {**r["learning"], "since": str(SINCE.date()), "until": UNTIL}
            r["control_mode"] = "broker"
        r.update(edits.get(r["id"], {}))
    path = tmp_path / "arms.yaml"
    path.write_text(yaml.safe_dump({"arms": rows}, sort_keys=False))
    cfg = exploration.config_for(acc if acc is not None else _probe(), spec_path=path,
                                 spec_arms_path=tmp_path / "none.yaml", state_dir=tmp_path / "snap")
    assert cfg is not None
    return cfg


def _start(tmp_path: Path, cfg: exploration.ExplorationConfig, **engine: Any) -> tuple[Any, Any]:
    """An engine on that block, started on the eve (the caps of both arms in its gate)."""
    eng, pb = _engine(tmp_path, list(cfg.arms), caps=dict.fromkeys(PAIR, 100.0))
    eng.cfg = eng.cfg.model_copy(update={"exploration_config": cfg, **engine})
    eng.exploration = exploration.Exploration.start(eng)
    return eng, pb


def _pass(eng: Any, pb: Any, monkeypatch: pytest.MonkeyPatch, close: pd.Timestamp) -> None:
    _clock(monkeypatch, close)
    exploration.on_pass(eng, _at(eng, pb, close))


def _next_day(eng: Any, pb: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The since day's pass at CLOSE and, when a break is armed, its touch: the arms that armed a level."""
    _pass(eng, pb, monkeypatch, CLOSE)
    armed = [d for d in eng.decisions if d.get("action") == level_touch.ARMED]
    for d in armed:
        if d["arm"] == "BXL15":
            _minute(eng, pb, CLOSE, mid=d["level"], touch=_through(d["side"], d["level"]))
    return sorted(d["arm"] for d in armed)


def test_an_arm_loaded_the_day_before_its_since_enters_on_the_day_without_a_restart_and_its_twin_records(
        tmp_path, monkeypatch) -> None:
    _boxes_at_last_close(monkeypatch)
    monkeypatch.setattr(X, "random_ladder", lambda arm_id, tops, bots: (tops, bots))    # the arm's own geometry
    cfg = _config(tmp_path)
    assert cfg.not_started == dict.fromkeys(PAIR, str(SINCE.date()))
    by = {a.arm_id: a.spec.entry_refused for a in cfg.arms}
    assert "more than 45 days away" in by["BXL15"] and "stops with them" in by["BXLC15"]     # not worded "not yet"
    eng, pb = _start(tmp_path, cfg)
    _pass(eng, pb, monkeypatch, EVE)
    assert eng.exploration.retired >= PAIR and not _actions(eng, STARTED) and not _actions(eng, level_touch.ARMED)
    assert _next_day(eng, pb, monkeypatch) == sorted(PAIR)
    assert [d["arm"] for d in _sent(eng)] == ["BXL15"], eng.decisions
    assert [(d["arm"], d["since"]) for d in _actions(eng, STARTED)] == [(a, str(SINCE.date())) for a in sorted(PAIR)]
    ex = eng.exploration
    assert not PAIR & ex.retired and not PAIR & set(ex.unqualified)
    assert all(not ex.arms[a].spec.entry_refused for a in PAIR)
    assert not exploration.entry_refused(ex.cfg)
    # trading-safety LOW 1 (review of 6d74b1b0): a started arm leaves `recording` with `retired`
    assert ex.recording <= ex.retired | {a for a, arm in ex.arms.items() if arm.spec.control_mode == "replay_only"}
    assert "BXL15" not in ex.recording


def test_the_arm_starts_at_midnight_utc_not_a_minute_before(tmp_path, monkeypatch) -> None:
    eng, pb = _start(tmp_path, _config(tmp_path))
    ex = eng.exploration
    last = SINCE - pd.Timedelta(minutes=1)
    _clock(monkeypatch, last)
    exploration_learning.refresh(eng, ex, last)
    assert ex.retired >= PAIR
    _clock(monkeypatch, SINCE)
    exploration_learning.refresh(eng, ex, SINCE)
    assert not PAIR & ex.retired


def test_a_run_shorter_than_the_longest_one_starts_the_same_way(tmp_path, monkeypatch) -> None:
    block = {**_config(tmp_path).arms[0].spec.learning, "until": str((SINCE + 10 * DAY).date())}
    cfg = _config(tmp_path, BXL15={"learning": block})
    assert "not yet" in cfg.arms[0].spec.entry_refused and set(cfg.not_started) == PAIR
    eng, pb = _start(tmp_path, cfg)
    _pass(eng, pb, monkeypatch, CLOSE)
    assert not PAIR & eng.exploration.retired


# ------------------------------------------------------------------------------------------------ nothing else is lifted
def _still_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cfg: exploration.ExplorationConfig,
                   **engine: Any) -> Any:
    _boxes_at_last_close(monkeypatch)
    eng, pb = _start(tmp_path, cfg, **engine)
    _next_day(eng, pb, monkeypatch)
    assert "BXL15" in eng.exploration.retired and not _sent(eng), eng.decisions
    assert "BXL15" not in [d["arm"] for d in _actions(eng, STARTED)]
    return eng


def test_an_arm_whose_k_row_was_not_booked_at_the_load_stays_refused_even_once_it_is(tmp_path, monkeypatch) -> None:
    k = A.EVIDENCE_EXEMPT_DATA_ARMS["BXL15"]
    _registry(tmp_path, monkeypatch, "0" * 12)
    cfg = _config(tmp_path)
    assert cfg.not_started == {}
    _registry(tmp_path, monkeypatch, k)
    _still_refused(tmp_path, monkeypatch, cfg)


def test_an_arm_whose_k_row_is_gone_on_the_day_stays_refused_with_that_reason_journalled_once(tmp_path,
                                                                                               monkeypatch) -> None:
    cfg = _config(tmp_path)
    _registry(tmp_path, monkeypatch, "0" * 12)
    assert A._registry_hashes(A.REGISTRY_PATH) == frozenset({"0" * 12})      # read (in a pass: tests/test_registry_read_in_pass.py)
    eng = _still_refused(tmp_path, monkeypatch, cfg)
    told = [d for d in _actions(eng, "exploration_arm_unqualified") if "does not resolve" in d["rule"]]
    assert [d["arm"] for d in told] == ["BXL15"] and eng.exploration.retired >= PAIR


@pytest.mark.parametrize("case", ["hash", "retired", "no_max_loss", "adds", "evidence", "twin_broker"])
def test_an_arm_the_load_refuses_for_another_reason_too_stays_refused(tmp_path, monkeypatch, case) -> None:
    """Judged as a restart on the since day would: the row refused then is not one waiting for its day now."""
    acc, edits = _probe(), {}
    if case == "hash":
        edits = {"BXL15": {"config_hash": "0" * 16}}
    elif case == "retired":
        edits = {"BXL15": {"retired_day": "2025-03-01", "retired_rule": "a ruling"}}
    elif case == "evidence":
        edits = {"BXL15": {"evidence": ""}}
    elif case == "twin_broker":
        edits = {"BXLC15": {"control_mode": "broker"}}
    else:
        reg = acc.exploration.arms["BXL15"]
        acc = _probe(arms={**acc.exploration.arms, "BXL15": reg.model_copy(
            update={"adds": 1} if case == "adds" else {"max_loss": None})})
    cfg = _config(tmp_path, acc, **edits)
    assert "BXL15" not in cfg.not_started
    _still_refused(tmp_path, monkeypatch, cfg)


def test_an_arm_the_daily_review_retired_stays_refused(tmp_path, monkeypatch) -> None:
    with Database.open(tmp_path, "aux").write() as conn:
        conn.execute("INSERT INTO exploration_arm_status (arm_id, broker, status, rule, day, recorded_ns) "
                     "VALUES ('BXL15', 'icm', 'retired', 'review', '2025-03-03', 0)")
    eng = _still_refused(tmp_path, monkeypatch, _config(tmp_path))
    assert eng.exploration.retired >= PAIR


def test_an_arm_on_a_timeframe_that_is_not_live_stays_refused(tmp_path, monkeypatch) -> None:
    _still_refused(tmp_path, monkeypatch, _config(tmp_path), timeframes_live=("1h",))


def test_an_arm_whose_twin_is_not_running_here_stays_refused(tmp_path, monkeypatch) -> None:
    cfg = _config(tmp_path)
    cfg = cfg.model_copy(update={"arms": tuple(a for a in cfg.arms if a.arm_id == "BXL15")})
    _still_refused(tmp_path, monkeypatch, cfg)


def test_a_kill_since_its_first_day_stops_the_arm_in_the_pass_that_starts_it(tmp_path, monkeypatch) -> None:
    """A later `since` day reached with the kill already in the ledger (an engine down over the first days)."""
    monkeypatch.setattr(data_arm_kills, "verdict",
                        lambda *a: (data_arm_kills.DISASTER_STOP, "3 disaster-stop exits", {"days": list(DAYS)}))
    _still_refused_after_start(tmp_path, monkeypatch, data_arm_kills.DISASTER_STOP)


def test_a_loss_cap_reached_in_the_ledger_stops_the_arm_in_the_pass_that_starts_it(tmp_path, monkeypatch) -> None:
    for i in range(160):
        _close(tmp_path, f"x{i}", str(SINCE.date()), "target")                    # 160 x -1.0 against a cap of 150
    _still_refused_after_start(tmp_path, monkeypatch, exploration_learning.LOSS_CAP)


def _still_refused_after_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kill: str) -> None:
    _boxes_at_last_close(monkeypatch)
    eng, pb = _start(tmp_path, _config(tmp_path))
    # BXL-ORDERS-PRECONDITIONS O1: stopped for orders, its rule still records the break replay-only, never sent
    assert _next_day(eng, pb, monkeypatch) == ["BXL15"] and not _sent(eng)
    assert [d["arm"] for d in _actions(eng, kill)] == ["BXL15"] and eng.exploration.retired >= PAIR
    assert eng.exploration.recording >= PAIR
    _pass(eng, pb, monkeypatch, CLOSE + pd.Timedelta(minutes=15))                 # and never starts again
    assert eng.exploration.retired >= PAIR and len(_actions(eng, STARTED)) == 2


def test_an_arm_retired_after_it_started_is_never_started_again(tmp_path, monkeypatch) -> None:
    eng, pb = _start(tmp_path, _config(tmp_path))
    _pass(eng, pb, monkeypatch, CLOSE)
    ex = eng.exploration
    assert not PAIR & ex.retired
    exploration_learning._stop(eng, ex, {"BXL15": (exploration_learning.LOSS_CAP, "cap", {})}, CLOSE)
    _pass(eng, pb, monkeypatch, CLOSE + DAY)
    assert "BXL15" in ex.retired and len(_actions(eng, STARTED)) == 2


def test_an_unreadable_ledger_keeps_the_arm_refused_until_it_reads(tmp_path, monkeypatch) -> None:
    eng, pb = _start(tmp_path, _config(tmp_path))
    ex = eng.exploration
    real = ex.db

    class Broken:
        def connection(self) -> Any:
            raise OSError("disk")
    ex.db = Broken()
    _clock(monkeypatch, SINCE)
    exploration_learning.refresh(eng, ex, SINCE)
    assert ex.retired >= PAIR and not _actions(eng, STARTED)
    ex.db = real
    exploration_learning.refresh(eng, ex, SINCE + pd.Timedelta(minutes=1))
    assert not PAIR & ex.retired


def test_an_engine_started_on_the_since_day_waits_for_nothing(tmp_path, monkeypatch) -> None:
    _clock(monkeypatch, SINCE)
    cfg = _config(tmp_path)
    assert cfg.not_started == {} and not exploration.entry_refused(cfg)


def test_the_real_rows_loaded_the_day_before_wait_for_their_day_on_icm_probe(tmp_path, monkeypatch) -> None:
    _clock(monkeypatch, pd.Timestamp("2026-12-18 12:00", tz="UTC"))
    acc = acc_mod.load_accounts(logins=False)["icm-probe"]
    cfg = exploration.config_for(acc)
    assert cfg is not None
    assert cfg.not_started == dict.fromkeys(("BXL15", "BXL1H", "BXL4H", "BXLC15", "BXLC1H", "BXLC4H"), "2026-12-19")
    gold = exploration.book_config(cfg, exploration.GOLD)
    assert gold is not None and gold.not_started == cfg.not_started
    from goldbot.config import load_settings
    caps = engine_limits(load_settings(), acc).exploration_arms
    assert set(cfg.not_started) - {"BXLC15", "BXLC1H", "BXLC4H"} <= set(caps)          # their caps are in the gate already


# ------------------------------------------------------------------------------------------------ what it publishes
def _published(eng: Any) -> dict[str, str]:
    out: dict[str, str] = exploration_learning.published(eng)["arms_refused"]
    return out


def test_the_engine_publishes_the_arms_it_loaded_refused_but_not_one_that_starts_by_itself(tmp_path,
                                                                                             monkeypatch) -> None:
    eng, pb = _start(tmp_path, _config(tmp_path))
    assert _published(eng) == {}                                                  # only waiting for the day
    _pass(eng, pb, monkeypatch, CLOSE)
    exploration_learning._stop(eng, eng.exploration, {"BXL15": (exploration_learning.LOSS_CAP, "cap", {})}, CLOSE)
    assert "BXL15" in eng.exploration.retired and _published(eng) == {}           # a stop since is no load refusal


def test_an_arm_loaded_before_its_k_row_is_booked_is_published_with_the_reason_in_the_state_file(tmp_path,
                                                                                                   monkeypatch) -> None:
    _registry(tmp_path, monkeypatch, "0" * 12)
    eng, _ = _start(tmp_path, _config(tmp_path))
    _registry(tmp_path, monkeypatch, *A.EVIDENCE_EXEMPT_DATA_ARMS.values())
    got = _published(eng)
    assert set(got) == PAIR and "does not resolve" in got["BXL15"]
    eng._write_state()
    assert json.loads((tmp_path / "engine_icm-probe.json").read_text())["arms_refused"] == got


def test_an_arm_refused_again_on_its_day_is_published_with_that_reason(tmp_path, monkeypatch) -> None:
    eng = _still_refused(tmp_path, monkeypatch, _config(tmp_path), timeframes_live=("1h",))
    assert "timeframes_live" in _published(eng)["BXL15"]


def test_a_failure_while_starting_arms_starts_none_and_the_kills_and_loss_caps_are_still_read(tmp_path,
                                                                                                monkeypatch) -> None:
    """Trading-safety L1 2026-12-17."""
    eng, _ = _start(tmp_path, _config(tmp_path))
    ex = eng.exploration
    running = ex.arms["BXL15"].model_copy(update={"spec": ex.arms["BXL15"].spec.model_copy(
        update={"id": "BXLOLD", "entry_refused": ""})})                              # a learning arm already running
    ex.arms["BXLOLD"] = running
    monkeypatch.setattr(data_arm_kills, "verdict",
                        lambda e, x, c, arm, *a: (data_arm_kills.DISASTER_STOP, "3 stops", {}))

    def broken(*a: Any, **k: Any) -> None:
        raise RuntimeError("registry")
    monkeypatch.setattr(exploration_learning, "qualification_refusal", broken)
    _clock(monkeypatch, SINCE)
    for k in range(2):
        exploration_learning.refresh(eng, ex, SINCE + pd.Timedelta(minutes=k))
    assert ex.retired >= PAIR and not _actions(eng, STARTED)
    assert [d["arm"] for d in _actions(eng, data_arm_kills.DISASTER_STOP)] == ["BXLOLD"]
    assert len(_actions(eng, exploration_learning.START_FAILED)) == 1


# ------------------------------------------------------------------------------------------------ recording only
def _both_legs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cfg: exploration.ExplorationConfig,
               closes: tuple[pd.Timestamp, ...]) -> tuple[Any, list[tuple[Any, ...]]]:
    """The since day's `closes` passed and each level armed on the last one touched: the engine, its candidate rows."""
    _boxes_at_last_close(monkeypatch)
    monkeypatch.setattr(X, "random_ladder", lambda arm_id, tops, bots: (tops, bots))    # the arm's own geometry
    eng, pb = _start(tmp_path, cfg)
    for close in closes:
        _pass(eng, pb, monkeypatch, close)
    armed = [d for d in eng.decisions if d.get("action") == level_touch.ARMED]
    if armed:
        _minute(eng, pb, closes[-1], mid=armed[-1]["level"], touch=_through(armed[-1]["side"], armed[-1]["level"]))
    with eng.exploration.db.connection() as conn:
        return eng, sorted(tuple(r) for r in conn.execute("SELECT arm_id, taken, blocked_reason FROM exploration_obs"))


def test_replay_only_bxl_and_its_twin_both_record_and_send_nothing_once_k_is_booked(tmp_path, monkeypatch) -> None:
    """Quant re-review 2026-12-17 M1: the shipped rows record both legs; booking the K rows starts no order."""
    cfg = _config(tmp_path, BXL15={"control_mode": _shipped_mode("BXL15")})
    calls: list[Any] = []
    monkeypatch.setattr(RiskGate, "check", lambda *a, **k: calls.append(a))
    eng, rows = _both_legs(tmp_path, monkeypatch, cfg, (CLOSE,))
    assert rows == [("BXL15", 0, "replay_only"), ("BXLC15", 0, "replay_only")], eng.decisions
    assert not calls and not _sent(eng) and not eng.open
    shipped = {r["id"]: r for r in yaml.safe_load(SPEC.read_text())["arms"] if str(r["id"]).startswith("BXL")}
    assert len(shipped) == 6 and {r["control_mode"] for r in shipped.values()} == {"replay_only"}
    for a, k in A.EVIDENCE_EXEMPT_DATA_ARMS.items():                                 # the switch moves no hash, no K id
        arm = A.Arm(**shipped[a])
        assert A.arm_hash(arm) == arm.config_hash and A.learning_k_id(a, arm.config_hash, DOC) == k


def _shipped_mode(arm_id: str) -> str:
    [row] = [r for r in yaml.safe_load(SPEC.read_text())["arms"] if r["id"] == arm_id]
    return str(row["control_mode"])


def test_a_replay_only_arm_refused_at_load_records_nothing_without_its_twin(tmp_path, monkeypatch) -> None:
    """Its K row booked days late: an arm recording alone from `since` would read as a silent twin and be stopped for
    good at the first start after the booking."""
    _registry(tmp_path, monkeypatch, "0" * 12)
    cfg = _config(tmp_path, BXL15={"control_mode": "replay_only"})
    eng, rows = _both_legs(tmp_path, monkeypatch, cfg, (CLOSE,))
    assert eng.exploration.retired >= PAIR and rows == []
