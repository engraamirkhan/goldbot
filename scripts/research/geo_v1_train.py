"""geo-v1 history read (docs/research/prereg-2026-12-11-geo-v1.md sections 5-6; architecture 2026-12-11 slice S4):
the one read of the 2014-17 walk-forward that decides whether GEO rows may ever send.

    python scripts/research/geo_v1_train.py --rows <history rows parquet>            # dry run (the default)
    python scripts/research/geo_v1_train.py --rows <history rows parquet> --apply    # the read, once

Order, each step refusing before the next:
1. spec_sha (`geo_v1.spec_sha`: spec + geo_v1.py + geo_labels.py) and loop_sha (`geo_loop.loop_sha`: geo_loop.py +
   geo_store.py) of THIS checkout;
2. K booked: the latest geo-v1 trial row of the registry carries both, equal to this checkout's (`geo_train.booked`),
   else refused ("book K first"); the history rows are learn 2010-17 only (`sr_v4.assert_learn`);
   and the K row's config carries the rows' provenance (quant 2026-12-11, card section 1: "Rows file sha256 and
   ENTRY_RULE are carried in the K row config"): `rows_sha256`, `entry_rule`, `tiers_sha256` and `market_sha256`, each
   equal to the rows' (the builder's manifest `<rows>.json`, scripts/research/geo_history_rows.py, whose sha256 must be
   the file's; the market tuple's sha recomputed from the rows with `geo_v1.market_columns`), else refused;
3. read_key (`geo_v1.read_key`: spec, spec_sha and the rows' sha). Dry run: prints the shas, the K row, the read_key
   and the rows' counts, and writes nothing;
4. --apply: books the read in the read-once ledger (family geo-v1, window learn, ref {read_key, rows, rows_sha256}:
   the nightly loop re-reads exactly these bytes, `geo_jobs.history_frame`; `rows` is the absolute path of their copy
   at <state>/geo/history-<sha256>.parquet, backed up with state/), runs the leak suite (binding) and the
   walk-forward gate (`geo_v1.history_read`), and writes the completion row (`geo_store.record_history_read_done`,
   verdict and gate_sha). A second completion of the same read_key is refused by the store.

The evaluator then records its verdict on the K row (continue = HISTORY_PASS); GEO rows send only with both.
Market-derived rows and reports stay on the machine that ran the read (ADR 0048); nothing here reaches an order.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldbot.data import holdout_guard  # noqa: E402
from goldbot.db.connection import now_ns  # noqa: E402
from goldbot.research import geo_loop as gl  # noqa: E402
from goldbot.research import geo_store as gs  # noqa: E402
from goldbot.research import geo_train as GT  # noqa: E402
from goldbot.research import geo_v1 as G  # noqa: E402
from goldbot.research import sr_v4  # noqa: E402
from goldbot.research import windows as WN  # noqa: E402

HistoryRead = Callable[..., tuple[G.GateRead, G.LeakRead]]
PROVENANCE: tuple[str, ...] = ("rows_sha256", "entry_rule", "tiers_sha256", "market_sha256")   # in the K row config
# the units of the printed read (evaluator 2026-12-12): `geo_v1.GateRead` keeps the deltas per event and the bounds on
# the mean day sum, so a bound printed bare beside a delta reads as per event when it is per day
R_PER_EVENT = "R/event (mean over events, net, f = 1)"
R_PER_DAY = "R/day (one-sided 95 % day-block bound of the mean day sum; not per event)"
UNITS: dict[str, str] = {**{k: R_PER_EVENT for k in ("delta_vs_g0", "delta_vs_random", "delta_vs_perm",
                                                      "delta_vs_g0_sized", "v_model_mean")},
                         **{k: R_PER_DAY for k in ("lo95_vs_g0", "ub95_vs_g0", "lo95_vs_random", "lo95_vs_perm",
                                                   "lo95_model", "ub95_model")}}


class Refused(RuntimeError):
    """A precondition of the read does not hold; nothing was booked or written."""


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def market_sha(rows: pd.DataFrame) -> str:
    """sha256 of the JSON list of the market columns geo_v1 chooses on `rows` (`geo_v1.market_columns`)."""
    return hashlib.sha256(json.dumps(list(G.market_columns(rows))).encode()).hexdigest()


def provenance(rows_path: Path, rows: pd.DataFrame, file_sha: str) -> dict[str, str]:
    """The rows' PROVENANCE from the builder's manifest `<rows>.json` (its sha256 must be the file's; the market sha
    must be the rows' own); raises Refused."""
    man_path = Path(str(rows_path) + ".json")
    if not man_path.is_file():
        raise Refused(f"geo-v1: no builder manifest {man_path} beside the rows (scripts/research/geo_history_rows.py "
                      "writes it): the entry rule and tiers cannot be checked")
    man = json.loads(man_path.read_text())
    if man.get("sha256") != file_sha:
        raise Refused(f"geo-v1: the manifest {man_path.name} describes {str(man.get('sha256'))[:12]}, the rows are "
                      f"{file_sha[:12]}")
    got = {"rows_sha256": file_sha, "entry_rule": str(man.get("entry_rule") or ""),
           "tiers_sha256": str(man.get("tiers_sha256") or ""), "market_sha256": market_sha(rows)}
    if man.get("market_sha256") != got["market_sha256"]:
        raise Refused("geo-v1: the manifest's market tuple sha is not the one the rows give (geo_v1.market_columns)")
    if not got["entry_rule"] or not got["tiers_sha256"]:
        raise Refused("geo-v1: the manifest carries no entry_rule or tiers_sha256")
    return got


def plan(rows_path: Path, registry: Path, ledger: Path) -> dict[str, Any]:
    """Steps 1-3 (module docstring); raises Refused."""
    spec_sha, loop_sha = G.spec_sha(G.SPEC), gl.loop_sha()
    regs = GT.read_registry(registry)
    k = GT.booked(regs, ledger)
    if k is None:
        raise Refused("geo-v1: K is not booked (a geo-v1 trial row with spec_sha and loop_sha): book K first")
    if (k.spec_sha, k.loop_sha) != (spec_sha, loop_sha):
        raise Refused(f"geo-v1: the K row books spec {k.spec_sha[:12]} / loop {k.loop_sha[:12]}, this checkout is "
                      f"{spec_sha[:12]} / {loop_sha[:12]}: book a new K row for this code")
    G.require_k_booked(k.k_refs, regs, G.SPEC)
    if not rows_path.exists():
        raise Refused(f"geo-v1: no history rows at {rows_path}")
    rows = pd.read_parquet(rows_path)
    rows["decision_utc"] = pd.to_datetime(rows["decision_utc"], utc=True)
    holdout_guard.refuse(rows, what="geo-v1 history rows", col="decision_utc")     # the holdout first
    sr_v4.assert_learn(rows)
    file_sha = _sha256(rows_path)
    prov = provenance(rows_path, rows, file_sha)
    cfg = k.trial.get("config") or {}
    off = {f: v for f, v in prov.items() if cfg.get(f) != v}
    if off:
        raise Refused(f"geo-v1: the K row config does not carry these rows' {sorted(off)} (it must: card section 1); "
                      f"the rows give {json.dumps(off)}")
    return {"spec_sha": spec_sha, "loop_sha": loop_sha, "k_refs": k.k_refs, "read_key": G.read_key(G.SPEC, rows),
            "rows": str(rows_path), "rows_sha256": file_sha, "n_rows": len(rows), "provenance": prov,
            "years": {str(y): int(n) for y, n in rows["decision_utc"].dt.year.value_counts().sort_index().items()},
            "_rows": rows, "_registry": regs}


def keep_rows(src: Path, sha256: str, state_dir: Path) -> Path:
    """Copy the rows to `geo_jobs.durable_rows_path` (<state>/geo/history-<sha256>.parquet, backed up with state/),
    written to a temporary name and renamed, its sha256 checked; the absolute path the booking names (SRE review
    2026-12-11 MEDIUM 3). An existing copy with the right bytes is kept as it is."""
    from goldbot.ops.geo_jobs import durable_rows_path
    dest = durable_rows_path(state_dir, sha256).resolve()
    if dest.is_file() and _sha256(dest) == sha256:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".parquet.tmp")
    shutil.copyfile(src, tmp)
    if _sha256(tmp) != sha256:
        tmp.unlink(missing_ok=True)
        raise Refused(f"geo-v1: the copy of {src} is not the planned {sha256[:12]} (the file changed): not booked")
    os.replace(tmp, dest)
    return dest


def report(gate: dict[str, Any], leak: dict[str, Any]) -> dict[str, Any]:
    """The printed read: the gate and the leak suite as recorded, each bound's unit beside it (UNITS), and
    `shuffle_delta3_vacuous` on the leak legs. A shuffled walk-forward that keeps nothing gives Δ3 = 0 with SE 0 on
    every event, so its pass inside ±4 SE tests nothing; the flag says so instead of a silent pass. Printing only:
    the gate_sha and the leak verdict are computed from the records, never from this (geo_v1.py, inside spec_sha,
    is not edited for it)."""
    # Exact 0.0 is right: identical skip-all decisions give Δ3 and its SE exactly 0. The flag covers only the Δ3
    # half; the template-choice half (shuffle_choice_*) is a real test and is not covered by it.
    vacuous = leak.get("shuffle_delta") == 0.0 and leak.get("shuffle_se") == 0.0
    return {"gate": gate, "units": {k: u for k, u in UNITS.items() if k in gate},
            "leak": {**leak, "shuffle_delta3_vacuous": vacuous}}


def apply(p: dict[str, Any], ledger: Path, *, history_read: HistoryRead = G.history_read) -> gs.GeoReadDone:
    """Step 4 (module docstring): keep the rows, book, read, record."""
    kept = keep_rows(Path(p["rows"]), p["rows_sha256"], ledger.parent)
    WN.record_read_once(ledger, G.FAMILY, WN.Window.LEARN, ref={"read_key": p["read_key"], "rows": str(kept),
                                                                 "rows_sha256": p["rows_sha256"],
                                                                 "source_rows": str(Path(p["rows"]).resolve()),
                                                                 **{f: p["provenance"][f] for f in PROVENANCE[1:]}})
    read, leak = history_read(p["_rows"], G.SPEC, k_refs=p["k_refs"], registry_rows=p["_registry"], ledger=ledger,
                              booked_read=p["read_key"])
    gate_sha = hashlib.sha256(read.model_dump_json().encode()).hexdigest()
    done = gs.GeoReadDone(read_key=p["read_key"], spec_sha=p["spec_sha"], verdict=read.verdict, gate_sha=gate_sha,
                          written_ns=now_ns())
    gs.record_history_read_done(ledger, done)
    print(json.dumps(report(read.model_dump(mode="json"), leak.model_dump(mode="json")), indent=1))
    return done


def main(argv: Sequence[str] | None = None, *, history_read: HistoryRead = G.history_read) -> int:
    from goldbot.config import load_settings
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rows", type=Path, required=True, help="the learn 2010-17 history rows (parquet, labelled)")
    ap.add_argument("--registry", type=Path, default=None, help="trial registry (default settings.research.registry)")
    ap.add_argument("--apply", action="store_true", help="book and run the read (default: dry run, writes nothing)")
    a = ap.parse_args(argv)
    registry = a.registry or Path(load_settings().research.registry)
    ledger = registry.parent / WN.READS_LEDGER
    try:
        p = plan(a.rows, registry, ledger)
    except (Refused, G.KNotBooked) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({k: v for k, v in p.items() if not k.startswith("_")}, indent=1))
    if not a.apply:
        print("dry run: nothing booked or written (--apply runs the read once)")
        return 0
    done = apply(p, ledger, history_read=history_read)
    print(f"geo-v1 history read {done.read_key[:12]}: {done.verdict} (completion row written)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
