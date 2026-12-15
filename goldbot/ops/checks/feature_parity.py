"""Health `parity:<model_version>`: train/serve feature parity of every served self-retrain model (G7 red-team
2026-12-07, CTO F7 / research-director finding 2; docs/data/feature-parity-2026-12-07.md).

A served model (aux.db `self_retrain_models`, status active or shadow, of a spec not in
`learning_contract.CLOSED_SPECS`: the focus directive 2026-12-15 closes sr-v2 and sr-v4) is trained on the nightly point-in-time
snapshots (research/feature_snapshots.py, `exploration_feature_snapshots`) and scores the engine's own decision-time
vector (engine/shadow_scoring.py, `exploration_model_scores.vector_sha256`). Both vectors are kept in
`exploration_feature_vectors`, so parity is a join: over the last WINDOW_D days, of the model's scored candidates that
also have an `ok` snapshot, the share whose vectors agree on every one of the model's own inputs (its stored
`inputs`, `side` aside: the side is the candidate's, never a feature), each within TOL relative
(|a - b| <= TOL * max(1, |a|, |b|); a missing value matches only a missing value).

  ok     every joined candidate's inputs agree on at least MIN_SHARE of them, or nothing joined yet (snapshots are
         built nightly, so the newest day has none)
  warn   below MIN_SHARE: the model decides on a distribution it was not trained on. The reason names the worst
         WORST columns (how many candidates each differs on) and the full-vector match count (all columns)

When the window's joins span more than one UTC day (or hold rows of an older read rule), the reason also gives the
newest day's own share (`newest day <date> (<READ_RULE> snapshots): a of b`), counting only snapshots built under the
current read rule (`feature_snapshots.READ_RULE`, quant C3): ENG-FEATURE-PARITY passes on such days, and the 7-day
share keeps counting every row, the days before a fix included (docs/data/feature-parity-rc3.md). The status stays on
the window.

Never FAIL: skew degrades learning quality, it does not open or hold a position (the gate and the RiskGate are
unchanged), and a FAIL would page for a research-data fault. Read at most every CACHE_S per host; aux.db read-only.
"""
from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter
from typing import TYPE_CHECKING, Any

import pandas as pd

from goldbot.ops.checks._base import Check
from goldbot.ops.checks.learning import on_brain
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

PREFIX = "parity"
SERVED = ("active", "shadow")     # engine/shadow_scoring.SERVED_STATUSES (tests hold them equal)
WINDOW_D = 7
TOL = 1e-6                        # relative; the research-director's pass check (12-07)
MIN_SHARE = 0.99
WORST = 5
CACHE_S = 3600.0                  # snapshots land nightly: an hourly read sees every new join
_CACHE: dict[str, tuple[pd.Timestamp, list[Check]]] = {}


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def same(a: Any, b: Any, tol: float = TOL) -> bool:
    """Two feature values agree: both missing, or within `tol` relative (module docstring)."""
    x, y = _num(a), _num(b)
    if x is None or y is None:
        return x is None and y is None
    return abs(x - y) <= tol * max(1.0, abs(x), abs(y))


def differing(served: dict[str, Any], trained: dict[str, Any], columns: list[str] | None = None,
              tol: float = TOL) -> list[str]:
    """The columns (`columns`, default every column of either vector) on which the two vectors disagree."""
    cols = columns if columns is not None else sorted(set(served) | set(trained))
    return [c for c in cols if not same(served.get(c), trained.get(c), tol)]


def model_inputs(model_json: str | None) -> list[str] | None:
    """A stored model's feature inputs (its `inputs` without `side`), or None when it names none."""
    try:
        got = json.loads(model_json or "").get("inputs")
    except (ValueError, AttributeError):
        return None
    return [str(c) for c in got if str(c) != "side"] if isinstance(got, list) and got else None


def parity(con: sqlite3.Connection, *, since: pd.Timestamp, until: pd.Timestamp) -> list[dict[str, Any]]:
    """Per served model (newest first): joined candidates, how many match on its inputs and on every column, and the
    columns differing most often."""
    from goldbot.ops.checks.learning import open_spec_sql
    open_sql, closed = open_spec_sql()        # a closed spec's model has no parity line (focus 2026-12-15)
    models = con.execute(
        f"SELECT model_version, model FROM self_retrain_models WHERE status IN ({','.join('?' * len(SERVED))})"
        f"{open_sql} ORDER BY recorded_ns DESC, model_version", (*SERVED, *closed)).fetchall()
    from goldbot.research.feature_snapshots import READ_RULE
    lo, hi = int(since.value), int(until.value)
    vectors: dict[str, dict[str, Any] | None] = {}

    def vector(sha: str) -> dict[str, Any] | None:
        if sha not in vectors:
            r = con.execute("SELECT features FROM exploration_feature_vectors WHERE sha256 = ?", (sha,)).fetchone()
            vectors[sha] = json.loads(r[0]) if r is not None else None
        return vectors[sha]

    out: list[dict[str, Any]] = []
    for version, body in models:
        inputs = model_inputs(body)
        pairs = con.execute(
            "SELECT m.vector_sha256, s.vector_sha256, m.decision_ns, s.read_rule FROM exploration_model_scores m "
            "JOIN exploration_feature_snapshots s ON s.candidate_id = m.candidate_id "
            "WHERE m.model_version = ? AND m.decision_ns >= ? AND m.decision_ns < ? AND s.status = 'ok' "
            "AND s.vector_sha256 IS NOT NULL", (str(version), lo, hi)).fetchall()
        joined = matched = full = 0
        worst: Counter[str] = Counter()
        days: dict[str, list[int]] = {}   # UTC decision day -> [joined, matched on the inputs], current rule only
        spans: set[str] = set()                   # every joined day; `older`: a joined row of another read rule
        older = False
        for served_sha, snap_sha, dec_ns, rule in pairs:
            served, trained = vector(str(served_sha)), vector(str(snap_sha))
            if served is None or trained is None:
                continue
            joined += 1
            stamp = pd.Timestamp(int(dec_ns), tz="UTC").strftime("%Y-%m-%d")
            spans.add(stamp)
            current = rule == READ_RULE
            older |= not current
            day = days.setdefault(stamp, [0, 0]) if current else [0, 0]
            day[0] += 1
            if served_sha == snap_sha:
                matched += 1
                full += 1
                day[1] += 1
                continue
            diff = differing(served, trained, inputs)
            worst.update(diff)
            matched += not diff
            day[1] += not diff
            full += not differing(served, trained)
        newest = max(days) if days else None
        out.append({"model_version": str(version), "inputs": len(inputs) if inputs else None, "joined": joined,
                    "matched": matched, "full": full, "worst": worst.most_common(WORST),
                    "newest_day": (newest, *days[newest]) if newest is not None and (len(spans) > 1 or older)
                    else None})
    return out


def rows(found: list[dict[str, Any]]) -> list[Check]:
    """One `parity:<model_version>` row per served model (module docstring)."""
    from goldbot.research.feature_snapshots import READ_RULE
    out: list[Check] = []
    for p in found:
        name = f"{PREFIX}:{p['model_version']}"
        on = f"its {p['inputs']} inputs" if p["inputs"] else "every column (the model names no inputs)"
        if not p["joined"]:
            out.append(Check(name=name, status="ok",
                             reason=f"no scored candidate with a nightly snapshot in {WINDOW_D} d yet"))
            continue
        share = p["matched"] / p["joined"]
        line = (f"{p['matched']} of {p['joined']} scored candidates in {WINDOW_D} d match the nightly snapshot on {on} "
                f"({share:.1%}, tol {TOL:g} rel); {p['full']} on all columns")
        if p.get("newest_day"):
            day, n, ok = p["newest_day"]
            line += f"; newest day {day} ({READ_RULE} snapshots): {ok} of {n} ({ok / n:.1%})"
        if share < MIN_SHARE:
            worst = ", ".join(f"{c} {n}" for c, n in p["worst"])
            out.append(Check(name=name, status="warn",
                             reason=f"{line}: below {MIN_SHARE:.0%}, served on inputs it was not trained on "
                                    f"(worst: {worst})"))
        else:
            out.append(Check(name=name, status="ok", reason=line))
    return out


def _ro(ctx: HealthContext) -> sqlite3.Connection:
    from goldbot.db.connection import db_path
    return sqlite3.connect(f"file:{db_path(ctx.state_dir, 'aux')}?mode=ro", uri=True, timeout=5)


@register_check("global", block=BLOCK_TAIL, pos=187, when=on_brain)
def check_feature_parity(ctx: HealthContext) -> list[Check]:
    """`parity:<model_version>` per served self-retrain model (module docstring)."""
    key = str(ctx.state_dir)
    hit = _CACHE.get(key)
    if hit is not None and 0 <= (ctx.now - hit[0]).total_seconds() < CACHE_S:
        return hit[1]
    try:
        con = _ro(ctx)
        try:
            found = parity(con, since=ctx.now - pd.Timedelta(days=WINDOW_D), until=ctx.now)
        finally:
            con.close()
    except (sqlite3.Error, ValueError) as exc:
        return [Check(name=PREFIX, status="warn", reason=f"aux.db unreadable: {type(exc).__name__}")]
    got = rows(found)
    _CACHE[key] = (ctx.now, got)
    return got
