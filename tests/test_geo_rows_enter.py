"""The five `<ARM>GEO` rows may enter only on the card's K (research-director review 2026-12-11, items 1 and 2).

Item 1, the retired control: every GEO row's matched control (LCZ9D, LCZ10D, LCZ5P, LCZ3D, RBRC15) is a retired
`replay_only` row. Retired for SENDING only, it records every candidate, the matched null the GEO row is read against,
exactly as for an RL row (rl-v1 prereg amendment E4). So `learning_cross_refusals` and the engine's start
(`exploration_learning.start`) let a GEO row's retired replay-only control run; a retired control that sends (broker
mode) still refuses it.

Item 2, the K row: a GEO row's `k_id` names a NOT_TRIAL serving row (`scripts/research/record_geo_rows.py`), written
with 0 K because K is the card's single geo-v1 trial row. So a GEO row resolves only while the registry holds that
trial row (numbered, config `"spec": "geo-v1"` and the card's `spec_sha`): a NOT_TRIAL row written early can never
resolve a row with no K behind it.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from goldbot.engine import exploration
from goldbot.research import arms, geo_v1
from goldbot.research import registry as R

# config/accounts.yaml before the 2026-12-19 focus de-registration (tests/pre_focus.py): the arms these tests
# read left the live file; the record keeps their mechanisms covered until removal waves W2/W3 delete them
from tests.pre_focus import PRE_FOCUS_ACCOUNTS

GEO_ROWS = ("Z9DGEO", "Z10DGEO", "Z5PGEO", "Z3DGEO", "RBR15GEO")
PREREG = "docs/research/prereg-2026-12-11-geo-v1.md"
DAY = pd.Timestamp("2026-12-15", tz="UTC")          # inside the GEO rows' learning run (since 12-14, until 01-15)


def k_row(**over: Any) -> dict[str, Any]:
    """The card's geo-v1 K row as the evaluator books it: a numbered trial carrying spec_sha (and loop_sha)."""
    cfg = {"spec": geo_v1.SPEC_VERSION, "spec_sha": geo_v1.spec_sha(geo_v1.SPEC), "loop_sha": "l" * 64}
    row = {"trial": 41, "family": geo_v1.FAMILY, "config_hash": R.config_hash(cfg), "config": cfg,
           "status": "evaluated"}
    return {**row, **over}


def serving_rows(spec: Path = exploration.SPEC_PATH) -> list[dict[str, Any]]:
    """The five NOT_TRIAL serving rows, config_hash == each GEO row's k_id."""
    out = []
    for a in arms.load_arms(spec, check_hash=False, registry=Path("/nonexistent")):
        if a.geo_policy:
            cfg = arms.learning_k_config(a.id, arms.arm_hash(a), PREREG)
            out.append({"trial": None, "family": geo_v1.FAMILY, "config_hash": R.config_hash(cfg), "config": cfg,
                        "status": R.NOT_TRIAL})
    return out


def _write(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


@pytest.fixture(autouse=True)
def _today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(arms, "_now", lambda: DAY)


def _geo_refusals(registry: Path) -> dict[str, str]:
    return {a.id: a.entry_refused for a in arms.load_arms(exploration.SPEC_PATH, check_hash=True, registry=registry)
            if a.geo_policy}


# ------------------------------------------------------------------------------------------------ item 2: the K row
def test_the_five_geo_rows_enter_when_the_k_row_and_their_serving_rows_are_in_the_registry(tmp_path):
    rows = serving_rows()
    assert sorted(r["config"]["arm"] for r in rows) == sorted(GEO_ROWS)
    got = _geo_refusals(_write(tmp_path / "reg.jsonl", [k_row(), *rows]))
    assert got == dict.fromkeys(GEO_ROWS, "")


def test_without_the_k_row_every_geo_row_is_refused_even_though_its_serving_row_resolves(tmp_path):
    got = _geo_refusals(_write(tmp_path / "reg.jsonl", serving_rows()))
    assert set(got) == set(GEO_ROWS)
    assert all("geo-v1 K row" in why for why in got.values()), got


@pytest.mark.parametrize("bad", [
    {"status": R.NOT_TRIAL, "trial": None},                  # a NOT_TRIAL row is no K
    {"status": R.PREREGISTERED},                             # a pre-registration is no K
    {"trial": None},                                         # an unnumbered row is no trial
], ids=["not_trial", "preregistered", "unnumbered"])
def test_a_k_row_that_is_not_a_numbered_trial_does_not_let_a_geo_row_enter(tmp_path, bad):
    got = _geo_refusals(_write(tmp_path / "reg.jsonl", [k_row(**bad), *serving_rows()]))
    assert all(got.values()) and set(got) == set(GEO_ROWS)


def test_a_k_row_of_another_spec_sha_does_not_let_a_geo_row_enter(tmp_path):
    other = k_row()
    other["config"] = {**other["config"], "spec_sha": "0" * 64}
    got = _geo_refusals(_write(tmp_path / "reg.jsonl", [other, *serving_rows()]))
    assert all(got.values())


# ------------------------------------------------------------------------------------------------ item 1: the control
def _cross(geo: str, **ctl: Any) -> str | None:
    """`geo`'s cross refusal with its row cleared of row-level refusals and its control row changed by `ctl`."""
    rows = arms.load_arms(exploration.SPEC_PATH, check_hash=True, registry=Path("/nonexistent"))
    control = next(r.learning["control"] for r in rows if r.id == geo)
    assert next(r for r in rows if r.id == control).retired
    rows = [r.model_copy(update={"entry_refused": ""}) if r.id == geo
            else r.model_copy(update=ctl) if r.id == control else r for r in rows]
    return arms.learning_cross_refusals(rows).get(geo)


@pytest.mark.parametrize("geo", GEO_ROWS)
def test_a_geo_row_with_a_retired_replay_only_control_passes_the_cross_check(geo):
    assert _cross(geo) is None


@pytest.mark.parametrize("geo", GEO_ROWS)
def test_a_geo_row_whose_retired_control_sends_is_still_refused(geo):
    why = _cross(geo, control_mode="broker")
    assert why is not None and "does not run (retired or blocked)" in why


def test_a_geo_row_whose_retired_control_is_blocked_is_still_refused():
    assert _cross("Z9DGEO", status="blocked") is not None


# ------------------------------------------------------------------------------------------------ item 1: engine start
def _pre_closure_config() -> Any:
    """icm-probe's registration as it stood while geo-v1 ran (geo_policy on, the five GEO rows registered, none
    retired). geo-v1 closed 2026-12-12 on its history read ABSTAIN (prereg section 5): the shipped account no longer
    registers the rows and the rows are retired (unhashed), which would hold them at start before their control is
    looked at; the replay-only control rule stays the engine's for any GEO row, so it is proven on the pre-closure
    registration (as tests/test_learning_replay_only_control.py `_probe_config` does for rl-v1's row)."""
    from goldbot.ops import accounts as acc_mod
    from goldbot.ops.accounts import ExplorationArm
    from tests.test_learning_replay_only_control import _changed
    acc = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)["icm-probe"]
    assert acc.exploration is not None
    caps = {g: ExplorationArm(style="intraday" if g == "RBR15GEO" else "scalp",
                              max_loss=15.0 if g == "RBR15GEO" else 6.5) for g in GEO_ROWS}
    ex = acc.exploration.model_copy(update={"arms": {**acc.exploration.arms, **caps}})
    cfg = exploration.config_for(acc.model_copy(update={"geo_policy": True, "exploration": ex}))
    assert cfg is not None
    for g in GEO_ROWS:
        cfg = _changed(cfg, g, retired_day=None, retired_rule="")
    return cfg


def _start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, geo: str, **ctl: Any) -> tuple[str | None, str]:
    """icm-probe started on the shipped spec (registry: the K row and the serving rows) in its pre-closure
    registration with `geo`'s control changed by `ctl` after the load: (geo's start refusal, its control id)."""
    from tests.test_learning_replay_only_control import _changed
    from tests.test_learning_replay_only_control import _start as start
    monkeypatch.setattr(arms, "REGISTRY_PATH", _write(tmp_path / "reg.jsonl", [k_row(), *serving_rows()]))
    cfg = _pre_closure_config()
    control = next(a.spec.learning["control"] for a in cfg.arms if a.arm_id == geo)
    ex = start(tmp_path, _changed(cfg, control, **ctl) if ctl else cfg).exploration
    assert ex is not None and control in ex.retired
    return ex.unqualified.get(geo), control


@pytest.mark.parametrize("geo", GEO_ROWS)
def test_a_geo_row_is_not_stopped_at_start_by_its_recording_replay_only_control(tmp_path, monkeypatch, geo):
    why, _ = _start(tmp_path, monkeypatch, geo)
    assert why is None


def test_a_geo_row_whose_retired_control_sends_is_stopped_at_start(tmp_path, monkeypatch):
    why, control = _start(tmp_path, monkeypatch, "Z9DGEO", control_mode="broker")
    assert why == f"{arms.LEARNING_RULE}: control {control} may not enter on icm-probe"


def test_the_arms_geo_spec_name_is_the_cards():
    assert arms.GEO_SPEC == geo_v1.SPEC_VERSION


def test_an_import_failure_behind_the_k_row_check_refuses_the_geo_rows_and_never_raises(tmp_path, monkeypatch):
    """Trading-safety LOW (S5 re-verify): `_geo_spec_sha` imports geo_v1 (and through it self_retrain, sr_v4, rl_exits);
    any failure there must fail closed (GEO rows refused), never escape learning_refusal into the exploration pass."""
    def boom() -> str:
        raise ImportError("lightgbm")

    monkeypatch.setattr(arms, "_geo_spec_sha", boom)
    assert arms._geo_unbooked(tmp_path / "registry.jsonl") is True
