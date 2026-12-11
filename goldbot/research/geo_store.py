"""geo-v1 artifact store and serving pointer (geo-v1 architecture 2026-12-11, section 2 and slice S2; aux migration 56).

* Artifacts (`geo_models`). "The body is JSON holding LightGBM model strings, never a pickle (ADR 0010)". The body also
  carries the lineage a rebuild needs (ADR 0106 d.7: "every model rebuildable from data version, settings, seed, code
  sha"): parent, kind, spec and feature versions, columns, data cutoff, rows sha, seed and code sha. model_sha is the
  sha256 of the body, so the sha names the whole artifact. `load` "verifies sha256(body) and the column cap" and
  refuses anything else with GeoArtifactError; nothing is ever served from an artifact it cannot vouch for.
* One artifact per slot (kind, parent, data cutoff): a re-run of the same night's fine-tune finds its slot taken and
  writes no second artifact (`slot_artifact`, and a unique index underneath).
* Serving pointer (`geo_serving`), a log read from the end: the newest promote / revert / close row names what serves
  (close serves nothing). "Revert means re-pointing to parent_sha" (section 5): a fine-tune's trees are appended to its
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
from pydantic import ValidationError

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
    """What serves: the model sha, the log row that pointed at it, and whether nightly fine-tunes are frozen."""
    model_sha: str
    seq: int
    action: Literal["promote", "revert"]
    weekly_only: bool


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


def _pointer_row(conn: sqlite3.Connection) -> tuple[int, str | None, str] | None:
    row = conn.execute("SELECT seq, model_sha, action FROM geo_serving WHERE action IN ('promote', 'revert', 'close') "
                       "ORDER BY seq DESC LIMIT 1").fetchone()
    return None if row is None else (int(row[0]), row[1], str(row[2]))


def serving(db: Database) -> Pointer | None:
    """The served model's pointer, or None (fail closed): nothing promoted, serving closed, or the store unreadable."""
    try:
        with db.read() as conn:
            row = _pointer_row(conn)
            if row is None or row[2] == "close" or row[1] is None:
                return None
            last_refit = conn.execute(
                "SELECT COALESCE(MAX(s.seq), 0) FROM geo_serving s JOIN geo_models m ON m.model_sha = s.model_sha "
                "WHERE s.action = 'promote' AND m.kind = 'refit'").fetchone()[0]
            frozen = conn.execute("SELECT 1 FROM geo_serving WHERE action = 'freeze' AND seq > ? LIMIT 1",
                                  (int(last_refit),)).fetchone() is not None
    except sqlite3.Error as exc:
        log.warning("geo serving pointer unreadable (%s): serves nothing", type(exc).__name__)
        return None
    action: Literal["promote", "revert"] = "promote" if row[2] == "promote" else "revert"
    return Pointer(model_sha=str(row[1]), seq=row[0], action=action, weekly_only=frozen)


def revert(db: Database, *, reason: str, now: pd.Timestamp) -> str | None:
    """Re-point serving to the served model's parent_sha (its sha returned). A served model without a parent in the
    store closes serving instead (None returned): the base arm keeps trading its own bracket. Raises GeoArtifactError
    when nothing is served."""
    p = serving(db)
    if p is None:
        raise GeoArtifactError("nothing is served: no revert")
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
