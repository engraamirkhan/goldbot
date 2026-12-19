"""Only the box-learn-v1 data arms run on demo (owner focus directive 2026-12-15, "remove anything else from the
system"; ADR 0125; docs/research/ruling-2026-12-15-focus.md; scorecard 2026-12-18 gap 3).

An arm writes `exploration_obs` rows or sends an order only if it is registered under its account's
`exploration.arms` (the RiskGate refuses an unregistered id, `exploration_arm_unregistered`) and the engine loads it
(`engine.exploration.config_for`); a cohort member recorded even when retired (`Exploration.recording`). So the
shipped config alone decides who may record or send: the six BXL rows on icm-probe, nothing on any other account,
and no learning cohort anywhere.
"""
from __future__ import annotations

from typing import Any

import pytest

from goldbot.engine import exploration
from goldbot.ops import accounts as acc_mod
from goldbot.research import arms as arms_mod

BOX_LEARN = frozenset({"BXL15", "BXLC15", "BXL1H", "BXLC1H", "BXL4H", "BXLC4H"})
EXPECTED = {"icm-probe": BOX_LEARN, "icm-demo": frozenset(), "vantage-demo": frozenset()}


class _AnyKey(set[Any]):
    """As on the hosts: every K row and cited trial resolves in the registry (absent here)."""

    def __contains__(self, item: object) -> bool:
        return True


@pytest.fixture
def accounts(monkeypatch: pytest.MonkeyPatch) -> dict[str, acc_mod.Account]:
    monkeypatch.setattr(arms_mod, "_registry_hashes", lambda *a, **k: _AnyKey())
    monkeypatch.setattr(arms_mod, "_registry_trials", lambda *a, **k: _AnyKey())
    return acc_mod.load_accounts(logins=False)


def test_only_the_six_box_learn_arms_on_icm_probe_may_record_or_send(accounts):
    """Per enabled account with an engine: the registered ids (what the RiskGate may admit) and the ids the engine
    loads (what may record a row) are exactly BXL15/1H/4H and their BXLC twins on icm-probe, and none elsewhere."""
    seen: dict[str, frozenset[str]] = {}
    for acc in accounts.values():
        if not (acc.enabled and acc.exploration.enabled):
            continue
        cfg = exploration.config_for(acc)
        loaded = frozenset(a.arm_id for a in cfg.arms) if cfg is not None else frozenset()
        seen[acc.account_id] = frozenset(acc_mod.exploration_arm_caps(acc)) | loaded
    assert seen == EXPECTED


def test_no_account_names_a_learning_cohort(accounts):
    """A cohort member keeps its rule running retired (`Exploration.recording`): the focus leaves no cohort, so no
    retired arm records through one. Both cohorts' frozen fills stay in the ledger for the 2027-01-08 read."""
    assert {a.account_id: a.exploration.cohort for a in accounts.values() if a.exploration.cohort is not None} == {}


def test_every_box_learn_row_is_still_registered_with_its_frozen_cap(accounts):
    """The BXL rows and their per-trade caps are untouched (prereg-2026-12-15-box-learn-v1.md A4)."""
    reg = accounts["icm-probe"].exploration.arms
    assert {a: reg[a].max_loss for a in sorted(BOX_LEARN)} == {
        "BXL15": 25.0, "BXL1H": 40.0, "BXL4H": 65.0, "BXLC15": 25.0, "BXLC1H": 40.0, "BXLC4H": 65.0}


def test_every_account_in_the_file_registers_only_what_the_focus_allows(accounts):
    """Quant F1 / code-review LOW (2026-12-19): the check above skips disabled and exploration-off accounts, so a
    future account (a live one included) could carry a non-focus registration unnoticed. Every account in the live
    file is pinned here: the six BXL rows on icm-probe; vantage-247 keeps only its weekend-lane random controls and
    stays disabled (the lane's code stays tested until W2-W4 deletes it); every other account registers nothing."""
    pinned = {**EXPECTED, "vantage-247": frozenset({"WKS0", "WKI0"})}
    assert {a.account_id: frozenset(a.exploration.arms) for a in accounts.values()} == {
        a: pinned.get(a, frozenset()) for a in accounts}
    assert not accounts["vantage-247"].enabled


def test_no_account_turns_on_a_retired_learning_policy():
    """geo-v1 and rl-v1 are closed (ruling-2026-12-15-focus.md): no account in the live file sets geo_policy or
    rl_policy (quant F1: the retargeted guards now read the frozen fixture)."""
    import yaml

    from goldbot.ops.accounts import ACCOUNTS_FILE
    raw = yaml.safe_load(ACCOUNTS_FILE.read_text())["accounts"]
    rows = raw.items() if isinstance(raw, dict) else ((r.get("account_id"), r) for r in raw)
    assert {k: (r.get("geo_policy"), r.get("rl_policy")) for k, r in rows if r.get("geo_policy") or r.get("rl_policy")} == {}
