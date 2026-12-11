"""geo-v1 artifact store and serving pointer (geo-v1 architecture 2026-12-11, section 2 and slice S2; aux migration 56).

* Artifacts (`geo_models`). "The body is JSON holding LightGBM model strings, never a pickle (ADR 0010)". The body also
  carries the lineage a rebuild needs (ADR 0106 d.7: "every model rebuildable from data version, settings, seed, code
  sha"): parent, kind, spec and feature versions, columns, data cutoff, rows sha, seed and code sha. model_sha is the
  sha256 of the body, so the sha names the whole artifact. `load` "verifies sha256(body) and the column cap" and
  refuses anything else with GeoArtifactError; nothing is ever served from an artifact it cannot vouch for.
* One artifact per slot (kind, parent, data cutoff): a re-run of the same night's fine-tune finds its slot taken and
  writes no second artifact (`slot_artifact`, and a unique index underneath).
* Serving pointer (`geo_serving`), a log read from the end: the newest promote / revert / close row names what serves
  (close serves nothing). With no champion, the SHADOW bootstrap (quant ruling 2026-12-11, aux migration 59
  `geo_shadow`): `shadow` points a model that scores every GEO candidate and sends nothing, written only from EMPTY,
  at most `max_attempts` per K (`shadow_attempts`); it leaves by `promote` (its one look passed), `shadow_failed`
  (no second look at that sha) or the kill latch, and never by a revert. `Pointer.state` says which. "Revert means re-pointing to parent_sha" (section 5): a fine-tune's trees are appended to its
  parent's, so its parent is exactly the model with those trees dropped. "Two reverts in 7 days freeze the model to the
  weekly refit": a freeze row makes the pointer `weekly_only` until a later weekly refit is promoted.
* "Serving fails closed" (section 4): no pointer, an unreadable store, or a pointer to an artifact that fails `load`
  serves nothing (`serving` returns None; the engine's geo_serve maps load errors to geo_off). An unreadable
  suspension table is `unread`, which the engine treats as suspended.

* History-read completion (quant ruling on 8a7df982): the gate a refit serves on is a completion row in the
  read-once ledger, {family geo-v1, window learn, status done, read_key, spec_sha, verdict, gate_sha}
  (`GeoReadDone`). S4's runner writes it once after history_read returns (`record_history_read_done`); S2 only
  reads it (`history_read_passed`): PASS only when the row's read_key and spec_sha match the booked K row and its
  verdict is PASS. An unreadable ledger, no row, or any other verdict (NULL, ABSTAIN, HARMFUL, NOT_READY) refuses.

Market-derived bodies stay on the brain (ADR 0048): this module writes to aux.db only. It imports nothing from the
engine, risk or execution packages and sends nothing.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from pydantic import ValidationError, model_validator

from goldbot.base import FrozenRecord, load_record, load_record_json
from goldbot.data.timeutil import epoch_ns
from goldbot.db.connection import Database
from goldbot.research.model import check_feature_cap
from goldbot.research.windows import Window, append_row, locked_ledger, parse_ledger, read_ledger

log = logging.getLogger("goldbot.geo_store")

Kind = Literal["refit", "finetune"]
Action = Literal["promote", "revert", "freeze", "close"]
BODY_FORMAT = "geo-v1-body-1"
REVERT_WINDOW = pd.Timedelta(days=7)
_REVERT_CLOSE = "revert:no_parent:"
_MODEL_COLS = ("model_sha", "parent_sha", "kind", "spec_version", "feature_version", "columns_json", "data_cutoff_ns",
               "rows_sha", "seed", "code_sha", "body", "report_json", "written_ns")


class GeoArtifactError(RuntimeError):
    """An artifact or pointer the store cannot vouch for (missing, sha mismatch, unreadable body, column cap, slot)."""


class GeoBody(FrozenRecord):
    """The artifact itself: what sha256 covers. heads: head name ("mean", "q20", "q80", "mfe", "mae") -> LightGBM model
    string."""
    format: str = BODY_FORMAT
    parent_sha: str | None
    kind: Kind
    spec_version: str
    feature_version: str
    columns: tuple[str, ...]
    data_cutoff_ns: int
    rows_sha: str
    seed: int
    code_sha: str
    heads: dict[str, str]


class GeoModel(FrozenRecord):
    """A stored artifact: its sha, the body text it hashes, the body's fields, and the run's report (outside the sha)."""
    model_sha: str
    parent_sha: str | None
    kind: Kind
    spec_version: str
    feature_version: str
    columns: tuple[str, ...]
    data_cutoff_ns: int
    rows_sha: str
    seed: int
    code_sha: str
    body: str
    report: dict[str, Any]

    def heads(self) -> dict[str, str]:
        return _parse(self.body, self.model_sha).heads


class Pointer(FrozenRecord):
    """What serves: the model sha, the log row that pointed at it (its seq and written_ns; `geo_shadow`'s for a
    shadow), whether nightly fine-tunes are frozen, and its state: `champion` (promoted, may send under the history
    PASS) or `shadow` (the bootstrap: scores every GEO candidate, sends nothing)."""
    model_sha: str
    seq: int
    action: Literal["promote", "revert", "shadow"]
    weekly_only: bool
    state: Literal["shadow", "champion"] = "champion"
    written_ns: int = 0
    frozen_ns: int | None = None       # when weekly_only: the first freeze row since the last refit promote

    @model_validator(mode="after")
    def _weekly_only_is_dated(self) -> Pointer:
        """SRE re-verify S7 N5: `weekly_only` always carries its freeze time, so the fine-tune's reason is always
        `weekly_only:<freeze day>` (the learning contract dates it, GEO_FINETUNE_DATED); never a bare one."""
        if self.weekly_only and self.frozen_ns is None:
            raise ValueError("a weekly_only pointer needs frozen_ns (its first freeze row)")
        return self


def body_sha(body: str) -> str:
    return hashlib.sha256(body.encode()).hexdigest()


def rows_sha(rows: pd.DataFrame) -> str:
    """sha256 of the training rows (columns, index and every value), so a rebuild proves it read the same rows."""
    h = hashlib.sha256(json.dumps([str(c) for c in rows.columns]).encode())
    h.update(pd.util.hash_pandas_object(rows, index=True).to_numpy().tobytes())
    return h.hexdigest()


def _ns(ts: pd.Timestamp) -> int:
    return int(epoch_ns(pd.DatetimeIndex([pd.Timestamp(ts)]))[0])


def _canonical(body: GeoBody) -> str:
    return json.dumps(body.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))


def _parse(body: str, sha: str) -> GeoBody:
    try:
        return load_record_json(GeoBody, body, source="aux.db geo_models")
    except (ValidationError, ValueError) as exc:
        raise GeoArtifactError(f"geo model {sha[:12]}: body is not a geo-v1 artifact ({type(exc).__name__})") from exc


def build(*, heads: dict[str, str], columns: tuple[str, ...], parent_sha: str | None, kind: Kind, spec_version: str,
          feature_version: str, data_cutoff_ns: int, rows_sha: str, seed: int, code_sha: str,
          report: dict[str, Any]) -> GeoModel:
    """A new artifact from fitted heads. Refuses more than 40 columns ("max 40 features per live model", the action
    column included) and an empty head set."""
    check_feature_cap(list(columns))
    if not heads or any(not isinstance(s, str) or not s for s in heads.values()):
        raise ValueError("a geo-v1 artifact needs at least one non-empty LightGBM head")
    body = _canonical(GeoBody(parent_sha=parent_sha, kind=kind, spec_version=spec_version,
                              feature_version=feature_version, columns=tuple(columns), data_cutoff_ns=data_cutoff_ns,
                              rows_sha=rows_sha, seed=seed, code_sha=code_sha, heads=dict(heads)))
    return GeoModel(model_sha=body_sha(body), parent_sha=parent_sha, kind=kind, spec_version=spec_version,
                    feature_version=feature_version, columns=tuple(columns), data_cutoff_ns=data_cutoff_ns,
                    rows_sha=rows_sha, seed=seed, code_sha=code_sha, body=body, report=dict(report))


def slot_artifact(db: Database, *, kind: Kind, parent_sha: str | None, data_cutoff_ns: int) -> str | None:
    """The sha already written for (kind, parent, cutoff), or None."""
    with db.connection() as conn:
        row = conn.execute("SELECT model_sha FROM geo_models WHERE kind = ? AND COALESCE(parent_sha, '') = ? "
                           "AND data_cutoff_ns = ?", (kind, parent_sha or "", data_cutoff_ns)).fetchone()
    return None if row is None else str(row[0])


def put(db: Database, model: GeoModel, *, now: pd.Timestamp) -> str:
    """Append the artifact (its sha returned). The same artifact again is a no-op; another artifact for a slot that is
    taken raises GeoArtifactError."""
    if body_sha(model.body) != model.model_sha:
        raise GeoArtifactError(f"geo model {model.model_sha[:12]}: sha is not the body's")
    taken = slot_artifact(db, kind=model.kind, parent_sha=model.parent_sha, data_cutoff_ns=model.data_cutoff_ns)
    if taken == model.model_sha:
        return taken
    if taken is not None:
        raise GeoArtifactError(f"slot ({model.kind}, {model.parent_sha}, {model.data_cutoff_ns}) already holds "
                               f"{taken[:12]}")
    with db.write() as conn:
        conn.execute(f"INSERT INTO geo_models ({', '.join(_MODEL_COLS)}) VALUES ({', '.join('?' * len(_MODEL_COLS))})",
                     (model.model_sha, model.parent_sha, model.kind, model.spec_version, model.feature_version,
                      json.dumps(list(model.columns)), model.data_cutoff_ns, model.rows_sha, model.seed,
                      model.code_sha, model.body, json.dumps(model.report, sort_keys=True), _ns(now)))
    return model.model_sha


def load(db: Database, sha: str) -> GeoModel:
    """The artifact `sha`, verified: present, sha256(body) == sha, a geo-v1 body within the column cap, and the row's
    columns equal to the body's. Anything else raises GeoArtifactError (serving maps it to geo_off)."""
    try:
        with db.connection() as conn:
            row = conn.execute("SELECT body, report_json, columns_json FROM geo_models WHERE model_sha = ?",
                               (sha,)).fetchone()
    except sqlite3.Error as exc:
        raise GeoArtifactError(f"geo model store unreadable ({type(exc).__name__})") from exc
    if row is None:
        raise GeoArtifactError(f"geo model {sha[:12]} missing")
    body, report_json, columns_json = str(row[0]), str(row[1]), str(row[2])
    if body_sha(body) != sha:
        raise GeoArtifactError(f"geo model {sha[:12]}: sha mismatch")
    b = _parse(body, sha)
    try:
        check_feature_cap(list(b.columns))
    except ValueError as exc:
        raise GeoArtifactError(f"geo model {sha[:12]}: {exc}") from exc
    if list(b.columns) != json.loads(columns_json):
        raise GeoArtifactError(f"geo model {sha[:12]}: row columns differ from the body's")
    return GeoModel(model_sha=sha, parent_sha=b.parent_sha, kind=b.kind, spec_version=b.spec_version,
                    feature_version=b.feature_version, columns=b.columns, data_cutoff_ns=b.data_cutoff_ns,
                    rows_sha=b.rows_sha, seed=b.seed, code_sha=b.code_sha, body=body, report=json.loads(report_json))


def _log_action(db: Database, sha: str | None, action: Action, reason: str, now: pd.Timestamp) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO geo_serving (model_sha, action, reason, written_ns) VALUES (?, ?, ?, ?)",
                     (sha, action, reason, _ns(now)))


def promote(db: Database, sha: str, *, reason: str, now: pd.Timestamp) -> None:
    """Point serving at `sha`, which must load (a corrupt artifact is never promoted)."""
    load(db, sha)
    _log_action(db, sha, "promote", reason, now)


def _pointer_row(conn: sqlite3.Connection) -> tuple[int, str | None, str, int] | None:
    row = conn.execute("SELECT seq, model_sha, action, written_ns FROM geo_serving "
                       "WHERE action IN ('promote', 'revert', 'close') ORDER BY seq DESC LIMIT 1").fetchone()
    return None if row is None else (int(row[0]), row[1], str(row[2]), int(row[3]))


def _shadow_row(conn: sqlite3.Connection) -> tuple[int, str, int] | None:
    """The live SHADOW: the newest `shadow` row whose model never failed its look and was never promoted."""
    row = conn.execute(
        "SELECT seq, model_sha, written_ns FROM geo_shadow s WHERE action = 'shadow' AND NOT EXISTS ("
        "SELECT 1 FROM geo_shadow f WHERE f.action = 'shadow_failed' AND f.model_sha = s.model_sha) AND NOT EXISTS ("
        "SELECT 1 FROM geo_serving p WHERE p.action = 'promote' AND p.model_sha = s.model_sha) "
        "ORDER BY seq DESC LIMIT 1").fetchone()
    return None if row is None else (int(row[0]), str(row[1]), int(row[2]))


def serving(db: Database) -> Pointer | None:
    """The pointer, or None (EMPTY, fail closed): a CHAMPION (`geo_serving`'s newest promote or revert row), else the
    live SHADOW (`geo_shadow`, the bootstrap: only ever written while no champion serves), else nothing (nothing
    promoted, serving closed, or the store unreadable)."""
    try:
        with db.read() as conn:
            row = _pointer_row(conn)
            if row is None or row[2] == "close" or row[1] is None:
                sh = _shadow_row(conn)
                if sh is None:
                    return None
                return Pointer(model_sha=sh[1], seq=sh[0], action="shadow", weekly_only=False, state="shadow",
                               written_ns=sh[2])
            last_refit = conn.execute(
                "SELECT COALESCE(MAX(s.seq), 0) FROM geo_serving s JOIN geo_models m ON m.model_sha = s.model_sha "
                "WHERE s.action = 'promote' AND m.kind = 'refit'").fetchone()[0]
            first = conn.execute("SELECT written_ns FROM geo_serving WHERE action = 'freeze' AND seq > ? "
                                 "ORDER BY seq LIMIT 1", (int(last_refit),)).fetchone()
    except sqlite3.Error as exc:
        log.warning("geo serving pointer unreadable (%s): serves nothing", type(exc).__name__)
        return None
    action: Literal["promote", "revert"] = "promote" if row[2] == "promote" else "revert"
    return Pointer(model_sha=str(row[1]), seq=row[0], action=action, weekly_only=first is not None,
                   written_ns=row[3], frozen_ns=None if first is None else int(first[0]))


def shadow_attempts(db: Database, k_id: str) -> int:
    """SHADOW bootstraps written under the K row `k_id` (the ruling's cap counts them, failed or promoted)."""
    with db.connection() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM geo_shadow WHERE action = 'shadow' AND k_id = ?",
                                (k_id,)).fetchone()[0])


def shadow(db: Database, sha: str, *, k_id: str, reason: str, now: pd.Timestamp, max_attempts: int) -> None:
    """EMPTY -> SHADOW(sha) (quant ruling 2026-12-11): only while nothing serves (no champion ever under this K, or
    the last one closed with no parent), never a model that had its look, at most `max_attempts` under `k_id`, and
    only an artifact that loads, never after the kill latch (procedure-wide and terminal for the spec; code review
    S6 C4). Raises GeoArtifactError otherwise; nothing written."""
    load(db, sha)
    if suspension_state(db) != "clear":
        raise GeoArtifactError("geo shadow refused: killed (the kill latch is set or unread; the spec is closed)")
    if serving(db) is not None:
        raise GeoArtifactError("geo shadow refused: a model is served (a shadow enters only from EMPTY)")
    with db.connection() as conn:
        seen = conn.execute("SELECT action FROM geo_shadow WHERE model_sha = ?", (sha,)).fetchall()
    if seen:
        raise GeoArtifactError(f"geo shadow refused: {sha[:12]} already had its shadow (failed or looked at)")
    if shadow_attempts(db, k_id) >= max_attempts:
        raise GeoArtifactError(f"geo shadow refused: {max_attempts} attempts under K {k_id} (bootstrap NULL)")
    with db.write() as conn:
        conn.execute("INSERT INTO geo_shadow (model_sha, action, k_id, reason, written_ns) VALUES (?, 'shadow', ?, ?, "
                     "?)", (sha, k_id, reason, _ns(now)))


def shadow_failed(db: Database, sha: str, *, reason: str, now: pd.Timestamp, k_id: str | None = None) -> None:
    """SHADOW(sha) -> EMPTY at its one fixed look (no second look at the same sha); `k_id` defaults to the shadow
    row's. Raises GeoArtifactError when `sha` is not the live shadow."""
    p = serving(db)
    if p is None or p.state != "shadow" or p.model_sha != sha:
        raise GeoArtifactError(f"geo shadow_failed refused: {sha[:12]} is not the live shadow")
    if k_id is None:
        with db.connection() as conn:
            k_id = str(conn.execute("SELECT k_id FROM geo_shadow WHERE seq = ?", (p.seq,)).fetchone()[0])
    with db.write() as conn:
        conn.execute("INSERT INTO geo_shadow (model_sha, action, k_id, reason, written_ns) VALUES (?, 'shadow_failed', "
                     "?, ?, ?)", (sha, k_id, reason, _ns(now)))


def lineage(db: Database, sha: str) -> tuple[str, ...]:
    """`sha` and its parent_sha chain in the store, newest first (the champion's ancestry the lineage prequential read
    is taken over); stops at a parent the store does not hold or at a repeat."""
    out: list[str] = []
    cur: str | None = sha
    with db.connection() as conn:
        while cur is not None and cur not in out:
            row = conn.execute("SELECT parent_sha FROM geo_models WHERE model_sha = ?", (cur,)).fetchone()
            if row is None:
                break
            out.append(cur)
            cur = row[0]
    return tuple(out)


def revert(db: Database, *, reason: str, now: pd.Timestamp) -> str | None:
    """Re-point serving to the served model's parent_sha (its sha returned). A served model without a parent in the
    store closes serving instead (None returned): the base arm keeps trading its own bracket. Raises GeoArtifactError
    when nothing is served."""
    p = serving(db)
    if p is None:
        raise GeoArtifactError("nothing is served: no revert")
    if p.state == "shadow":
        raise GeoArtifactError("a shadow has no revert (its exits: promotion, shadow_failed or the kill latch)")
    parent = load(db, p.model_sha).parent_sha
    if parent is not None and exists(db, parent):
        _log_action(db, parent, "revert", reason, now)
        return parent
    _log_action(db, p.model_sha, "close", _REVERT_CLOSE + reason, now)
    return None


def exists(db: Database, sha: str) -> bool:
    with db.connection() as conn:
        return conn.execute("SELECT 1 FROM geo_models WHERE model_sha = ?", (sha,)).fetchone() is not None


def reverts_since(db: Database, since: pd.Timestamp) -> int:
    """Reverts written at or after `since` (a revert that closed serving for want of a parent counts too)."""
    with db.connection() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM geo_serving WHERE written_ns >= ? AND (action = 'revert' OR "
                                "(action = 'close' AND reason LIKE ?))", (_ns(since), _REVERT_CLOSE + "%")
                                ).fetchone()[0])


def freeze(db: Database, *, reason: str, now: pd.Timestamp) -> None:
    """Freeze to the weekly refit: nightly fine-tunes stop until a later refit is promoted."""
    p = serving(db)
    _log_action(db, None if p is None else p.model_sha, "freeze", reason, now)


def suspend(db: Database, model_sha: str, *, rule: str, detail: str, now: pd.Timestamp) -> None:
    """Latch the kill rule (card: harm e-process > 20, or -0.05 R after 500 candidates). A second trip of the same rule
    on the same model keeps the first row."""
    with db.write() as conn:
        conn.execute("INSERT OR IGNORE INTO geo_suspended (model_sha, rule, detail, written_ns) VALUES (?, ?, ?, ?)",
                     (model_sha, rule, detail, _ns(now)))


RATE_TRIPWIRE = "rate_tripwire"


def hold(db: Database, *, rule: str, detail: str, now: pd.Timestamp) -> None:
    """Hold GEO rows to G0, no sends (card section 10a, the rate tripwire), until a `release` of the same rule."""
    with db.write() as conn:
        conn.execute("INSERT INTO geo_holds (action, rule, detail, written_ns) VALUES ('hold', ?, ?, ?)",
                     (rule, detail, _ns(now)))


def release(db: Database, *, rule: str, detail: str, now: pd.Timestamp) -> None:
    """Lift `rule`'s hold: written only by the pre-declared 0-K check (the kill sim rerun at the measured rate, every
    cell passing; `detail` carries its log sha256)."""
    with db.write() as conn:
        conn.execute("INSERT INTO geo_holds (action, rule, detail, written_ns) VALUES ('release', ?, ?, ?)",
                     (rule, detail, _ns(now)))


def hold_written(db: Database, rule: str) -> bool:
    """Whether `rule` ever held (the tripwire fires once; a released hold is not rewritten by the same window)."""
    with db.connection() as conn:
        return conn.execute("SELECT 1 FROM geo_holds WHERE rule = ? AND action = 'hold' LIMIT 1",
                            (rule,)).fetchone() is not None


def held(db: Database) -> bool:
    """True while any rule's newest row is a hold; an unreadable table is held (fail closed)."""
    try:
        with db.connection() as conn:
            rows = conn.execute("SELECT rule, action FROM geo_holds ORDER BY seq").fetchall()
    except sqlite3.Error as exc:
        log.warning("geo holds unreadable (%s): held", type(exc).__name__)
        return True
    last: dict[str, str] = {}
    for rule, action in rows:
        last[str(rule)] = str(action)
    return any(a == "hold" for a in last.values())


def suspension_state(db: Database) -> Literal["clear", "suspended", "unread"]:
    """`suspended` when any kill is latched, `unread` when the latch cannot be read (serving treats it as suspended),
    `clear` otherwise."""
    try:
        with db.connection() as conn:
            row = conn.execute("SELECT 1 FROM geo_suspended LIMIT 1").fetchone()
    except sqlite3.Error as exc:
        log.warning("geo suspension table unreadable (%s): counted as suspended", type(exc).__name__)
        return "unread"
    return "clear" if row is None else "suspended"


def suspended_since(db: Database) -> int | None:
    """When the kill latch was first set (the earliest `geo_suspended` row, ns); None when clear or unreadable. The
    learning contract dates `killed` by it (SRE re-verify S7 N3: WARN for 7 days from the latch, then FAIL)."""
    try:
        with db.connection() as conn:
            row = conn.execute("SELECT MIN(written_ns) FROM geo_suspended").fetchone()
    except sqlite3.Error:
        return None
    return None if row is None or row[0] is None else int(row[0])


FAMILY: Literal["geo-v1"] = "geo-v1"
Verdict = Literal["PASS", "NULL", "ABSTAIN", "HARMFUL", "NOT_READY"]


class GeoReadDone(FrozenRecord):
    """The history read's completion row in the read-once ledger (written once by S4's runner)."""
    family: Literal["geo-v1"] = FAMILY
    window: Literal["learn"] = "learn"
    status: Literal["done"] = "done"
    read_key: str
    spec_sha: str
    verdict: Verdict
    gate_sha: str
    written_ns: int


def _done_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if r.get("family") == FAMILY and r.get("window") == Window.LEARN.value
            and r.get("status") == "done"]


def record_history_read_done(ledger: Path | str, row: GeoReadDone) -> None:
    """Append the completion row under the ledger's lock; a second completion of the same read_key is refused
    (ValueError): the history read is read once."""
    p = Path(ledger)
    with locked_ledger(p) as fd:
        if any(r.get("read_key") == row.read_key for r in _done_rows(parse_ledger(p.read_text(encoding="utf-8"),
                                                                                 where=str(p)))):
            raise ValueError(f"the geo-v1 history read {row.read_key!r} is already complete")
        append_row(fd, row.model_dump(mode="json"))


def history_read_passed(ledger: Path | str, *, read_key: str, spec_sha: str) -> tuple[bool, str]:
    """(True, reason) only when the ledger's completion row for the booked read_key also carries the booked spec_sha
    and verdict PASS; (False, why) otherwise, an unreadable ledger included (fail closed)."""
    try:
        rows = _done_rows(read_ledger(ledger))
    except (OSError, ValueError) as exc:
        return False, f"history read: ledger unreadable ({type(exc).__name__})"
    if not rows:
        return False, "history read: no completion row"
    mine = [r for r in rows if r.get("read_key") == read_key]
    if not mine:
        return False, f"history read: no completion row for read_key {read_key!r}"
    try:
        done = load_record(GeoReadDone, mine[-1], source="window_reads.jsonl geo-v1 done")
    except ValidationError as exc:
        return False, f"history read: completion row unreadable ({type(exc).__name__})"
    if done.spec_sha != spec_sha:
        return False, "history read: spec_sha differs from the booked K row"
    if done.verdict != "PASS":
        return False, f"history read: verdict {done.verdict}"
    return True, "history read PASS"
