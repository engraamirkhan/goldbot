"""Load-time pieces of `goldbot.engine.exploration`, moved out under its line cap (`test_order_path_guard`):
the hash check (`_hash_checked`), the TWIN-LOAD-DEMOTE / EVIDENCE-AT-LOAD / CONFIG-FAULT-STOPS-ENGINE demotion
(`demote_at_load`, `evidence_refusal`, `registered`, `block_faults`), the shared rl-v1 row check (`shared_rl_problems`) and the learning rows waiting for their `since`
day (`not_started`). `exploration` re-exports every name; callers keep using `exploration.<name>`."""
from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping
from typing import TYPE_CHECKING

import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.engine import exit_policy
from goldbot.engine.arm_snapshot import INVALID_RULE
from goldbot.research.arms import (
    EVIDENCE_EXEMPT_DATA_ARMS,
    LEARNING_RULE,
    DataArmSource,
    arm_hash,
    data_arm_refusal,
    dedicated_control_of,
    evidence_reference_refusal,
)
from goldbot.research.arms import Arm as SpecArm

if TYPE_CHECKING:
    from goldbot.engine.exploration import Arm, ExplorationConfig
    from goldbot.ops.accounts import Account, ExplorationArm

log = logging.getLogger("goldbot.engine.exploration")   # the engine's logger, as before the move

# EVIDENCE-AT-LOAD: the rule a sending row without an evidence reference is demoted under (`evidence_refusal`)
EVIDENCE_RULE = "EVIDENCE-ONLY-ORDERS"
DEMOTED_ACTION = "exploration_arm_demoted"   # journalled at start for each row demoted at load (`demote_at_load`)
FAULT_RULE = "arm config fault"         # a row or registration the configuration rules refuse (`fault`)


HASH_RULE = "arm hash mismatch"         # an ARM-SPEC row edited after it was frozen: entries refused (`_hash_checked`)


def _hash_checked(rows: list[SpecArm]) -> tuple[dict[str, SpecArm], list[str]]:
    """The ARM-SPEC rows by id, each row whose `config_hash` is not its own (`research.arms.arm_hash`) stamped
    `entry_refused` (HASH_RULE) and named in the second result; logged as an error, never raised."""
    out: dict[str, SpecArm] = {}
    bad: list[str] = []
    for a in rows:
        if a.config_hash != (want := arm_hash(a)):
            log.error("exploration arm %s: config_hash %r does not match the arm (expected %r); entries refused",
                      a.id, a.config_hash, want)
            a = a.model_copy(update={"entry_refused": f"{HASH_RULE}: config_hash {a.config_hash!r} != {want!r} "
                                                      f"(an arm is frozen; amend it under a new id)"})
            bad.append(a.id)
        out[a.id] = a
    return out, bad


class DataArmLoad(FrozenRecord):
    """Where a row is being loaded, for the data-arm exemption (ruling 2026-12-16 section 2.3,
    `research.arms.data_arm_refusal`): the account's id, mode and probe flag, whether the load is live class, the row's
    registered per-trade `max_loss`, its `learning.control` row as configured on the same account (None when it is
    not), the path it came in by and the day it is judged on (None: today)."""
    account_id: str
    demo: bool
    probe_only: bool
    live_class: bool
    max_loss: float | None
    control: SpecArm | None
    source: DataArmSource
    now: pd.Timestamp | None = None


def evidence_refusal(spec: SpecArm, load: DataArmLoad | None = None) -> str | None:
    """EVIDENCE-ONLY-ORDERS (owner 2026-11-22): "No broker fill from any arm without a history or confirm pass, nor
    from any random control". Why a row that may send has no evidence of a pass, None when it has one: a
    `qualification` record (a screen and a confirm, judged by `qualification_refusal`) or the row's `evidence`, a
    history/confirm pass naming its registry trial and the document recording it, resolved against the registry and
    the repo (`research.arms.evidence_reference_refusal`, quant C1-C2 2026-12-15). A replay_only row sends nothing and
    needs none.

    Ruling 2026-12-16 (docs/research/ruling-2026-12-16-bxl-evidence.md): an EVIDENCE_EXEMPT_DATA_ARMS id is judged
    by `data_arm_refusal` alone, on the account `load` it comes in by ("Exemption in code, not by string alone");
    without a `load` it is refused (fail closed). Every other row is judged as before."""
    if spec.control_mode != "broker" or spec.qualification is not None:
        return None
    if spec.id in EVIDENCE_EXEMPT_DATA_ARMS:
        why: str | None
        if load is None:
            why = "a data arm is judged on its account load only (fail closed)"
        else:
            why = data_arm_refusal(spec, account_id=load.account_id, demo=load.demo, probe_only=load.probe_only,
                                   live_class=load.live_class, max_loss=load.max_loss, control=load.control, source=load.source, now=load.now)
        return None if why is None else f"{EVIDENCE_RULE}: {why}; demoted at load, exits run (EVIDENCE-AT-LOAD)"
    if not spec.evidence.strip():
        return (f"{EVIDENCE_RULE}: control_mode broker with no evidence reference (no qualification record, no history "
                "or confirm pass); demoted at load, exits run (EVIDENCE-AT-LOAD)")
    if bad := evidence_reference_refusal(spec.evidence):
        return f"{EVIDENCE_RULE}: {bad}; demoted at load, exits run (EVIDENCE-AT-LOAD)"
    return None


def data_arm_load(arm: Arm, arms: list[Arm], cohort: Collection[str], account: Account | None,
                  from_spec: Collection[str], now: pd.Timestamp | None = None) -> DataArmLoad | None:
    """The `DataArmLoad` of an EVIDENCE_EXEMPT_DATA_ARMS row on `account` (None for any other row or with no account):
    the source is "cohort" for any member of the account's learning cohort (whose caps would replace the learning
    block's, `exploration_learning.group`), "spec" for a row of config/exploration_arms.yaml (`from_spec`), else
    "discovered"."""
    if account is None or arm.arm_id not in EVIDENCE_EXEMPT_DATA_ARMS:
        return None
    ctl_id = arm.spec.learning.get("control") if isinstance(arm.spec.learning, dict) else None
    control = next((a.spec for a in arms if a.arm_id == ctl_id), None)
    reg = account.exploration.arms.get(arm.arm_id)
    source: DataArmSource = ("cohort" if arm.arm_id in cohort
                             else "spec" if arm.arm_id in from_spec else "discovered")
    return DataArmLoad(account_id=account.account_id, demo=account.mode == "demo", probe_only=account.probe_only,
                       live_class=account.mode != "demo", max_loss=None if reg is None else reg.max_loss, control=control, source=source,
                       now=now)


def demote_at_load(arms: list[Arm], cohort: Collection[str] = (), *, account: Account | None = None,
                   from_spec: Collection[str] = (), now: pd.Timestamp | None = None,
                   faults: Mapping[str, str] | None = None) -> tuple[list[Arm], dict[str, str]]:
    """TWIN-LOAD-DEMOTE and EVIDENCE-AT-LOAD (trading-safety and quant reviews 2026-12-14): a row that could send from
    this load (`exit_policy.sends`; a retired row only as a member of the account's learning `cohort`, its one way
    back) and must not is kept configured with its entries refused (stamped `entry_refused`, as a hash-refused row
    is), never a load error: "a twin reaching the host outside CI ... stops the engine and engine-run exits (time
    barrier, weekend flat, trail, orphan stops)". First every such row without an evidence reference
    (`evidence_refusal`), then both rows of each unlinked twin still sending (`exit_policy.unlinked_twins`). Returns
    the arms and the demoted ids -> why. Exits, the RiskGate and replay_only rows are untouched. `account` and
    `from_spec` (the ids loaded from config/exploration_arms.yaml) are what an exempt data arm is judged on
    (`data_arm_load`, ruling 2026-12-16); without them such a row is demoted; `now`: the day
    its dates are judged on (default today). `faults` (arm id -> why, CONFIG-FAULT-STOPS-ENGINE) are demoted before
    either rule, whatever their mode: a demoted row sends nothing, so it is no twin and needs no evidence."""
    def may_send(a: Arm) -> bool:
        return exit_policy.sends(a, cohort) and (not a.spec.retired or a.arm_id in cohort)

    why = {a.arm_id: faults[a.arm_id] for a in arms if a.arm_id in faults} if faults else {}
    for a in arms:
        if a.arm_id not in why and may_send(a) and (refusal := evidence_refusal(a.spec, data_arm_load(a, arms, cohort, account, from_spec, now))):
            why[a.arm_id] = refusal
    stamped = [_stamped(a, why[a.arm_id]) if a.arm_id in why else a for a in arms]
    for a, b in exit_policy.unlinked_twins(stamped, lambda x: exit_policy.sends(x, cohort) and x.arm_id not in why):
        for x, other in ((a, b), (b, a)):
            why.setdefault(x.arm_id, f"{exit_policy.TWIN_RULE}: one rule body with {other.arm_id} and no base_arm link; "
                                     "both demoted at load, exits run (TWIN-LOAD-DEMOTE)")
    for arm_id, reason in sorted(why.items()):
        log.error("exploration arm %s demoted at load: %s", arm_id, reason)
    return [_demoted(a, why[a.arm_id]) if a.arm_id in why else a for a in arms], why


def _demoted(arm: Arm, why: str) -> Arm:
    """`arm` with its entries refused for `why`, unless its row was refused already as edited or invalid: that reason
    stays on the row (its journal lines and the runbook step read it), and `demoted` carries `why`."""
    return arm if arm.spec.entry_refused.startswith((HASH_RULE, INVALID_RULE)) else _stamped(arm, why)


def _stamped(arm: Arm, why: str) -> Arm:
    return arm.model_copy(update={"spec": arm.spec.model_copy(update={"entry_refused": why})})


def fault(why: object) -> str:
    """The refusal a row carries when `why` demotes it (CONFIG-FAULT-STOPS-ENGINE)."""
    return f"{FAULT_RULE}: {why}; demoted at load, exits run (CONFIG-FAULT-STOPS-ENGINE)"


def registered(acc: Account, spec: SpecArm, reg: ExplorationArm, demote_faults: bool) -> tuple[Arm, str | None]:
    """`spec` under the account's registration of it, and the refusal its registration earns (None: none).

    Finding CONFIG-FAULT-STOPS-ENGINE (trading-safety 2026-12-15): "each demotes (entries refused, journalled, exits run)
    where a last good row exists". With `demote_faults` (the engine) a policy row registered with pyramid adds, or an RL
    row with growth sizing, is a refusal; without it (the deploy preflight, CI, registration) it raises ValueError. A
    learning row's sizing was never an error: a refusal either way. The arm keeps the parameters its positions are managed
    by; only a policy row's `adds` are dropped, because it "never pyramids" (dp-v1 G3): no load ever accepted one with
    adds, so no open pyramid group is its, and the block refuses two stop-movers on one ticket."""
    from goldbot.engine.exploration import Arm as EngineArm
    why, adds = None, reg.adds
    if spec.rl_policy and (reg.sizing == "growth" or reg.adds):
        # rl-v1 card 7 RL_ROW: "never in `growth_arms`", `adds: 0` (as a DP arm with adds)
        why = f"{spec.id} on {acc.account_id}: an rl_policy arm is minimum-lot sizing with no pyramid adds (rl-v1 card 7)"
    elif spec.policy_row and reg.adds:
        kind = "deep_policy" if spec.deep_policy else "geo_policy"
        why = f"{spec.id} on {acc.account_id}: a {kind} arm never pyramids (dp-v1 G3: one stop-mover per ticket)"
    if why is not None:
        if not demote_faults:
            raise ValueError(why)
        why, adds = fault(why), 0
    elif spec.role == "learning" and (reg.sizing == "growth" or reg.adds):
        # ADR 0061 amendment 2026-11-02: a learning arm trades the minimum lot, one unit (refused, kept configured)
        why = (f"{LEARNING_RULE}: a learning arm takes no {'pyramid adds' if reg.adds else 'growth sizing'} (registered "
               f"on {acc.account_id})")
    assert reg.style is not None                # `config_for` drops a registration without one, as the account load does
    return EngineArm(spec=spec, style=reg.style, control_share=reg.control_share, adds=adds, unit_lots=reg.unit_lots), why


def block_faults(arms: list[Arm], cohort: Collection[str], base_specs: Mapping[str, SpecArm],
                 faulted: Collection[str] = ()) -> dict[str, str]:
    """The rows `ExplorationConfig` would refuse the whole block for, arm id -> why (CONFIG-FAULT-STOPS-ENGINE): a
    policy row the learning cohort names, one that breaks its family's rules (`exit_policy.family_problems`), and every
    control of a pot whose fixed shares exceed 1 (no one of them is the wrong one). A row in `faulted`, or named by an
    earlier rule here, sends nothing: no healthy row is demoted for sharing a rank or a pot with it."""
    out = {a.arm_id: policy_member([a.arm_id]) for a in arms
           if a.spec.policy_row and a.arm_id in cohort and a.arm_id not in faulted}
    out |= exit_policy.family_problems(arms, base_specs, {*faulted, *out})
    left = [a for a in arms if a.arm_id not in faulted and a.arm_id not in out]
    for style in sorted(over_shared(left)):
        out |= {a.arm_id: over_shares(style) for a in left if a.style == style and a.control_share is not None}
    return out


def over_shared(arms: Collection[Arm]) -> set[str]:
    """The pots whose controls' fixed shares exceed 1."""
    return {s for s in {a.style for a in arms} if sum(a.control_share or 0.0 for a in arms if a.style == s) > 1 + 1e-9}


def over_shares(style: str) -> str:
    return f"exploration controls' shares of the {style} pot exceed 1"


def policy_member(ids: list[str]) -> str:
    """dp-v1 G7 (TS LOW-5) / rl-v1 7a R7: the learning loss cap is skipped for a cohort member, so a DP, RL or GEO arm
    never is one."""
    return f"deep_policy / rl_policy arms {ids} are never learning cohort members (dp-v1 G7, rl-v1 7a R7)"


def shared_rl_problems(registered: Collection[str], specs: Mapping[str, SpecArm]) -> dict[str, str]:
    """prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md section 3 condition 1 (trading-safety R3): a
    `SHARED_RL_ARMS` id (the ids `ops.accounts.shared_arm_problems` lets onto several variant accounts) registered here
    must be an `rl_policy: true` row, or a `control_mode: replay_only` control named in such a row's
    `learning.control`; else the in-code table would let a broker control or a plain arm run on several accounts.
    Arm id -> its problem; `config_for` demotes those rows at engine start and raises them everywhere else. An id with no spec row is dropped by the load (it
    can send nothing) and is not judged here."""
    from goldbot.ops.accounts import SHARED_RL_ARMS
    named = {str((s.learning or {}).get("control")) for s in specs.values()
             if s.rl_policy and isinstance(s.learning, dict)}
    out: dict[str, str] = {}
    for arm_id in sorted(set(registered) & SHARED_RL_ARMS):
        spec = specs.get(arm_id)
        if spec is None or spec.rl_policy:
            continue
        if not (spec.role == "control" and spec.control_mode == "replay_only" and arm_id in named):
            out[arm_id] = (f"shared rl-v1 id {arm_id} is neither an rl_policy row nor a replay_only control named in one's "
                           "learning.control (prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md)")
    return out


def not_started(arms: list[Arm], load_on: Callable[[pd.Timestamp], ExplorationConfig | None]) -> dict[str, str]:
    """ENG-LEARNING-SINCE ("a learning arm loaded before its start day is refused for the engine's whole run"): the
    learning rows of `arms` refused only because their `since` day has not come, and each refused control dedicated to
    one -> that day. "Only because" is the load's own verdict, never a reading of the reason's words: `load_on(day)`
    loads the same block as a start on that day would, and the row must load there, unchanged, with no refusal and no
    retirement. A row refused for anything else as well (its hash, its K row, its evidence, its control, its
    registration) is therefore not here and stays refused. A later load that fails names none (fail closed)."""
    from goldbot.research.arms import _now
    today = _now().tz_convert("UTC").strftime("%Y-%m-%d")
    refused = {a.arm_id: a for a in arms if a.spec.entry_refused and not a.spec.retired}
    since = {i: str(a.spec.learning["since"]) for i, a in refused.items()
             if a.spec.role == "learning" and isinstance(a.spec.learning, dict) and "since" in a.spec.learning}
    out: dict[str, str] = {}
    for day in sorted({d for d in since.values() if d > today}):
        try:
            later = load_on(pd.Timestamp(day, tz="UTC"))
        except Exception as exc:    # noqa: BLE001 - the block loaded today; its rows only stay refused
            log.error("learning rows starting on %s could not be judged (%s: %s): refused until a restart", day,
                      type(exc).__name__, exc)
            continue
        ok = {a.arm_id for a in (later.arms if later is not None else ())
              if a.arm_id in refused and a == cleared(refused[a.arm_id])}
        mine = {i for i, d in since.items() if d == day and i in ok}
        out |= dict.fromkeys(mine, day)
        out |= {i: day for i in ok - set(out) if mine & set(dedicated_control_of(refused[i].spec))}
    return out


def cleared(arm: Arm) -> Arm:
    """`arm` without the loader's refusal stamp."""
    return _stamped(arm, "")
