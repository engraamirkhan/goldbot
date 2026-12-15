"""Load-time pieces of `goldbot.engine.exploration`, moved out under its line cap (`test_order_path_guard`):
TWIN-LOAD-DEMOTE / EVIDENCE-AT-LOAD demotion (`demote_at_load`, `evidence_refusal`) and the shared rl-v1 row check
(`shared_rl_problems`). `exploration` re-exports every name; callers keep using `exploration.<name>`."""
from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING

from goldbot.engine import exit_policy
from goldbot.research.arms import Arm as SpecArm
from goldbot.research.arms import evidence_reference_refusal

if TYPE_CHECKING:
    from goldbot.engine.exploration import Arm

log = logging.getLogger("goldbot.engine.exploration")   # the engine's logger, as before the move

# EVIDENCE-AT-LOAD: the rule a sending row without an evidence reference is demoted under (`evidence_refusal`)
EVIDENCE_RULE = "EVIDENCE-ONLY-ORDERS"
DEMOTED_ACTION = "exploration_arm_demoted"   # journalled at start for each row demoted at load (`demote_at_load`)


def evidence_refusal(spec: SpecArm) -> str | None:
    """EVIDENCE-ONLY-ORDERS (owner 2026-11-22): "No broker fill from any arm without a history or confirm pass, nor
    from any random control". Why a row that may send has no evidence of a pass, None when it has one: a
    `qualification` record (a screen and a confirm, judged by `qualification_refusal`) or the row's `evidence`, a
    history/confirm pass naming its registry trial and the document recording it, resolved against the registry and
    the repo (`research.arms.evidence_reference_refusal`, quant C1-C2 2026-12-15). A replay_only row sends nothing and
    needs none."""
    if spec.control_mode != "broker" or spec.qualification is not None:
        return None
    if not spec.evidence.strip():
        return (f"{EVIDENCE_RULE}: control_mode broker with no evidence reference (no qualification record, no history "
                "or confirm pass); demoted at load, exits run (EVIDENCE-AT-LOAD)")
    if why := evidence_reference_refusal(spec.evidence):
        return f"{EVIDENCE_RULE}: {why}; demoted at load, exits run (EVIDENCE-AT-LOAD)"
    return None


def demote_at_load(arms: list[Arm], cohort: Collection[str] = ()) -> tuple[list[Arm], dict[str, str]]:
    """TWIN-LOAD-DEMOTE and EVIDENCE-AT-LOAD (trading-safety and quant reviews 2026-12-14): a row that could send from
    this load (`exit_policy.sends`; a retired row only as a member of the account's learning `cohort`, its one way
    back) and must not is kept configured with its entries refused (stamped `entry_refused`, as a hash-refused row
    is), never a load error: "a twin reaching the host outside CI ... stops the engine and engine-run exits (time
    barrier, weekend flat, trail, orphan stops)". First every such row without an evidence reference
    (`evidence_refusal`), then both rows of each unlinked twin still sending (`exit_policy.unlinked_twins`). Returns
    the arms and the demoted ids -> why. Exits, the RiskGate and replay_only rows are untouched."""
    def may_send(a: Arm) -> bool:
        return exit_policy.sends(a, cohort) and (not a.spec.retired or a.arm_id in cohort)

    why: dict[str, str] = {}
    for a in arms:
        if may_send(a) and (refusal := evidence_refusal(a.spec)):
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
