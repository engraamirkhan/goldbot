"""geo-v1 wiring, research side (architecture 2026-12-11 slice S4: "Wire S2 to S1: a GeoTrainer adapter over geo_v1").

* `V1Trainer` is S2's `geo_loop.GeoTrainer` over S1's `geo_v1`: `fit` is `geo_v1.fit` (K booked for the spec, learn or
  demo rows only, the fine-tune appending `ft_trees` trees through `init_model` on the parent's design), `value` is the
  gate's value of the model's choice at f = 1 (`geo_v1.choose` over the feasible templates, 0 for a skip: card section
  5), `design` is `geo_v1.design` on the model's own market columns and vocabularies.
* The design an artifact needs to be served again (arm and timeframe vocabularies, sigma_ref) travels inside the
  artifact's sha-covered body as its `feature_version` (`DesignMeta`, canonical JSON), because geo_store's body
  (inside loop_sha) has no other field for it; the market columns are the body's columns minus the action columns.
  So `geo_store.load`'s sha256 check covers everything serving decodes, and a refit or a fine-tune can never be served
  with another model's vocabularies.
* `booked` finds the geo-v1 K row and its pinned shas: the latest registry trial row with config {"spec": "geo-v1",
  "spec_sha", "loop_sha"} (plan: "K row must carry spec_sha 9d1d1637... and loop_sha 6240e856...") and the read-once
  ledger's learn booking of family geo-v1 (its read_key). No row with both shas: not booked, nothing fits.
* `history_gate` is the one rule for "the history read passed", read by the weekly refit's report and by serving
  (the pointer's verdict): the ledger's completion row for the booked read_key and spec_sha says PASS
  (`geo_store.history_read_passed`) AND the evaluator's verdict on the K row is `geo_loop.HISTORY_PASS`.

Research only: nothing here imports the engine, the RiskGate or an order path, and nothing sends.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd

from goldbot.base import FrozenRecord, load_record_json
from goldbot.research import geo_labels as GL
from goldbot.research import geo_loop as gl
from goldbot.research import geo_store as gs
from goldbot.research import geo_v1 as G
from goldbot.research import windows as WN
from goldbot.research.director import verdict_of
from goldbot.research.registry import is_trial

META_VERSION: Literal["geo-v1-design-1"] = "geo-v1-design-1"


class DesignMeta(FrozenRecord):
    """What serving needs beyond the heads and columns: the vocabularies the arm and tf codes index and sigma_ref."""
    version: Literal["geo-v1-design-1"] = META_VERSION
    arms: tuple[str, ...]
    tfs: tuple[str, ...]
    sigma_ref: float


def encode_meta(meta: DesignMeta) -> str:
    return json.dumps(meta.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))


def decode_meta(text: str) -> DesignMeta:
    """The artifact's `feature_version` as a DesignMeta; ValueError when it is not one (serving fails closed)."""
    return load_record_json(DesignMeta, text, source="geo_models feature_version")


def market_of(columns: Sequence[str]) -> tuple[str, ...]:
    """The market columns of an artifact's columns (the action columns last, `geo_v1.design`)."""
    cols = tuple(columns)
    if cols[-len(G.ACTION_COLS):] != G.ACTION_COLS:
        raise ValueError(f"geo-v1 columns do not end with the action columns {G.ACTION_COLS}")
    return cols[:-len(G.ACTION_COLS)]


def boosters(model: gs.GeoModel, spec: G.GeoSpec = G.SPEC) -> G.GeoBoosters:
    """S1's GeoBoosters of a stored artifact (sha = the artifact's sha)."""
    meta = decode_meta(model.feature_version)
    return G.GeoBoosters(spec=spec, market=market_of(model.columns), columns=tuple(model.columns), arms=meta.arms,
                         tfs=meta.tfs, sigma_ref=meta.sigma_ref, heads=model.heads(), n_rows=0,
                         rows_sha=model.rows_sha, parent_sha=model.parent_sha, sha256=model.model_sha)


class V1Trainer:
    """`geo_loop.GeoTrainer` over `geo_v1` (module docstring). `seed` is the spec's (GeoSpec.seed, frozen by the card):
    the loop's seed only draws its history sample. Built from the served artifact for a fine-tune (`from_model`: its
    market columns, vocabularies and sigma_ref), or with market columns for a refit (vocabularies set by the fit)."""

    def __init__(self, *, market: Sequence[str], k_refs: str, registry_rows: Sequence[Mapping[str, Any]],
                 spec: G.GeoSpec = G.SPEC, parent: G.GeoBoosters | None = None) -> None:
        self.market = tuple(market)
        self.k_refs, self.registry_rows, self.spec = k_refs, list(registry_rows), spec
        self.parent = parent
        self.arms: tuple[str, ...] | None = parent.arms if parent is not None else None
        self.tfs: tuple[str, ...] | None = parent.tfs if parent is not None else None
        self.sigma_ref: float | None = parent.sigma_ref if parent is not None else None

    @classmethod
    def from_model(cls, model: gs.GeoModel, *, k_refs: str, registry_rows: Sequence[Mapping[str, Any]],
                   spec: G.GeoSpec = G.SPEC) -> V1Trainer:
        b = boosters(model, spec)
        return cls(market=b.market, k_refs=k_refs, registry_rows=registry_rows, spec=spec, parent=b)

    @property
    def columns(self) -> tuple[str, ...]:
        return (*self.market, *G.ACTION_COLS)

    @property
    def market_columns(self) -> tuple[str, ...]:
        return self.market

    @property
    def spec_version(self) -> str:
        return G.SPEC_VERSION

    @property
    def feature_version(self) -> str:
        if self.arms is None or self.tfs is None or self.sigma_ref is None:
            raise RuntimeError("geo-v1 trainer: no fit yet, so no vocabularies to record")
        return encode_meta(DesignMeta(arms=self.arms, tfs=self.tfs, sigma_ref=self.sigma_ref))

    def design(self, rows: pd.DataFrame) -> pd.DataFrame:
        return G.design(rows, self.market, self.arms, self.tfs)

    def fit(self, rows: pd.DataFrame, weight: np.ndarray, *, init: Mapping[str, str] | None,
            params: gl.FitParams | None, seed: int) -> dict[str, str]:
        """`geo_v1.fit` on `rows` weighted by `weight`. With `init` (the parent's heads) the parent's design and
        sigma_ref, the spec's fine-tune settings (which must be the loop's FINETUNE), and only the auxiliary heads the
        parent has (a head the parent lacks would make the child's head set differ: the loop refuses that)."""
        fine = init is not None
        if fine != (params is not None):
            raise ValueError("geo-v1 trainer: a fine-tune (init) runs FINETUNE params, a refit none")
        if params is not None and (params.num_boost_round, params.learning_rate, params.num_leaves,
                                   params.min_data_in_leaf) != (self.spec.ft_trees, self.spec.ft_learning_rate,
                                                                self.spec.ft_num_leaves, self.spec.ft_min_data_in_leaf):
            raise ValueError("geo-v1 trainer: the loop's FINETUNE params are not the spec's fine-tune settings")
        data = rows.assign(w=np.asarray(weight, dtype=float)).reset_index(drop=True)
        parent: G.GeoBoosters | None = None
        if init is not None:
            if self.parent is None:
                raise ValueError("geo-v1 trainer: a fine-tune needs the parent's design (V1Trainer.from_model)")
            parent = self.parent.model_copy(update={"heads": dict(init)})
            data = data.drop(columns=[c for h, c in G.AUX_HEADS.items() if h not in init and c in data.columns])
        m = G.fit(data, self.spec, k_refs=self.k_refs, registry_rows=self.registry_rows, init=parent,
                  market=None if fine else self.market)
        self.arms, self.tfs, self.sigma_ref = m.arms, m.tfs, m.sigma_ref
        return dict(m.heads)

    def predict(self, heads: Mapping[str, str], rows: pd.DataFrame) -> pd.DataFrame:
        """The decision of `heads` on `rows` (`geo_v1.choose`): tpl, skip, f, mean, q20_chosen per candidate."""
        if self.sigma_ref is None:
            raise RuntimeError("geo-v1 trainer: no sigma_ref (no fit and no parent)")
        X = self.design(rows)
        P = {h: np.asarray(G._booster(heads[h]).predict(X)).reshape(len(rows), G.N_TPL) for h in G.HEADS}
        return G.choose(P["mean"], P["q20"], P["q80"], G.feasible(rows), sigma_ref=self.sigma_ref, spec=self.spec)

    def value(self, heads: Mapping[str, str], rows: pd.DataFrame) -> np.ndarray:
        """Net R per candidate of the model's choice at f = 1 (the gate's value), 0 for a skip."""
        if not len(rows):
            return np.zeros(0)
        d = self.predict(heads, rows)
        net = rows[GL.NET_COLS].to_numpy(dtype=float)
        tpl, skip = d["tpl"].to_numpy(dtype=int), d["skip"].to_numpy(dtype=bool)
        return np.where(skip, 0.0, net[np.arange(len(rows)), tpl])


# ---------------------------------------------------------------------------------------------- K and the gate
class Booked(FrozenRecord):
    """The geo-v1 K row (registry trial) with both pinned shas, and the read-once ledger's booked read_key and the
    booking's ref (the history-read runner records the pinned history rows there: `rows`, `rows_sha256`)."""
    trial: dict[str, Any]
    k_refs: str
    spec_sha: str
    loop_sha: str
    read_key: str | None
    booking: dict[str, Any] = {}


def booked(registry_rows: Sequence[Mapping[str, Any]], ledger: Path | str) -> Booked | None:
    """The latest geo-v1 trial row carrying both spec_sha and loop_sha, and the ledger's learn booking of family
    geo-v1 (None while the read is not booked; an unreadable ledger reads as not booked). None: K not booked."""
    rows = [dict(r) for r in registry_rows if is_trial(dict(r)) and isinstance(r.get("config"), Mapping)
            and r["config"].get("spec") == G.SPEC_VERSION and r["config"].get("spec_sha")
            and r["config"].get("loop_sha")]
    if not rows:
        return None
    k = rows[-1]
    try:
        bookings = [r for r in WN.read_ledger(ledger) if r.get("family") == G.FAMILY
                    and r.get("window") == WN.Window.LEARN.value and r.get("status") in ("started", "resumed")]
    except (OSError, ValueError):
        bookings = []
    booking = dict(bookings[-1].get("ref") or {}) if bookings else {}
    key = booking.get("read_key")
    ref = str(k.get("trial") if k.get("trial") is not None else k.get("config_hash"))
    return Booked(trial=k, k_refs=ref, spec_sha=str(k["config"]["spec_sha"]), loop_sha=str(k["config"]["loop_sha"]),
                  read_key=None if key is None else str(key), booking=booking)


def history_gate(registry_rows: Sequence[Mapping[str, Any]], ledger: Path | str, k: Booked | None
                 ) -> tuple[bool, str]:
    """(True, why) only when the read ledger's completion row for the booked read_key and spec_sha says PASS AND the
    evaluator's verdict on the K row is HISTORY_PASS (`geo_loop.refit`'s gate, read the same way); else (False, why)."""
    if k is None:
        return False, "history read: K not booked"
    if k.read_key is None:
        return False, "history read: not booked in the read-once ledger"
    ok, why = gs.history_read_passed(ledger, read_key=k.read_key, spec_sha=k.spec_sha)
    if not ok:
        return False, why
    if verdict_of([dict(r) for r in registry_rows], dict(k.trial)) != gl.HISTORY_PASS:
        return False, "history read: registry verdict is not continue"
    return True, why


def read_registry(path: Path | str) -> list[dict[str, Any]]:
    """The trial registry's rows ([] when the file is missing: nothing is booked)."""
    p = Path(path)
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]


__all__ = ["META_VERSION", "Booked", "DesignMeta", "V1Trainer", "booked", "boosters", "decode_meta", "encode_meta",
           "history_gate", "market_of", "read_registry"]
