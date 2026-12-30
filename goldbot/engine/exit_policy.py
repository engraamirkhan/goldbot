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
* G3 one candidate, one order (rl-v1 card section 7, trading-safety HIGH-1): the base row, `<ARM>DP` and later
  `<ARM>RL` (one family by the explicit `base_arm`, never the id) decide in that order; the sender claims the
  candidate in aux.db before the send and every later sender is refused `candidate_claimed:<arm>` before the RiskGate
  (`claim`, `higher_refusal`); the family's realised loss, open risk and this trade stay within ONE arm's runaway room
  on every account (`family_room`, judged again on the loss at the gate's stop); another member's position or order
  refuses a new order on a netting host (`family_netting_refusal`); and exactly one policy moves a ticket's stop (`stop_mover`: none on a DP ticket until xl-v1 is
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
import json
import logging
import math
import sqlite3
from collections.abc import Callable, Collection, Iterable, Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.risk import sizing

if TYPE_CHECKING:
    from goldbot.db import Database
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
H80_TRAIL = "h80_trail"            # the H-80 runner trail (`exploration.trail`)
XL_MOVER = "xl-v1"                 # xl-v1's X2 stop move, once it is signed for DP
GEO_MOVER = "geo-v1"               # geo-v1's tighten-only template mover (`engine/geo_serve.py` `trail`)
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


# ------------------------------------------------------------------------------------------------ G3: one candidate
# rl-v1 card section 7 (signed; trading-safety HIGH-1 on #554/#577), applied to the base row and <ARM>DP now and to
# <ARM>RL rows later by the same field: "A candidate is keyed (account, base_arm, decision close, side). `base_arm` is
# an explicit field on every <ARM>DP and <ARM>RL row, never parsed from the id; the base row is <ARM> (gated by sr-v4)
# or <ARM>V4 where one exists. At most one order per candidate per account."
SENDERS = ("base", "dp", "rl", "geo")        # the fixed decision order on one candidate (geo-v1 last, section 1)
CLAIMED = "candidate_claimed:"               # + the claiming arm: a later sender, refused before the RiskGate
UNDECIDED = "candidate_higher_undecided:"    # + the higher sender whose decision is missing: it counts as sending
CLAIM_UNREADABLE = "candidate_claim_unreadable"
FAMILY_ROOM = "family_runaway"               # the family's ONE ARM_RUNAWAY_FRAC room (a `_send` room key)
FAMILY_NETTING = "family_netting_second_order"
FAMILY_REFUSALS = (CLAIMED, UNDECIDED)       # refused because of a higher sender: logged with the joint propensity
GEO_SKIP = "geo_skip:"                       # + model sha: geo-v1's skip, not passed through (`engine/geo_serve.py`)
# the refusals whose candidate row keeps its logged propensity (the policy's own rejection, or a higher sender's)
PROPENSITY_REFUSALS = (REJECTED_REFUSAL, GEO_SKIP, *FAMILY_REFUSALS)
DECIDED_KEEP_S = 2 * 86_400                  # decisions older than this (by decision close) are forgotten


class CandidateKey(FrozenRecord):
    """One candidate of a family: the account, the base row's id, the decision close (epoch ns) and the side."""
    account_id: str
    base_arm: str
    decision_ns: int
    side: int


class CandidateClaimed(RuntimeError):
    """The candidate is already claimed by `holder`: nothing is sent."""

    def __init__(self, holder: str) -> None:
        super().__init__(holder)
        self.holder = holder


class ClaimUnwritable(RuntimeError):
    """The claim could not be written (the table unreadable, a locked or broken aux.db): nothing is sent."""


def base_of(arm: Arm) -> str:
    """The arm's family: its explicit `base_arm` (a DP row, later an RL row), else its own id (a base row)."""
    return arm.spec.base_arm or arm.arm_id


def rank(arm: Arm) -> int:
    """The arm's place in SENDERS: 0 a base row, 1 a DP row, 2 an RL row (rl-v1 card 7: "(1) the base row ...; (2)
    `<ARM>DP`; (3) `<ARM>RL`"), 3 a GEO row (geo-v1 section 1: "rank after base/DP/RL, claim before send")."""
    if arm.spec.geo_policy:
        return SENDERS.index("geo")
    if arm.spec.rl_policy:
        return SENDERS.index("rl")
    return SENDERS.index("dp") if arm.spec.deep_policy else SENDERS.index("base")


def members(arms: Mapping[str, Arm], base: str) -> list[Arm]:
    """The family's configured arms in decision order (base, DP, RL)."""
    return sorted((a for a in arms.values() if base_of(a) == base), key=lambda a: (rank(a), a.arm_id))


def in_family(ex: Exploration, arm: Arm) -> bool:
    """The arm shares its candidates with another configured sender (a family of more than one)."""
    return len(members(ex.arms, base_of(arm))) > 1


def check_families(arms: Sequence[Arm], base_specs: Mapping[str, Any] | None = None,
                   cohort: Collection[str] = (), demoted: Collection[str] = ()) -> None:
    """At load (`ExplorationConfig`): every DP row names a `base_arm` (a row edited in memory skips the row's own
    validator), never itself and never another lower sender (the base row is <ARM> or <ARM>V4). Trading-safety M3
    (signing the claim code, 2026-11-30): the base row is configured on the account, the DP row's frozen rule body
    (rule, timeframe, params) is the base's (it decides on the base's candidates), and a family has one sender per
    rank. Raises ValueError.

    M3 amended (trading-safety 2026-12-01; prereg-amendment-2026-12-01-rl-row-without-base.md; `<ARM>RL` rows only,
    never `<ARM>DP`): "An <ARM>RL row may be configured on an account where its base_arm is not configured; it is then
    the only sender of its candidates there. Load accepts it only if, judged from this account's configuration and
    config/exploration_arms.yaml alone, never from another account's configuration: (1) base_arm names a spec row that
    is not role: control, and the RL row's (rule, timeframe, params) equal that spec row's byte for byte; (2) no row on
    the account has arm_id == base_arm and no other row names the same base_arm." `base_specs` is that spec mapping
    (base arm id -> its spec row), from `exploration.config_for`; `cohort` the account's learning cohort members
    (`check_unlinked_twins`). A row in `demoted` is not judged: the loader refused its entries for the same problem
    (`family_problems`, finding CONFIG-FAULT-STOPS-ENGINE), and raising here would stop the engine and its exits."""
    for why in family_problems(arms, base_specs, demoted).values():
        raise ValueError(why)
    check_unlinked_twins(arms, cohort)


def family_problems(arms: Sequence[Arm], base_specs: Mapping[str, Any] | None = None,
                    skip: Collection[str] = ()) -> dict[str, str]:
    """The family rules of `check_families` (its twin check aside) as arm id -> why: each policy row that breaks one, and
    every row of a rank two senders share. A base row is never named for the fault of a lower sender. A row in `skip`,
    or with a problem of its own, sends nothing: it is on the account as a base, but no second sender of a rank."""
    by_id = {a.arm_id: a for a in arms}
    specs = base_specs or {}
    judged = [a for a in arms if a.arm_id not in skip]
    out = {a.arm_id: why for a in judged if (why := _family_problem(a, by_id, specs)) is not None}
    left = [a for a in judged if a.arm_id not in out]
    for a in left:
        family = [o for o in left if base_of(o) == base_of(a)]
        ranks = sorted(rank(o) for o in family)
        if ranks.count(rank(a)) < 2:
            continue
        others = sorted(o.arm_id for o in family if o is not a)
        out[a.arm_id] = (f"family {base_of(a)}: two senders of one rank {ranks} (one base, DP, RL each)"
                         if base_of(a) in by_id else
                         f"{a.arm_id}: {others} name the same base_arm {a.spec.base_arm!r}: an RL row without its base "
                         "is the sole sender (M3 amended)")
    return out


def _family_problem(a: Arm, by_id: Mapping[str, Arm], specs: Mapping[str, Any]) -> str | None:
    if a.spec.policy_row and not a.spec.base_arm:
        return f"{a.arm_id}: a deep_policy, rl_policy or geo_policy arm names its base_arm (rl-v1 card 7)"
    if a.spec.base_arm is None:
        return None
    base = by_id.get(a.spec.base_arm)
    if a.spec.base_arm == a.arm_id or (base is not None and rank(base) > 0):
        return f"{a.arm_id}: base_arm {a.spec.base_arm!r} is not a base row"
    if base is None:
        return _sole_rl_sender(a, specs.get(a.spec.base_arm))
    if (a.spec.rule, a.spec.timeframe, a.spec.params) != (base.spec.rule, base.spec.timeframe, base.spec.params):
        return f"{a.arm_id}: its rule body (rule, timeframe, params) differs from its base {base.arm_id}"
    return None


TWIN_RULE = "FAMILY-UNLINKED-TWIN"
# params that point at prose, never at what the rule does: a copy row that differs only in them has the same rule body
BODY_PROSE = frozenset({"prereg", "note"})


def rule_body(spec: Any) -> tuple[str, str, str]:
    """The row's rule body as FAMILY-UNLINKED-TWIN compares it (TWIN-LOAD-DEMOTE, code review LOW 1 2026-12-14:
    "params compared after normalising (drop prereg/note, fill instrument default)"): rule, timeframe and the params
    without the BODY_PROSE pointers, `instrument` filled with its default (`instruments.arm_instrument`), as canonical
    JSON."""
    from goldbot.instruments import arm_instrument
    params = {k: v for k, v in spec.params.items() if k not in BODY_PROSE}
    params["instrument"] = arm_instrument(spec.params)
    return str(spec.rule), str(spec.timeframe), json.dumps(params, sort_keys=True, default=str)


def sends(arm: Arm, cohort: Collection[str] = ()) -> bool:
    """Whether the row can send an order from this load: `control_mode: broker` (a replay_only row never sends) and no
    load refusal on the row (`entry_refused`: unqualified, hash-refused, kept invalid, demoted), except on a member of
    the account's learning cohort, whose start lifts an unqualified refusal (`exploration_cohort.start`). A retired row
    counts: a cohort can send it again."""
    return arm.spec.control_mode == "broker" and (not arm.spec.entry_refused or arm.arm_id in cohort)


def unlinked_twins(arms: Sequence[Arm], sending: Callable[[Arm], bool]) -> list[tuple[Arm, Arm]]:
    """Each pair of `sending` rows with one `rule_body` in different families (`base_of`): FAMILY-UNLINKED-TWIN."""
    senders = [a for a in arms if sending(a)]
    return [(a, b) for i, a in enumerate(senders) for b in senders[i + 1:]
            if base_of(a) != base_of(b) and rule_body(a.spec) == rule_body(b.spec)]


def check_unlinked_twins(arms: Sequence[Arm], cohort: Collection[str] = ()) -> None:
    """FAMILY-UNLINKED-TWIN (trading-safety ruling on FAMILY-ONE-ORDER 2026-12-07): "families are defined only by
    base_arm, so an unlinked twin would send on the same candidate with its own runaway room". Two sending rows
    (`sends`) on one account with one rule body (`rule_body`) are one family, linked by `base_arm`: a V4 or copy row
    without the link is its own family. Raises ValueError: the block built in code (tests, CI) is refused. The engine's
    loader never gets here with a twin: TWIN-LOAD-DEMOTE (trading-safety M1 2026-12-14), `exploration.config_for`
    demotes both rows to entry_refused first, so the engine and its exits keep running."""
    if pairs := unlinked_twins(arms, lambda a: sends(a, cohort)):
        a, b = pairs[0]
        raise ValueError(f"{a.arm_id} and {b.arm_id}: one rule body (rule, timeframe, params) with no base_arm link, an "
                         f"unlinked twin would send on the same candidate ({TWIN_RULE})")


def _sole_rl_sender(a: Arm, spec: Any) -> str | None:
    """M3 amended (`check_families`): an RL row whose base is not on the account loads only as its family's sole
    sender (`family_problems`), on a non-control spec row with its exact rule body. Why it may not otherwise (a DP row
    never may)."""
    where = f"{a.arm_id}: its base_arm {a.spec.base_arm!r} is not configured on this account"
    if not a.spec.rl_policy:
        return where + " (a DP or GEO row needs its base on the account)"
    if spec is None:
        return where + " and names no spec row"
    if getattr(spec, "role", None) == "control":
        return f"{a.arm_id}: base_arm {a.spec.base_arm!r} is a control row (M3 amended)"
    if (a.spec.rule, a.spec.timeframe, a.spec.params) != (spec.rule, spec.timeframe, spec.params):
        return (f"{a.arm_id}: its rule body (rule, timeframe, params) differs from its base spec row "
                f"{a.spec.base_arm} (M3 amended)")
    return None


def _candidate_close(arm: Arm, s: Pending) -> Any:
    from goldbot.engine import long_bars
    return long_bars.origin(arm.tf, s.bar_ts, s.decision_utc)


def candidate_key(eng: Engine, arm: Arm, s: Pending) -> CandidateKey:
    """The candidate `s` of `arm` as its family sees it: (account, base_arm, decision close, side)."""
    from goldbot.data.timeutil import epoch_ns
    close = pd.DatetimeIndex([pd.Timestamp(_candidate_close(arm, s))])
    return CandidateKey(account_id=str(eng.cfg.account_id), base_arm=base_of(arm),
                        decision_ns=int(epoch_ns(close)[0]), side=int(s.side))


def note_decision(ex: Exploration, key: CandidateKey, arm_id: str, p_send: float, *, sent: bool) -> None:
    """A sender's decision on the candidate: its logged propensity of sending (`exploration.candidate`) and whether it
    sent (a `duplicate`, sent before, is a send). Held on the Exploration as long as the queue it orders (both in
    memory: a restart loses them together; the claim is what outlives it), forgotten DECIDED_KEEP_S after the decision
    close."""
    book = ex.family_decided
    book.setdefault(key, {})[arm_id] = (float(p_send), bool(sent))
    cut = key.decision_ns - DECIDED_KEEP_S * 1_000_000_000
    for k in [k for k in book if k.decision_ns < cut]:
        del book[k]


def higher_refusal(ex: Exploration, arm: Arm, key: CandidateKey) -> tuple[str | None, float]:
    """Card 7: "A sender decides only after every higher sender on that candidate has recorded its decision in the
    same pass; a higher sender whose decision is missing or unknown counts as sending -> lower sender refused (fail
    closed)": (refusal or None, P(no higher sender sent|x)). Quant review 2 (amendment 2026-12-01): at most one sender
    sends, so that is 1 - the sum over higher senders of their logged propensities, clamped at 0 (a lower sender's
    logged propensity is already joint, so a product would count the higher senders twice). A
    higher sender that sent refuses the lower one `candidate_claimed:<it>` without reading the claim (its order may
    predate the claim table). A higher member whose rule does not run (`exploration.silent`, deregistered) can send
    nothing and is passed over; any claim it wrote is still read by the caller."""
    from goldbot.engine.exploration import silent
    seen = ex.family_decided.get(key, {})
    sent_p = 0.0
    for h in members(ex.arms, key.base_arm):
        if rank(h) >= rank(arm):
            break
        if h.arm_id not in seen:
            if silent(ex, h.arm_id) or h.arm_id in ex.deregistered:
                continue
            return UNDECIDED + h.arm_id, 0.0
        p_send, sent = seen[h.arm_id]
        sent_p += p_send
        if sent:
            return CLAIMED + h.arm_id, max(0.0, 1.0 - sent_p)
    return None, max(0.0, 1.0 - sent_p)


def joint_mu(eng: Engine, ex: Exploration, arm: Arm, s: Pending, mu: float, pid: str) -> float:
    """Quant review 1 (amendment 2026-12-01): a lower sender refused by its own policy, before the family block, logs
    its own propensity x P(no higher sender sent) (`higher_refusal` has no side effect; undecided gives 0; unreadable
    gives 0, never overstated). A pyramid add is no family candidate: its own propensity."""
    if s.group_id is not None:
        return mu
    try:
        _, p_none = higher_refusal(ex, arm, candidate_key(eng, arm, s))
    except Exception as exc:                  # noqa: BLE001 - unknown: propensity 0 (never overstated)
        log.warning("%s: higher senders of %s unread (%s): propensity 0", arm.arm_id, pid, type(exc).__name__)
        return 0.0
    return mu * p_none


def waits_on_higher(ex: Exploration, s: Pending, waiting: Iterable[Pending]) -> bool:
    """A lower sender's signal stays queued while a higher sender's signal on the same candidate is queued and not due
    yet (the higher decides first)."""
    arm = ex.arms[s.arm_id]
    if s.group_id is not None or not in_family(ex, arm):
        return False
    me = (base_of(arm), _candidate_close(arm, s), s.side)
    return any(w.group_id is None and (o := ex.arms.get(w.arm_id)) is not None and rank(o) < rank(arm)
               and (base_of(o), _candidate_close(o, w), w.side) == me for w in waiting)


def claimed_by(db: Database, key: CandidateKey) -> str | None:
    """The arm holding the candidate's claim, None when unclaimed. Raises when the table cannot be read."""
    with db.connection() as conn:
        row = conn.execute("SELECT arm_id FROM candidate_claims WHERE account_id = ? AND base_arm = ? AND "
                           "decision_ns = ? AND side = ?",
                           (key.account_id, key.base_arm, key.decision_ns, key.side)).fetchone()
    return None if row is None else str(row[0])


def claim(db: Database, key: CandidateKey, arm_id: str, client_order_id: str) -> None:
    """Card 7: "The sending sender writes a candidate claim (SQLite, same transaction as its client-id persist, before
    the send)." The client id is persisted to the orders snapshot file (`Engine._orders_record`), which no SQLite
    transaction spans, so the claim commits in its own write transaction just before it: a crash between them leaves a
    claim with no order, which the card says stands. Raises CandidateClaimed with the holder when the candidate is
    claimed already; any other failure propagates (nothing is sent)."""
    from goldbot.db.connection import now_ns
    try:
        with db.write() as conn:
            conn.execute("INSERT INTO candidate_claims (account_id, base_arm, decision_ns, side, arm_id, "
                         "client_order_id, claimed_ns) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (key.account_id, key.base_arm, key.decision_ns, key.side, arm_id, client_order_id,
                          now_ns()))
    except sqlite3.IntegrityError:
        raise CandidateClaimed(claimed_by(db, key) or "unknown") from None


def family_room(hwm: float, ids: Iterable[str], *, lost: Mapping[str, float], held: Mapping[str, float | None],
                in_flight: bool, cost: float) -> float | None:
    """Card 7: "realised loss today + open risk at stops + this trade's loss and round trip of base, DP and RL together
    within ONE ARM_RUNAWAY_FRAC room of the closed-balance high-water mark, on every account; ADR 0097 `free` does not
    lift it. Unknown open risk of a member, or its in-flight order -> refused `open_risk_unknown`": what this order may
    lose at its stop, or None (refused)."""
    from goldbot.engine import exploration
    if in_flight:
        return None
    total = 0.0
    for a in ids:
        h = held.get(a, 0.0)
        if h is None:
            return None
        total += float(lost.get(a, 0.0)) + float(h)
    return exploration.ARM_RUNAWAY_FRAC * hwm - total - cost


def _member_tags(ex: Exploration, arm: Arm, *, others: bool) -> set[str]:
    from goldbot.engine.exploration import PREFIX
    return {PREFIX + a.arm_id for a in members(ex.arms, base_of(arm)) if not (others and a.arm_id == arm.arm_id)}


def family_in_flight(eng: Engine, ex: Exploration, arm: Arm) -> bool:
    """A family member's order is still sending or ambiguous (its open risk is unknown)."""
    from goldbot.engine import unconfirmed
    tags = _member_tags(ex, arm, others=False)
    return any(o.agent_id in tags and o.status in ("sending", unconfirmed.AMBIGUOUS) for o in eng._orders.values())


def family_netting_refusal(eng: Engine, ex: Exploration, arm: Arm) -> str | None:
    """Card 7 "Netting: a family member's open position or in-flight order refuses any other member's new order
    (`family_netting_second_order`)", on a netting host (`exploration._nets`; G3: netting hosts are refused, not
    deferred, so that one policy never modifies another's volume). The arm's own positions are its max_open's."""
    from goldbot.engine import unconfirmed
    from goldbot.engine.exploration import _nets
    if not in_family(ex, arm) or not _nets(eng, ex):
        return None
    tags = _member_tags(ex, arm, others=True)
    busy = any(t.agent_id in tags for t in eng.open.values()) or any(
        o.agent_id in tags and o.status in ("sending", unconfirmed.AMBIGUOUS) for o in eng._orders.values())
    return FAMILY_NETTING if busy else None


class StopOwnerConflict(RuntimeError):
    """Two policies claimed one ticket's stop (G3: "Exactly one stop-mover per ticket, asserted")."""


def stop_mover(arm: Arm) -> str | None:
    """G3: the one policy that may move this arm's tickets' stops. A DP ticket's stop is xl-v1's once it is signed for
    DP, and nobody's before (template 0's bracket stands, section 2.4); an H-80 runner's is its trail; any other arm's
    stop is never moved by a policy (the pyramid moves its own group's units, `exploration_pyramid`, never a DP
    arm's: refused at load). An RL ticket has no mover at all (rl-v1 card 7: "`<ARM>RL` tickets have no mover:
    template 0 only, no H-80 trail, no xl-v1"). A GEO ticket's is geo-v1's tighten-only template mover (geo-v1 section
    1.5: "a new mover `geo-v1` ... which only ratchets"), never the H-80 trail."""
    if arm.spec.geo_policy:
        return GEO_MOVER
    if arm.spec.rl_policy:
        return None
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
        if arm.spec.policy_row and arm.adds > 0:
            raise StopOwnerConflict(f"{arm.arm_id}: a deep_policy, rl_policy or geo_policy arm with pyramid adds has "
                                    "two stop-movers")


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
    from goldbot.engine import cost_probe
    if eng.cfg.mode != "demo" or not cost_probe.demo_now(eng) or eng.gate.real_money(st=eng.state):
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
