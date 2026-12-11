"""Health `rl_chain` (goldbot/ops/checks/rl_chain.py; SRE follow-up of the rl-v1 R201 slice A reviews): the daily
chain rl_shadow 21:05 -> rl_targets 21:10 -> rl_update 21:15 (aux `rl_job_marks`, research/rl_update.py `mark`,
ops/rl_targets.py). A step that leaves its mark pending skips that day's fit; two in a row leave the served posterior
older than rl_posterior.STALE_AFTER (49 h) and the engine refuses rl_gate:stale.

WARN (told on Telegram) for the first missing link of the last cutoff judged (from 22:00 UTC, the day's; before, the
day before's), and for a posterior past 49 h while the broker's fit is meant to run. Absent while RL is off (no
eligible account) or the chain never ran. Never FAIL: dp-v1 unserved is RL off by design (deploy-watch note), and a
job that failed or is overdue is `job:<name>`'s FAIL already."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import exploration
from goldbot.ops.checks import rl_chain as R
from goldbot.research import rl_update as U

NOW = pd.Timestamp("2026-12-03 23:00", tz="UTC")        # judges the 2026-12-03 21:00 cutoff
C = pd.Timestamp("2026-12-03 21:00", tz="UTC")
PREV = C - pd.Timedelta(days=1)


def _acc(account_id: str = "icm-probe", broker: str = "icm", **kw: Any) -> Any:
    return SimpleNamespace(account_id=account_id, broker=broker, enabled=kw.get("enabled", True),
                           mode=kw.get("mode", "demo"), probe_only=kw.get("probe_only", True))


def _db(tmp_path: Path) -> Any:
    return exploration.ledger_db(str(tmp_path))


def _marks(db: Any, cutoff: pd.Timestamp, jobs: tuple[str, ...] = ("shadow", "targets"), broker: str = "icm") -> None:
    for j in jobs:
        U.mark(db, j, broker, cutoff, at=cutoff + pd.Timedelta(minutes=5))


def _scheduler(tmp_path: Path, **jobs: dict[str, Any]) -> None:
    (tmp_path / "scheduler.json").write_text(json.dumps({"ts": NOW.isoformat(), "jobs": jobs}), encoding="utf-8")


def _update(cutoff: pd.Timestamp, not_started: list[str] | None = None, published: int = 3) -> dict[str, Any]:
    return {"last_started": (cutoff + pd.Timedelta(minutes=15)).isoformat(), "last_ok": True,
            "last_result": {"cutoff": cutoff.isoformat(), "published": published, "not_started": not_started or [],
                            "rows": published, "refused": [], "shadow": 0}}


def _check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, accounts: list[Any] | None = None,
           now: pd.Timestamp = NOW) -> Any:
    from goldbot.ops import accounts as ACC
    accs = accounts if accounts is not None else [_acc()]
    monkeypatch.setattr(ACC, "load_accounts", lambda *a, **k: {a.account_id: a for a in accs})
    ctx: Any = SimpleNamespace(state_dir=tmp_path, now=now)
    return R.check_rl_chain(ctx)


def _posterior(db: Any, account: str, published: pd.Timestamp, variant: str = "A", ok: int = 1) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO rl_posteriors (account_id, broker, variant_id, sha, parent_sha, body, published_ns, "
                     "preserve_ok) VALUES (?, 'icm', ?, ?, NULL, '{}', ?, ?)",
                     (account, variant, f"{int(published.value):064d}"[-64:], int(published.value), ok))


def test_ok_when_every_step_finished_and_the_fit_published(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _marks(db, PREV)
    _marks(db, C)
    _posterior(db, "icm-probe", C + pd.Timedelta(minutes=16))
    _scheduler(tmp_path, rl_update=_update(C))
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.name == "rl_chain" and c.status == "ok", c
    assert "2026-12-03" in c.reason and "icm" in c.reason


def test_warn_when_rl_shadow_left_its_mark_pending(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _marks(db, PREV)
    _scheduler(tmp_path, rl_update=_update(C, ["icm:targets_pending"]))
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "warn" and "rl_shadow" in c.reason and "icm" in c.reason, c
    assert "rl_targets left" not in c.reason                       # the first missing link only


def test_warn_when_rl_targets_left_its_mark_pending(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _marks(db, PREV)
    _marks(db, C, ("shadow",))
    _scheduler(tmp_path, rl_update=_update(C, ["icm:targets_pending"]))
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "warn" and "rl_targets" in c.reason, c


def test_warn_when_rl_update_ran_before_the_targets_mark(tmp_path, monkeypatch):
    """Both marks are there now (rl_targets ran late), but rl_update had already skipped the broker."""
    db = _db(tmp_path)
    _marks(db, PREV)
    _marks(db, C)
    _scheduler(tmp_path, rl_update=_update(C, ["icm:targets_pending"], published=0))
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "warn" and "rl_update" in c.reason and "skipped" in c.reason, c


def test_warn_when_rl_update_has_not_reported_the_cutoff(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _marks(db, PREV)
    _marks(db, C)
    _scheduler(tmp_path, rl_update=_update(PREV))
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "warn" and "rl_update" in c.reason, c


def test_a_first_night_step_that_ran_and_left_no_mark_warns(tmp_path, monkeypatch):
    _db(tmp_path)
    _scheduler(tmp_path, rl_shadow={"last_started": (C + pd.Timedelta(minutes=5)).isoformat(), "last_ok": True,
                                    "last_result": {"cutoff": C.isoformat(), "shadow": 0, "marked": []}})
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "warn" and "rl_shadow" in c.reason, c


def test_before_22_utc_the_day_befores_cutoff_is_judged(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _marks(db, PREV - pd.Timedelta(days=1))
    _marks(db, PREV)
    _marks(db, C, ("shadow",))                                     # tonight's chain is still running
    _scheduler(tmp_path, rl_update=_update(PREV))
    c = _check(tmp_path, monkeypatch, now=C + pd.Timedelta(minutes=12))
    assert c is not None and c.status == "ok" and "2026-12-02" in c.reason, c


def test_rl_update_reporting_a_later_cutoff_is_not_a_miss(tmp_path, monkeypatch):
    """21:15-22:00: rl_update already reported tonight's cutoff while the day before's is judged."""
    db = _db(tmp_path)
    _marks(db, PREV - pd.Timedelta(days=1))
    _marks(db, PREV)
    _marks(db, C)
    _scheduler(tmp_path, rl_update=_update(C))
    c = _check(tmp_path, monkeypatch, now=C + pd.Timedelta(minutes=30))
    assert c is not None and c.status == "ok", c


def test_dp_v1_unserved_is_rl_off_by_design_and_ok(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _marks(db, PREV)
    _marks(db, C)
    _posterior(db, "icm-probe", C - pd.Timedelta(days=5))         # an old posterior: DP was switched off since
    _scheduler(tmp_path, rl_update=_update(C, ["icm:dp_v1_unserved"], published=0))
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "ok" and "dp_v1_unserved" in c.reason, c


def test_warn_when_a_served_posterior_is_past_49_hours_while_the_fit_should_run(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _marks(db, PREV)
    _marks(db, C)
    _posterior(db, "icm-probe", NOW - pd.Timedelta(hours=50))
    _posterior(db, "icm-probe", NOW - pd.Timedelta(hours=1), ok=0)  # failed the pre-serve check: not served
    _scheduler(tmp_path, rl_update=_update(C, published=0))
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "warn" and "icm-probe/A" in c.reason and "rl_gate:stale" in c.reason, c


def test_warn_when_rl_targets_reported_a_cell_above_five_percent_geometry_unlogged(tmp_path, monkeypatch):
    """Quant condition on #588: a cell whose candidates are more than 5 % geometry_unlogged (masked on the block
    reason alone) is told, from rl_targets' last result; another broker's cells are not this account's."""
    db = _db(tmp_path)
    _marks(db, PREV)
    _marks(db, C)
    _posterior(db, "icm-probe", C + pd.Timedelta(minutes=16))
    geo = {"icm": {"icm-probe/RBR15": "3/20"}, "vantage": {"vantage-demo/S1A": "9/10"}}
    targets: dict[str, Any] = {"last_started": (C + pd.Timedelta(minutes=10)).isoformat(), "last_ok": True,
                               "last_result": {"cutoff": C.isoformat(), "geometry_unlogged": geo}}
    _scheduler(tmp_path, rl_update=_update(C), rl_targets=targets)
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "warn", c
    assert "geometry_unlogged" in c.reason and "icm-probe/RBR15 3/20" in c.reason and "vantage" not in c.reason
    targets["last_result"]["geometry_unlogged"] = {}
    _scheduler(tmp_path, rl_update=_update(C), rl_targets=targets)
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status == "ok", c


@pytest.mark.parametrize("accounts", [[], [_acc(probe_only=False)], [_acc(enabled=False)], [_acc(mode="live")],
                                      [_acc(broker="pepperstone")]])
def test_absent_while_rl_is_off(tmp_path, monkeypatch, accounts):
    db = _db(tmp_path)
    _marks(db, PREV)
    assert _check(tmp_path, monkeypatch, accounts) is None


def test_absent_before_the_chain_ever_ran(tmp_path, monkeypatch):
    _db(tmp_path)
    _scheduler(tmp_path, rl_shadow={"last_started": None, "last_ok": None})
    assert _check(tmp_path, monkeypatch) is None


def test_absent_once_the_chain_is_unscheduled_although_earlier_marks_and_a_stale_posterior_remain(tmp_path, monkeypatch):
    """rl-v1 closed 2026-12-05 (prereg-2026-11-30-rl-v1.md) and its three jobs left JOBS on 2026-12-11: the marks of
    the last nights stay in aux.db, but no step is scheduled, so there is no chain to judge (no daily WARN)."""
    db = _db(tmp_path)
    _marks(db, PREV)
    _posterior(db, "icm-probe", PREV - pd.Timedelta(days=3))
    _scheduler(tmp_path, backup={"last_started": NOW.isoformat(), "last_ok": True})
    assert _check(tmp_path, monkeypatch) is None


def test_absent_without_an_aux_db(tmp_path, monkeypatch):
    assert _check(tmp_path, monkeypatch) is None


def test_the_check_is_registered_and_tells_the_owner():
    from goldbot.ops import health
    assert "check_rl_chain" in health.__all__
    assert health._alerting("rl_chain", "warn")


def test_the_judge_window_follows_the_chain_and_the_chain_has_no_slot_since_rl_v1_closed():
    """The chain's slots were 21:05, 21:10 and 21:15 UTC; since 2026-12-11 (rl-v1 closed 2026-12-05) none is
    scheduled: no scheduler setting, no JOBS entry (learning_contract.CLOSED_SPECS)."""
    assert U.CUTOFF_HOUR == 21 and R.JUDGE_AFTER == pd.Timedelta(hours=1)
    from goldbot.config import SchedulerSettings, load_settings
    from goldbot.ops.jobs import JOBS
    load_settings()                               # the shipped settings still load without the three entries
    assert not R.CHAIN_JOBS & (set(SchedulerSettings.model_fields) | set(JOBS))


# ------------------------------------------------- deploy-watch note: never FAIL while DP and RL are off on purpose
SCENARIOS = ["ok", "shadow_pending", "targets_pending", "update_skipped", "dp_off", "stale"]


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_rl_chain_never_fails(tmp_path, monkeypatch, scenario):
    """goldbot-deploy reports any check that got worse as deployed_degraded; a FAIL here would also page. The chain
    is research only (demo probe accounts, 0 K): WARN is the ceiling, and a failed or overdue job is job:<name>'s."""
    db = _db(tmp_path)
    _marks(db, PREV)
    if scenario != "shadow_pending":
        _marks(db, C, ("shadow",) if scenario == "targets_pending" else ("shadow", "targets"))
    _posterior(db, "icm-probe", NOW - pd.Timedelta(hours=60 if scenario in ("stale", "dp_off") else 1))
    ns = {"update_skipped": ["icm:targets_pending"], "dp_off": ["icm:dp_v1_unserved"]}.get(scenario, [])
    _scheduler(tmp_path, rl_update=_update(C, ns))
    c = _check(tmp_path, monkeypatch)
    assert c is not None and c.status != "fail", c
    assert (c.status == "ok") is (scenario in ("ok", "dp_off")), c


def test_dp_serving_never_fails_while_dp_is_off(tmp_path):
    """The deploy-watch note: DP off by design (no models/dp-v1, or no pin) is absent or ok; a pin the loader will not
    serve is a WARN; the check never FAILs (a DP that is off falls back to V4)."""
    from goldbot.ops.checks import dp_serving as D
    models = tmp_path / "models"
    assert D.judge(models, load=lambda m: (None, "no pin")) is None            # nothing installed
    (models / "dp-v1").mkdir(parents=True)
    c = D.judge(models, load=lambda m: (None, "no pin"))
    assert c is not None and c.status == "ok" and c.reason.startswith("DP off")

    def boom(m: Path) -> tuple[Any, str]:
        raise RuntimeError("bad artifact")
    c = D.judge(models, load=boom)
    assert c is not None and c.status == "ok"                                 # no pin: still off by design
    (models / "dp-v1" / "pin.json").write_text("{not json", encoding="utf-8")
    c = D.judge(models, load=boom)
    assert c is not None and c.status == "warn"                               # a pin the team set does not serve
    no_settings: Any = SimpleNamespace(settings=None)
    c = D.check_dp_serving(no_settings)
    assert c is not None and c.status == "warn"                               # settings unreadable: unknown
