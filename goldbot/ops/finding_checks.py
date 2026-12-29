"""The registered checks of the findings register (config/findings.yaml, goldbot/ops/findings.py; owner 2026-11-20:
"feedback must close itself").

Design rule, as built here: a finding is closed only by a measurement on the brain's own data, never by a status
someone types. Each row of the register names one check below and its parameters; the check returns a verdict:

  pass         the measurement says the finding is fixed (the row reads `closed`)
  fail         it says it is not (the value names the offending accounts, days or arms)
  cant_check   the data is missing or unreadable: never a pass, and past its due date it counts as overdue

A check reads only: aux.db opened read-only, the trade ledger (`goldbot.ops.learning_ledger`), the last health report
(state/health_last.json), files in this checkout, and the GitHub API through a read-only `RepoReader` (the keyring's
github-token; none -> cant_check). Nothing here touches an order, a limit, an arm or a setting. A check that raises is
reported cant_check by the caller (`findings.evaluate`), never a pass.

  controls_to_signal_ratio  A4 / P8: broker-filled random controls per signal (exploration) trade, per account, over
                            the last `days` (cost probes are neither)
  trades_per_day            owner decision 2026-10-30: demo trades a day, every account, each completed weekday of the
                            last `days` inside [min, max]
  bleeding_arms             no arm with mean net R below `max_mean_r` over n >= `min_n` in `days` still trading
  mean_net_r                A1: the book's mean net R over `days` at least `min_mean_r` (too thin: cant_check)
  arms_not_trading          a decided retirement or replay-only switch took effect: no fill of the named arms
  failed_but_filled         A6: exploration sends reported failed that the look-up found filled, at most `max_count`
  learner_outputs           the learner trains: rows in each aux.db output table (models, weights)
  learning_jobs_produce     every learning job's last run produced output under the learning-job output contract
                            (goldbot/ops/learning_contract.py): no WARN (0 rows / weights / published, not_started)
                            unless `allow_warn`, no FAIL (empty, 3 WARNs in a row, a closed spec still scheduled)
  file_exists               a document exists in this checkout (a postmortem, a published ledger)
  file_text                 a regex present in / absent from files of this checkout (a hook, an ADR status, a pin)
  state_field_set           a field of an existing state file is set (the backup's last prune)
  health_ok                 named health checks ok in the last report (fnmatch patterns)
  reconcile_price_ok        no price fault in any account's last feed reconciliation (frozen or wrong closes, an
                            offset) and the quote-age checks ok; a coverage gap (missing minutes) is not one
  github_issue_closed       a numbered issue is closed
  github_update_prs_fresh   no dependency update waits longer than max_days: an open PR, counted from the first of the
                            PRs that replaced each other, or an open Dependabot alert that has a fixed version
  github_path_fresh         a path on the default branch was last changed at most max_days ago (GitHub unreadable:
                            judged on the last date read)
  github_security           repository security features enabled (secret scanning, push protection, Dependabot)
  manual                    a step with no data trail: closed only by a dated entry with evidence in the register
                            (reviewed in its PR); use it only where nothing can be measured
"""
from __future__ import annotations

import fnmatch
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import date
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, Protocol

import pandas as pd
from pydantic import BaseModel, Field, field_validator, model_validator

from goldbot.base import FrozenRecord, Record, UtcTimestamp
from goldbot.config import Settings

if TYPE_CHECKING:
    from goldbot.engine.exploration import ExplorationRecord
    from goldbot.ops.learning_ledger import LearningCloses

Verdict = Literal["pass", "fail", "cant_check"]
VALUE_CHARS = 400
_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


class CheckResult(FrozenRecord):
    verdict: Verdict
    reason: str
    value: str | None = None
    seen_at: UtcTimestamp | None = None               # the date a freshness check read; the next run gets it as last_seen


class RepoReader(Protocol):
    """Read-only GitHub reads (`GitHubIssues` on the brain, a stub in tests)."""

    def issue(self, number: int) -> dict[str, Any]: ...

    def repository(self) -> dict[str, Any]: ...

    def open_pulls(self) -> list[dict[str, Any]]: ...

    def closed_pulls(self) -> list[dict[str, Any]]: ...

    def open_alerts(self) -> list[dict[str, Any]]: ...

    def newest_commit(self, path: str) -> dict[str, Any] | None: ...


class FindingsContext(Record):
    """What the checks read. The trade sources are loaders, called at most once per run (`memo`)."""
    state_dir: Path
    repo_root: Path
    now: UtcTimestamp
    settings: Settings | None = None
    github: Any = None                                 # a RepoReader (GitHubIssues); None: GitHub not read
    closes_loader: Callable[[], Any] | None = None    # -> LearningCloses; default: learning_ledger.read_learning_closes
    records_loader: Callable[[], Any] | None = None   # -> {trade id: ExplorationRecord}; default: trades_ledger.exploration_records
    memo: dict[str, Any] = Field(default_factory=dict)
    last_seen: UtcTimestamp | None = None             # this row's latest `seen_at` of an earlier run

    def closes(self) -> LearningCloses:
        if "closes" not in self.memo:
            if self.closes_loader is not None:
                self.memo["closes"] = self.closes_loader()
            else:
                from goldbot.ops.learning_ledger import read_learning_closes
                self.memo["closes"] = read_learning_closes(self.state_dir, self.now)
        out: LearningCloses = self.memo["closes"]
        return out

    def records(self) -> dict[str, ExplorationRecord]:
        if "records" not in self.memo:
            if self.records_loader is not None:
                self.memo["records"] = self.records_loader()
            else:
                from goldbot.api.trades_ledger import exploration_records
                self.memo["records"] = exploration_records(self.state_dir)
        out: dict[str, ExplorationRecord] = self.memo["records"]
        return out


CheckFn = Callable[[FindingsContext, Any], CheckResult]


class CheckDef(FrozenRecord):
    name: str
    params: type[BaseModel]
    fn: CheckFn


CHECKS: dict[str, CheckDef] = {}


def register(name: str, params: type[BaseModel]) -> Callable[[CheckFn], CheckFn]:
    """Decorator: `fn(ctx, params)` answers rows whose check is `name`, its params validated by `params` at load."""
    def add(fn: CheckFn) -> CheckFn:
        if name in CHECKS:
            raise ValueError(f"finding check {name} is registered twice")
        CHECKS[name] = CheckDef(name=name, params=params, fn=fn)
        return fn
    return add


def parse_params(name: str, params: dict[str, Any]) -> BaseModel:
    """`params` validated for check `name`; ValueError on an unknown check or a bad parameter."""
    spec = CHECKS.get(name)
    if spec is None:
        raise ValueError(f"unknown finding check {name!r} (registered: {', '.join(sorted(CHECKS))})")
    return spec.params.model_validate(params)


def _clip(text: str) -> str:
    return text if len(text) <= VALUE_CHARS else text[: VALUE_CHARS - 3] + "..."


# --------------------------------------------------------------------------------------------- trade-based checks
Kind = Literal["exploration", "control", "cost_probe"]
KINDS: tuple[Kind, ...] = ("exploration", "control", "cost_probe")


def _every_kind() -> list[Kind]:
    return list(KINDS)


def _arm_kinds() -> list[Kind]:
    return ["exploration", "control"]                 # arm trades; a cost probe has no arm


def _window(ctx: FindingsContext, days: int) -> tuple[pd.Timestamp, pd.Timestamp]:
    return ctx.now - pd.Timedelta(days=days), ctx.now


def _unreadable(ctx: FindingsContext) -> CheckResult | None:
    closes = ctx.closes()
    if closes.unreadable:
        return CheckResult(verdict="cant_check", reason=f"trade ledger source unreadable: {', '.join(closes.unreadable)}")
    return None


def _traded(ctx: FindingsContext, days: int) -> list[Any] | CheckResult:
    """The closed trades opened in the last `days`, or cant_check when the ledger is unreadable or holds none: an
    empty window (a weekend, a stopped book, a state dir without trades) is no evidence, never a pass."""
    if (bad := _unreadable(ctx)) is not None:
        return bad
    since, end = _window(ctx, days)
    rows = [c for c in ctx.closes().rows if since <= c.opened_utc < end]
    if not rows:
        return CheckResult(verdict="cant_check", reason=f"no trade opened in the last {days} d")
    return rows


class RatioParams(FrozenRecord):
    max_ratio: float = Field(1.0, gt=0)
    days: int = Field(7, ge=1, le=60)


@register("controls_to_signal_ratio", RatioParams)
def controls_to_signal_ratio(ctx: FindingsContext, p: RatioParams) -> CheckResult:
    """A4 (owner volume decision 2026-10-30, "controls <= 1:1"): per account, broker-filled control trades over signal
    (exploration) trades opened in the window. An account with controls and no signal trade fails; one with neither is
    not judged. Replay-only controls never reach the broker, so they never count."""
    rows = _traded(ctx, p.days)
    if isinstance(rows, CheckResult):
        return rows
    ctrl: Counter[str] = Counter(c.account for c in rows if c.kind == "control")
    sig: Counter[str] = Counter(c.account for c in rows if c.kind == "exploration")
    parts, over = [], []
    for acc in sorted(set(ctrl) | set(sig)):
        ratio = ctrl[acc] / sig[acc] if sig[acc] else float("inf")
        txt = f"{acc} {ctrl[acc]}:{sig[acc]}" + (f" ({ratio:.1f}:1)" if sig[acc] else "")
        parts.append(txt)
        if ratio > p.max_ratio:
            over.append(txt)
    value = "; ".join(parts) or "no trades"
    if over:
        return CheckResult(verdict="fail", value=_clip(value),
                           reason=f"controls:signal over {p.max_ratio:g}:1 in {p.days} d on " + "; ".join(over))
    return CheckResult(verdict="pass", value=_clip(value), reason=f"controls:signal at most {p.max_ratio:g}:1 in {p.days} d")


class PerDayParams(FrozenRecord):
    min: int = Field(..., ge=0)
    max: int = Field(..., ge=1)
    days: int = Field(5, ge=1, le=30)
    kinds: list[Kind] = Field(default_factory=_every_kind)

    @model_validator(mode="after")
    def _band(self) -> PerDayParams:
        if self.min > self.max:
            raise ValueError("min must not exceed max")
        return self


def _weekdays_before(now: pd.Timestamp, n: int) -> list[date]:
    """The `n` completed UTC weekdays before `now`'s day, oldest first."""
    out: list[date] = []
    day = now.normalize() - pd.Timedelta(days=1)
    while len(out) < n:
        if day.dayofweek < 5:
            out.append(day.date())
        day -= pd.Timedelta(days=1)
    return out[::-1]


@register("trades_per_day", PerDayParams)
def trades_per_day(ctx: FindingsContext, p: PerDayParams) -> CheckResult:
    """Owner decision 2026-10-30: 150-250 demo trades a day over every account. Counted by entry (UTC day) over the
    closed trades of the ledger, each of the last `days` completed weekdays; a trade still open is not counted yet (a
    1h/4h hold crossing midnight, a handful at most). A market holiday counts as a day like any other."""
    if (bad := _unreadable(ctx)) is not None:
        return bad
    days = _weekdays_before(ctx.now, p.days)
    first = pd.Timestamp(days[0], tz="UTC")
    per: Counter[date] = Counter(c.opened_utc.date() for c in ctx.closes().rows
                                 if c.kind in p.kinds and c.opened_utc >= first)
    value = ", ".join(f"{d:%m-%d} {per[d]}" for d in days)
    out = [f"{d:%m-%d} {per[d]}" for d in days if not p.min <= per[d] <= p.max]
    if out:
        return CheckResult(verdict="fail", value=value,
                           reason=f"{len(out)} of {len(days)} weekdays outside {p.min}-{p.max} a day: {', '.join(out)}")
    return CheckResult(verdict="pass", value=value, reason=f"every weekday of {len(days)} inside {p.min}-{p.max} a day")


class BleedWaiver(FrozenRecord):
    """A dated, conditional exemption of one (account, arm) from `bleeding_arms`, recorded from a research-director
    ruling. It holds only before `until` and only while the arm's net P&L (in `currency`) on its closed trades opened
    from `since` (the whole ledger, not the check's window) stays above `-max_net_loss`, and no UTC day from
    `max_fills_from` has more than `max_fills_per_day` closed fills (a fill still open counts once it closes). These
    stops are judged on every run, whether or not the arm is under the R floor: a void unexpired waiver fails the
    finding and the value says why. Detective only: nothing here stops the arm; the switch to replay_only is manual."""
    account: str
    arm: str
    since: UtcTimestamp
    until: UtcTimestamp
    max_net_loss: float = Field(..., gt=0)
    max_fills_per_day: int = Field(..., ge=1)
    max_fills_from: UtcTimestamp
    currency: str = "GBP"
    ruling: str = Field(..., min_length=1)

    @model_validator(mode="after")
    def _dates(self) -> BleedWaiver:
        if not self.since < self.until <= self.since + pd.Timedelta(days=31):
            raise ValueError("bleeding_arms waiver: since < until <= since + 31 days")
        if self.max_fills_from < self.since:
            raise ValueError("bleeding_arms waiver: max_fills_from before since")
        return self

    def expired(self, now: pd.Timestamp) -> bool:
        return now >= self.until

    def read(self, rows: list[Any], now: pd.Timestamp) -> tuple[str | None, str]:
        """(void reason or None, a short note of what was read)."""
        if self.expired(now):
            return f"expired {self.until:%Y-%m-%d}", ""
        mine = [c for c in rows if c.account == self.account and c.arm_id == self.arm and self.since <= c.opened_utc < now]
        other = sorted({c.currency for c in mine if c.currency is not None and c.currency != self.currency})
        if other:
            return f"P&L in {', '.join(other)}, not {self.currency}", ""
        blind = sum(c.pnl is None for c in mine)
        if blind:
            return f"net unknown: {blind} closed fill(s) without P&L since {self.since:%Y-%m-%d}", ""
        net = sum(c.pnl for c in mine if c.pnl is not None)
        note = f"net {net:+.2f} {self.currency} since {self.since:%Y-%m-%d}"
        if net <= -self.max_net_loss:
            return f"{note} <= -{self.max_net_loss:.2f}", note
        per_day: Counter[str] = Counter(f"{c.opened_utc:%Y-%m-%d}" for c in mine if c.opened_utc >= self.max_fills_from)
        over = sorted(d for d, k in per_day.items() if k > self.max_fills_per_day)
        if over:
            return f"{per_day[over[0]]} fills on {over[0]} > {self.max_fills_per_day}", note
        return None, note


class BleedParams(FrozenRecord):
    max_mean_r: float = Field(..., le=0)
    min_n: int = Field(..., ge=5)
    days: int = Field(14, ge=1, le=90)
    active_days: int = Field(2, ge=1, le=14)
    kinds: list[Kind] = Field(default_factory=_arm_kinds)
    waivers: list[BleedWaiver] = Field(default_factory=list)

    @model_validator(mode="after")
    def _one_waiver_per_arm(self) -> BleedParams:
        keys = [(w.account, w.arm) for w in self.waivers]
        if len(keys) != len(set(keys)):
            raise ValueError("bleeding_arms: more than one waiver for the same (account, arm)")
        return self


@register("bleeding_arms", BleedParams)
def bleeding_arms(ctx: FindingsContext, p: BleedParams) -> CheckResult:
    """Performance audit 2026-11-20 (leaks 1, 5): no (account, arm) whose mean net R over its trades opened in the
    last `days` is below `max_mean_r` on at least `min_n` trades still trading (an entry in the last `active_days`).
    Censored trades (closed by anything but the arm's own stop, target or hold) and trades without R are left out.
    A `waivers` entry exempts one arm while its own stops hold (BleedWaiver); a void unexpired waiver always fails."""
    rows = _traded(ctx, p.days)
    if isinstance(rows, CheckResult):
        return rows
    ledger = ctx.closes().rows
    reads = {(w.account, w.arm): (w, *w.read(ledger, ctx.now)) for w in p.waivers}
    active_from = ctx.now - pd.Timedelta(days=p.active_days)
    rs: dict[tuple[str, str], list[float]] = defaultdict(list)
    last: dict[tuple[str, str], pd.Timestamp] = {}
    for c in rows:
        if c.kind not in p.kinds or c.arm_id is None:
            continue
        key = (c.account, c.arm_id)
        last[key] = max(last.get(key, c.opened_utc), c.opened_utc)
        if c.r is not None and not c.censored:
            rs[key].append(c.r)
    bleeding, waived = [], []
    for key, vals in sorted(rs.items()):
        mean = sum(vals) / len(vals)
        if len(vals) >= p.min_n and mean < p.max_mean_r and last[key] >= active_from:
            txt = f"{key[1]}@{key[0]} {mean:+.2f} R n {len(vals)}"
            if key in reads and reads[key][1] is None:
                w, _, note = reads[key]
                waived.append(f"{txt} waived to {w.until:%Y-%m-%d} ({w.ruling}; {note})")
            else:
                void = reads[key][1] if key in reads else None
                bleeding.append(txt + (f" (waiver void: {void})" if void else ""))
    # a waiver's own stops fire whatever the R floor says (an arm above the floor, or under min_n, is still stopped)
    flagged = {b.split(" ", 1)[0] for b in bleeding}
    for (acc, arm), (w, void, _) in sorted(reads.items()):
        if void is not None and not w.expired(ctx.now) and f"{arm}@{acc}" not in flagged:
            bleeding.append(f"{arm}@{acc} waiver void: {void}")
    if bleeding:
        return CheckResult(verdict="fail", value=_clip("; ".join(bleeding + waived)),
                           reason=f"{len(bleeding)} arm(s) below {p.max_mean_r:+.2f} R on n >= {p.min_n} still trading"
                                  " or past a waiver's stop")
    return CheckResult(verdict="pass", value=_clip("; ".join([f"{len(rs)} arm(s) read", *waived])),
                       reason=f"no unwaived arm below {p.max_mean_r:+.2f} R on n >= {p.min_n} still trading")


class FilledParams(FrozenRecord):
    days: int = Field(14, ge=1, le=90)
    max_count: int = Field(0, ge=0)


@register("failed_but_filled", FilledParams)
def failed_but_filled(ctx: FindingsContext, p: FilledParams) -> CheckResult:
    """A6 / P4 (finance audit 2026-11-20 N7): exploration sends the broker answered without a fill or a definite
    reject that the look-up then found filled (`resolution` adopted or opened_closed), sent in the window. Cost probes
    are not in this source (4 of the audit's 13)."""
    since, end = _window(ctx, p.days)
    sent = [r for r in ctx.records().values() if since <= r.sent_utc < end]
    if not sent:
        return CheckResult(verdict="cant_check", reason=f"no exploration send in the last {p.days} d")
    hits: Counter[str] = Counter(r.account_id for r in sent if r.resolution in ("adopted", "opened_closed"))
    n = sum(hits.values())
    value = "; ".join(f"{a} {k}" for a, k in sorted(hits.items())) or "none"
    if n > p.max_count:
        return CheckResult(verdict="fail", value=value, reason=f"{n} send(s) reported failed but filled in {p.days} d")
    return CheckResult(verdict="pass", value=value, reason=f"{n} send(s) reported failed but filled in {p.days} d")


class MeanRParams(FrozenRecord):
    min_mean_r: float = 0.0
    min_n: int = Field(100, ge=10)
    days: int = Field(20, ge=1, le=90)
    kinds: list[Kind] = Field(default_factory=_arm_kinds)


@register("mean_net_r", MeanRParams)
def mean_net_r(ctx: FindingsContext, p: MeanRParams) -> CheckResult:
    """Finance audit A1/N1-N3 ("losing, significantly"): the mean net R of the trades of `kinds` opened in the last
    `days`, censored ones and ones without R left out, at least `min_mean_r` on at least `min_n` trades. Fewer than
    `min_n`: cant_check (too thin to call it fixed). A point estimate, not a test: it closes the finding when the book
    stops losing, it does not certify an edge (that stays with the gates)."""
    if (bad := _unreadable(ctx)) is not None:
        return bad
    since, end = _window(ctx, p.days)
    rs = [c.r for c in ctx.closes().rows
          if c.kind in p.kinds and c.r is not None and not c.censored and since <= c.opened_utc < end]
    if len(rs) < p.min_n:
        return CheckResult(verdict="cant_check", value=f"n {len(rs)}", reason=f"{len(rs)} trades in {p.days} d, need {p.min_n}")
    mean = sum(rs) / len(rs)
    value = f"{mean:+.3f} R n {len(rs)}"
    if mean < p.min_mean_r:
        return CheckResult(verdict="fail", value=value, reason=f"mean net R {value} in {p.days} d, under {p.min_mean_r:+.2f}")
    return CheckResult(verdict="pass", value=value, reason=f"mean net R {value} in {p.days} d")


class StoppedParams(FrozenRecord):
    arms: list[str] = Field(..., min_length=1)
    days: int = Field(2, ge=1, le=30)


@register("arms_not_trading", StoppedParams)
def arms_not_trading(ctx: FindingsContext, p: StoppedParams) -> CheckResult:
    """A decided retirement or replay-only switch took effect: no broker fill of the named arms (exploration or
    control) opened in the last `days` while the book traded (no trade at all in the window, a weekend: cant_check)."""
    rows = _traded(ctx, p.days)
    if isinstance(rows, CheckResult):
        return rows
    want = set(p.arms)
    hits: Counter[str] = Counter(c.arm_id for c in rows if c.arm_id is not None and c.arm_id in want)
    if hits:
        value = "; ".join(f"{a} {n}" for a, n in sorted(hits.items()))
        return CheckResult(verdict="fail", value=value, reason=f"still filling in {p.days} d: {value}")
    return CheckResult(verdict="pass", value="none", reason=f"no fill of {', '.join(p.arms)} in {p.days} d")


# --------------------------------------------------------------------------------------------- state and files
class StateFieldParams(FrozenRecord):
    file: str = Field(..., pattern=r"^[\w.-]+\.json$")
    field: str = Field(..., pattern=r"^[\w]+(\.[\w]+)*$")


@register("state_field_set", StateFieldParams)
def state_field_set(ctx: FindingsContext, p: StateFieldParams) -> CheckResult:
    """A field of an existing state file (a file name in state/, dotted path) is present and not null: the backup's
    `last_prune_ts` once retention has run (SRE audit 2026-11-20 #7). No such file: cant_check."""
    import json
    path = ctx.state_dir / p.file
    try:
        doc: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return CheckResult(verdict="cant_check", reason=f"{p.file} unreadable ({type(exc).__name__})")
    for part in p.field.split("."):
        doc = doc.get(part) if isinstance(doc, dict) else None
    if doc is None:
        return CheckResult(verdict="fail", reason=f"{p.file} {p.field} not set")
    return CheckResult(verdict="pass", value=_clip(str(doc)), reason=f"{p.file} {p.field} = {_clip(str(doc))}")


class TextParams(FrozenRecord):
    patterns: list[str] = Field(..., min_length=1)
    regex: str = Field(..., min_length=1)
    expect: Literal["present", "absent"]

    @field_validator("patterns")
    @classmethod
    def _inside(cls, v: list[str]) -> list[str]:
        for pat in v:
            pp = PurePosixPath(pat)
            if pp.is_absolute() or ".." in pp.parts:
                raise ValueError("patterns must be relative to the checkout, without '..'")
        return v

    @field_validator("regex")
    @classmethod
    def _compiles(cls, v: str) -> str:
        re.compile(v, re.MULTILINE)
        return v


@register("file_text", TextParams)
def file_text(ctx: FindingsContext, p: TextParams) -> CheckResult:
    """Text in files of this checkout (globs relative to the repository root, regex in MULTILINE mode). `present`:
    some matching file contains it (a gitleaks hook in .pre-commit-config.yaml); `absent`: no matching file does (an
    ADR on an order path still `Status: proposed`, a vulnerable pin in uv.lock). No file matches the globs: cant_check."""
    rx = re.compile(p.regex, re.MULTILINE)
    files = sorted({f for pat in p.patterns for f in ctx.repo_root.glob(pat) if f.is_file()})
    if not files:
        return CheckResult(verdict="cant_check", reason=f"no file matches {', '.join(p.patterns)}")
    hits = [str(f.relative_to(ctx.repo_root)) for f in files if rx.search(f.read_text(encoding="utf-8", errors="replace"))]
    value = ", ".join(hits[:6]) + (f" (+{len(hits) - 6})" if len(hits) > 6 else "") if hits else "none"
    ok = bool(hits) if p.expect == "present" else not hits
    what = f"{len(hits)} of {len(files)} file(s) match"
    return CheckResult(verdict="pass" if ok else "fail", value=_clip(value), reason=f"{what} (expected {p.expect})")
class LearnerParams(FrozenRecord):
    tables: list[str] = Field(default_factory=lambda: ["exploration_models", "exploration_weights"], min_length=1)
    min_rows: int = Field(1, ge=1)

    @field_validator("tables")
    @classmethod
    def _idents(cls, v: list[str]) -> list[str]:
        for t in v:
            if not _IDENT.match(t):
                raise ValueError(f"bad table name {t!r}")
        return v


@register("learner_outputs", LearnerParams)
def learner_outputs(ctx: FindingsContext, p: LearnerParams) -> CheckResult:
    """Research audit 2026-11-20 section 3 ("Does the learner train? No."): each named aux.db table holds at least
    `min_rows` rows. aux.db is opened read-only; a missing file is cant_check, a missing table a fail."""
    from goldbot.db.connection import db_path
    path = db_path(ctx.state_dir, "aux")
    if not path.exists():
        return CheckResult(verdict="cant_check", reason="no aux.db on this host")
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            counts = {t: (con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] if t in have else None)
                      for t in p.tables}
        finally:
            con.close()
    except sqlite3.Error as exc:
        return CheckResult(verdict="cant_check", reason=f"aux.db unreadable ({type(exc).__name__})")
    value = ", ".join(f"{t} {'no table' if n is None else n}" for t, n in counts.items())
    short = [t for t, n in counts.items() if n is None or n < p.min_rows]
    if short:
        return CheckResult(verdict="fail", value=value, reason=f"under {p.min_rows} row(s): {', '.join(short)}")
    return CheckResult(verdict="pass", value=value, reason="every learner output table has rows")


class LearningJobsParams(FrozenRecord):
    allow_warn: bool = False


@register("learning_jobs_produce", LearningJobsParams)
def learning_jobs_produce(ctx: FindingsContext, p: LearningJobsParams) -> CheckResult:
    """Plan 2026-12-11 lane 2: "a result that publishes 0 / writes 0 rows / changes 0 weights, or has any not_started,
    is WARN; 3 consecutive WARNs or an empty result is FAIL; a job still scheduled after its spec is closed is FAIL",
    read from the scheduler's status (learning_contract.review). The value names each job, what was zero and since
    when. No scheduler status, or no learning job with a recorded run: cant_check."""
    from goldbot.ops.checks.loop import _scheduler_doc
    from goldbot.ops.learning_contract import review
    try:
        doc = _scheduler_doc(ctx.state_dir)
    except (ValueError, OSError) as exc:
        return CheckResult(verdict="cant_check", reason=f"scheduler status unreadable ({type(exc).__name__})")
    if doc is None:
        return CheckResult(verdict="cant_check", reason="no scheduler status on this host")
    found = review(doc.get("jobs") or {})
    bad = [f for f in found if f.status == "fail" or (f.status == "warn" and not p.allow_warn)]
    if bad:
        return CheckResult(verdict="fail", value=_clip("; ".join(f.reason for f in bad)),
                           reason=f"{len(bad)} learning job(s) produced nothing: {', '.join(f.job for f in bad)}")
    if not found:
        return CheckResult(verdict="cant_check", reason="no learning job has a recorded run yet")
    return CheckResult(verdict="pass", value=_clip("; ".join(f.reason for f in found)),
                       reason=f"{len(found)} learning job(s) produced")


class FileParams(FrozenRecord):
    pattern: str = Field(..., min_length=1)
    min_count: int = Field(1, ge=1)

    @field_validator("pattern")
    @classmethod
    def _inside(cls, v: str) -> str:
        pp = PurePosixPath(v)
        if pp.is_absolute() or ".." in pp.parts:
            raise ValueError("pattern must be relative to the checkout, without '..'")
        return v


@register("file_exists", FileParams)
def file_exists(ctx: FindingsContext, p: FileParams) -> CheckResult:
    """A document exists in this checkout (glob relative to the repository root): a postmortem in docs/incidents/, a
    committed ledger in docs/finance/. The brain deploys main, so a file counts once it is merged."""
    found = sorted(str(f.relative_to(ctx.repo_root)) for f in ctx.repo_root.glob(p.pattern) if f.is_file())
    value = ", ".join(found[:5]) + (f" (+{len(found) - 5})" if len(found) > 5 else "") if found else "none"
    if len(found) < p.min_count:
        return CheckResult(verdict="fail", value=value, reason=f"{len(found)} file(s) match {p.pattern}, need {p.min_count}")
    return CheckResult(verdict="pass", value=value, reason=f"{len(found)} file(s) match {p.pattern}")


class HealthParams(FrozenRecord):
    names: list[str] = Field(..., min_length=1)
    allow_warn: bool = False


@register("health_ok", HealthParams)
def health_ok(ctx: FindingsContext, p: HealthParams) -> CheckResult:
    """Every health check matching `names` (fnmatch: `reconcile:*`) is ok in the last report the Telegram service
    stored (state/health_last.json `statuses`); warn passes only with `allow_warn`. No match: cant_check."""
    from goldbot.base import load_record_json
    from goldbot.ops.checks._base import WATCH_FILE, WatchState
    path = ctx.state_dir / WATCH_FILE
    try:
        watch = load_record_json(WatchState, path.read_text(encoding="utf-8"), source=WATCH_FILE)
    except (OSError, ValueError) as exc:
        return CheckResult(verdict="cant_check", reason=f"no readable health report ({type(exc).__name__})")
    hit = {n: s for n, s in watch.statuses.items() if any(fnmatch.fnmatchcase(n, pat) for pat in p.names)}
    if not hit:
        return CheckResult(verdict="cant_check", reason=f"no health check matches {', '.join(p.names)}")
    ok = ("ok", "warn") if p.allow_warn else ("ok",)
    bad = sorted(f"{n} {s}" for n, s in hit.items() if s not in ok)
    value = ", ".join(f"{n} {s}" for n, s in sorted(hit.items()))
    if bad:
        return CheckResult(verdict="fail", value=_clip(value), reason=f"not ok: {', '.join(bad)}")
    return CheckResult(verdict="pass", value=_clip(value), reason=f"{len(hit)} check(s) ok")


class PriceParams(FrozenRecord):
    quote_age: list[str] = Field(default_factory=lambda: ["quote_age:*"])


@register("reconcile_price_ok", PriceParams)
def reconcile_price_ok(ctx: FindingsContext, p: PriceParams) -> CheckResult:
    """SRE 2026-12-10: a stale-quote finding asks whether the engine's prices are frozen or wrong, not whether minutes
    went missing (icm-probe 12-09: reconcile WARN on 9 of 1377 minutes lost to bridge outages, no price fault, and
    the finding read it as a regression). For each account in the last health report's `reconcile:*` checks, its
    stored feed reconciliation (state/reconcile_<account>.json) is graded by the check's own lines (`crossfeed.grade`)
    with only the pure coverage counts set to 0: `missing_engine` (broker minutes with no engine bar), `edge_excluded`
    (the minutes either side of an engine stop) and `missing_broker_short` (engine minutes outside the span the broker
    returned, taken out of `missing_broker` as the grade does). The rule (code review 2026-12-10):

      price fault  closes outside the broker's minute range; frozen closes while the broker moved; a one-sided close
                   offset; engine bars the broker never quoted inside the span it served (`missing_broker` less
                   `missing_broker_short`); a stalled feed, the engine up and storing no bar for most of its run
                   (`crossfeed.stalled`: frozen quotes); a `quote_age` check not ok
      coverage     minutes the engine did not store while it was stopped, minutes lost while it was up under the
                   stall line (a few-minute bridge outage, icm-probe 12-09) and a short broker return: a WARN on
                   reconcile:* itself, not here

    Any price fault over its line fails. No health report, no reconcile check, a report missing, unreadable or older
    than the check's own limit, or no engine minute compared: cant_check, never a pass."""
    from goldbot.base import load_record_json
    from goldbot.data import crossfeed as cf
    from goldbot.data.crossfeed import ReconcileReport
    from goldbot.ops.checks._base import WATCH_FILE, WatchState
    try:
        watch = load_record_json(WatchState, (ctx.state_dir / WATCH_FILE).read_text(encoding="utf-8"),
                                 source=WATCH_FILE)
    except (OSError, ValueError) as exc:
        return CheckResult(verdict="cant_check", reason=f"no readable health report ({type(exc).__name__})")
    accounts = sorted(n.split(":", 1)[1] for n in watch.statuses if n.startswith("reconcile:"))
    if not accounts:
        return CheckResult(verdict="cant_check", reason="no reconcile:* check in the last health report")
    faults: list[str] = []
    unknown: list[str] = []
    seen: list[str] = []
    for acc in accounts:
        f = cf.reconcile_file(ctx.state_dir, acc)
        try:
            r = load_record_json(ReconcileReport, f.read_text(encoding="utf-8"), source=f.name)
        except (OSError, ValueError) as exc:
            unknown.append(f"{acc} report unreadable ({type(exc).__name__})")
            continue
        age_h = (ctx.now - r.ts_utc).total_seconds() / 3600
        if age_h > cf.RECONCILE_MAX_AGE_HOURS:
            unknown.append(f"{acc} last reconciliation {age_h:.0f} h ago")
            continue
        unquoted = r.missing_broker - min(max(r.missing_broker_short, 0), r.missing_broker)
        counts = {k: getattr(r, k) for k in cf._COUNTS} | {"missing_engine": 0, "edge_excluded": 0,
                                                             "missing_broker": unquoted, "missing_broker_short": 0}
        _, sev = cf.grade(**counts, close_bias=r.close_bias, close_bias_share=r.close_bias_share,
                          tolerance=r.tolerance)
        line = f"{acc} mismatch {r.close_mismatch}, stale {r.stale_minutes}"
        if unquoted > 0:
            line += f", missing broker {unquoted}"
        if cf.stalled(r.missing_engine_up, r.up_minutes):
            line += f", stalled {r.missing_engine_up} of {r.up_minutes} up minutes"
        if cf.biased(r.close_bias, r.close_bias_share, r.tolerance):
            line += f", offset {r.close_bias:+.2f} on {r.close_bias_share:.0%}"
        seen.append(line)
        if not r.engine_minutes:
            unknown.append(f"{acc} no engine minute compared")
        elif sev != "ok":
            faults.append(f"{line} over {r.engine_minutes} engine minutes ({sev})")
    quotes = {n: s for n, s in watch.statuses.items() if any(fnmatch.fnmatchcase(n, pat) for pat in p.quote_age)}
    faults += sorted(f"{n} {s}" for n, s in quotes.items() if s != "ok")
    value = _clip("; ".join(seen + [f"{n} {s}" for n, s in sorted(quotes.items())]))
    if faults:
        return CheckResult(verdict="fail", value=value, reason=_clip(f"price fault: {'; '.join(faults)}"))
    if unknown:
        return CheckResult(verdict="cant_check", value=value, reason=_clip("; ".join(unknown)))
    return CheckResult(verdict="pass", value=value,
                       reason=f"no price fault on {len(accounts)} account(s); {len(quotes)} quote_age check(s) ok")


# --------------------------------------------------------------------------------------------- GitHub
class IssueParams(FrozenRecord):
    number: int = Field(..., ge=1)


@register("github_issue_closed", IssueParams)
def github_issue_closed(ctx: FindingsContext, p: IssueParams) -> CheckResult:
    """A numbered GitHub issue is closed (read with the keyring's github-token; none: cant_check)."""
    if ctx.github is None:
        return CheckResult(verdict="cant_check", reason="no github-token: GitHub not read")
    state = str(ctx.github.issue(p.number).get("state", "?"))
    return CheckResult(verdict="pass" if state == "closed" else "fail", value=f"#{p.number} {state}",
                       reason=f"issue #{p.number} is {state}")


PULLS_PAGE = 100                                       # GitHub's largest page: a full one may hide newer PRs


class UpdatePrParams(FrozenRecord):
    max_days: int = Field(7, ge=1)
    author: str = "dependabot[bot]"


REPLACED_WITHIN = pd.Timedelta(days=1)                 # a PR closed this close to the next one's opening was replaced


def _family(pr: dict[str, Any]) -> str:
    """The branch of an update PR without its version or group hash: the same for the PRs that replace each other. Empty
    (no chain) for `multi-<hash>`, the name Dependabot gives every unrelated set of packages."""
    name = str((pr.get("head") or {}).get("ref") or "").rpartition("-")[0]
    return "" if name.rpartition("/")[2] == "multi" else name


def _utc(value: Any) -> pd.Timestamp | None:
    at = pd.to_datetime(value, utc=True, errors="coerce")
    return None if pd.isna(at) else at


def _waiting_since(ctx: FindingsContext, pr: dict[str, Any], opened: pd.Timestamp, closed: list[dict[str, Any]],
                   author: str) -> tuple[pd.Timestamp, int]:
    """When the update of an open PR was first offered, and by which PR (UPDATE-PR-AGE-RESET): back through the unmerged
    PRs of its branch family that the bot itself closed as the next one opened. A merged PR, or one a person closed (with
    a reason, by the rule), starts a new wait. An unknown closer raises ValueError. The list holds the newest 100
    closed PRs, so an older link can be missed."""
    since, first, seen = opened, int(pr["number"]), {int(pr["number"])}
    while family := _family(pr):
        links = []
        for old in closed:
            start, end = _utc(old.get("created_at")), _utc(old.get("closed_at"))
            if (int(old["number"]) not in seen and (old.get("user") or {}).get("login") == author
                    and not old.get("merged_at") and _family(old) == family and start is not None and end is not None
                    and start < since and abs(end - since) <= REPLACED_WITHIN):
                links.append((start, int(old["number"])))
        if not links:
            break
        start, number = min(links)
        closer = (ctx.github.issue(number).get("closed_by") or {}).get("login")
        if not closer:
            raise ValueError(f"who closed update PR #{number} is not readable")
        seen.add(number)
        if closer != author:
            break
        since, first = start, number
    return since, first


@register("github_update_prs_fresh", UpdatePrParams)
def github_update_prs_fresh(ctx: FindingsContext, p: UpdatePrParams) -> CheckResult:
    """No dependency update waits longer than `max_days` (DEPENDENCY-UPDATES-STALE): no open PR, counted from the first
    of the PRs that replaced each other, and no open alert that has a fixed version (one without a fix is read in
    docs/ops/advisory-readings.md). An unreadable date or closer, or a full page with nothing stale on it, is
    cant_check, never a pass."""
    if ctx.github is None:
        return CheckResult(verdict="cant_check", reason="no github-token: GitHub not read")
    pulls = ctx.github.open_pulls()
    updates = [pr for pr in pulls if (pr.get("user") or {}).get("login") == p.author]
    limit = pd.Timedelta(days=p.max_days)
    stale: list[str] = []
    unknown: list[str] = []
    closed: list[dict[str, Any]] = []
    try:                                               # no failed read below may hide a stale PR: it only adds an unknown
        closed = ctx.github.closed_pulls() if updates else []
    except Exception as exc:              # noqa: BLE001
        unknown.append(f"closed PRs not readable ({type(exc).__name__})")
    for pr in sorted(updates, key=lambda x: int(x["number"])):
        n, opened = int(pr["number"]), _utc(pr.get("created_at"))
        if opened is None:
            unknown.append(f"update PR #{n} has no readable open date")
            continue
        if ctx.now - opened > limit:
            stale.append(f"#{n}")
            continue
        try:
            since, first = _waiting_since(ctx, pr, opened, closed, p.author)
        except ValueError as exc:
            unknown.append(str(exc))
            continue
        except Exception as exc:          # noqa: BLE001
            unknown.append(f"the PRs before #{n} are not readable ({type(exc).__name__})")
            continue
        if ctx.now - since > limit:
            stale.append(f"#{n} (waiting since #{first}, {since:%Y-%m-%d})")
    value = f"{len(stale)} of {len(updates)} open update PRs older than {p.max_days} d"
    alerts: list[dict[str, Any]] = []
    try:
        alerts = ctx.github.open_alerts()
    except Exception as exc:              # noqa: BLE001 - a failed read must not hide a stale PR found above
        unknown.append(f"dependency alerts not readable ({type(exc).__name__})")
    waiting = 0                                        # counted, never named: the register is posted on a public issue
    for alert in alerts:
        if not (alert.get("security_vulnerability") or {}).get("first_patched_version"):
            continue
        raised = _utc(alert.get("created_at"))
        if raised is None:
            unknown.append("a dependency alert has no readable date")
        elif ctx.now - raised > limit:
            waiting += 1
    if waiting:
        stale.append(f"{waiting} other dependency update(s)")
    if stale:
        return CheckResult(verdict="fail", value=value, reason=_clip("stale: " + ", ".join(stale)))
    if unknown:
        return CheckResult(verdict="cant_check", value=value, reason=_clip("; ".join(unknown)))
    for name, rows in (("open PRs", pulls), ("open alerts", alerts)):
        if len(rows) >= PULLS_PAGE:
            return CheckResult(verdict="cant_check", value=value, reason=f"{len(rows)} {name}: the list is cut off")
    return CheckResult(verdict="pass", value=value, reason=value)


class PathFreshParams(FrozenRecord):
    path: str = Field(..., min_length=1)
    max_days: int = Field(..., ge=1)


@register("github_path_fresh", PathFreshParams)
def github_path_fresh(ctx: FindingsContext, p: PathFreshParams) -> CheckResult:
    """The newest commit on the default branch that touched `path` is at most `max_days` old (CYCLE-STOPPED: the work
    cycle writes a scorecard a day, so an old one means it stopped). While GitHub cannot be read, or shows no dated
    commit, the date of the last good read decides: too old is a fail (a stop must not hide behind an ended token),
    still inside the limit, or never read, is cant_check."""
    at, blind = _newest_change(ctx, p.path)
    limit = pd.Timedelta(days=p.max_days)
    if at is None:
        at = ctx.last_seen
        if at is None or (ctx.now - at) <= limit:
            return CheckResult(verdict="cant_check", reason=blind)
    value = f"{p.path} last changed {at:%Y-%m-%d %H:%M} UTC"
    fresh = (ctx.now - at) <= limit
    note = "" if not blind else f"; newer changes can't be read ({blind})"
    return CheckResult(verdict="pass" if fresh else "fail", value=value, seen_at=at,
                       reason=value if fresh else f"{value}, over {p.max_days} d ago{note}")


def _newest_change(ctx: FindingsContext, path: str) -> tuple[pd.Timestamp | None, str]:
    """When the default branch last changed `path`; None with the reason when that cannot be read now."""
    if ctx.github is None:
        return None, "no github-token: GitHub not read"
    try:
        commit = (ctx.github.newest_commit(path) or {}).get("commit") or {}
    except Exception as exc:              # noqa: BLE001 - any failed read: the last date read decides
        return None, f"GitHub read failed: {type(exc).__name__}"
    at = pd.to_datetime(str((commit.get("committer") or {}).get("date")), utc=True, errors="coerce")
    if pd.isna(at):
        return None, f"no dated commit of {path} on the default branch"
    return at, ""


SecurityFeature = Literal["secret_scanning", "secret_scanning_push_protection", "dependabot_security_updates",
                          "secret_scanning_non_provider_patterns", "secret_scanning_validity_checks"]


class SecurityParams(FrozenRecord):
    features: list[SecurityFeature] = Field(..., min_length=1)


@register("github_security", SecurityParams)
def github_security(ctx: FindingsContext, p: SecurityParams) -> CheckResult:
    """Security audit 2026-11-20 F1: the repository's `security_and_analysis` features are enabled. GitHub returns
    that block only to an admin token; without it the answer is cant_check (never a pass)."""
    if ctx.github is None:
        return CheckResult(verdict="cant_check", reason="no github-token: GitHub not read")
    block = ctx.github.repository().get("security_and_analysis")
    if not isinstance(block, dict):
        return CheckResult(verdict="cant_check", reason="the token cannot read the repository's security settings")
    states = {f: str((block.get(f) or {}).get("status", "absent")) for f in p.features}
    value = ", ".join(f"{f} {s}" for f, s in states.items())
    off = [f for f, s in states.items() if s != "enabled"]
    if off:
        return CheckResult(verdict="fail", value=value, reason=f"not enabled: {', '.join(off)}")
    return CheckResult(verdict="pass", value=value, reason="every listed security feature is enabled")


# --------------------------------------------------------------------------------------------- manual
class ManualParams(FrozenRecord):
    done_on: date | None = None
    evidence: str | None = None

    @model_validator(mode="after")
    def _both(self) -> ManualParams:
        if (self.done_on is None) != (not self.evidence):
            raise ValueError("a manual close needs both done_on and evidence")
        return self


@register("manual", ManualParams)
def manual(ctx: FindingsContext, p: ManualParams) -> CheckResult:
    """A step with no data trail: closed only by a dated entry with its evidence (a commit, a PR, a document),
    written into the register and reviewed in its PR. Open until then, and overdue past its due date."""
    if p.done_on is not None and p.evidence:
        return CheckResult(verdict="pass", value=f"{p.done_on}", reason=f"done {p.done_on}: {p.evidence}")
    return CheckResult(verdict="fail", reason="not done (no dated evidence in the register)")
