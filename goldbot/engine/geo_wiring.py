"""geo-v1 serving wiring (architecture 2026-12-11 slice S4; S3 carry-over "S4 MUST set ex.geo_store when wiring an
account, or the store-only trail never runs"). Adapts S2's store (aux 56) and S1's model to S3's `geo_serve` protocols
and attaches them to the exploration block of a demo icm account that sets `geo_policy`.

* `AuxGeoStore` is `geo_serve.GeoStore` on aux.db: the pointer is `geo_store.serving` (None, i.e. nothing served, on
  any read error), its verdict PASS only while `geo_train.history_gate` passes (the same rule the weekly refit reads:
  the read ledger's PASS completion row for the booked read and the evaluator's continue; cached on both files'
  (inode, mtime, size)), psi_capped from the last fine-tune's PSI read (DESIGN "Drift and health": PSI > 0.25 sizes
  down to 50 %; an unreadable record counts as capped); `load` is `geo_store.load`
  (sha256 and column cap verified) wrapped as `ServedModel`; `suspended` raises when the latch cannot be read (serving
  fails closed); decisions are written once (INSERT OR IGNORE, the table refuses UPDATE) and the stored row returned.
* `ServedModel` is `geo_serve.GeoModel` over the artifact: the design is decoded from the sha-covered body
  (`geo_train.DesignMeta`), one decision vector scored per template with the mean, q20 and q80 heads; a model column
  missing from the vector raises (`MissingColumns`, counted), never scored as NaN.
* `wire` (ops.services.engine `wire_geo`, which guards the geo imports too, after the engine is built): sets
  `ex.geo_store` and `ex.geo` (`geo_serve.load`, which
  refuses real money, a non-icm broker and an account without geo_policy). Never raises: a failure leaves `geo` None
  (GEO rows send nothing, `geo_off:not_loaded`) and keeps `geo_store` when it was built, so the trail of an open GEO
  ticket still runs.

Nothing here sends an order: the RiskGate stays the only path (geo_serve.intent).
"""
from __future__ import annotations

import json
import logging
import math
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from goldbot.base import load_record_json
from goldbot.db.connection import Database
from goldbot.engine import geo_serve
from goldbot.engine.geo_serve import GeoDecision, GeoPointer, TemplateScore
from goldbot.research import geo_loop as gl
from goldbot.research import geo_store as gs
from goldbot.research import geo_train as GT
from goldbot.research import geo_v1 as G

log = logging.getLogger("goldbot.geo_wiring")

FINETUNE_JOB = "geo_finetune"


class MissingColumns(ValueError):
    """The decision vector lacks a column the served model was fitted on: nothing is scored."""


class ServedModel:
    """`geo_serve.GeoModel` over a verified artifact (module docstring)."""

    def __init__(self, model: gs.GeoModel) -> None:
        meta = GT.decode_meta(model.feature_version)
        self.model_sha = model.model_sha
        self.columns = tuple(model.columns)
        self.market = GT.market_of(self.columns)
        self.arms, self.tfs, self.sigma_ref = meta.arms, meta.tfs, float(meta.sigma_ref)
        heads = model.heads()
        missing = [h for h in G.HEADS if h not in heads]
        if missing:
            raise gs.GeoArtifactError(f"geo model {model.model_sha[:12]}: heads {missing} missing")
        self._boosters = {h: G._booster(heads[h]) for h in G.HEADS}
        self.missing_columns = 0              # scores refused for a model column missing from the vector

    def score(self, features: Mapping[str, Any], *, arm_id: str, tf: str, side: int,
              templates: Sequence[int]) -> list[TemplateScore]:
        """Every template's heads from one decision vector. A model column the vector does not carry raises
        MissingColumns, counted in `missing_columns` (geo_serve reports score_failed and sends nothing): it used to be
        scored as NaN, silently (trading-safety review 2026-12-11 LOW c). A carried None is the feature's own NaN."""
        gone = [c for c in self.market if c not in features]
        if gone:
            self.missing_columns += 1
            raise MissingColumns(f"geo model {self.model_sha[:12]}: the vector lacks {gone[:5]} ({len(gone)})")
        row = {c: features.get(c) for c in self.market}
        rows = pd.DataFrame([{**row, "side": int(side), "arm": arm_id, "tf": tf}])
        for c in self.market:
            rows[c] = pd.to_numeric(rows[c], errors="coerce").astype(float)
        X = G.design(rows, self.market, self.arms, self.tfs)
        P = {h: np.asarray(b.predict(X), dtype=float) for h, b in self._boosters.items()}
        return [TemplateScore(template=int(t), mean=float(P["mean"][t]), q20=float(P["q20"][t]),
                              q80=float(P["q80"][t])) for t in templates]


def last_psi_capped(db: Database) -> bool:
    """The last geo_finetune run's PSI read crossed PSI_SKIP (scheduler_jobs, aux.db). False when the fine-tune never
    ran or its result carries no PSI read. Fails closed (trading-safety review 2026-12-11 LOW b): a record that cannot
    be read, is not a JSON object, or whose PSI is not a finite number counts as capped, so a bad record sizes down
    and can never switch the cap off for every pointer read."""
    try:
        with db.connection() as conn:
            row = conn.execute("SELECT body FROM scheduler_jobs WHERE name = ?", (FINETUNE_JOB,)).fetchone()
        if row is None:
            return False
        body = json.loads(row[0])
        res = body.get("last_result") if isinstance(body, dict) else None
        if not isinstance(res, dict):
            return True
        psi = res.get("max_psi")
        if psi is None:
            return False
        if isinstance(psi, bool) or not isinstance(psi, (int, float)) or not math.isfinite(psi):
            return True
        return bool(gl.drift_skips(float(psi)))
    except Exception:                         # noqa: BLE001 - unread: capped, never uncapped
        return True


class AuxGeoStore:
    """`geo_serve.GeoStore` on aux.db (module docstring). `gate()`: (passed, why) of the history read."""

    def __init__(self, db: Database, *, gate: Callable[[], tuple[bool, str]],
                 psi_capped: Callable[[], bool] | None = None) -> None:
        self.db, self.gate = db, gate
        self.psi_capped = psi_capped if psi_capped is not None else (lambda: last_psi_capped(db))

    def serving(self) -> GeoPointer | None:
        p = gs.serving(self.db)
        if p is None:
            return None
        try:
            ok = self.gate()[0]
        except Exception:                     # noqa: BLE001 - an unread gate is no PASS: shadow only
            ok = False
        return GeoPointer(model_sha=p.model_sha, verdict=geo_serve.PASS_VERDICT if ok else None,
                          psi_capped=bool(self.psi_capped()), state=p.state,    # a shadow never sends (geo_serve)
                          held=gs.held(self.db))                                    # the rate tripwire (unreadable: held)

    def load(self, model_sha: str) -> ServedModel:
        return ServedModel(gs.load(self.db, model_sha))

    def suspended(self, model_sha: str) -> bool:
        state = gs.suspension_state(self.db)
        if state == "unread":
            raise sqlite3.OperationalError("geo_suspended unreadable")
        return state == "suspended"

    def decision(self, candidate_id: str) -> GeoDecision | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT body FROM geo_decisions WHERE candidate_id = ?", (candidate_id,)).fetchone()
        return None if row is None else load_record_json(GeoDecision, str(row[0]), source="geo_decisions body")

    def put_decision(self, d: GeoDecision) -> GeoDecision:
        role = "shadow" if d.shadow else "pass_through" if d.explored else d.branch
        with self.db.write() as conn:
            conn.execute("INSERT OR IGNORE INTO geo_decisions (candidate_id, account_id, arm_id, model_sha, role, "
                         "template, size_scale, propensity, written_ns, body) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (d.candidate_id, d.account_id, d.arm_id, d.model_sha, role, d.template, d.size_scale,
                          d.p_action, d.written_ns, d.model_dump_json()))
        got = self.decision(d.candidate_id)
        if got is None:
            raise sqlite3.OperationalError("geo decision not stored")
        return got


FileKey = tuple[int, int, int] | None


def _file_key(path: Path) -> FileKey:
    """(inode, mtime_ns, size) of `path`, None when it is not there: an append, rewrite or atomic replace moves it."""
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_ino, st.st_mtime_ns, st.st_size


def history_gate_reader(registry: Path, ledger: Path) -> Callable[[], tuple[bool, str]]:
    """The history gate read from the registry and the read-once ledger (the pointer is re-read every
    geo_serve.RELOAD_S, so a verdict recorded on the brain reaches serving within a minute). The answer is cached on
    both files' (inode, mtime, size): the read runs on the engine thread at bar close and the registry is ~17 MB, so
    it is parsed again only when either file moved (trading-safety review 2026-12-11 LOW a)."""
    cache: dict[str, tuple[tuple[FileKey, FileKey], tuple[bool, str]]] = {}

    def gate() -> tuple[bool, str]:
        key = (_file_key(registry), _file_key(ledger))
        hit = cache.get("gate")
        if hit is not None and hit[0] == key:
            return hit[1]
        rows = GT.read_registry(registry)
        got = GT.history_gate(rows, ledger, GT.booked(rows, ledger))
        cache["gate"] = (key, got)
        return got
    return gate


def wire(eng: Any, acc: Any, *, state_dir: str | Path, registry: Path, ledger: Path) -> None:
    """Attach geo-v1 serving to `eng.exploration` when `acc` serves it (demo, icm, geo_policy) and one of its
    exploration rows is a GEO row. Never raises (module docstring)."""
    ex = getattr(eng, "exploration", None)
    if ex is None or not getattr(acc, "geo_policy", False):
        return
    if not any(a.spec.geo_policy for a in ex.arms.values()):
        return
    try:
        store = AuxGeoStore(Database.open(state_dir, "aux"), gate=history_gate_reader(registry, ledger))
        ex.geo_store = store
        ex.geo = geo_serve.load(acc, store)
    except Exception as exc:                  # noqa: BLE001 - GEO rows send nothing; the engine and exits go on
        log.warning("geo-v1 serving not wired on %s (%s): GEO rows send nothing", getattr(acc, "account_id", "?"),
                    type(exc).__name__)
        ex.geo = None


__all__ = ["AuxGeoStore", "MissingColumns", "ServedModel", "history_gate_reader", "last_psi_capped", "wire"]
