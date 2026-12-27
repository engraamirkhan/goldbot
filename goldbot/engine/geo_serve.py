"""geo-v1 serving (architecture 2026-12-11, slice S3; plan "Build geo-v1: one LightGBM model, net of costs, over the 40
features x 8 fixed exit templates + skip. It picks stop, target and trail per trade, skips a trade when the 20th
percentile of the best template is < 0, and may only scale size DOWN (0.25-1, stop never widened)"). Demo only.

Topology (section 1): geo-v1 serves through `<ARM>GEO` learning rows (`research.arms.Arm.geo_policy`), the fourth
sender of the base arm's family (`exit_policy.SENDERS`: base, DP, RL, GEO), so the base arm's evidence stays clean,
the learning loss cap counts every GEO fill and the claim, family room and netting refusal are DP's, unchanged. No
file under goldbot/risk changes: the GEO order is a `deep_policy` Intent carrying f as `size_scale` (the RiskGate's
demo-at-check, stop-cap recheck and [0.25, 1] clamp, gate.py), and `RiskGate.check` stays the only path to an order.

The engine calls four things (engine/exploration.py keeps only the hooks):

* `waits(eng, ex, s, now)` beside `shadow_scoring.gate_waits`: holds a GEO signal for its decision vector at most
  GATE_WAIT_S, through the scorer's own prewarm (never starts a scorer).
* `decide(eng, ex, ps, arm, s, pid, applied) -> GeoRung` beside the DP and RL blocks, before sizing: the demo fence
  (section 4: "not demo now" sends nothing), the model and its suspension read fail closed, then the decision, written
  once to `geo_decisions` keyed by the candidate id BEFORE the claim (section 1.4: "A restart replays the recorded
  decision and never redraws it"). The rung's stop and target replace the arm's for every room, cap and loss check.
* `intent(eng, intent, rung)` at the Intent: the chosen bracket through `exit_policy.feasible` against
  `RiskGate.max_stop_distance` (no ADR 0097 demo exception; above it: `geo_stop_above_cap`, never wider), then
  `deep_policy=True, size_scale=f`.
* `trail(eng, ex, complete, close_ts)` from `exploration.trail`: the `geo-v1` stop-mover, a pure function of the 1m
  bars, the fill and the recorded template (section 1.5: "It needs no model, so a suspended or unloaded model never
  affects an open trade's exit"), out through `Engine._tighten_stop`, a ratchet: never loosened, never removed.

Guarantees (each with a named test in tests/test_geo_serve.py):

* Stops are never widened (reading 1): a template whose stop is wider than the arm's own (template 0) is removed before
  it is scored or drawn (`brackets`), and the mover only tightens.
* The lot never rises: the GEO Intent's lot ceiling is the minimum lot (`intent`), never above the arm's lot.
* Size only scales down: f = clamp(sigma_ref / sigma_hat, 0.25, 1), sigma_hat from the chosen template's q20..q80
  (`Z80`); PSI drift on a model column caps it at 0.5 (reading 7).
* Fails closed (section 4): a missing or unreadable pointer, an artifact that fails to load, a sha mismatch, a model
  over the 40-column cap, a suspended model or an unreadable suspension, an unreadable or unwritable decision table,
  no vector by the deadline, a failed or non-finite score, no serving object, or not demo now: the GEO row sends
  nothing (`geo_off:<why>`, WARN, counted in `GeoServe.counts`). Open trades (their SL/TP at the broker and the
  mover) and the base arm are unaffected.
* Before the history PASS (reading 5) every GEO decision is written and journalled and nothing is sent
  (`geo_shadow`).
* A SHADOW pointer (quant ruling 2026-12-11, the bootstrap) scores every GEO candidate outside the split (branch model,
  p_action 1, `shadow_choice`), logs its model_sha and sends nothing, sizes nothing and moves no stop, even under the
  history PASS (`geo_shadow`); only its promotion to CHAMPION lets the split send.
* Real money never serves it: `load` refuses an account that is not demo, not `geo_policy` or not icm (reading 6),
  `ops.accounts` refuses `geo_policy` at load off demo and off icm, the engine checks demo at every decision and the
  RiskGate refuses a `deep_policy` Intent off demo at check time.
* Exits are never gated: nothing here touches a close, a time exit or a protective stop beyond tightening it.

Propensities (section 5, "Demo forward read"): the served split is MODEL_P model, CONTROL_P template 0 (f = 1) and
RANDOM_P a uniform feasible template (f = 1), drawn from the candidate's sha-seeded `draws`; PASS_THROUGH of the model's
skips are sent anyway. Each decision logs P(send | x) (`p_send`, multiplied into the candidate's mu) and P(its action |
x) (`p_action`).

S1 (`research/geo_v1.py`) and S2 (`research/geo_store.py`) land in parallel; this module reads them only through the
`GeoModel` and `GeoStore` protocols below, which the wiring (S4) adapts. The template table is
`research/geo_templates.py`, shared with the labeller so train and serve use one rule.
"""
from __future__ import annotations

import hashlib
import logging
import math
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, Protocol
from weakref import WeakKeyDictionary

import pandas as pd

from goldbot.base import FrozenRecord
from goldbot.data.timeutil import epoch_ns
from goldbot.engine import exit_policy
from goldbot.engine.exit_guard import each
from goldbot.research.geo_constants import LOOP
from goldbot.research.geo_templates import ATR_COLUMN, TEMPLATES, bracket, stop_level_r
from goldbot.risk import sizing

if TYPE_CHECKING:
    from goldbot.engine.exploration import Arm, Exploration, Pending
    from goldbot.engine.runner import Engine
    from goldbot.engine.store import OpenTrade
    from goldbot.risk.gate import Intent

log = logging.getLogger("goldbot.geo_serve")

SPEC_VERSION = "geo-v1"
GEO_MOVER = exit_policy.GEO_MOVER
OFF = "geo_off:"                   # + why: serving failed closed (WARN, counted); propensity 0
SKIP = exit_policy.GEO_SKIP        # + model sha: the model's skip, not passed through; the candidate keeps P(send)
SHADOW = "geo_shadow"              # before the history PASS: the decision is written, nothing is sent
STOP_CAP = "geo_stop_above_cap"    # the chosen stop above `RiskGate.max_stop_distance`: refused, never sent wider
NOT_LEARNING = "geo_not_learning"  # a GEO row that is not role: learning (refused at load; a backstop)
IN_COHORT = "geo_in_cohort"        # a GEO row in the learning cohort (refused at load; a backstop)
# the GEO refusals that are neither `geo_off:` (operational) nor `geo_skip:` (the model's skip): deterministic, so
# research/rl_reward.py classes them masks (the action did not exist)
GEO_REFUSALS = (SHADOW, STOP_CAP, NOT_LEARNING, IN_COHORT)
SERVING_BROKERS = frozenset({"icm"})   # reading 6: vantage rows train only, until lane 1 records their controls
PASS_VERDICT = "PASS"              # the history gate's verdict that lets a GEO row send (research/geo_v1 `GateRead`)
MODEL_P, CONTROL_P, RANDOM_P = LOOP.model_p, LOOP.control_p, LOOP.random_p    # section 5 served split (loop_sha)
PASS_THROUGH = 0.10                # section 5: "10 % pass-through of model skips"
F_MIN = sizing.SIZE_SCALE_MIN      # the RiskGate clamps with the same floor
PSI_F_CAP = 0.5                    # reading 7 / DESIGN "Drift and health": PSI > 0.25 sizes down to 50 %
Z80 = 0.8416212335729143           # the standard normal's 80th percentile: q80 - q20 = 2 x Z80 x sigma
RELOAD_S = 60.0                    # the pointer and the artifact are re-read at most this often (promote, revert)
WARN_EVERY_S = 300.0               # one WARN per reason per serving object in this time

Branch = Literal["model", "control", "random"]
Vector = Mapping[str, Any]
VectorOf = Callable[["Engine", "Exploration", "Arm", "Pending"], "Vector | None"]


# ---------------------------------------------------------------------------------------------- the S1 / S2 contracts
class TemplateScore(FrozenRecord):
    """The model's read of one template for one candidate, net R: the mean head and the q20 / q80 quantile heads."""
    template: int
    mean: float
    q20: float
    q80: float


class GeoModel(Protocol):
    """The served model (S1's `GeoBoosters`, loaded by S2's `geo_store.load`, sha256 verified)."""
    model_sha: str
    columns: tuple[str, ...]           # every input column, the action columns included (the 40-feature cap)
    sigma_ref: float                   # the reference dispersion f is scaled against (R)

    def score(self, features: Vector, *, arm_id: str, tf: str, side: int,
              templates: Sequence[int]) -> Sequence[TemplateScore]: ...


class GeoPointer(FrozenRecord):
    """The serving pointer (S2's `geo_serving`, or `geo_shadow` for a SHADOW): the model to serve, its history gate
    verdict (only PASS sends), whether last night's PSI read crossed 0.25 on a model column (caps f at PSI_F_CAP) and
    its state (a `shadow` never sends)."""
    model_sha: str
    verdict: str | None = None
    psi_capped: bool = False
    state: Literal["shadow", "champion"] = "champion"
    held: bool = False                 # the rate tripwire's hold (card section 10a): GEO rows serve G0, send nothing


class GeoDecision(FrozenRecord):
    """One candidate's decision as written to `geo_decisions` (write-once, keyed by the candidate id) and replayed after
    a restart. `template` None is a skip; stop and target are price distances from the entry."""
    candidate_id: str
    account_id: str
    arm_id: str
    base_arm: str
    model_sha: str
    spec_version: str = SPEC_VERSION
    branch: Branch
    template: int | None
    stop_usd: float | None
    target_usd: float | None
    size_scale: float
    keep: bool                         # the model's own verdict on its best template (q20 >= 0)
    sends: bool
    explored: bool                     # a model skip sent as a pass-through sample
    p_send: float                      # P(the candidate is sent | x)
    p_action: float                    # P(this action | x): the template sent, or the skip
    mean: float | None = None          # the model's best template's heads
    q20: float | None = None
    q80: float | None = None
    shadow: bool                       # written before the history PASS or under a SHADOW pointer: never sent
    decision_ns: int
    written_ns: int
    pointer: Literal["champion", "shadow"] = "champion"   # the pointer's state when decided


class GeoStore(Protocol):
    """What geo-v1 serving reads and writes (S2's `geo_store`, aux migration 56). Every method raises when its table
    cannot be read or written; the caller fails closed."""

    def serving(self) -> GeoPointer | None: ...

    def load(self, model_sha: str) -> GeoModel: ...

    def suspended(self, model_sha: str) -> bool: ...

    def decision(self, candidate_id: str) -> GeoDecision | None: ...

    def put_decision(self, d: GeoDecision) -> GeoDecision:
        """Write once (INSERT, never UPDATE): returns the stored row, which is the earlier one when it existed."""
        ...


class Choice(FrozenRecord):
    """`choose`'s answer for one candidate."""
    branch: Branch
    template: int | None
    sends: bool
    keep: bool
    explored: bool
    size_scale: float
    p_send: float
    p_action: float
    mean: float | None = None
    q20: float | None = None
    q80: float | None = None


class GeoRung(FrozenRecord):
    """A GEO row's answer: its decision (None when it failed closed before one) and the refusal (None: send)."""
    decision: GeoDecision | None = None
    refusal: str | None = None

    @property
    def kept(self) -> bool:
        """The model kept it (evidence `model_kept`); a control, random or pass-through send is not kept."""
        d = self.decision
        return d is not None and d.branch == "model" and d.keep and not d.explored

    @property
    def explored(self) -> bool:
        return self.decision is not None and self.decision.explored

    @property
    def size_scale(self) -> float:
        """The f the Intent carries (1.0 without a decision); the realised f after lot rounding is the gate's."""
        return self.decision.size_scale if self.decision is not None else 1.0


# ---------------------------------------------------------------------------------------------- pure policy
def draws(candidate_id: str) -> tuple[float, float, float]:
    """The candidate's three seeded uniforms in [0, 1): the branch, the random template and the pass-through (SHA-256
    of a geo-salted id, independent of every other draw in the engine), so research recomputes them."""
    h = hashlib.sha256(f"geo_v1|{candidate_id}".encode()).hexdigest()
    return tuple(int(h[i * 13:(i + 1) * 13], 16) / float(16 ** 13) for i in range(3))  # type: ignore[return-value]


def brackets(*, arm_stop: float, arm_target: float, atr: float | None) -> dict[int, tuple[float, float]]:
    """The feasible templates' (stop, target), price distances: template 0 (the arm's own) and every template whose
    stop is within the arm's own stop (reading 1: "Stop never widened"); none can be built without a finite ATR."""
    out: dict[int, tuple[float, float]] = {}
    for t in TEMPLATES:
        b = bracket(t, arm_stop=arm_stop, arm_target=arm_target, atr=atr)
        if b is None or not (math.isfinite(b[0]) and b[0] > 0 and math.isfinite(b[1])):
            continue
        if t.index == 0 or b[0] <= float(arm_stop) + 1e-9:
            out[t.index] = b
    return out


def _f(best: TemplateScore, sigma_ref: float, f_cap: float) -> float:
    """f = clamp(sigma_ref / sigma_hat, F_MIN, 1), at most f_cap: only ever down."""
    sigma = (best.q80 - best.q20) / (2.0 * Z80)
    f = sigma_ref / sigma if sigma > 0 else 1.0
    return max(F_MIN, min(1.0, f_cap, f))


def choose(scores: Mapping[int, TemplateScore], feasible: Mapping[int, tuple[float, float]],
           u: tuple[float, float, float], *, sigma_ref: float, f_cap: float = 1.0) -> Choice:
    """Section 5's served policy on one candidate. The model's action: the feasible scored template with the highest
    mean (a tie to the lower index), kept when its q20 >= 0, else skipped (PASS_THROUGH of the skips sent anyway).
    The branch: u[0] < MODEL_P the model, < MODEL_P + CONTROL_P template 0, else a uniform feasible template (u[1]).
    P(a | x) = MODEL_P x [a = best] x (1 kept, PASS_THROUGH skipped) + CONTROL_P x [a = 0] + RANDOM_P / n."""
    scored = {t: v for t, v in scores.items() if t in feasible}
    if not scored or 0 not in feasible:
        raise ValueError("geo-v1: no feasible scored template")
    best = max(scored, key=lambda t: (scored[t].mean, -t))
    b = scored[best]
    keep = b.q20 >= 0.0
    n = len(feasible)
    m_best = 1.0 if keep else PASS_THROUGH

    def p(a: int) -> float:
        return MODEL_P * m_best * (a == best) + CONTROL_P * (a == 0) + RANDOM_P / n

    p_send = 1.0 if keep else CONTROL_P + RANDOM_P + MODEL_P * PASS_THROUGH
    heads = {"mean": b.mean, "q20": b.q20, "q80": b.q80}
    flat = max(F_MIN, min(1.0, f_cap))
    if u[0] < MODEL_P:
        if keep or u[2] < PASS_THROUGH:
            return Choice(branch="model", template=best, sends=True, keep=keep, explored=not keep,
                          size_scale=_f(b, sigma_ref, f_cap), p_send=p_send, p_action=p(best), **heads)
        return Choice(branch="model", template=None, sends=False, keep=False, explored=False, size_scale=1.0,
                      p_send=p_send, p_action=MODEL_P * (1.0 - PASS_THROUGH), **heads)
    if u[0] < MODEL_P + CONTROL_P:
        return Choice(branch="control", template=0, sends=True, keep=keep, explored=False, size_scale=flat,
                      p_send=p_send, p_action=p(0), **heads)
    a = sorted(feasible)[min(int(u[1] * n), n - 1)]
    return Choice(branch="random", template=a, sends=True, keep=keep, explored=False, size_scale=flat,
                  p_send=p_send, p_action=p(a), **heads)


def shadow_choice(scores: Mapping[int, TemplateScore], feasible: Mapping[int, tuple[float, float]], *,
                  sigma_ref: float) -> Choice:
    """A SHADOW pointer's decision (quant ruling 2026-12-11): the model's own action on every candidate, outside the
    split (branch model, p_action 1, p_send 0): its best feasible template when q20 >= 0, else a skip. It never
    sends, sizes (size_scale 1.0, unused) or explores; sigma_ref is kept for the call shape only."""
    del sigma_ref
    scored = {t: v for t, v in scores.items() if t in feasible}
    if not scored or 0 not in feasible:
        raise ValueError("geo-v1: no feasible scored template")
    best = max(scored, key=lambda t: (scored[t].mean, -t))
    b = scored[best]
    keep = b.q20 >= 0.0
    return Choice(branch="model", template=best if keep else None, sends=False, keep=keep, explored=False,
                  size_scale=1.0, p_send=0.0, p_action=1.0, mean=b.mean, q20=b.q20, q80=b.q80)


# ---------------------------------------------------------------------------------------------- the serving object
def scorer_vector(eng: Engine, ex: Exploration, arm: Arm, s: Pending) -> Vector | None:
    """The candidate's decision vector as the shadow scorer built it off the tick (`ShadowScorer.cached`, the same
    (timeframe, decision) key as the model gate's); None when not built (never builds here)."""
    from goldbot.engine import long_bars
    sc = getattr(ex, "shadow_scorer", None)
    if sc is None:
        return None
    decision = pd.Timestamp(long_bars.origin(arm.tf, s.bar_ts, s.decision_utc)).tz_convert("UTC")
    _, snap = sc.cached(arm.tf, int(decision.value))
    return None if snap is None else snap.features


class GeoServe:
    """The account's geo-v1 serving: the store, the model behind the pointer (re-read every RELOAD_S), the vector
    reader and the off-reason counts health reads. Built by `load` (the engine service, S4); `Exploration.geo`."""

    def __init__(self, store: GeoStore, account_id: str, *, vector: VectorOf | None = None,
                 reload_s: float = RELOAD_S, clock: Callable[[], float] = time.monotonic) -> None:
        self.store = store
        self.account_id = account_id
        self.vector: VectorOf = vector if vector is not None else scorer_vector
        self.reload_s, self.clock = reload_s, clock
        self._at: float | None = None
        self._state: tuple[GeoModel | None, GeoPointer | None, str] = (None, None, "not_read")
        self._warned: dict[str, float] = {}
        self.counts: Counter[str] = Counter()

    @property
    def on(self) -> bool:
        return self.state()[0] is not None

    def state(self) -> tuple[GeoModel | None, GeoPointer | None, str]:
        """(model, pointer, "ok"), or (None, pointer or None, the first failing check); re-read every reload_s."""
        now = self.clock()
        if self._at is None or now - self._at >= self.reload_s:
            self._state, self._at = self._read(), now
        return self._state

    def _read(self) -> tuple[GeoModel | None, GeoPointer | None, str]:
        try:
            ptr = self.store.serving()
        except Exception:                     # noqa: BLE001 - fail closed: nothing served
            return None, None, "pointer_unreadable"
        if ptr is None:
            return None, None, "no_pointer"
        try:
            model = self.store.load(ptr.model_sha)
        except Exception as exc:              # noqa: BLE001 - fail closed: nothing served
            return None, ptr, f"artifact:{type(exc).__name__}"
        if getattr(model, "model_sha", None) != ptr.model_sha:
            return None, ptr, "sha_mismatch"
        try:
            from goldbot.research.model import check_feature_cap
            check_feature_cap(list(model.columns))
        except Exception:                     # noqa: BLE001 - over the cap or unreadable: never served
            return None, ptr, "column_cap"
        if not (math.isfinite(float(model.sigma_ref)) and float(model.sigma_ref) > 0):
            return None, ptr, "bad_sigma_ref"
        return model, ptr, "ok"

    def off(self, why: str) -> GeoRung:
        """Fail closed: counted, WARN at most once per WARN_EVERY_S per reason."""
        self.counts[why] += 1
        now = self.clock()
        if now - self._warned.get(why, -math.inf) >= WARN_EVERY_S:
            self._warned[why] = now
            log.warning("geo-v1 sends nothing on %s (%s%s); open trades and the base arm go on", self.account_id,
                        why, ": the account is not demo now" if why == "not_demo" else "")
        return GeoRung(refusal=OFF + why)


def load(account: Any, store: GeoStore, *, vector: VectorOf | None = None) -> GeoServe:
    """The account's serving object. Refused (ValueError) unless the account is demo, sets `geo_policy` and is icm:
    real money never serves geo-v1 whatever the config says. A model that does not load is geo off (WARN), never an
    error: the engine and every other arm go on."""
    if getattr(account, "mode", None) != "demo":
        raise ValueError(f"geo-v1 never serves real money: {account.account_id} is mode {account.mode}")
    if not getattr(account, "geo_policy", False):
        raise ValueError(f"geo_policy is off on {account.account_id}")
    if account.broker not in SERVING_BROKERS:
        raise ValueError(f"geo-v1 serves icm accounts only (reading 6), not {account.broker}")
    serve = GeoServe(store, str(account.account_id), vector=vector)
    _, _, why = serve.state()
    if why != "ok":
        log.warning("geo-v1 not served on %s (%s): GEO rows send nothing", account.account_id, why)
    return serve


# ---------------------------------------------------------------------------------------------- engine hooks
def permitted(eng: Engine, ex: Exploration) -> str | None:
    """Section 4 at every decision: `cfg.mode == "demo"`, `risk.gate.is_demo` read now and not real money, and an icm
    account (reading 6). None when geo-v1 may act; else the reason."""
    from goldbot.engine import cost_probe
    if eng.cfg.mode != "demo" or not cost_probe.demo_now(eng) or eng.gate.real_money(st=eng.state):
        return "not_demo"
    if ex.broker not in SERVING_BROKERS:
        return "broker"
    return None


def waits(eng: Engine, ex: Exploration, s: Pending, now: pd.Timestamp) -> bool:
    """True while a GEO signal should stay queued for its vector (at most GATE_WAIT_S after its bar close), through the
    running scorer's prewarm of the base arm's key; never starts a scorer, never raises (an error: no wait, and the
    decision then finds no vector: `geo_off:no_vector`)."""
    from goldbot.engine import long_bars, shadow_scoring
    try:
        arm = ex.arms[s.arm_id]
        serve: GeoServe | None = getattr(ex, "geo", None)
        sc = getattr(ex, "shadow_scorer", None)
        if not arm.spec.geo_policy or serve is None or serve.vector is not scorer_vector or sc is None \
                or s.group_id is not None or now >= s.bar_ts + pd.Timedelta(seconds=shadow_scoring.GATE_WAIT_S):
            return False
        decision = pd.Timestamp(long_bars.origin(arm.tf, s.bar_ts, s.decision_utc)).tz_convert("UTC")
        return bool(sc.prewarm(exit_policy.base_of(arm), arm.tf, decision, eng.bars_1m,
                               deadline=s.bar_ts + pd.Timedelta(seconds=shadow_scoring.GATE_WAIT_S), geo=True))
    except Exception as exc:                  # noqa: BLE001 - never holds an entry on an error
        log.warning("geo-v1: no vector wait for %s (%s)", s.arm_id, type(exc).__name__)
        return False


def decide(eng: Engine, ex: Exploration, ps: Any, arm: Arm, s: Pending, pid: str,
           applied: dict[str, Any]) -> GeoRung:
    """A GEO row's pre-sizing decision in `exploration._send` (module docstring). Journals the decision into `applied`
    and multiplies the candidate's propensity `ps.mu` by P(send | x) when it sends or the model skipped it (x P(no
    higher sender sent) for the skip, refused before the family block). Never raises."""
    try:
        rung = _decide(eng, ex, arm, s, pid)
    except Exception as exc:                  # noqa: BLE001 - fail closed: nothing sent, the engine continues
        log.warning("geo-v1 decision of %s failed (%s): nothing sent", pid, type(exc).__name__)
        rung = GeoRung(refusal=OFF + "error")
    applied.update(journal(rung))
    d = rung.decision
    if d is not None and (rung.refusal is None or rung.refusal.startswith(SKIP)):
        from goldbot.engine.exploration import PI_RANDOM
        mu = (ps.mu if ps.mu is not None else PI_RANDOM) * d.p_send
        ps.mu = mu if rung.refusal is None else exit_policy.joint_mu(eng, ex, arm, s, mu, pid)
    return rung


def _decide(eng: Engine, ex: Exploration, arm: Arm, s: Pending, pid: str) -> GeoRung:
    serve: GeoServe | None = getattr(ex, "geo", None)
    if (why := permitted(eng, ex)) is not None:
        return serve.off(why) if serve is not None else _unwired(ex, arm, why)
    if serve is None:
        return _unwired(ex, arm, "not_loaded")
    from goldbot.engine import exploration_cohort
    if arm.spec.role != "learning":            # refused at load; again here (a row edited in memory)
        return GeoRung(refusal=NOT_LEARNING)
    if arm.arm_id in exploration_cohort.members(ex):
        return GeoRung(refusal=IN_COHORT)
    if s.group_id is not None:                 # a GEO row never pyramids (refused at load): a backstop
        return serve.off("pyramid_add")
    model, ptr, why = serve.state()
    if model is None or ptr is None:
        return serve.off(why)
    if ptr.held:                               # the rate tripwire: no decision, nothing sent, the base arm goes on
        return serve.off("rate_hold")
    try:
        if serve.store.suspended(model.model_sha):
            return serve.off("suspended")
    except Exception:                         # noqa: BLE001 - fail closed
        return serve.off("suspension_unreadable")
    try:
        recorded = serve.store.decision(pid)
    except Exception:                         # noqa: BLE001 - fail closed: a decision may exist that we cannot see
        return serve.off("decisions_unreadable")
    if recorded is not None:
        # section 1.4: replayed, never redrawn; its own model must not be suspended since
        try:
            if recorded.model_sha != model.model_sha and serve.store.suspended(recorded.model_sha):
                return serve.off("suspended")
        except Exception:                     # noqa: BLE001 - fail closed
            return serve.off("suspension_unreadable")
        return _rung(recorded)
    try:
        vec = serve.vector(eng, ex, arm, s)
    except Exception:                         # noqa: BLE001 - no vector: nothing sent
        vec = None
    if vec is None:
        return serve.off("no_vector")
    atr = vec.get(ATR_COLUMN)
    feas = brackets(arm_stop=float(s.stop_usd), arm_target=float(s.target_usd),
                    atr=float(atr) if isinstance(atr, (int, float)) else None)
    try:
        got = model.score(vec, arm_id=exit_policy.base_of(arm), tf=arm.tf, side=int(s.side), templates=tuple(feas))
        scores = {int(x.template): x for x in got}
        if not all(math.isfinite(v) for x in scores.values() for v in (x.mean, x.q20, x.q80)):
            raise ValueError("a non-finite head")
        shadow_ptr = ptr.state == "shadow"
        c = (shadow_choice(scores, feas, sigma_ref=float(model.sigma_ref)) if shadow_ptr else
             choose(scores, feas, draws(pid), sigma_ref=float(model.sigma_ref),
                    f_cap=PSI_F_CAP if ptr.psi_capped else 1.0))
    except Exception:                         # noqa: BLE001 - a corrupt model sends nothing
        return serve.off("score_failed")
    from goldbot.db.connection import now_ns
    from goldbot.engine import long_bars
    close = pd.DatetimeIndex([pd.Timestamp(long_bars.origin(arm.tf, s.bar_ts, s.decision_utc))])
    stop, target = feas[c.template] if c.template is not None else (None, None)
    d = GeoDecision(candidate_id=pid, account_id=serve.account_id, arm_id=arm.arm_id, base_arm=exit_policy.base_of(arm),
                    model_sha=model.model_sha, branch=c.branch, template=c.template, stop_usd=stop, target_usd=target,
                    size_scale=c.size_scale, keep=c.keep, sends=c.sends, explored=c.explored, p_send=c.p_send,
                    p_action=c.p_action, mean=c.mean, q20=c.q20, q80=c.q80,
                    shadow=shadow_ptr or ptr.verdict != PASS_VERDICT, pointer="shadow" if shadow_ptr else "champion",
                    decision_ns=int(epoch_ns(close)[0]), written_ns=now_ns())
    try:
        d = serve.store.put_decision(d)
    except Exception:                         # noqa: BLE001 - unrecorded is unreplayable: nothing sent
        return serve.off("decision_unwritable")
    return _rung(d)


_WARNED: WeakKeyDictionary[Any, dict[tuple[str, str], float]] = WeakKeyDictionary()


def _warn_once(ex: Exploration, key: tuple[str, str], msg: str, *args: Any) -> None:
    """One WARN per (exploration block, key) per WARN_EVERY_S: a misconfigured row never floods the log."""
    seen = _WARNED.setdefault(ex, {})
    now = time.monotonic()
    if now - seen.get(key, -math.inf) >= WARN_EVERY_S:
        seen[key] = now
        log.warning(msg, *args)


def _unwired(ex: Exploration, arm: Arm, why: str) -> GeoRung:
    """No serving object on this engine: nothing sent, a WARN once per arm and reason per WARN_EVERY_S."""
    _warn_once(ex, (arm.arm_id, why), "geo-v1 sends nothing on %s (%s%s): no serving object on this engine",
               arm.arm_id, why, ": the account is not demo now" if why == "not_demo" else "")
    return GeoRung(refusal=OFF + why)


def check_row(acc: Any, spec: Any) -> None:
    """At load (`exploration.config_for`, trading-safety LOW-3): an `<ARM>GEO` row is configured only on a demo icm
    account that sets `geo_policy` (reading 6, section 4). Raises ValueError; any other row passes."""
    if getattr(spec, "geo_policy", False) and not (acc.mode == "demo" and acc.broker in SERVING_BROKERS
                                                   and getattr(acc, "geo_policy", False)):
        raise ValueError(f"{spec.id} on {acc.account_id}: a GEO row loads only on a demo icm account with geo_policy "
                         f"(mode {acc.mode}, broker {acc.broker})")


def _rung(d: GeoDecision) -> GeoRung:
    if d.shadow:
        return GeoRung(decision=d, refusal=SHADOW)
    if not d.sends or d.template is None or d.stop_usd is None or d.target_usd is None:
        return GeoRung(decision=d, refusal=SKIP + d.model_sha[:12])
    return GeoRung(decision=d)


def intent(eng: Engine, it: Intent, rung: GeoRung) -> tuple[Intent, float] | str:
    """Section 1.3: the chosen bracket within `RiskGate.max_stop_distance` (no demo exception; above it STOP_CAP,
    never sent wider), then the Intent as `deep_policy` (the RiskGate refuses it off demo at check time and re-checks
    its own floored stop) carrying f as `size_scale` (never the multiplier), its lot ceiling the minimum lot. Quant
    condition on S1: "net R is measured in units of the arm's own stop at a fixed lot, so geo serving must NEVER raise
    the lot when a template has a tighter stop than the arm's": the arm's lot is never below the minimum lot, so the
    GEO lot is never above the arm's (a growth row's rooms would otherwise buy more lots at the tighter stop). The
    RiskGate stays the only path. Returns (the Intent, d_cap) for the order core's `max_stop` (a stop the gate floors
    past d_cap is refused there too, as on the DP path), or the refusal."""
    d = rung.decision
    if d is None or d.template is None or d.stop_usd is None or d.target_usd is None:
        return OFF + "no_decision"
    out = it.model_copy(update={"deep_policy": True, "size_scale": d.size_scale, "volume_max": it.volume_min})
    d_cap = eng.gate.max_stop_distance(out, eng.state)          # on the Intent that is sent
    if d_cap is None or not exit_policy.feasible([exit_policy.Bracket(template=d.template, stop_usd=d.stop_usd,
                                                                      target_usd=d.target_usd)], d_cap):
        return STOP_CAP
    return out, d_cap


def journal(rung: GeoRung) -> dict[str, Any]:
    """The candidate's geo facts for its decision record."""
    d = rung.decision
    if d is None:
        return {"geo_p_send": 0.0}
    return {"geo_branch": d.branch, "geo_template": d.template, "geo_keep": d.keep, "geo_explored": d.explored,
            "geo_p_send": d.p_send, "geo_p_action": d.p_action, "size_scale": d.size_scale, "geo_shadow": d.shadow,
            "geo_model": d.model_sha[:16], "spec_version": SPEC_VERSION,
            **({"stop_usd": round(d.stop_usd, 4)} if d.stop_usd is not None else {})}      # the GEO stop (INFO-5)


# ---------------------------------------------------------------------------------------------- the geo-v1 mover
def _mid(bars: pd.DataFrame, k: str) -> pd.Series:
    if k in bars.columns:
        return bars[k].astype(float)
    return (bars[f"bid_{k}"].astype(float) + bars[f"ask_{k}"].astype(float)) / 2


def best_r(path: pd.DataFrame, side: int, entry: float, risk: float) -> float:
    """The best favourable excursion in R of the 1m mid bars in `path` (the history replay's `best`)."""
    if path.empty or risk <= 0:
        return -math.inf
    fav = _mid(path, "high").max() if side > 0 else _mid(path, "low").min()
    return float(side * (float(fav) - entry) / risk)


def trail(eng: Engine, ex: Exploration, complete: pd.DataFrame, close_ts: pd.Timestamp) -> None:
    """Every open GEO ticket whose recorded template has a mover (break-even at +1 R, or the ATR trail): its stop in
    force is `geo_templates.stop_level_r` of the best 1m mid excursion since its decision close, at its fill price and
    its template's R (live == history), sent through `Engine._tighten_stop` only when tighter than the stop in force
    (a ratchet). Needs no model: a suspended or unloaded model never changes an open trade's exit; with no serving
    object (nothing to read the template from) the broker's SL and TP stand. A ticket whose decision cannot be read, or
    is missing, has no known trail: an exit fault, so entries are blocked until it reads. Never raises."""
    try:
        _trail(eng, ex, complete, close_ts)
    except Exception as exc:                  # noqa: BLE001 - the server stops stand; retried at the next close
        eng.note_tick_error(exc)
        log.exception("geo-v1 trail failed; the server stops stand, retried at the next close")


def _trail(eng: Engine, ex: Exploration, complete: pd.DataFrame, close_ts: pd.Timestamp) -> None:
    from goldbot.engine.exploration import PREFIX, is_exploration
    mine = []
    for pid, tr in eng.open.items():
        arm = ex.arms.get(tr.agent_id.removeprefix(PREFIX)) if is_exploration(tr.agent_id) else None
        if arm is not None and arm.spec.geo_policy and exit_policy.may_move_stop(arm, GEO_MOVER) \
                and pid not in eng._close_due:
            mine.append((pid, tr))
    if not mine or complete.empty:
        return
    serve: GeoServe | None = getattr(ex, "geo", None)
    # trading-safety LOW-4: the store alone reads the templates, so break-even and the trail run when no serving
    # object loads (`Exploration.geo_store`, wired with or without one)
    store: GeoStore | None = serve.store if serve is not None else getattr(ex, "geo_store", None)
    if store is None:
        _warn_once(ex, ("*", "trail"), "geo-v1: %d GEO ticket(s) open and no store to read: their broker SL/TP stand",
                   len(mine))
    ts = pd.to_datetime(complete["ts_utc"], utc=True)
    moves: dict[int, tuple[int, OpenTrade, float]] = {}

    def level_of(x: tuple[int, OpenTrade]) -> None:
        pid, tr = x
        d = store.decision(tr.client_order_id or "") if store is not None else None
        if d is None:                         # EXIT-FAULT-ESCALATION: a ticket whose trail is not known blocks entries
            raise LookupError("no GEO decision to read: its stop stands, retried at the next close")
        if d.template is None or d.stop_usd is None or tr.open_price is None or d.stop_usd <= 0:
            return
        tpl = TEMPLATES[d.template]
        if tpl.mover == "none":
            return
        entry, risk = float(tr.open_price), float(d.stop_usd)
        # bars opening at or after max(decision close, fill): a price before the fill was never the trade's
        since = pd.Timestamp(d.decision_ns, unit="ns", tz="UTC")
        if tr.opened_utc is not None:
            since = max(since, pd.Timestamp(tr.opened_utc).tz_convert("UTC"))
        level = stop_level_r(tpl, best_r(complete.loc[(ts >= since).to_numpy()], tr.side, entry, risk))
        if level <= -1.0 + 1e-12:
            return                                      # not armed: the entry stop stands
        new = round(entry + tr.side * level * risk, eng.cfg.price_digits)
        if tr.sl is not None and tr.side * (new - tr.sl) <= 1e-9:
            return                                      # never looser than the stop in force
        moves[pid] = (pid, tr, new)
    each(eng, "geo-v1 level", {x[0]: x for x in mine}, level_of, due=moves)
    if not moves:
        return
    positions = eng._read_positions("geo-v1 trails run at the next bar close; the server stops stand")
    if positions is None:
        return
    live = {p.position_id: p for p in positions}

    def step(x: tuple[int, OpenTrade, float]) -> None:
        if (pos := live.get(x[0])) is not None:
            eng._tighten_stop(x[0], x[1], pos, x[2])
    each(eng, "geo-v1 trail", {pid: x for pid, x in moves.items() if pid in live}, step)
    eng._save_orders()


__all__ = ["CONTROL_P", "GEO_MOVER", "MODEL_P", "OFF", "PASS_THROUGH", "RANDOM_P", "SHADOW", "SKIP", "STOP_CAP",
           "Choice", "GeoDecision", "GeoModel", "GeoPointer", "GeoRung", "GeoServe", "GeoStore", "TemplateScore",
           "best_r", "brackets", "check_row", "choose", "decide", "draws", "intent", "journal", "load", "permitted",
           "scorer_vector", "shadow_choice", "trail", "waits"]
