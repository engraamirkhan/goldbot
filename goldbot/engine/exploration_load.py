"""Load-time pieces of `goldbot.engine.exploration`, moved out under its line cap (`test_order_path_guard`):
the hash check (`_hash_checked`), the TWIN-LOAD-DEMOTE / EVIDENCE-AT-LOAD demotion (`demote_at_load`,
`evidence_refusal`), the shared rl-v1 row check (`shared_rl_problems`) and the learning rows waiting for their `since`
day (`not_started`). `exploration` re-exports every name; callers keep using `exploration.<name>`."""
from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping
from typing import TYPE_CHECKING

import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.engine import exit_policy
from goldbot.research.arms import (
    EVIDENCE_EXEMPT_DATA_ARMS,
    DataArmSource,
    arm_hash,
    data_arm_refusal,
    dedicated_control_of,
    evidence_reference_refusal,
)
from goldbot.research.arms import Arm as SpecArm

if TYPE_CHECKING:
    from goldbot.engine.exploration import Arm, ExplorationConfig
    from goldbot.ops.accounts import Account

log = logging.getLogger("goldbot.engine.exploration")   # the engine's logger, as before the move

# EVIDENCE-AT-LOAD: the rule a sending row without an evidence reference is demoted under (`evidence_refusal`)
EVIDENCE_RULE = "EVIDENCE-ONLY-ORDERS"
DEMOTED_ACTION = "exploration_arm_demoted"   # journalled at start for each row demoted at load (`demote_at_load`)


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
    ctl_id = (arm.spec.learning or {}).get("control")
    control = next((a.spec for a in arms if a.arm_id == ctl_id), None)
    reg = account.exploration.arms.get(arm.arm_id)
    source: DataArmSource = ("cohort" if arm.arm_id in cohort
                             else "spec" if arm.arm_id in from_spec else "discovered")
    return DataArmLoad(account_id=account.account_id, demo=account.mode == "demo", probe_only=account.probe_only,
                       live_class=account.mode != "demo", max_loss=None if reg is None else reg.max_loss, control=control, source=source,
                       now=now)


def demote_at_load(arms: list[Arm], cohort: Collection[str] = (), *, account: Account | None = None,
                   from_spec: Collection[str] = (), now: pd.Timestamp | None = None
                   ) -> tuple[list[Arm], dict[str, str]]:
    """TWIN-LOAD-DEMOTE and EVIDENCE-AT-LOAD (trading-safety and quant reviews 2026-12-14): a row that could send from
    this load (`exit_policy.sends`; a retired row only as a member of the account's learning `cohort`, its one way
    back) and must not is kept configured with its entries refused (stamped `entry_refused`, as a hash-refused row
    is), never a load error: "a twin reaching the host outside CI ... stops the engine and engine-run exits (time
    barrier, weekend flat, trail, orphan stops)". First every such row without an evidence reference
    (`evidence_refusal`), then both rows of each unlinked twin still sending (`exit_policy.unlinked_twins`). Returns
    the arms and the demoted ids -> why. Exits, the RiskGate and replay_only rows are untouched. `account` and
    `from_spec` (the ids loaded from config/exploration_arms.yaml) are what an exempt data arm is judged on
    (`data_arm_load`, ruling 2026-12-16); without them such a row is demoted; `now`: the day
    its dates are judged on (default today)."""
    def may_send(a: Arm) -> bool:
        return exit_policy.sends(a, cohort) and (not a.spec.retired or a.arm_id in cohort)

    why: dict[str, str] = {}
    for a in arms:
        if may_send(a) and (refusal := evidence_refusal(a.spec, data_arm_load(a, arms, cohort, account, from_spec, now))):
            why[a.arm_id] = refusal
    stamped = [_stamped(a, why[a.arm_id]) if a.arm_id in why else a for a in arms]
    for a, b in exit_policy.unlinked_twins(stamped, lambda x: exit_policy.sends(x, cohort) and x.arm_id not in why):
        for x, other in ((a, b), (b, a)):
            why.setdefault(x.arm_id, f"{exit_policy.TWIN_RULE}: one rule body with {other.arm_id} and no base_arm link; "
                                     "both demoted at load, exits run (TWIN-LOAD-DEMOTE)")
    for arm_id, reason in sorted(why.items()):
        log.error("exploration arm %s demoted at load: %s", arm_id, reason)
    return [_stamped(a, why[a.arm_id]) if a.arm_id in why else a for a in arms], why


def _stamped(arm: Arm, why: str) -> Arm:
    return arm.model_copy(update={"spec": arm.spec.model_copy(update={"entry_refused": why})})


def shared_rl_problems(registered: Collection[str], specs: Mapping[str, SpecArm]) -> list[str]:
    """prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md section 3 condition 1 (trading-safety R3): a
    `SHARED_RL_ARMS` id (the ids `ops.accounts.shared_arm_problems` lets onto several variant accounts) registered here
    must be an `rl_policy: true` row, or a `control_mode: replay_only` control named in such a row's
    `learning.control`; else the in-code table would let a broker control or a plain arm run on several accounts.
    One problem per id; `config_for` raises them at engine start. An id with no spec row is dropped by the load (it
    can send nothing) and is not judged here."""
    from goldbot.ops.accounts import SHARED_RL_ARMS
    named = {str((s.learning or {}).get("control")) for s in specs.values()
             if s.rl_policy and isinstance(s.learning, dict)}
    out = []
    for arm_id in sorted(set(registered) & SHARED_RL_ARMS):
        spec = specs.get(arm_id)
        if spec is None or spec.rl_policy:
            continue
        if not (spec.role == "control" and spec.control_mode == "replay_only" and arm_id in named):
            out.append(f"shared rl-v1 id {arm_id} is neither an rl_policy row nor a replay_only control named in one's "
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
