"""box-learn-v2 round 2: the fixed, quant-signed diagnostics on the saved decisions (0 K; ruling 2026-12-24 (b) section 2,
docs/research/diagnostics-2026-12-25-box-learn-v2-round2.md). Nothing is fitted, no policy is changed, the seven cells whose
seed gate failed are never touched. The output stays under ~/tmp (ADR 0048).

    uv run --extra dl python scripts/research/box_learn_diagnostics.py --ledger <window_reads.jsonl>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pickle
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldbot.data import holdout_guard  # noqa: E402
from goldbot.research import box_learn_labels as BL  # noqa: E402
from goldbot.research import box_learn_model as BM  # noqa: E402
from goldbot.research import windows as WN  # noqa: E402

V2 = Path.home() / "tmp" / "box-learn" / "v2"
OUT = V2 / "stage-b" / "diagnostics.json"                    # one place: read once
NOTE = ROOT / "docs" / "research" / "diagnostics-2026-12-25-box-learn-v2-round2.md"
SIGNED = "Status: **signed by the quant-reviewer"
# a kept decision that never became a trade: `score` counts it 0, and so does this
NO_TRADE = (BL.NO_RETEST, BL.NO_BAR, BL.STOP_NOT_BEYOND, BL.NA_STOP)
LABELS = ["event_id", "entry", "stop", "exit", "status", "stop_dist", "exit_reason", "nights", "gross_usd", "cost_usd",
          "swap_usd", "net_usd", "net_atr"]


def scored_cells(verdict: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(config/learner, T) of every cell whose outcomes the round took: a failed seed gate leaves `kept_atr` None."""
    return [(c, tf) for c, tfs in verdict["cells"].items() for tf, s in tfs.items() if s["kept_atr"] is not None]


def kept_ids(frames: Mapping[str, pd.DataFrame], want: Sequence[tuple[str, str]], ids: np.ndarray) -> list[str]:
    """The events whose label rows are loaded: the kept decisions of the scored cells, never those of another T."""
    out: set[str] = set()
    for c, tf in want:
        f = frames[c]
        out |= set(ids[f.loc[f["kept"].to_numpy(bool) & (f["tf"].astype(str) == tf).to_numpy(), "idx"].to_numpy(int)])
    return sorted(out)


def trades(fr: pd.DataFrame, event_ids: np.ndarray, labels: pd.DataFrame, entries: pd.DataFrame, spec: BL.LabelSpec
           ) -> pd.DataFrame:
    """The kept decisions of one cell with their label row and cost parts in ATR of T. `filled` False: no fill, 0."""
    k = fr[fr["kept"].to_numpy(bool) & (fr["tpl"].to_numpy(int) >= 0)].copy()
    k["event_id"] = event_ids[k["idx"].to_numpy(int)]
    tpl = [BM.TEMPLATES[t] for t in k["tpl"].to_numpy(int)]
    for j, c in enumerate(("entry", "stop", "exit")):
        k[c] = [t[j] for t in tpl]
    n = len(k)
    k = k.merge(labels, on=["event_id", "entry", "stop", "exit"], how="left", validate="one_to_one")
    k = k.merge(entries[["event_id", "entry", "entry_mid"]], on=["event_id", "entry"], how="left", validate="many_to_one")
    if len(k) != n or not k["status"].isin([BL.OK, *NO_TRADE]).all():
        raise SystemExit("REFUSED: a kept decision has no scored label row")
    k["filled"] = k["status"] == BL.OK
    f = k["filled"].to_numpy()
    with np.errstate(all="ignore"):
        atr = np.where(f, k["net_usd"] / k["net_atr"], np.nan)       # the label's own ATR of T
    if (f & ~np.isfinite(atr)).any():
        raise SystemExit("REFUSED: a trade's ATR cannot be recovered from its label")
    over = np.where(k["exit_reason"] == "stop", spec.overshoot_bp * 1e-4 * k["entry_mid"], 0.0)
    parts = {"gross": k["gross_usd"], "overshoot": over, "swap": k["swap_usd"],
             "round_trip": k["cost_usd"] - k["swap_usd"] - over}
    for name, v in parts.items():
        k[name] = np.where(f, np.asarray(v, float) / atr, 0.0)
    k["net"] = np.where(f, k["net_atr"], 0.0)
    off = k["gross"] - k["round_trip"] - k["overshoot"] - k["swap"] - k["net"]
    if (off.abs() > 1e-9).any() or (k["round_trip"] < -1e-9).any():
        raise SystemExit("REFUSED: gross minus the cost parts is not the net")
    return k


def check(k: pd.DataFrame, cell: Mapping[str, Any], name: str) -> None:
    f = k[k["filled"]]
    got = {"filled_kept_n": len(f), "kept_atr": f["net"].mean(), "net_usd_per_trade": f["net_usd"].mean(),
           "cost_r": (f["cost_usd"] / f["stop_dist"]).mean()}
    bad = {c: (v, cell[c]) for c, v in got.items() if not np.isclose(v, cell[c], rtol=1e-9, atol=1e-9)}
    if bad:
        raise SystemExit(f"REFUSED: {name} does not reproduce the recorded verdict: {sorted(bad)}")


def _mean(x: pd.DataFrame, col: str, spec: BM.ModelSpec) -> dict[str, float | None]:
    lo, hi = BM.cluster_bounds(x[col].to_numpy(float), x["week"].to_numpy(), x["day"].to_numpy(), spec, spec.alpha) \
        if len(x) > 1 else (None, None)
    return {"n": len(x), "mean": float(x[col].mean()) if len(x) else None, "lo": lo, "hi": hi}


def report(k: pd.DataFrame, spec: BM.ModelSpec) -> dict[str, Any]:
    f = k[k["filled"]]
    rank = k["best"].rank(method="first").to_numpy() - 1
    dec = (rank * 10 // len(k)).astype(int)
    by = k.groupby("year")["best"]                                   # each year is its own fold and fit
    up = (by.rank(method="first") > by.transform("size") / 2).to_numpy()
    return {
        "cost": {c: _mean(f, c, spec) for c in ("gross", "round_trip", "overshoot", "swap", "net")},
        "deciles": [{"decile": d + 1, "n": int((dec == d).sum()), "predicted": float(k["best"][dec == d].mean()),
                     "realised": float(k["net"][dec == d].mean())} for d in range(10) if (dec == d).any()],
        "upper_minus_lower": float(k["net"][up].mean() - k["net"][~up].mean()),
        "exit": {str(r): {"share": len(g) / len(f), **_mean(g, "net", spec)} for r, g in f.groupby("exit_reason")},
        "past_rollover": float((f["nights"] > 0).mean()),
        "year": {str(y): _mean(g, "net", spec) for y, g in f.groupby("year")},
        "side": {str(s): _mean(g, "net", spec) for s, g in f.groupby("side")},
    }


def readings(cells: Mapping[str, Mapping[str, Any]]) -> dict[str, bool]:
    """The note's rules, on C1/LightGBM only; 1d decides nothing."""
    c = {tf: cells[f"C1/lightgbm/{tf}"] for tf in ("15m", "1h", "4h")}
    m = c["15m"]
    return {"stop_ranking": all(x["upper_minus_lower"] <= 0 for x in c.values()),
            "stop_gross": all(x["cost"]["gross"]["mean"] <= 0 for x in c.values()),
            "drop_c3": m["cost"]["swap"]["mean"] < 0.04 or m["past_rollover"] < 0.10,
            "c2_weakened": m["exit"].get("stop", {"share": 0.0})["share"] < 0.30}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ledger", type=Path, required=True)
    p.add_argument("--stage-a", type=Path, default=V2 / "stage-a")
    p.add_argument("--synth", type=Path, default=V2 / "synth")
    p.add_argument("--read", type=Path, default=V2 / "stage-b")
    a = p.parse_args(argv)
    import box_learn_stage_b as S
    import pyarrow.parquet as pq
    if SIGNED not in NOTE.read_text():
        raise SystemExit("REFUSED: the note is not signed")
    commit = S.clean_commit()
    S.require_ledger(a.ledger)
    if OUT.exists():
        raise SystemExit(f"REFUSED: {OUT} exists, the diagnostics are read once")
    raw, blob = (a.read / "history_read.json").read_bytes(), (a.read / "decisions.pkl").read_bytes()
    rows = [json.loads(x) for x in a.ledger.read_text().splitlines() if x.strip()]
    mine = {r["status"]: r["ref"] for r in rows if r["family"] == BM.FAMILY_MODEL and r.get("round") == 2
            and r["status"] in (WN.SCORING, WN.VERDICT)}
    if (mine[WN.VERDICT]["verdict_sha256"], mine[WN.SCORING]["saved_sha256"]) != (
            hashlib.sha256(raw).hexdigest(), hashlib.sha256(blob).hexdigest()):
        raise SystemExit("REFUSED: the files are not the ones the ledger names")
    verdict, fits = json.loads(raw), pickle.loads(blob)["fits"]
    lspec = BL.LabelSpec()
    inp, _, _ = S.load(a.stage_a, a.synth, list(BM.PRIMARY_TFS), lspec, c5_required=True)
    holdout_guard.refuse(inp.events, what="box-learn diagnostics", col="decision_utc")   # every row read below is one of these
    ids = inp.events["event_id"].to_numpy()
    want = scored_cells(verdict)
    use = {c: fits[c].frame for c in {c for c, _ in want}}
    labels = pq.read_table(a.stage_a / "learn" / "labels.parquet", columns=LABELS,
                           filters=[("event_id", "in", kept_ids(use, want, ids))]).to_pandas()
    entries = pd.read_parquet(a.stage_a / "learn" / "entries.parquet", columns=["event_id", "entry", "entry_mid"])
    cells: dict[str, Any] = {}
    for c, tf in want:
        fr = use[c]
        k = trades(fr[fr["tf"].astype(str) == tf], ids, labels, entries, lspec)
        check(k, verdict["cells"][c][tf], f"{c}/{tf}")
        cells[f"{c}/{tf}"] = report(k, BM.FROZEN)
    S.write_atomic(OUT, json.dumps({"commit": commit, "note_sha256": hashlib.sha256(NOTE.read_bytes()).hexdigest(),
                                    "cells": cells, "readings": readings(cells)}, indent=2).encode())
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
