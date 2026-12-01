"""The sr-v4 H-v0 harm watch's health check (prereg-2026-11-29 sr-v4 rev 9 item (9); goldbot/research/sr_v4_harm.py).

  sr_v4_harm   WARN while the newest entered day of a watched (account, arm) is outside the simulated envelope
               (trailing 20-session-day mean above 22 candidates a day, `harm_watch_out_of_envelope`): the false-alarm
               claim is void for those rows; the watch keeps scoring and does not suspend on that alone. This WARN is
               the program-director's alert path (health on the status issue).
               WARN on the trailing SHARE_DAYS entered session days (shares of all candidates) when the unscored share
               (n_no_vector + n_no_cost + n_timeout: rows never stepped, counted, never imputed, so a high share thins
               and may bias the watch; missing vectors cluster in fast markets) or the fail-closed share (n_stale,
               quant R1) exceeds SHARE_MAX, or the unresolved-timeout share alone (n_timeout: the labeller never
               labelled them) exceeds TIMEOUT_MAX (code review r2 L1, quant r2 F5: a label should almost never time
               out, so 2 % is the labeller's alarm and 10 % the watch's thinning alarm, timeouts counted in both); the
               reason always reports the n_stale / n_recomputed / n_no_cost / n_no_vector / n_timeout shares.
               WARN when the watch stalls (code review M1): the oldest session day still waiting to enter is more than
               WAIT_MAX_DAYS session days old, or no day has entered WAIT_MAX_DAYS session days after v0's activation.
               FAIL when a re-record audit row (`sr_v4_harm_supersede`) has no re-recorded row of the same key
               (`sr_v4_harm_days_rerecorded`): the current view would hide that recorded day (quant F2.R1).
               WARN when the current chain forks (SRE F2): a current row's t - n is not the previous current row's
               t (0 for the first) of the same (account, arm, model), e.g. a rollback below the re-record that
               spanned a 00:20 run entered a day from the superseded state.
               Otherwise ok, with each watch's rows, M, threshold and whether the gate is suspended.

Absent until the watch has run once (its table exists). Reads aux.db read-only. No order path.
"""
from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, NamedTuple

from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    import pandas as pd

    from goldbot.ops.health import HealthContext

NAME = "sr_v4_harm"
SHARE_DAYS = 20
SHARE_MAX = 0.10
TIMEOUT_MAX = 0.02                                         # quant r2 F5: unresolved-timeout share, same 20 days
NO_VECTOR_DAYS, NO_VECTOR_MAX = SHARE_DAYS, SHARE_MAX     # the rev 9 sign-off names (kept)
WAIT_MAX_DAYS = 2                                          # code review M1: session days


class Shares(NamedTuple):
    """Per watch, over its trailing SHARE_DAYS entered days."""
    n_rows: int
    n_stale: int
    n_recomputed: int
    n_no_cost: int
    n_no_vector: int
    n_timeout: int = 0


class Wait(NamedTuple):
    """Per watch: the oldest session day still waiting and how many session days it is behind; or, before any day
    entered, the session days since v0's activation."""
    waiting: str | None
    waiting_days: int
    entered_any: bool
    since_activation_days: int


def _pct(k: int, n: int) -> str:
    return f"{k}/{n} = {k / n:.1%}" if n else f"{k}/0"


def judge(rows: list[tuple[str, str, str, str, int, float, int, float, int]], suspended: set[tuple[str, str]],
          threshold: float, envelope: float, shares: dict[tuple[str, str, str], Shares] | None = None,
          waits: dict[tuple[str, str, str], Wait] | None = None) -> Check | None:
    """rows: per watched (account, arm, model_version) its newest day (session_day, t, log_m, out_of_envelope,
    rate20, fired); shares / waits: per watch (`Shares`, `Wait`)."""
    keys = {(a, b, c) for a, b, c, *_ in rows} | set(waits or {})
    if not keys:
        return None
    newest = {(a, b, c): (d, t, m, o, r, f) for a, b, c, d, t, m, o, r, f in rows}
    parts, out = [], []
    for key in sorted(keys):
        account, arm, version = key
        sus = (account, arm) in suspended
        if key in newest:
            day, t, log_m, out_env, rate, fired = newest[key]
            parts.append(f"{account}/{arm} {version[-12:]}: {t} rows to {day}, log M {log_m:.2f} "
                         f"(fires at M >= {threshold:g}){', FIRED' if fired else ''}"
                         f"{', gate suspended' if sus else ''}")
            if out_env:
                out.append(f"{account}/{arm} out of the simulated envelope: trailing mean {rate:.1f} candidates/day > "
                           f"{envelope:g} (FA claim void for these rows; still scoring, no suspension on that alone)")
        else:
            parts.append(f"{account}/{arm} {version[-12:]}: no day entered{', gate suspended' if sus else ''}")
        sh = (shares or {}).get(key)
        if sh is not None and sh.n_rows:
            n = sh.n_rows
            parts.append(f"shares over {SHARE_DAYS} days: stale {_pct(sh.n_stale, n)}, recomputed "
                         f"{_pct(sh.n_recomputed, n)}, no cost {_pct(sh.n_no_cost, n)}, no vector "
                         f"{_pct(sh.n_no_vector, n)}, timeout {_pct(sh.n_timeout, n)}")
            unscored = sh.n_no_vector + sh.n_no_cost + sh.n_timeout
            if unscored / n > SHARE_MAX:
                out.append(f"{account}/{arm} unscored (no-vector + no-cost + unresolved-timeout) share "
                           f"{_pct(unscored, n)} over the trailing {SHARE_DAYS} days > {SHARE_MAX:.0%} (counted, never "
                           "imputed: the watch thins and may be biased)")
            if sh.n_timeout / n > TIMEOUT_MAX:
                out.append(f"{account}/{arm} unresolved-timeout share {_pct(sh.n_timeout, n)} over the trailing "
                           f"{SHARE_DAYS} days > {TIMEOUT_MAX:.0%} (labels never written: voided, never stepped)")
            if sh.n_stale / n > SHARE_MAX:
                out.append(f"{account}/{arm} fail-closed (stale) share {_pct(sh.n_stale, n)} over the trailing "
                           f"{SHARE_DAYS} days > {SHARE_MAX:.0%}")
        w = (waits or {}).get(key)
        if w is not None and w.waiting is not None and w.waiting_days > WAIT_MAX_DAYS:
            out.append(f"{account}/{arm} harm watch stalled: session day {w.waiting} still waiting to enter, "
                       f"{w.waiting_days} session days behind (> {WAIT_MAX_DAYS})")
        if w is not None and not w.entered_any and w.since_activation_days > WAIT_MAX_DAYS:
            out.append(f"{account}/{arm} harm watch has entered no day {w.since_activation_days} session days after "
                       f"v0's activation (> {WAIT_MAX_DAYS})")
    if out:
        return Check(name=NAME, status="warn", reason="; ".join(out + parts))
    return Check(name=NAME, status="ok", reason="; ".join(parts))


def days_source(con: sqlite3.Connection) -> str:
    """The entered days as the watch reads them: the view `sr_v4_harm_days_current` (a re-recorded day once, with its
    new row; research/sr_v4_harm `rerecord`), or the table on an aux.db the watch has not opened since it was added."""
    from goldbot.research import sr_v4_harm as H
    have = con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (H.CURRENT,)).fetchone()
    return H.CURRENT if have else H.DAYS_TABLE


def orphan_supersedes(con: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    """Quant F2.R1: the (account, arm, model_version, session_day) of every audit row in `sr_v4_harm_supersede` with
    no row of the same key in `sr_v4_harm_days_rerecorded`, the only way `sr_v4_harm_days_current` can hide a
    recorded day. Empty before the re-record tables exist."""
    from goldbot.research import sr_v4_harm as H
    have = {str(r[0]) for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not {H.SUPERSEDE, H.RERECORDED} <= have:
        return []
    return [(str(a), str(b), str(c), str(d)) for a, b, c, d in con.execute(
        f"SELECT s.account, s.arm, s.model_version, s.session_day FROM {H.SUPERSEDE} s WHERE NOT EXISTS (SELECT 1 "
        f"FROM {H.RERECORDED} x WHERE x.account = s.account AND x.arm = s.arm AND x.model_version = s.model_version "
        "AND x.session_day = s.session_day) ORDER BY s.account, s.arm, s.model_version, s.session_day")]


def chain_breaks(con: sqlite3.Connection, src: str) -> list[tuple[str, str, str, str, int, int, int]]:
    """SRE F2: every current row (`src`) whose t - n is not the previous current row's t (0 for the first) of the same
    (account, arm, model_version): (account, arm, model, session_day, t, n, previous t)."""
    return [(str(a), str(b), str(c), str(d), int(t), int(n), int(p)) for a, b, c, d, t, n, p in con.execute(
        "SELECT account, arm, model_version, session_day, t, n, prev FROM (SELECT account, arm, model_version, "
        "session_day, t, n, COALESCE(LAG(t) OVER (PARTITION BY account, arm, model_version ORDER BY session_day), 0) "
        f"AS prev FROM {src}) WHERE t - n != prev ORDER BY account, arm, model_version, session_day")]


def waits_of(con: sqlite3.Connection, now: pd.Timestamp) -> dict[tuple[str, str, str], Wait]:
    """The watched pair's stall state at `now` (research/sr_v4_harm: v0 of (BROKER, ARM), its candidates on ACCOUNT):
    the oldest closed session day after the last entered one that holds a candidate decided at or after v0's
    activation, and its lag in session days."""
    import pandas as pd

    from goldbot.research import exploration_data as EX
    from goldbot.research import sr_v4_harm as H
    v0 = con.execute("SELECT model_version, activation_ns FROM self_retrain_models WHERE broker = ? AND arm_id = ? "
                     "AND spec_version = ? ORDER BY activation_ns, model_version LIMIT 1",
                     (H.BROKER, H.ARM, H.SPEC)).fetchone()
    if v0 is None:
        return {}
    version, activation_ns = str(v0[0]), int(v0[1])
    today = str(EX.session_day(now))
    last = con.execute(f"SELECT MAX(session_day) FROM {days_source(con)} WHERE account = ? AND arm = ? AND "
                       "model_version = ?", (H.ACCOUNT, H.ARM, version)).fetchone()[0]
    waiting = con.execute("SELECT MIN(session_day) FROM exploration_obs WHERE arm_id = ? AND account_id = ? AND "
                          "decision_ns >= ? AND session_day > ? AND session_day < ?",
                          (H.ARM, H.ACCOUNT, activation_ns, last or "", today)).fetchone()[0]
    act_day = str(EX.session_day(pd.Timestamp(activation_ns, unit="ns", tz="UTC")))
    return {(H.ACCOUNT, H.ARM, version): Wait(
        waiting=None if waiting is None else str(waiting),
        waiting_days=0 if waiting is None else H.session_days_between(str(waiting), today) + 1,
        entered_any=last is not None,
        since_activation_days=H.session_days_between(act_day, today) + 1 if today > act_day else 0)}


def _brain(ctx: HealthContext) -> bool:
    from goldbot.db.connection import db_path
    return db_path(ctx.state_dir, "aux").exists()


@register_check("global", block=BLOCK_TAIL, pos=172, when=_brain)
def check_sr_v4_harm(ctx: HealthContext) -> Check | None:
    """FAIL on a re-record audit row without its re-recorded row; WARN on a forked chain or while a watch is out of
    its envelope, thin,
    mostly fail-closed or stalled (module docstring)."""
    import pandas as pd

    from goldbot.db.connection import db_path
    from goldbot.research import sr_v4_harm as H
    now = pd.Timestamp(getattr(ctx, "now", None) or pd.Timestamp.now(tz="UTC"))
    try:
        con = sqlite3.connect(f"file:{db_path(ctx.state_dir, 'aux')}?mode=ro", uri=True, timeout=5)
        try:
            if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'sr_v4_harm_days'").fetchone() is None:
                return None
            src = days_source(con)
            rows = con.execute(
                "SELECT account, arm, model_version, session_day, t, log_m, out_of_envelope, rate20, fired FROM ("
                "SELECT *, ROW_NUMBER() OVER (PARTITION BY account, arm, model_version ORDER BY session_day DESC) AS k "
                f"FROM {src}) WHERE k = 1 ORDER BY account, arm, model_version").fetchall()
            shr = con.execute(
                "SELECT account, arm, model_version, SUM(n_rows), SUM(n_stale), SUM(n_recomputed), SUM(n_no_cost), "
                "SUM(n_no_vector), SUM(n_timeout) FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY account, arm, model_version "
                f"ORDER BY session_day DESC) AS k FROM {src}) WHERE k <= ? "
                "GROUP BY account, arm, model_version", (SHARE_DAYS,)).fetchall()
            has_sus = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'sr_v4_gate_suspended'").fetchone()
            sus = {(str(a), str(b)) for a, b in con.execute("SELECT account, arm FROM sr_v4_gate_suspended")} \
                if has_sus else set()
            waits = waits_of(con, now)
            orphans = orphan_supersedes(con)
            forks = chain_breaks(con, src)
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Check(name=NAME, status="warn", reason=f"can't read sr_v4_harm_days: {type(exc).__name__}")
    fork = ("harm watch chain forked (a day entered from another state than the previous current row's): " +
            ", ".join(f"{a}/{b}/{c} {d}: t - n = {t - n} != previous t {p}" for a, b, c, d, t, n, p in forks)
            ) if forks else None
    if orphans:
        return Check(name=NAME, status="fail", reason="; ".join(x for x in (
            f"{len(orphans)} re-record audit row(s) in {H.SUPERSEDE} with no re-recorded row in {H.RERECORDED}: "
            "the view hides these recorded days (" + ", ".join(f"{a}/{b}/{c} {d}" for a, b, c, d in orphans) + ")",
            fork) if x))
    res = judge([(str(a), str(b), str(c), str(d), int(t), float(m), int(o), float(r), int(f))
                 for a, b, c, d, t, m, o, r, f in rows], sus, H.FIRE_THRESHOLD, H.ENVELOPE_RATE,
                {(str(a), str(b), str(c)): Shares(*(int(x or 0) for x in rest)) for a, b, c, *rest in shr}, waits)
    if fork is None:
        return res
    return Check(name=NAME, status="warn", reason=fork if res is None else f"{fork}; {res.reason}")
