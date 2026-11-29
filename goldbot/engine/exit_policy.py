"""dp-v1 serving guarantees (H-109, docs/research/prereg-2026-11-29-deep-policy.md section 9a, G1-G8; trading-safety
on #541): the plumbing a deep-policy (`<ARM>DP`) entry passes through before the RiskGate. Section 2.4: "The
`size_scale` and exit interfaces land in one `goldbot/engine/exit_policy.py` (xl-v1 item 5). It writes the bracket and
`size_scale` into the `Intent` before `RiskGate.check`."

Nothing here is on. No account sets `deep_policy` (accounts.yaml), no arm row is a `deep_policy` arm, and no head is
served (`Exploration.dp_heads` stays None: the loader, `load_heads`, is the serving lane's to call), so a DP arm, were
one registered, would send nothing (fallback level `v4_only`). What it guarantees once a head is served:

* G1 `size_scale` (S1's f) travels on the Intent as its own field, never `Intent.multiplier`; the RiskGate finite-checks
  it, clamps it to [F_MIN, 1], applies it after `sizing.effective_risk` and ignores it unless demo at check time.
* G2 every exit template and every explore draw is filtered by `RiskGate.max_stop_distance` (the minimum-lot arithmetic
  without the ADR 0097 demo exception) before it is scored or drawn (`feasible`); the DP Intent is `deep_policy`, so the
  gate re-checks its own floored stop and refuses `stop_above_cap`; `recheck` names the fallback (template 0, or none).
* G3 the DP and V4 orders on one candidate together stay within one arm's runaway room (`pair_room`, a room in
  `exploration._send`, judged again on the loss at the gate's stop), the second order is refused on a netting host
  (`pair_refusal`), and exactly one policy moves a ticket's stop (`stop_mover`: none on a DP ticket until xl-v1 is
  signed, so the H-80 trail never touches it; a DP arm never pyramids, refused at load).
* G4 at every decision: the account's flag, `cfg.mode == "demo"`, `risk.gate.is_demo` read now and not real money
  (`permitted`, WARN otherwise); the RiskGate refuses a DP Intent off demo itself; `deep_policy` is refused at load off
  demo (`ops.accounts`).
* G5 the fallback ladder (section 7), every level journalled as `fallback_level`: E1 and S1 served -> `dp`; S1 missing
  or a non-finite f -> `s1_fallback` (f = 1); E1, the encoder or an artifact missing -> `v4_only` (DP sends nothing);
  V4 missing too -> `refuse`. Explore (`explore_u < EXPLORE_P` sends a rejected candidate, propensity 0.10) never sends
  while the ladder has failed closed (propensity 0). A missing or mismatched artifact is DP off, never an engine error.
* G6 the DP order goes through the one order core (`cost_probe._place`): SL and TP in the request, the client id
  persisted before the send.
* G7 a DP arm is `role: learning` and never a cohort member (refused at load and again at the send), so the learning
  loss cap counts every fill.
* G8 template 0 (the arm's own xt-v1 bracket) only, until xl-v1 is amended and signed for DP (`XL_SIGNED_FOR_DP`).

Scope (section 7): the first unit of a new entry only: keep or drop, and `size_scale` <= 1. It never touches a cap,
kill switch, pyramid add, stop or exit. Exits are never gated.
"""
from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Callable, Iterable, MutableMapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from goldbot.base import FrozenRecord
from goldbot.risk import sizing

if TYPE_CHECKING:
    from goldbot.engine.exploration import Arm, Exploration, Pending
    from goldbot.engine.runner import Engine

log = logging.getLogger("goldbot.exit_policy")

SPEC_VERSION = "dp-v1"
F_MIN = sizing.SIZE_SCALE_MIN      # section 11 F_MIN; the gate clamps with it (`sizing.clamp_size_scale`)
EXPLORE_P = 0.10                   # section 11 EXPLORE_P: the entry explore share of model-rejected candidates
TEMPLATE_0 = 0                     # the arm's own xt-v1 bracket
# G8 (section 2.4, TS MEDIUM-4): "Binding until xl-v1 is amended to serve on `<ARM>DP` trades and is signed: every DP
# trade runs template 0 only." Flipped only by the xl-v1 serving lane, with trading-safety's re-verification
XL_SIGNED_FOR_DP = False
DP_SUFFIX, V4_SUFFIX = "DP", "V4"
H80_TRAIL = "h80_trail"            # the H-80 runner trail (`exploration.trail`)
XL_MOVER = "xl-v1"                 # xl-v1's X2 stop move, once it is signed for DP
FALLBACK_REFUSAL = "dp_fallback:"  # blocked_reason prefix of a DP candidate the ladder failed closed on (propensity 0)
REJECTED_REFUSAL = "dp_rejected:"  # ...and of one E1 rejected and the explore draw did not send (propensity EXPLORE_P)

Level = Literal["dp", "s1_fallback", "v4_only", "refuse"]


class HeadOutput(FrozenRecord):
    """The served heads' answer for one candidate (the serving lane's object fills it): E1's keep (None: missing or
    stale), S1's f (None: missing; any value, the gate clamps it) and the exit template asked for."""
    keep: bool | None
    size_scale: float | None = None
    template: int = TEMPLATE_0
    model_version: str = ""


class DpHeads(Protocol):
    """What `Exploration.dp_heads` serves (None in this release). `decide` returns None when E1 or the encoder is
    missing, stale or sha-mismatched; `v4_served` says whether the arm's V4 control model is served."""

    def decide(self, arm_id: str, s: Pending) -> HeadOutput | None: ...

    def v4_served(self, arm_id: str) -> bool: ...


class Rung(FrozenRecord):
    """One candidate's place on the fallback ladder (section 7), journalled with it."""
    fallback_level: Level
    sends: bool                    # the DP order may go (kept, or an explore sample)
    explored: bool                 # a model-rejected candidate sent as an explore sample
    propensity: float              # 1.0 kept, EXPLORE_P rejected (sent or not), 0 failed closed
    size_scale: float              # the f the Intent carries (1.0 at s1_fallback)
    template: int = TEMPLATE_0
    model_version: str = ""


def explore_u(candidate_id: str) -> float:
    """The candidate's seeded entry-explore draw in [0, 1): SHA-256 of a dp-salted id (independent of the model gate's
    `shadow_scoring.explore_u` and of `exploration.draw`), so research can recompute it."""
    return int(hashlib.sha256(f"dp_explore|{candidate_id}".encode()).hexdigest()[:13], 16) / float(16 ** 13)


def ladder(out: HeadOutput | None, v4_ok: bool, u: float) -> Rung:
    """Section 7's fallback ladder. E1 is a residual on the V4 offset, so V4 missing refuses whatever E1 says; E1
    missing is V4's own trade only (DP sends nothing); S1 missing or a non-finite f sizes at f = 1. Explore never
    sends while the ladder has failed closed."""
    if not v4_ok:
        return Rung(fallback_level="refuse", sends=False, explored=False, propensity=0.0, size_scale=1.0)
    if out is None or out.keep is None:
        return Rung(fallback_level="v4_only", sends=False, explored=False, propensity=0.0, size_scale=1.0)
    f = out.size_scale
    s1 = f is not None and math.isfinite(f)
    level: Level = "dp" if s1 else "s1_fallback"
    template = served_template(out.template)
    if out.keep:
        return Rung(fallback_level=level, sends=True, explored=False, propensity=1.0,
                    size_scale=float(f) if s1 and f is not None else 1.0, template=template,
                    model_version=out.model_version)
    explored = u < EXPLORE_P
    return Rung(fallback_level=level, sends=explored, explored=explored, propensity=EXPLORE_P,
                size_scale=float(f) if s1 and f is not None else 1.0, template=template,
                model_version=out.model_version)


# ------------------------------------------------------------------------------------------------ G2, G8: brackets
class Bracket(FrozenRecord):
    """One exit template's stop and target, price units from the entry."""
    template: int
    stop_usd: float
    target_usd: float


def feasible(brackets: Iterable[Bracket], d_cap: float | None) -> tuple[Bracket, ...]:
    """G2: "Actions with d > d_cap are removed before they are scored or drawn": the brackets whose stop is a finite
    positive number within `RiskGate.max_stop_distance` (`d_cap`); none when d_cap is unknown (fail closed)."""
    if d_cap is None or not math.isfinite(d_cap):
        return ()
    return tuple(b for b in brackets if math.isfinite(b.stop_usd) and 0 < b.stop_usd <= d_cap + 1e-9)


def served_template(requested: int) -> int:
    """G8: template 0 until xl-v1 is amended and signed for DP; then the head's own choice."""
    return requested if XL_SIGNED_FOR_DP else TEMPLATE_0


def recheck(chosen: Bracket, floored_stop: float, d_cap: float | None) -> Literal["send", "template0", "refuse"]:
    """G2: the chosen stop re-checked on the gate's floored stop (`GateDecision.stop_distance`): within d_cap it goes;
    above it a wider template falls back to template 0 (the caller checks that one through the gate again) and template
    0 itself is not sent. Never sent wider."""
    if d_cap is not None and math.isfinite(floored_stop) and floored_stop <= d_cap + 1e-9:
        return "send"
    return "template0" if chosen.template != TEMPLATE_0 and d_cap is not None else "refuse"


# ------------------------------------------------------------------------------------------------ G3: DP + V4
def sibling(arm_id: str) -> str | None:
    """The other order of a DP/V4 pair on one candidate: `<ARM>DP` <-> `<ARM>V4`; None for any other arm."""
    for mine, other in ((DP_SUFFIX, V4_SUFFIX), (V4_SUFFIX, DP_SUFFIX)):
        if arm_id.endswith(mine) and len(arm_id) > len(mine):
            return arm_id[: -len(mine)] + other
    return None


def pair_active(ex: Exploration, arm: Arm) -> str | None:
    """The sibling's id when the pair is live on this host: the sibling is configured and one of the two is a DP arm."""
    other = sibling(arm.arm_id)
    if other is None or other not in ex.arms:
        return None
    return other if arm.spec.deep_policy or ex.arms[other].spec.deep_policy else None


def _candidate_close(arm: Arm, s: Pending) -> Any:
    from goldbot.engine import long_bars
    return long_bars.origin(arm.tf, s.bar_ts, s.decision_utc)


def pair_held(eng: Engine, ex: Exploration, arm: Arm, s: Pending) -> float | None:
    """The sibling's open risk at its stops on THIS candidate (its positions whose order id carries the same signal
    close), account currency: 0.0 with none; None when one is unknown or its order is still in flight (fail closed)."""
    from goldbot.engine import unconfirmed
    from goldbot.engine.exploration import PREFIX, signal_close
    other = pair_active(ex, arm)
    if other is None:
        return 0.0
    close, tag, held = _candidate_close(arm, s), PREFIX + other, 0.0
    for pid, tr in eng.open.items():
        if tr.agent_id == tag and signal_close(tr.client_order_id) == close:
            loss = ex.open_loss.get(pid)
            if loss is None:
                return None
            held += float(loss)
    if any(o.agent_id == tag and o.status in ("sending", unconfirmed.AMBIGUOUS) and signal_close(cid) == close
           for cid, o in eng._orders.items()):
        return None
    return held


def pair_room(hwm: float, held: float | None, cost: float) -> float | None:
    """G3 (section 7, TS MEDIUM-3): "The combined open risk at the stops of `<ARM>DP` and `<ARM>V4` on one candidate
    stays within ONE arm's runaway room (`ARM_RUNAWAY_FRAC`). The second order is cut to fit, or refused": what this
    order may lose at its stop, the round trip counted. None when the sibling's risk is unknown (refused)."""
    from goldbot.engine import exploration
    if held is None:
        return None
    return exploration.ARM_RUNAWAY_FRAC * hwm - held - cost


def pair_refusal(eng: Engine, ex: Exploration, arm: Arm) -> str | None:
    """G3: "On a netting host the second order is refused. Netting hosts are refused, not deferred, so that one policy
    never modifies another's volume": the sibling holds a position or an order in flight on a netting terminal."""
    from goldbot.engine import unconfirmed
    from goldbot.engine.exploration import PREFIX, _nets
    other = pair_active(ex, arm)
    if other is None or not _nets(eng, ex):
        return None
    tag = PREFIX + other
    busy = any(t.agent_id == tag for t in eng.open.values()) or any(
        o.agent_id == tag and o.status in ("sending", unconfirmed.AMBIGUOUS) for o in eng._orders.values())
    return "dp_netting_second_order" if busy else None


class StopOwnerConflict(RuntimeError):
    """Two policies claimed one ticket's stop (G3: "Exactly one stop-mover per ticket, asserted")."""


def stop_mover(arm: Arm) -> str | None:
    """G3: the one policy that may move this arm's tickets' stops. A DP ticket's stop is xl-v1's once it is signed for
    DP, and nobody's before (template 0's bracket stands, section 2.4); an H-80 runner's is its trail; any other arm's
    stop is never moved by a policy (the pyramid moves its own group's units, `exploration_pyramid`, never a DP
    arm's: refused at load)."""
    if arm.spec.deep_policy:
        return XL_MOVER if XL_SIGNED_FOR_DP else None
    from goldbot.engine.exploration import _is_runner
    return H80_TRAIL if _is_runner(arm) else None


def may_move_stop(arm: Arm, mover: str) -> bool:
    """Whether `mover` may move a stop of this arm's tickets (`stop_mover`)."""
    return stop_mover(arm) == mover


def assert_single_mover(arms: Sequence[Arm]) -> None:
    """G3, over a configuration: no DP arm pyramids (a second mover on its units) and none is an H-80 runner's ticket
    while it is DP (`stop_mover` gives one owner). Raises StopOwnerConflict."""
    for arm in arms:
        if arm.spec.deep_policy and arm.adds > 0:
            raise StopOwnerConflict(f"{arm.arm_id}: a deep_policy arm with pyramid adds has two stop-movers")


def claim_stop(owners: MutableMapping[int, str], ticket: int, mover: str) -> bool:
    """Record `mover` as the ticket's one stop-mover; True when it is (or already was) the owner. Raises
    StopOwnerConflict when another policy owns it."""
    held = owners.setdefault(ticket, mover)
    if held != mover:
        raise StopOwnerConflict(f"ticket {ticket}: stop owned by {held}, {mover} may not move it")
    return True


# ------------------------------------------------------------------------------------------------ G4, G5, G7
def permitted(eng: Engine) -> str | None:
    """G4 (section 9: "At every decision, the dp path requires `cfg.mode == "demo"`, `is_demo(...)` true and
    `real_money()` false"): None when the deep policy may act now, else the refusal. The account's flag off is
    `deep_policy_off`; any demo fact failing is `deep_policy_not_demo`, logged at WARN."""
    if not eng.cfg.deep_policy:
        return "deep_policy_off"
    from goldbot.engine import arm_registry
    if eng.cfg.mode != "demo" or not arm_registry.demo_now(eng) or eng.gate.real_money(st=eng.state):
        log.warning("deep_policy refused on %s: the account is not demo now (dp-v1 G4); DP sends nothing",
                    eng.cfg.account_id)
        return "deep_policy_not_demo"
    return None


def v4_ok(ex: Exploration, arm: Arm) -> bool:
    """Whether the arm's V4 control is served (the heads say; no heads: unknown, so not)."""
    heads: DpHeads | None = getattr(ex, "dp_heads", None)
    if heads is None:
        return False
    try:
        return bool(heads.v4_served(arm.arm_id))
    except Exception as exc:                  # noqa: BLE001 - fail closed: refuse
        log.warning("dp-v1: V4 serving unknown for %s (%s): the ladder refuses", arm.arm_id, type(exc).__name__)
        return False


def decide(eng: Engine, ex: Exploration, arm: Arm, s: Pending, candidate_id: str) -> tuple[Rung | None, str | None]:
    """A DP arm's pre-gate decision, in `exploration._send` (where the model gate stands for other arms): (rung, None)
    to go on, or (rung or None, refusal). The demo check first (G4: nothing is gated, sampled or scaled off demo),
    then the cohort fence (G7), then the ladder (G5). Never raises: an error in the heads is E1 missing (v4_only)."""
    if (why := permitted(eng)) is not None:
        return None, why
    from goldbot.engine import exploration_cohort
    if arm.spec.role != "learning":            # refused at load; again here (a row edited in memory, a stand-in)
        return None, "dp_not_learning"
    if arm.arm_id in exploration_cohort.members(ex):
        return None, "dp_in_cohort"
    heads: DpHeads | None = getattr(ex, "dp_heads", None)
    out: HeadOutput | None = None
    if heads is not None:
        try:
            out = heads.decide(arm.arm_id, s)
        except Exception as exc:              # noqa: BLE001 - E1 missing: V4's own trade only
            log.warning("dp-v1 heads failed for %s (%s): fallback v4_only", candidate_id, type(exc).__name__)
            out = None
    # no heads at all is "an artifact missing (C2: DP off)": V4's own trade only (its arm decides for itself); with
    # heads served, V4 missing refuses (E1 is a residual on it)
    rung = ladder(out, v4_ok(ex, arm) if heads is not None else True, explore_u(candidate_id))
    if rung.fallback_level in ("v4_only", "refuse"):
        return rung, FALLBACK_REFUSAL + rung.fallback_level
    if not rung.sends:
        return rung, REJECTED_REFUSAL + (rung.model_version or SPEC_VERSION)
    return rung, None


def load_heads(path: Path, sha256: str, build: Callable[[bytes], DpHeads]) -> DpHeads | None:
    """G5 / KD6: the served heads from their artifact, fail closed: a missing file, a sha256 that is not the pinned
    one or a build that raises is DP off (None, logged at WARN), never an engine error; V4 and every other arm go on."""
    try:
        body = Path(path).read_bytes()
        got = hashlib.sha256(body).hexdigest()
        if got != sha256:
            log.warning("dp-v1 artifact %s sha256 %s is not the pinned %s: DP off", path, got[:12], sha256[:12])
            return None
        return build(body)
    except Exception as exc:                  # noqa: BLE001 - DP off, the engine continues
        log.warning("dp-v1 artifact %s not served (%s): DP off", path, type(exc).__name__)
        return None


def journal(rung: Rung | None) -> dict[str, Any]:
    """The candidate's ladder facts for its decision record (section 7: "Each level is logged as `fallback_level`")."""
    if rung is None:                          # refused before the ladder (off demo, not learning, cohort): never sent
        return {"dp_propensity": 0.0}
    return {"fallback_level": rung.fallback_level, "dp_propensity": rung.propensity, "size_scale": rung.size_scale,
            "template": rung.template, "dp_explored": rung.explored, "spec_version": SPEC_VERSION,
            **({"model_version": rung.model_version} if rung.model_version else {})}
