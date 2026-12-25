"""Load-time demotion (findings TWIN-LOAD-DEMOTE and EVIDENCE-AT-LOAD, trading-safety + quant reviews 2026-12-14).

A row that could send an order but must not, found while the engine loads its exploration block
(`exploration.config_for`), is demoted: kept configured with its entries refused (`entry_refused`), named in
`ExplorationConfig.demoted` and journalled `exploration_arm_demoted` at the start. It never stops the engine, so the
engine-run exits (time barrier, weekend flat, trail, orphan stops) keep running on its open positions. Two cases:

* FAMILY-UNLINKED-TWIN: two sending rows with one rule body (rule, timeframe, params after normalising) and no
  `base_arm` link: both are demoted. A row that can never send (entry_refused, hash_refused, invalid, replay_only) is
  not a sender. Code that builds the block by hand (tests, CI) still raises.
* EVIDENCE-ONLY-ORDERS: a sending row with no evidence reference (a `qualification` record, or the row's `evidence`:
  a history/confirm pass naming its registry trial and the document recording it, quant C1-C2 2026-12-15) is
  demoted; so is one whose reference does not resolve (no such trial, withdrawn, registry unreadable, no document).
"""
from __future__ import annotations

import json
import re
import tempfile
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
from tests.pre_focus import PRE_FOCUS_ACCOUNTS  # config/accounts.yaml before the 2026-12-19 focus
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
PASS_DOC = "docs/research/prereg-2026-11-20-gold-daily.md"
A12, B12 = "a" * 12, "b" * 12
PASSED = {"verdict": "PASS"}                       # a trial's results as the evaluator books a pass
GOOD = f"history pass: registry trial #7, config_hash {A12}, test PASS 2026-11-20 ({PASS_DOC} Result)"


def _registry(path: Path, *rows: dict[str, Any]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A registry where trial #7 is a numbered trial, #8 a pre-registration withdrawn by #9: REGISTRY_PATH points at
    it, so the load resolves evidence references against it."""
    reg = _registry(tmp_path / "research_registry.jsonl",
                    {"trial": 7, "ts": "2026-11-20T00:00:00", "config_hash": "a" * 12, "family": "f",
                     "status": "evaluated", "results": PASSED},
                    {"trial": 8, "ts": "2026-11-20T00:01:00", "config_hash": "b" * 12, "family": "f",
                     "status": "preregistered"},
                    {"trial": 9, "ts": "2026-11-20T00:02:00", "config_hash": "b" * 12, "family": "f",
                     "status": "withdrawn", "withdraws": {"ts": "2026-11-20T00:01:00", "config_hash": "b" * 12}})
    monkeypatch.setattr(arms_mod, "REGISTRY_PATH", reg)
    return reg


def _control(arm_id: str, **update: Any) -> SpecArm:
    return SpecArm.model_validate({"id": arm_id, "rule": LONG, "timeframe": "15m", "role": "control",
                                   "params": {"stop_usd": 5.0, "target_r": 2.0, "hold_bars": 4, "fixture_id": arm_id},
                                   **update})


def test_a_broker_row_that_may_send_without_an_evidence_reference_is_demoted_at_load_and_journalled(tmp_path,
                                                                                                   registry):
    """EVIDENCE-AT-LOAD: a random control in control_mode broker (exempt from qualification, so nothing else stops it)
    with no evidence reference is demoted; one citing a resolving history pass, a qualified strategy, a replay_only
    control and a retired row outside any cohort are not."""
    rows = [_control("c0"), _control("c1", evidence=GOOD),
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
    cfg = exploration.config_for(_acct("m", "n", cohort=_cohort("m")), spec_path=_write(tmp_path / "arms.yaml", rows),
                                 spec_arms_path=tmp_path / "none.yaml", state_dir=tmp_path / "state")
    assert cfg is not None and set(cfg.demoted) == {"m"}


def test_an_evidence_reference_names_a_pass_its_registry_trial_and_the_first_document_it_cites():
    """Quant C1 (2026-12-15) and EVIDENCE-REF-BY-HASH: `(history|confirm) pass: registry trial #N, config_hash <12
    hex>, <what> (docs/research/<doc>.md ...)`; text after the first document (a learning-class caveat citing another doc) is allowed, the first doc is the record."""
    gd = ("history pass: registry trial #3440, config_hash ba781a2bfb66, GD-1 A1 PASS 2026-11-20 on 2003-09 "
          "(docs/research/prereg-2026-11-20-gold-daily.md Result); learning class only, never qualification "
          "(prereg-amendment-2026-11-20-gd1-asia-learning.md §1: 5/7 years fail intraday DQ; not distinguishable "
          "from drift since 2010)")
    assert arms_mod.evidence_reference(gd) == ("history", 3440, "ba781a2bfb66",
                                               "docs/research/prereg-2026-11-20-gold-daily.md")
    assert arms_mod.evidence_reference(f"confirm pass: registry trial #12, config_hash {A12}, x (docs/research/a.md)"
                                       ) == ("confirm", 12, A12, "docs/research/a.md")
    h = f"config_hash {A12}"
    for bad in ("ruling 2026-12-14 docs/research/x.md", f"history pass: trial 3440, {h}, x (docs/research/x.md)",
                f"history pass: registry trial #3440, {h}, x (x.md)",
                f"registry trial #1, {h}, x (docs/research/x.md)", "",
                "history pass: registry trial #3440, x (docs/research/x.md)",                      # no hash
                f"history pass: registry trial #3440, x, {h} (docs/research/x.md)",                # not where it belongs
                "history pass: registry trial #3440, config_hash aaaa, x (docs/research/x.md)",    # not the whole hash
                f"history pass: registry trial #3440, {h}a, x (docs/research/x.md)",
                f"history pass: registry trial #3440, config_hash {'A' * 12}, x (docs/research/x.md)"):
        assert arms_mod.evidence_reference(bad) is None, bad


@pytest.mark.parametrize("evidence", [
    "ruling 2026-12-14 docs/research/prereg-2026-11-20-gold-daily.md",           # quant C2: a ruling is not a pass
    f"history pass: registry trial #6, config_hash {'c' * 12}, test PASS ({PASS_DOC})",         # no such trial
    f"history pass: registry trial #8, config_hash {B12}, test PASS ({PASS_DOC})",    # a withdrawn pre-registration
    f"history pass: registry trial #7, config_hash {B12}, test PASS ({PASS_DOC})",    # the number of another config
    f"history pass: registry trial #7, test PASS ({PASS_DOC})",                       # no config_hash: fail closed
    f"history pass: registry trial #7, config_hash {A12}, test PASS (docs/research/no-such-doc.md)",   # no document
])
def test_an_evidence_reference_that_does_not_resolve_is_demoted_at_load_never_raised(tmp_path, registry, evidence):
    """Quant C1-C2: a hand edit on a host that cites a dated ruling, an unknown or withdrawn trial or a missing document
    demotes the row (entries refused, exits run); the engine still starts."""
    cfg = exploration.config_for(_acct("c"), spec_path=_write(tmp_path / "arms.yaml", [_control("c", evidence=evidence)]),
                                 spec_arms_path=tmp_path / "none.yaml", state_dir=tmp_path / "state")
    assert cfg is not None and set(cfg.demoted) == {"c"}
    assert cfg.demoted["c"].startswith(exploration.EVIDENCE_RULE) and "EVIDENCE-AT-LOAD" in cfg.demoted["c"]


def _trial(number: int, h: str, ts: str, **extra: Any) -> dict[str, Any]:
    return {"trial": number, "ts": ts, "config_hash": h, "family": "f", "status": "evaluated",
            "results": PASSED, **extra}


def _cite(number: int, h: str, kind: str = "history") -> str:
    return f"{kind} pass: registry trial #{number}, config_hash {h}, test PASS ({PASS_DOC} Result)"


def _refusal(reg: Path, number: int, h: str, kind: str = "history") -> str | None:
    return arms_mod.evidence_reference_refusal(_cite(number, h, kind), registry=reg)


@pytest.mark.parametrize("kind, row, said", [
    ("history", {"family": arms_mod.LEARNING_FAMILY}, "family learning_class, status evaluated, verdict PASS"),
    ("history", {"status": "learning"}, "family f, status learning, verdict PASS"),
    ("history", {"status": "booked"}, "family f, status booked, verdict PASS"),
    ("history", {"status": "discovery"}, "family f, status discovery, verdict PASS"),
    ("history", {"status": None}, "family f, status None, verdict PASS"),
    ("history", {"results": {"verdict": "FAIL"}}, "family f, status evaluated, verdict FAIL"),
    ("history", {"results": {"verdict": "FAIL", "passed": True, "gates": {"passed": True}}}, "verdict FAIL"),
    ("history", {"results": {"verdict": "MEMBER-ONLY", "passed": True}}, "verdict MEMBER-ONLY"),
    ("history", {"results": {"verdict": None, "passed": True}}, "verdict None"),
    ("history", {"results": {"sharpe": 2.0}}, "verdict absent"),
    ("history", {"results": {"passed": False, "gates": {"passed": False}}}, "verdict absent"),
    ("history", {"results": {"passed": "true", "gates": {"passed": 1}}}, "verdict absent"),
    ("history", {"results": None}, "verdict absent"),
    ("history", {"status": "screened"}, "family f, status screened, verdict PASS"),
    ("confirm", {"status": "screened"}, "family f, status screened, verdict PASS"),
])
def test_a_cited_trial_that_records_no_pass_is_refused(tmp_path, kind, row, said):
    """Quant review of baa19171: a learning, booked, discovery or failed trial resolved as a "history pass". The cited
    row itself records the pass: its verdict alone when it has one, else `passed` or the gates' `passed`."""
    why = _refusal(_registry(tmp_path / "r.jsonl", _trial(12, A12, "2026-11-20T00:00:00", **row)), 12, A12, kind)
    assert why is not None and why.startswith(f"evidence trial #12, config_hash {A12}, is no recorded pass (")
    assert said in why


@pytest.mark.parametrize("results", [[], "PASS", 1, True, {"verdict": ["PASS"]}, {"verdict": {"v": "PASS"}},
                                     {"verdict": True}, {"gates": "passed"}, {"gates": [True]}, {"passed": ["x"]}])
def test_a_cited_trial_whose_results_are_malformed_is_refused_and_never_raises(tmp_path, results):
    reg = _registry(tmp_path / "r.jsonl", _trial(12, A12, "2026-11-20T00:00:00", results=results))
    assert "is no recorded pass" in str(_refusal(reg, 12, A12))


@pytest.mark.parametrize("kind, row", [
    ("history", {"results": {"verdict": " Pass "}}),
    ("history", {"results": {"verdict": "PASS", "passed": False}}),                  # the verdict decides alone
    ("history", {"results": {"passed": True}}),
    ("history", {"results": {"gates": {"passed": True}}}),
    ("confirm", {}),
])
def test_a_cited_trial_that_records_its_pass_resolves(tmp_path, kind, row):
    reg = _registry(tmp_path / "r.jsonl", _trial(12, A12, "2026-11-20T00:00:00", **row))
    assert _refusal(reg, 12, A12, kind) is None


def test_every_row_the_reference_resolves_to_must_record_the_pass(tmp_path):
    """Two rows with the cited number and hash, or one trial a merge wrote twice: one that failed refuses both."""
    a, b = _trial(12, A12, "2026-11-20T00:00:00"), _trial(12, A12, "2026-11-21T00:00:00", results={"verdict": "FAIL"})
    assert "is no recorded pass" in str(_refusal(_registry(tmp_path / "r.jsonl", a, b), 12, A12))
    twice = _registry(tmp_path / "s.jsonl", a, {**a, "trial": 13, "results": {"verdict": "FAIL"}})
    assert _refusal(twice, 12, A12) is None and "is no recorded pass" in str(_refusal(twice, 9, A12))


def test_two_standing_trials_on_one_number_only_the_one_whose_hash_is_cited_resolves(tmp_path):
    """EVIDENCE-REF-BY-HASH, "collision test (two standing #N rows, only the hash match resolves)": trial numbers are
    not unique, so another trial that took the number is never read as the pass."""
    reg = _registry(tmp_path / "r.jsonl", _trial(12, A12, "2026-11-20T00:00:00"), _trial(12, B12, "2026-11-20T00:01:00"))
    assert _refusal(reg, 12, A12) is None and _refusal(reg, 12, B12) is None
    assert "no trial of the registry" in str(_refusal(reg, 12, "c" * 12))
    only_other = _registry(tmp_path / "s.jsonl", _trial(12, B12, "2026-11-20T00:01:00"))
    assert "no trial of the registry" in str(_refusal(only_other, 12, A12))


def test_a_renumbered_trial_still_resolves_by_its_hash(tmp_path):
    """"hash match if numbers drift": a registry merge renumbers rows and keeps (ts, config_hash). The number it had
    now belongs to another trial, or to none."""
    moved = _trial(3451, A12, "2026-11-20T00:00:00")
    taken = _registry(tmp_path / "r.jsonl", _trial(3440, B12, "2026-11-19T00:00:00"), moved)
    assert _refusal(taken, 3440, A12) is None
    assert _refusal(_registry(tmp_path / "s.jsonl", moved), 3440, A12) is None


def test_a_drifted_number_whose_hash_is_on_several_trials_is_refused_as_ambiguous(tmp_path):
    """Registry identity is (ts, config_hash): one config run twice is two trials under one hash. With the number on
    either row it is that one; with neither, which run passed cannot be told (fail closed), even when only one stands.
    One row written twice by a merge (one ts) is one trial."""
    a, b = _trial(20, A12, "2026-11-20T00:00:00"), _trial(21, A12, "2026-11-21T00:00:00")
    reg = _registry(tmp_path / "r.jsonl", a, b)
    assert _refusal(reg, 20, A12) is None and _refusal(reg, 21, A12) is None
    assert "ambiguous" in str(_refusal(reg, 19, A12))
    withdrawn = {"trial": 22, "ts": "2026-11-22T00:00:00", "config_hash": A12, "status": "withdrawn",
                 "withdraws": {"ts": a["ts"], "config_hash": A12}}
    one_stands = _registry(tmp_path / "s.jsonl", a, b, withdrawn)
    assert "withdrawn" in str(_refusal(one_stands, 20, A12)) and _refusal(one_stands, 21, A12) is None
    assert "ambiguous" in str(_refusal(one_stands, 19, A12))
    assert _refusal(_registry(tmp_path / "t.jsonl", a, {**a, "trial": 23}), 19, A12) is None


@pytest.mark.parametrize("run", ["before", "linked", "unlinked", "never"])
def test_a_withdrawal_written_by_the_registry_itself_leaves_its_trial_withdrawn(tmp_path, run):
    """Trading-safety gap 2 (2026-12-15): `TrialRegistry.withdraw` names the pre-registration, never the trial row
    that ran it, so the trial stood. A trial of a withdrawn pre-registration (linked to it, or naming none and of its
    config, whichever came first) is withdrawn; a trial of another config on the same number is not."""
    from goldbot.research.registry import TrialRegistry
    reg = TrialRegistry(tmp_path / "r.jsonl")
    config: dict[str, Any] = {"x": 1}
    kw: dict[str, Any] = {"agent_id": "t", "family": "f", "feature_version": "v", "rationale": "r"}
    if run == "before":
        ran = reg.record(config=config, results=PASSED, **kw)
        assert _refusal(reg.path, ran["trial"], ran["config_hash"]) is None
    pre = reg.preregister(config=config, reading_rule="rule", **kw)
    gone = reg.withdraw(pre, "never run")
    if run in ("linked", "unlinked"):
        ran = reg.record(config=config, results=PASSED, preregistration=pre if run == "linked" else None, **kw)
    if run == "never":
        ran = pre
    assert gone["config_hash"] == ran["config_hash"]
    why = _refusal(reg.path, ran["trial"], ran["config_hash"])
    assert why is not None and ("no trial of the registry" if run == "never" else "withdrawn") in why
    other = reg.record(config={"x": 2}, results=PASSED, **kw)
    assert _refusal(reg.path, other["trial"], other["config_hash"]) is None


def test_a_trial_of_a_config_registered_again_after_a_withdrawal_stands(tmp_path):
    """The withdrawal names one pre-registration; a trial linked to a later one of the same config is another run."""
    from goldbot.research.registry import TrialRegistry
    reg = TrialRegistry(tmp_path / "r.jsonl")
    kw: dict[str, Any] = {"agent_id": "t", "family": "f", "config": {"x": 1}, "feature_version": "v", "rationale": "r"}
    reg.withdraw(reg.preregister(reading_rule="rule", **kw), "wrong rule")
    again = reg.preregister(reading_rule="right rule", **kw)
    ran = reg.record(results=PASSED, preregistration=again, **kw)
    assert _refusal(reg.path, ran["trial"], ran["config_hash"]) is None


def test_a_registry_row_with_a_malformed_identity_is_skipped_and_never_raises(tmp_path):
    reg = _registry(tmp_path / "r.jsonl", _trial(7, A12, "2026-11-20T00:00:00"),
                    {"trial": 8, "ts": ["x"], "config_hash": {"y": 1}, "status": "evaluated"})
    assert _refusal(reg, 7, A12) is None and "no trial of the registry" in str(_refusal(reg, 8, B12))


def _withdrawn_line() -> str:
    """The withdrawal of trial #12 (A12), as its registry line."""
    return json.dumps({"trial": 13, "ts": "2026-11-21T00:00:00", "config_hash": A12, "status": "withdrawn",
                       "withdraws": {"ts": "2026-11-20T00:00:00", "config_hash": A12}})


@pytest.mark.parametrize("damage", [lambda x: x[:-20], lambda x: x.replace("{", "", 1), lambda x: "\x00" * 40,
                                    lambda x: x[:-9] + x, lambda x: json.dumps(x)])
def test_a_registry_with_a_line_that_cannot_be_read_resolves_no_evidence_reference(tmp_path, damage):
    """Trading-safety 2026-12-24: a damaged line was skipped, so a damaged withdrawal left its trial standing. What the
    line said is unknown: no reference resolves, whichever trial it cites (fail closed), and nothing raises."""
    ok, other = (_trial(12, A12, "2026-11-20T00:00:00"), _trial(14, B12, "2026-11-22T00:00:00"))
    reg = tmp_path / "r.jsonl"
    reg.write_text("\n".join([json.dumps(ok), damage(_withdrawn_line()), json.dumps(other)]) + "\n")
    for number, h in ((12, A12), (14, B12)):
        assert "line 2 of the registry cannot be read" in str(_refusal(reg, number, h))
    reg.write_text("\n".join([json.dumps(ok), "", "  ", json.dumps(other)]) + "\n\n")          # blank lines are none
    assert _refusal(reg, 12, A12) is None


@pytest.mark.parametrize("withdraws", [None, [], {"ts": ["x"], "config_hash": []}, {"config_hash": A12}])
def test_a_withdrawal_that_does_not_say_what_it_withdraws_resolves_no_evidence_reference(tmp_path, withdraws):
    """Quant review 2026-12-24: some trial is withdrawn and which one is unknown, as with an unreadable line."""
    row = {"trial": 13, "ts": "2026-11-21T00:00:00", "config_hash": A12, "status": "withdrawn"}
    reg = _registry(tmp_path / "r.jsonl", _trial(12, A12, "2026-11-20T00:00:00"),
                    row if withdraws is None else {**row, "withdraws": withdraws},
                    _trial(14, B12, "2026-11-22T00:00:00"))
    for number, h in ((12, A12), (14, B12)):
        assert "line 2 of the registry cannot be read" in str(_refusal(reg, number, h))


def test_a_registry_row_being_appended_is_read_again_until_it_is_whole(tmp_path, monkeypatch):
    """A row longer than the writer's buffer reaches the file in pieces, so a reader can meet a last line with no
    newline yet: it is read again, and the withdrawal it turns out to be counts."""
    reg = _registry(tmp_path / "r.jsonl", _trial(12, A12, "2026-11-20T00:00:00"), _trial(14, B12, "2026-11-22T00:00:00"))
    whole, line = reg.read_text(), _withdrawn_line()
    reg.write_text(whole + line[:50])
    waits: list[float] = []

    def finish(s: float) -> None:
        waits.append(s)
        reg.write_text(whole + line + "\n")
    monkeypatch.setattr(arms_mod, "_sleep", finish)
    assert _refusal(reg, 14, B12) is None and len(waits) == 1
    assert "withdrawn" in str(_refusal(reg, 12, A12))


def test_a_last_registry_line_that_stays_torn_is_refused(tmp_path, monkeypatch):
    """A writer that died part way leaves the tail for good: refused after the re-reads, and read once per version."""
    reg = _registry(tmp_path / "r.jsonl", _trial(12, A12, "2026-11-20T00:00:00"))
    reg.write_text(reg.read_text() + _withdrawn_line()[:50])
    waits: list[float] = []
    monkeypatch.setattr(arms_mod, "_sleep", waits.append)
    assert "line 2 of the registry cannot be read" in str(_refusal(reg, 12, A12))
    n = len(waits)
    assert 0 < n <= 5 and sum(waits) <= 0.5
    assert "cannot be read" in str(_refusal(reg, 12, A12)) and len(waits) == n


def test_an_evidence_reference_is_demoted_when_the_registry_cannot_be_read(tmp_path, monkeypatch):
    """Fail closed, as the learning K-row check: no registry, no resolved pass."""
    monkeypatch.setattr(arms_mod, "REGISTRY_PATH", tmp_path / "missing.jsonl")
    cfg = exploration.config_for(_acct("c"), spec_path=_write(tmp_path / "arms.yaml", [_control("c", evidence=GOOD)]),
                                 spec_arms_path=tmp_path / "none.yaml", state_dir=tmp_path / "state")
    assert cfg is not None and "cannot be read" in cfg.demoted["c"]


# ------------------------------------------------------------------------- code-review M1: demoted cohort members
def _cohort(*ids: str) -> acc_mod.LearningCohort:
    return acc_mod.LearningCohort(prereg="docs/research/prereg-amendment-2026-11-24-demo-learning-cohort.md",
                                  arms=ids, since="2026-12-01", until="2026-12-31", arm_loss_cap_gbp=15.0,
                                  week_loss_cap_gbp=50.0, max_per_day=10, max_per_hour=2)


def test_two_retired_cohort_twins_with_evidence_are_both_demoted_and_the_block_still_loads(tmp_path, registry):
    """Code-review M1 (2026-12-15): both rows of an unlinked twin in the account's cohort are senders (the cohort lifts
    their retirement); both are demoted, and the block's own twin check no longer counts a demoted member as a sender,
    so config_for returns (the engine and its exits start) instead of raising FAMILY-UNLINKED-TWIN."""
    m = _control("m", role="strategy", retired_day="2026-11-01", retired_rule="r", evidence=GOOD)
    cfg = exploration.config_for(_acct("m", "n", cohort=_cohort("m", "n")),
                                 spec_path=_write(tmp_path / "arms.yaml", [m, _twin_of(m, "n")]),
                                 spec_arms_path=tmp_path / "none.yaml", state_dir=tmp_path / "state")
    assert cfg is not None and set(cfg.demoted) == {"m", "n"}
    assert all(exit_policy.TWIN_RULE in w for w in cfg.demoted.values())
    assert {a.arm_id for a in cfg.arms} == {"m", "n"}                                # kept configured: exits run


def test_a_cohort_member_demoted_for_no_evidence_leaves_its_evidenced_twin_sending_and_the_block_loads(
        tmp_path, registry):
    """Code-review M1 case 2: the member without evidence is demoted first, so it can no longer send and is no twin of
    the evidenced sender, which keeps sending (one sender of the rule body is what FAMILY-UNLINKED-TWIN asks)."""
    m = _control("m", role="strategy", retired_day="2026-11-01", retired_rule="r")
    n = _control("n", evidence=GOOD).model_copy(update={"params": dict(m.params), "rule": m.rule})
    cfg = exploration.config_for(_acct("m", "n", cohort=_cohort("m")),
                                 spec_path=_write(tmp_path / "arms.yaml", [m, n]),
                                 spec_arms_path=tmp_path / "none.yaml", state_dir=tmp_path / "state")
    assert cfg is not None and set(cfg.demoted) == {"m"}
    assert cfg.demoted["m"].startswith(exploration.EVIDENCE_RULE)
    assert "n" not in exploration.entry_refused(cfg)


def test_two_cohort_member_twins_without_evidence_are_both_demoted_and_the_block_loads(tmp_path, registry):
    """Trading-safety probe test_two_cohort_member_twins (2026-12-15): both members lack evidence, both are demoted
    under EVIDENCE-ONLY-ORDERS, and the block's twin check counts neither (it used to raise FAMILY-UNLINKED-TWIN)."""
    m = _control("m", role="strategy", retired_day="2026-11-01", retired_rule="r")
    cfg = exploration.config_for(_acct("m", "n", cohort=_cohort("m", "n")),
                                 spec_path=_write(tmp_path / "arms.yaml", [m, _twin_of(m, "n")]),
                                 spec_arms_path=tmp_path / "none.yaml", state_dir=tmp_path / "state")
    assert cfg is not None and set(cfg.demoted) == {"m", "n"}
    assert all(w.startswith(exploration.EVIDENCE_RULE) for w in cfg.demoted.values())


def test_a_member_without_evidence_and_its_twin_citing_only_a_ruling_are_both_demoted_and_the_block_loads(
        tmp_path, registry):
    """Trading-safety probe test_probe2 (2026-12-15): a cohort member with no evidence and a sending twin whose
    evidence is a dated ruling (no pass, quant C2): both demoted for evidence, the load returns."""
    p = {"stop_usd": 5.0, "target_r": 2.0, "hold_bars": 4, "fixture_id": "m"}
    m = SpecArm.model_validate({"id": "m", "rule": LONG, "timeframe": "15m", "role": "control", "params": p,
                                "retired_day": "2026-11-01", "retired_rule": "r"})
    n = SpecArm.model_validate({"id": "n", "rule": LONG, "timeframe": "15m", "role": "control", "params": p,
                                "evidence": "ruling 2026-12-14 docs/x.md"})
    cfg = exploration.config_for(_acct("m", "n", cohort=_cohort("m")), spec_path=_write(tmp_path / "a.yaml", [m, n]),
                                 spec_arms_path=tmp_path / "none.yaml", state_dir=tmp_path / "state")
    assert cfg is not None and set(cfg.demoted) == {"m", "n"}
    assert all(w.startswith(exploration.EVIDENCE_RULE) for w in cfg.demoted.values())


def test_the_block_built_by_hand_still_refuses_a_cohort_twin_that_was_not_demoted():
    """CI stays strict: the subtraction is of demoted members only."""
    base = _arm("a")
    member = Arm(spec=_twin_of(base.spec, "b").model_copy(update={"entry_refused": "unqualified: test"}),
                 style="intraday")
    pots = {"intraday": Pot(gbp=48, max_open=5)}
    with pytest.raises(ValueError, match="unlinked twin"):
        ExplorationConfig(enabled=True, pots=pots, arms=(base, member), cohort=_cohort("b"))
    demoted = {"b": "demoted: test"}
    assert ExplorationConfig(enabled=True, pots=pots, arms=(base, member), cohort=_cohort("b"), demoted=demoted).arms


# ---------------------------------------------------------------------------------------------- the real config
def _spec_rows() -> list[SpecArm]:
    rows = list(load_arms(SPEC))
    if SPEC_ARMS.exists():
        rows += exploration._load_spec_arm_rows(SPEC_ARMS, live_class=False)[0]
    return rows


def _cited_trials() -> frozenset[arms_mod.RegistryTrial]:
    """Every trial an ARM-SPEC row cites, standing."""
    refs = [r for a in _spec_rows() if (r := arms_mod.evidence_reference(a.evidence)) is not None]
    return frozenset(arms_mod.RegistryTrial(number=n, ts="t", config_hash=h, standing=True, family="f",
                                             status="evaluated", passed=True, verdict="PASS") for _, n, h, _ in refs)


def _any_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """As on the hosts: every learning K row and every cited trial resolves in the registry (absent here)."""
    monkeypatch.setattr(arms_mod, "_registry_hashes", lambda *a, **k: _AnyKey())
    monkeypatch.setattr(arms_mod, "_registry_trials", lambda *a, **k: _cited_trials())


def test_every_real_broker_row_that_can_send_carries_an_evidence_reference(monkeypatch):
    """EVIDENCE-ONLY-ORDERS on config/exploration_arms.yaml: every control_mode broker row that is not retired (a
    retired row sends only as a cohort member, judged below) and that the loader does not refuse (as on the hosts:
    every learning K row resolves) has a qualification record or an `evidence` reference. No random control sends
    without one (controls are exempt from qualification). Ruling 2026-12-16: only the three exempt data arms may send
    without a pass, and only judged on their account load (with none they are refused). Which of them send follows
    their control_mode in the file (quant M1: they start replay_only, so none does)."""
    _any_registry(monkeypatch)
    _in_window(monkeypatch)
    senders = [a for a in _spec_rows() if a.control_mode == "broker" and not a.retired and not a.entry_refused]
    bare = sorted(a.id for a in senders if exploration.evidence_refusal(a))
    exempt = {a.id for a in _spec_rows() if a.id in arms_mod.EVIDENCE_EXEMPT_DATA_ARMS and a.control_mode == "broker"}
    assert bare == sorted(exempt), f"broker rows with no evidence reference: {bare}"
    assert {a.id for a in senders} == exempt


# a verdict line of a pass; a negation anywhere before the PASS ("did not PASS", "no family PASS", "NON-PASS") is none
DOC_PASS = re.compile(r"^.*Verdict by the rule: (?:(?!(?i:\b(?:not|no|non|cannot|never)\b|n['\u2019]t\b)).)*\bPASS\b", re.M)


@pytest.mark.parametrize("line, is_pass", [
    ("**Verdict by the rule: family PASS on A1.** B1/B2 fail", True), ("Verdict by the rule: PASS", True),
    ("Verdict by the rule: PASS on A1, not on B1", True),
    ("Verdict by the rule: A1 did not PASS", False), ("Verdict by the rule: did NOT PASS", False),
    ("Verdict by the rule: no family PASS", False), ("Verdict by the rule: NON-PASS", False),
    ("Verdict by the rule: not a PASS", False), ("Verdict by the rule: didn't PASS", False),
    ("Verdict by the rule: FAIL\nPASS", False),
])
def test_a_verdict_line_that_negates_the_pass_is_not_read_as_one(line, is_pass):
    """Quant F3: the pattern `Verdict by the rule: .*PASS` also matched "did not PASS"."""
    assert bool(DOC_PASS.search(line)) is is_pass


def test_every_evidence_reference_resolves_to_a_pass_in_its_document():
    """Quant C1 (2026-12-15), CI side (strict, unlike the load, which demotes): every row's non-empty `evidence` is a
    well-formed pass reference, and the document it cites records that trial (`registry trial #N`), its `config_hash`
    (or the registry's own row carries it, where a registry is present) and a PASS verdict by its rule (a line
    `Verdict by the rule: ... PASS`). The data-arm strings of ruling 2026-12-16 are no pass
    reference and are held to their own pattern below."""
    cited = [a for a in _spec_rows() if a.evidence and not arms_mod.DATA_ARM_REF.match(a.evidence)]
    assert cited
    for a in cited:
        ref = arms_mod.evidence_reference(a.evidence)
        assert ref is not None, (a.id, a.evidence)
        _, trial, h, doc = ref
        text = (REPO / doc).read_text()
        assert f"registry trial #{trial}" in text, (a.id, doc, trial)
        in_registry = {t.config_hash for t in arms_mod._registry_trials(arms_mod.REGISTRY_PATH) or ()
                       if t.number == trial}
        assert re.search(rf"\bconfig_hash `?{h}\b", text) or h in in_registry, (a.id, doc, h)
        assert DOC_PASS.search(text), (a.id, doc)


def test_the_gd1_rows_cite_their_trial_by_number_and_hash():
    """EVIDENCE-REF-BY-HASH: "GD1D/GD1P cite config_hash ba781a2bfb66" (trial #3440 is on three registry rows). They are
    retired; the reference stays true, and `evidence` is in no hash, so the rows are otherwise unchanged."""
    by = {a.id: a for a in _spec_rows()}
    for arm_id in ("GD1D", "GD1P"):
        ref = arms_mod.evidence_reference(by[arm_id].evidence)
        assert ref is not None and ref[1:3] == (3440, "ba781a2bfb66") and by[arm_id].retired
        assert by[arm_id].config_hash == arm_hash(by[arm_id])


def test_a_data_arm_string_is_never_a_pass_reference_and_only_the_exempt_rows_carry_one():
    """Ruling 2026-12-16 section 2.2: the data-arm string "is designed so that `EVIDENCE_REF` never matches it"; it
    names the row's own k_id; only the three exempt rows carry it (the BXLC* twins carry none)."""
    data = {a.id: a for a in _spec_rows() if arms_mod.DATA_ARM_REF.match(a.evidence)}
    assert set(data) == set(arms_mod.EVIDENCE_EXEMPT_DATA_ARMS)
    for arm_id, a in data.items():
        assert arms_mod.EVIDENCE_REF.match(a.evidence) is None and arms_mod.evidence_reference(a.evidence) is None
        assert "not a pass reference" in (arms_mod.evidence_reference_refusal(a.evidence) or "")
        m = arms_mod.DATA_ARM_REF.match(a.evidence)
        assert m is not None and m.group(1) == a.learning["k_id"] == arms_mod.EVIDENCE_EXEMPT_DATA_ARMS[arm_id]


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
    _any_registry(monkeypatch)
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
    probe = exploration.config_for(acc_mod.load_accounts(logins=False)["icm-probe"])
    # focus 2026-12-19: GD1P (spec-retired 2026-12-15) left the file once flat; box-learn-v1's six rows load
    assert probe is not None and "GD1P" not in {a.arm_id for a in probe.arms}
    assert {a.arm_id for a in probe.arms} == {"BXL15", "BXLC15", "BXL1H", "BXLC1H", "BXL4H", "BXLC4H"}


class _AnyKey(set[Any]):
    """A registry that resolves every k_id."""

    def __contains__(self, item: object) -> bool:
        return True


def test_an_evidence_reference_whose_document_leaves_docs_research_is_not_a_pass_reference() -> None:
    """Security LOW 2026-12-15: `docs/research/../../README.md` resolves inside the repo, so the document check alone
    would accept any .md file; the reference must name a document under docs/research."""
    ref = f"history pass: registry trial #3440, config_hash {A12}, A1"
    good = f"{ref} (docs/research/prereg-2026-11-20-gold-daily.md Result)"
    assert arms_mod.evidence_reference(good) == ("history", 3440, A12,
                                                 "docs/research/prereg-2026-11-20-gold-daily.md")
    for bad in (f"{ref} (docs/research/../../README.md Result)", f"{ref} (docs/research/x/../../../HANDOFF.md)"):
        assert arms_mod.evidence_reference(bad) is None
        assert "not a pass reference" in (arms_mod.evidence_reference_refusal(bad) or "")


# ---------------------------------------------------------------------------------------------- data arms (ruling 2026-12-16)
def _in_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """A day inside the BXL rows' learning since..until (2026-12-19..2027-02-02)."""
    monkeypatch.setattr(arms_mod, "_now", lambda: pd.Timestamp("2026-12-21 12:00", tz="UTC"))


def _bxl_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, family: str = arms_mod.LEARNING_FAMILY) -> Path:
    """The host registry once the evaluator has booked the arms' learning K rows (ruling section 4)."""
    reg = tmp_path / "research_registry.jsonl"
    reg.write_text("".join(json.dumps({"trial": 4000 + i, "config_hash": k, "family": family, "status": "learning"})
                           + "\n" for i, k in enumerate(arms_mod.EVIDENCE_EXEMPT_DATA_ARMS.values())))
    monkeypatch.setattr(arms_mod, "REGISTRY_PATH", reg)
    _in_window(monkeypatch)
    return reg


def _bxl_probe() -> acc_mod.Account:
    return acc_mod.load_accounts(logins=False)["icm-probe"]


def _bxl_cfg(acc: acc_mod.Account, spec: Path | None = None) -> exploration.ExplorationConfig:
    """`acc`'s block on `spec`, default the real ARM-SPEC with the data arms sending (`_bxl_rows`)."""
    if spec is None:
        with tempfile.TemporaryDirectory() as d:
            return _bxl_cfg(acc, _bxl_spec(Path(d), _bxl_rows()))
    cfg = exploration.config_for(acc, spec_path=spec, spec_arms_path=REPO / "nonexistent.yaml")
    assert cfg is not None
    return cfg


def _bxl_rows(**edits: dict[str, Any]) -> list[dict[str, Any]]:
    """The real ARM-SPEC rows with the three data arms switched to `control_mode: broker` (the exemption is about their
    orders; they ship replay_only, quant M1 2026-12-17), each id in `edits` updated (the config_hash re-derived only by
    `_bxl_spec`)."""
    rows = [{**r, "control_mode": "broker"} if r["id"] in arms_mod.EVIDENCE_EXEMPT_DATA_ARMS else r
            for r in yaml.safe_load(SPEC.read_text())["arms"]]
    return [{**r, **edits[r["id"]]} if r["id"] in edits else r for r in rows]


def _bxl_spec(tmp_path: Path, rows: list[dict[str, Any]], *, rehash: bool = True) -> Path:
    if rehash:
        rows = [{**r, "config_hash": arm_hash(SpecArm(**{k: v for k, v in r.items() if k != "config_hash"}))}
                for r in rows]
    path = tmp_path / "exploration_arms.yaml"
    path.write_text(yaml.safe_dump({"arms": rows}, sort_keys=False))
    return path


def test_the_three_data_arms_load_sending_on_icm_probe_once_their_k_rows_are_booked(monkeypatch, tmp_path):
    """Ruling 2026-12-16 section 2.3: every condition holds on icm-probe, so the BXL rows, once switched to broker,
    are not demoted and may enter; their replay-only twins send nothing either way."""
    _bxl_registry(monkeypatch, tmp_path)
    cfg = _bxl_cfg(_bxl_probe())
    by = {a.arm_id: a for a in cfg.arms}
    assert not set(cfg.demoted) & {"BXL15", "BXL1H", "BXL4H", "BXLC15", "BXLC1H", "BXLC4H"}, cfg.demoted
    for arm_id in arms_mod.EVIDENCE_EXEMPT_DATA_ARMS:
        assert by[arm_id].spec.entry_refused == "" and by[arm_id].spec.control_mode == "broker"


def test_the_data_arms_enter_nothing_until_their_k_rows_are_booked(monkeypatch, tmp_path):
    _in_window(monkeypatch)
    monkeypatch.setattr(arms_mod, "REGISTRY_PATH", tmp_path / "absent.jsonl")         # unreadable: fail closed
    by = {a.arm_id: a for a in _bxl_cfg(_bxl_probe()).arms}
    assert all("does not resolve" in by[i].spec.entry_refused for i in arms_mod.EVIDENCE_EXEMPT_DATA_ARMS)


def test_a_k_row_that_is_not_a_learning_class_row_does_not_exempt(monkeypatch, tmp_path):
    """Section 2.3: the k_id "resolves to a `learning_class` K row in the registry"."""
    _bxl_registry(monkeypatch, tmp_path, family="box_level_break")
    assert set(arms_mod.EVIDENCE_EXEMPT_DATA_ARMS) <= set(_bxl_cfg(_bxl_probe()).demoted)


def test_a_twin_switched_to_broker_mode_demotes_the_twin_and_its_arm(monkeypatch, tmp_path):
    """Section 2.4: "If one were switched to `control_mode: broker`, it would be a random control sending orders ...
    It must therefore demote." Its arm loses its replay-only twin and demotes too."""
    _bxl_registry(monkeypatch, tmp_path)
    spec = _bxl_spec(tmp_path, _bxl_rows(BXLC1H={"control_mode": "broker"}))
    cfg = _bxl_cfg(_bxl_probe(), spec)
    assert {"BXLC1H", "BXL1H"} <= set(cfg.demoted) and "replay_only" in cfg.demoted["BXL1H"]
    assert "BXL15" not in cfg.demoted and "BXL4H" not in cfg.demoted


@pytest.mark.parametrize("change", [{"probe_only": False}, {"mode": "live"}], ids=["not_probe", "not_demo"])
def test_a_data_arm_on_an_account_that_is_not_a_demo_probe_is_demoted(monkeypatch, tmp_path, change):
    """Sections 2.3 and 2.5: "the account is `mode: demo` and `probe_only`, and the load is not `live_class`"; on any
    non-demo or non-probe account the row demotes (never real money)."""
    _bxl_registry(monkeypatch, tmp_path)
    acc = _bxl_probe().model_copy(update=change)
    for arm_id in arms_mod.EVIDENCE_EXEMPT_DATA_ARMS:
        why = arms_mod.data_arm_refusal(
            SpecArm(**{k: v for k, v in _bxl_rows()[[r["id"] for r in _bxl_rows()].index(arm_id)].items()}),
            account_id="icm-probe", demo=acc.mode == "demo", probe_only=acc.probe_only, live_class=acc.mode != "demo",
            max_loss=acc.exploration.arms[arm_id].max_loss, control=None, source="spec")
        assert why is not None and "demo probe_only account only" in why
    if acc.mode == "demo":
        cfg = _bxl_cfg(acc)
        assert set(arms_mod.EVIDENCE_EXEMPT_DATA_ARMS) <= set(cfg.demoted)


@pytest.mark.parametrize("account", ["icm-demo", "vantage-demo"])
def test_a_data_arm_on_any_demo_account_but_icm_probe_is_demoted(monkeypatch, tmp_path, account):
    """Section 2.6, "icm-probe only", pinned in code (trading-safety M2 2026-12-17): the same rows registered on another
    demo probe account are refused there, whatever its mode and flags say."""
    _bxl_registry(monkeypatch, tmp_path)
    assert arms_mod.EVIDENCE_EXEMPT_ACCOUNTS == frozenset({"icm-probe"})
    here = _bxl_probe()
    acc = acc_mod.load_accounts(logins=False)[account].model_copy(
        update={"probe_only": True, "mode": "demo", "exploration": here.exploration})
    cfg = _bxl_cfg(acc)
    assert set(arms_mod.EVIDENCE_EXEMPT_DATA_ARMS) <= set(cfg.demoted)
    assert all("icm-probe only" in cfg.demoted[a] for a in arms_mod.EVIDENCE_EXEMPT_DATA_ARMS)
    assert not set(arms_mod.EVIDENCE_EXEMPT_DATA_ARMS) & set(_bxl_cfg(here).demoted)


def test_a_data_arm_whose_k_id_is_not_the_frozen_one_is_demoted(monkeypatch, tmp_path):
    """Section 2.3: "Any change to a param changes the arm hash, then the k_id, and so voids the exemption"."""
    _bxl_registry(monkeypatch, tmp_path)
    rows = _bxl_rows()
    r = next(x for x in rows if x["id"] == "BXL15")
    moved = {**r["params"], "entry_ttl_bars": 5}
    hashed = arm_hash(SpecArm(**{**{k: v for k, v in r.items() if k != "config_hash"}, "params": moved}))
    k_id = arms_mod.learning_k_id("BXL15", hashed, r["learning"]["prereg"])
    ev = r["evidence"].replace("df05891978ed", k_id)
    twin = next(x for x in rows if x["id"] == "BXLC15")
    reg = arms_mod.REGISTRY_PATH                      # the moved row's own K row booked too: only the map refuses it
    reg.write_text(reg.read_text() + json.dumps({"trial": 4999, "config_hash": k_id,
                                                 "family": arms_mod.LEARNING_FAMILY, "status": "learning"}) + "\n")
    spec = _bxl_spec(tmp_path, _bxl_rows(BXL15={"params": moved, "learning": {**r["learning"], "k_id": k_id},
                                                "evidence": ev},
                                         BXLC15={"params": {**twin["params"], "entry_ttl_bars": 5}}))
    cfg = _bxl_cfg(_bxl_probe(), spec)
    assert "BXL15" in cfg.demoted and "not the frozen df05891978ed" in cfg.demoted["BXL15"]


def test_a_data_arm_whose_evidence_names_another_k_row_or_is_missing_is_demoted(monkeypatch, tmp_path):
    _bxl_registry(monkeypatch, tmp_path)
    r = {x["id"]: x for x in _bxl_rows()}
    spec = _bxl_spec(tmp_path, _bxl_rows(BXL15={"evidence": r["BXL15"]["evidence"].replace("df05891978ed",
                                                                                            "7173f6afb039")},
                                         BXL4H={"evidence": ""}))
    cfg = _bxl_cfg(_bxl_probe(), spec)
    assert {"BXL15", "BXL4H"} <= set(cfg.demoted) and "BXL1H" not in cfg.demoted
    assert "data-arm string" in cfg.demoted["BXL15"]


def test_a_data_arm_whose_twin_is_not_configured_on_the_account_is_demoted(monkeypatch, tmp_path):
    _bxl_registry(monkeypatch, tmp_path)
    acc = _bxl_probe()
    arms = {k: v for k, v in acc.exploration.arms.items() if k != "BXLC4H"}
    acc = acc.model_copy(update={"exploration": acc.exploration.model_copy(update={"arms": arms})})
    cfg = _bxl_cfg(acc)
    assert "BXL4H" in cfg.demoted and "replay_only control" in cfg.demoted["BXL4H"]
    assert "BXL15" not in cfg.demoted


def test_a_data_arm_without_a_per_trade_max_loss_or_loss_cap_is_refused(monkeypatch, tmp_path):
    _bxl_registry(monkeypatch, tmp_path)
    rows = {x["id"]: x for x in _bxl_rows()}
    arm, twin = SpecArm(**rows["BXL1H"]), SpecArm(**rows["BXLC1H"])
    kw: dict[str, Any] = {"account_id": "icm-probe", "demo": True, "probe_only": True, "live_class": False, "control": twin, "source": "spec"}
    assert arms_mod.data_arm_refusal(arm, max_loss=40.0, **kw) is None
    assert "max_loss" in (arms_mod.data_arm_refusal(arm, max_loss=None, **kw) or "")


@pytest.mark.parametrize("source", ["cohort", "discovered", "hot_load"])
def test_a_data_arm_that_comes_in_by_any_other_path_is_refused(monkeypatch, tmp_path, source):
    """Section 2.3: "It never comes in through the arm registry hot-load, autodisc registration or the learning cohort
    (a retired BXL row brought back by a cohort stays demoted)"."""
    _bxl_registry(monkeypatch, tmp_path)
    rows = {x["id"]: x for x in _bxl_rows()}
    why = arms_mod.data_arm_refusal(SpecArm(**rows["BXL15"]), account_id="icm-probe", demo=True, probe_only=True, live_class=False,
                                    max_loss=25.0, control=SpecArm(**rows["BXLC15"]), source=source)
    assert why is not None and f"loaded through {source}" in why


@pytest.mark.parametrize("retired", [True, False], ids=["retired", "running"])
def test_a_data_arm_a_cohort_names_stays_demoted(monkeypatch, tmp_path, retired):
    """Retired and brought back, or still running: in a cohort the cohort's caps, not the learning block's, bind it."""
    _bxl_registry(monkeypatch, tmp_path)
    edit = {"retired_day": "2026-12-20", "retired_rule": "test"} if retired else {}
    spec = _bxl_spec(tmp_path, _bxl_rows(BXL1H=edit))
    # the last icm-probe with a cohort block (tests/pre_focus.py); the live file names none since 2026-12-19
    acc = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)["icm-probe"]
    assert acc.exploration.cohort is not None
    cohort = acc.exploration.cohort.model_copy(update={"arms": ("BXL1H",), "since": "2026-12-20",
                                                       "until": "2027-01-30"})
    acc = acc.model_copy(update={"exploration": acc.exploration.model_copy(update={"cohort": cohort})})
    cfg = _bxl_cfg(acc, spec)
    assert "BXL1H" in cfg.demoted and "through cohort" in cfg.demoted["BXL1H"]


def test_a_seventh_id_with_the_same_construction_and_string_is_never_exempt(monkeypatch, tmp_path):
    """Only the frozen in-code map exempts: a new id with a BXL row's body and data-arm string demotes."""
    _bxl_registry(monkeypatch, tmp_path)
    rows = {x["id"]: x for x in _bxl_rows()}
    seventh = SpecArm(**{**rows["BXL15"], "id": "BXL30"})
    load = exploration.DataArmLoad(account_id="icm-probe", demo=True, probe_only=True, live_class=False, max_loss=25.0,
                                   control=SpecArm(**rows["BXLC15"]), source="spec")
    assert "no evidence reference" not in (exploration.evidence_refusal(seventh, load) or "x")
    assert "not a pass reference" in (exploration.evidence_refusal(seventh, load) or "")
    assert "not an exempt data arm" in (arms_mod.data_arm_refusal(seventh, account_id="icm-probe", demo=True, probe_only=True,
                                                                   live_class=False, max_loss=25.0,
                                                                   control=load.control, source="spec") or "")
    assert exploration.evidence_refusal(SpecArm(**rows["BXL15"])) is not None      # no account load: fail closed
