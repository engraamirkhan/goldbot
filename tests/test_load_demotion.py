"""Load-time demotion (findings TWIN-LOAD-DEMOTE and EVIDENCE-AT-LOAD, trading-safety + quant reviews 2026-12-14).

A row that could send an order but must not, found while the engine loads its exploration block
(`exploration.config_for`), is demoted: kept configured with its entries refused (`entry_refused`), named in
`ExplorationConfig.demoted` and journalled `exploration_arm_demoted` at the start. It never stops the engine, so the
engine-run exits (time barrier, weekend flat, trail, orphan stops) keep running on its open positions. Two cases:

* FAMILY-UNLINKED-TWIN: two sending rows with one rule body (rule, timeframe, params after normalising) and no
  `base_arm` link: both are demoted. A row that can never send (entry_refused, hash_refused, invalid, replay_only) is
  not a sender. Code that builds the block by hand (tests, CI) still raises.
* EVIDENCE-ONLY-ORDERS: a sending row with no evidence reference (a `qualification` record, or the row's `evidence`:
  a history/confirm pass id or a dated evidence ruling) is demoted.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest
import yaml

from goldbot.data.resample import ticks_to_1m
from goldbot.engine import exit_policy, exploration, exploration_cohort
from goldbot.engine.exploration import Arm, ExplorationConfig, Pot
from goldbot.execution.broker import Tick
from goldbot.ops import accounts as acc_mod
from goldbot.research import arms as arms_mod
from goldbot.research.arms import Arm as SpecArm
from goldbot.research.arms import arm_hash, load_arms
from tests.test_exploration_engine import (
    CLOSE,
    LONG,
    TICKS,
    _arm,
    _at,
    _engine,
    _explore,
    _probe_account,
    _sent,
)
from tests.test_exploration_engine import (
    _rules as _rules,  # noqa: F401  (autouse: the test arms' fixed rules)
)

REPO = Path(__file__).parents[1]
SPEC = REPO / "config" / "exploration_arms.yaml"
SPEC_ARMS = REPO / "config" / "spec_arms.yaml"


def _row(spec: SpecArm) -> dict[str, Any]:
    spec = spec.model_copy(update={"config_hash": arm_hash(spec)})
    return spec.model_dump(mode="json", exclude={"entry_refused"}, exclude_defaults=True)


def _write(path: Path, specs: list[SpecArm]) -> Path:
    path.write_text(yaml.safe_dump({"arms": [_row(s) for s in specs]}, sort_keys=False))
    return path


def _twin_of(spec: SpecArm, arm_id: str, **params: Any) -> SpecArm:
    """`spec`'s rule body under another id, with `params` added (a prereg pointer, an explicit instrument)."""
    return spec.model_copy(update={"id": arm_id, "params": {**spec.params, **params}})


def _acct(*ids: str, cohort: acc_mod.LearningCohort | None = None) -> acc_mod.Account:
    return _probe_account(exploration=_explore(
        arms={i: acc_mod.ExplorationArm(max_loss=6.5, style="scalp") for i in ids},
        pots={"scalp": acc_mod.ExplorationPot(gbp=10, max_open=8)}, **({"cohort": cohort} if cohort else {})))


def _demoted_actions(decisions: list[dict[str, Any]]) -> dict[str, str]:
    return {d["arm"]: d["rule"] for d in decisions if d.get("action") == exploration.DEMOTED_ACTION}


# ---------------------------------------------------------------------------------------------- TWIN-LOAD-DEMOTE
def test_an_unlinked_twin_at_load_demotes_both_rows_journals_them_and_the_open_position_still_closes_at_its_hold(
        tmp_path):
    """Trading-safety M1 (2026-12-14): a twin reaching the host outside CI (a hand edit of the spec on a host with a
    state dir) no longer stops the engine. Both rows load with their entries refused and are journalled; the open
    position of the arm that traded is adopted and closed by its own hold."""
    arm = _arm("s", tf="5m", style="scalp", hold_bars=5)
    snap, spec_path, none = tmp_path / "state", tmp_path / "arms.yaml", tmp_path / "none.yaml"
    eng, pb = _engine(tmp_path, [arm])
    tick = _at(eng, pb, CLOSE)
    first = CLOSE + pd.Timedelta(minutes=5)                               # the 5m minute pass after the close
    eng.bars_1m = ticks_to_1m(TICKS[TICKS["ts_utc"] < first])
    exploration.on_pass(eng, Tick(ts_utc=first + pd.Timedelta(seconds=2), bid=tick.bid, ask=tick.ask))
    [pid] = list(eng.open)
    # a twin of `s` (its rule body with a prereg pointer: normalised away) arrives with the next deploy
    twin = _twin_of(arm.spec, "t", prereg="prereg-twin.md#rows")
    cfg = exploration.config_for(_acct("s", "t"), spec_path=_write(spec_path, [arm.spec, twin]),
                                 spec_arms_path=none, state_dir=snap)
    assert cfg is not None and [a.arm_id for a in cfg.arms] == ["s", "t"] and cfg.dropped == ()
    assert set(cfg.demoted) == {"s", "t"} and all(exit_policy.TWIN_RULE in w for w in cfg.demoted.values())
    assert set(exploration.entry_refused(cfg)) >= {"s", "t"}
    eng2, _ = _engine(tmp_path, list(cfg.arms), pb=pb, qualify=False)
    before = len(eng2.decisions)
    eng2.exploration = exploration.Exploration(eng2, eng2.exploration.cfg.model_copy(  # type: ignore[union-attr]
        update={"demoted": cfg.demoted}))
    started = eng2.decisions[before:]
    assert set(_demoted_actions(started)) == {"s", "t"}                     # journalled once each, as demoted only
    assert not [d for d in started if d.get("action") in ("exploration_arm_dropped", "exploration_arm_unqualified")]
    eng2.open.clear()
    eng2._reconcile(tick.ts_utc)                                          # the loop turns: reconciliation runs
    assert eng2.open[pid].agent_id == "explore:s"                         # adopted under its arm, never an orphan
    nxt = first + pd.Timedelta(minutes=5)
    eng2.bars_1m = ticks_to_1m(TICKS[TICKS["ts_utc"] < nxt])
    eng2._last_tick = Tick(ts_utc=nxt + pd.Timedelta(seconds=2), bid=tick.bid, ask=tick.ask)
    exploration.on_pass(eng2, eng2._last_tick)
    assert not _sent(eng2)                                                # both demoted: no new order
    opened = eng2.open[pid].opened_utc
    assert opened is not None
    eng2._retry_closes(opened + pd.Timedelta(minutes=25))                 # its own hold (5 bars of 5m) still closes it
    assert pid not in eng2.open and not pb.positions()


def test_twin_rule_bodies_are_compared_after_dropping_prereg_and_note_and_filling_the_instrument_default():
    """TWIN-LOAD-DEMOTE: a prereg or note pointer in params, or `instrument: XAUUSD` written out, does not make a
    second rule body; another instrument, stop or timeframe does."""
    base = _arm("a").spec
    body = exit_policy.rule_body
    assert body(base) == body(_twin_of(base, "b", prereg="x.md#1"))
    assert body(base) == body(_twin_of(base, "b", note="copied for vantage"))
    assert body(base) == body(_twin_of(base, "b", instrument="XAUUSD"))
    assert body(base) != body(_twin_of(base, "b", instrument="EURUSD"))
    assert body(base) != body(_twin_of(base, "b", stop_usd=6.0))
    assert body(base) != body(base.model_copy(update={"id": "b", "timeframe": "1h"}))
    twins = [Arm(spec=base, style="intraday"), Arm(spec=_twin_of(base, "b", prereg="x.md#1"), style="intraday")]
    with pytest.raises(ValueError, match="unlinked twin"):
        exit_policy.check_unlinked_twins(twins)


def test_rows_that_can_never_send_are_not_twin_senders_and_load_without_a_demotion(tmp_path):
    """A twin that is entry_refused (unqualified, hash-refused, kept invalid) or replay_only sends nothing: the block
    loads as it is (built by hand or by the loader), nothing demoted."""
    base = _arm("a")
    refused = Arm(spec=_twin_of(base.spec, "b").model_copy(update={"entry_refused": "unqualified: test"}),
                  style="intraday")
    pots = {"intraday": Pot(gbp=48, max_open=5)}
    assert len(ExplorationConfig(enabled=True, pots=pots, arms=(base, refused)).arms) == 2
    unqualified = _twin_of(base.spec, "b").model_copy(update={"qualification": None})
    cfg = exploration.config_for(_acct("a", "b"), spec_path=_write(tmp_path / "arms.yaml", [base.spec, unqualified]),
                                 spec_arms_path=tmp_path / "none.yaml", state_dir=tmp_path / "state")
    assert cfg is not None and cfg.demoted == {} and "a" not in exploration.entry_refused(cfg)


def test_a_cohort_member_counts_as_a_sender_even_when_its_row_is_entry_refused():
    """exploration_cohort.start lifts an unqualified refusal for its members, so an entry_refused member can send."""
    base = _arm("a")
    member = Arm(spec=_twin_of(base.spec, "b").model_copy(update={"entry_refused": "unqualified: test"}),
                 style="intraday")
    assert not exit_policy.unlinked_twins([base, member], lambda a: exit_policy.sends(a))
    assert exit_policy.unlinked_twins([base, member], lambda a: exit_policy.sends(a, {"b"}))


# ---------------------------------------------------------------------------------------------- EVIDENCE-AT-LOAD
def _control(arm_id: str, **update: Any) -> SpecArm:
    return SpecArm.model_validate({"id": arm_id, "rule": LONG, "timeframe": "15m", "role": "control",
                                   "params": {"stop_usd": 5.0, "target_r": 2.0, "hold_bars": 4, "fixture_id": arm_id},
                                   **update})


def test_a_broker_row_that_may_send_without_an_evidence_reference_is_demoted_at_load_and_journalled(tmp_path):
    """EVIDENCE-AT-LOAD: a random control in control_mode broker (exempt from qualification, so nothing else stops it)
    with no evidence reference is demoted; one citing a dated evidence ruling, a qualified strategy, a replay_only
    control and a retired row outside any cohort are not."""
    rows = [_control("c0"), _control("c1", evidence="ruling 2026-12-14 docs/research/x.md"),
            _control("c2", control_mode="replay_only"),
            _control("c3", retired_day="2026-11-01", retired_rule="test retirement"), _arm("q").spec]
    cfg = exploration.config_for(_acct("c0", "c1", "c2", "c3", "q"), spec_path=_write(tmp_path / "arms.yaml", rows),
                                 spec_arms_path=tmp_path / "none.yaml", state_dir=tmp_path / "state")
    assert cfg is not None and set(cfg.demoted) == {"c0"}
    assert cfg.demoted["c0"].startswith(exploration.EVIDENCE_RULE)
    assert exploration.entry_refused(cfg)["c0"] == cfg.demoted["c0"]
    assert {a.arm_id for a in cfg.arms} == {"c0", "c1", "c2", "c3", "q"}           # kept configured: exits run
    eng, _ = _engine(tmp_path, list(cfg.arms), qualify=False)
    before = len(eng.decisions)
    eng.exploration = exploration.Exploration(eng, eng.exploration.cfg.model_copy(  # type: ignore[union-attr]
        update={"demoted": cfg.demoted}))
    assert _demoted_actions(eng.decisions[before:]) == {"c0": cfg.demoted["c0"]}
    assert "c0" in eng.exploration.retired                                         # no new entry


def test_a_demoted_row_named_in_the_learning_cohort_is_refused_by_the_cohort():
    """The breach the finding records (Z5P, Z10D, S1B, Z1P sent as cohort members with no pass): the cohort lifts a
    retirement and an unqualified refusal, never a load demotion."""
    spec = _control("m", retired_day="2026-11-01", retired_rule="test").model_copy(update={"role": "learning"})
    arm = Arm(spec=spec, style="scalp")
    cfg = SimpleNamespace(hash_refused=(), invalid={}, demoted={"m": f"{exploration.EVIDENCE_RULE}: no evidence"})
    eng = SimpleNamespace(cfg=SimpleNamespace(mode="demo", probe_only=True, timeframes_live=("15m",)))
    why = exploration_cohort.refusal(eng, SimpleNamespace(cfg=cfg), arm, None, pd.Timestamp("2026-12-15", tz="UTC"))  # type: ignore[arg-type]
    assert why is not None and "demoted at load" in why


def test_a_retired_broker_row_named_in_the_account_cohort_needs_evidence(tmp_path):
    """A retired row sends again only through the account's learning cohort, so there it is a sender and is judged."""
    rows = [_control(i, role="strategy", retired_day="2026-11-01", retired_rule="test retirement") for i in "mn"]
    cohort = acc_mod.LearningCohort(prereg="docs/research/prereg-amendment-2026-11-24-demo-learning-cohort.md",
                                    arms=("m",), since="2026-12-01", until="2026-12-31", arm_loss_cap_gbp=15.0,
                                    week_loss_cap_gbp=50.0, max_per_day=10, max_per_hour=2)
    cfg = exploration.config_for(_acct("m", "n", cohort=cohort), spec_path=_write(tmp_path / "arms.yaml", rows),
                                 spec_arms_path=tmp_path / "none.yaml", state_dir=tmp_path / "state")
    assert cfg is not None and set(cfg.demoted) == {"m"}


# ---------------------------------------------------------------------------------------------- the real config
def _spec_rows() -> list[SpecArm]:
    rows = list(load_arms(SPEC))
    if SPEC_ARMS.exists():
        rows += exploration._load_spec_arm_rows(SPEC_ARMS, live_class=False)[0]
    return rows


def test_every_real_broker_row_that_can_send_carries_an_evidence_reference_to_a_document_in_the_repo(monkeypatch):
    """EVIDENCE-ONLY-ORDERS on config/exploration_arms.yaml: every control_mode broker row that is not retired (a
    retired row sends only as a cohort member, judged below) and that the loader does not refuse (as on the hosts:
    every learning K row resolves) has a qualification record or an `evidence` reference, and each reference names a
    document that exists here. No random control sends without one (controls are exempt from qualification)."""
    monkeypatch.setattr(arms_mod, "_registry_hashes", lambda *a, **k: _AnyKey())
    senders = [a for a in _spec_rows() if a.control_mode == "broker" and not a.retired and not a.entry_refused]
    bare = sorted(a.id for a in senders if exploration.evidence_refusal(a))
    assert not bare, f"broker rows with no evidence reference: {bare}"
    for a in senders:
        if a.evidence:
            docs = [w.strip(",;()") for w in a.evidence.split() if w.strip(",;()").endswith(".md")]
            assert docs and all((REPO / d).exists() for d in docs), (a.id, a.evidence)
    assert {a.id for a in senders if a.evidence} >= {"GD1D", "GD1P"}


def test_every_real_cohort_member_in_broker_mode_carries_an_evidence_reference():
    by_id = {a.id: a for a in _spec_rows()}
    for acc in acc_mod.load_accounts(logins=False).values():
        cohort = acc.exploration.cohort
        for arm_id in (cohort.arms if cohort is not None else ()):
            spec = by_id.get(arm_id)
            assert spec is None or spec.control_mode != "broker" or not exploration.evidence_refusal(spec), \
                (acc.account_id, arm_id)


def test_loading_the_real_config_demotes_nothing_on_any_account(monkeypatch):
    """As on the hosts, where every learning row's K row resolves in the registry (here it is absent, which would stamp
    GD1D/GD1P entry_refused and hide them from the check): nothing that sends today is demoted, and no two broker rows
    on an account are unlinked twins even counting every broker row as a sender (CI stays strict)."""
    monkeypatch.setattr(arms_mod, "_registry_hashes", lambda *a, **k: _AnyKey())
    loaded = 0
    for acc in acc_mod.load_accounts(logins=False).values():
        cfg = exploration.config_for(acc)
        if cfg is None:
            continue
        loaded += 1
        assert cfg.demoted == {}, (acc.account_id, cfg.demoted)
        broker = exit_policy.unlinked_twins(cfg.arms, lambda a: a.spec.control_mode == "broker")
        assert not broker, (acc.account_id, [(a.arm_id, b.arm_id) for a, b in broker])
    assert loaded >= 3
    gd = exploration.config_for(acc_mod.load_accounts(logins=False)["icm-probe"])
    assert gd is not None and "GD1P" not in exploration.entry_refused(gd)          # the registry stub took effect


class _AnyKey(set[str]):
    """A registry that resolves every k_id."""

    def __contains__(self, item: object) -> bool:
        return True
