"""Write the five geo-v1 serving rows (docs/research/prereg-2026-12-11-geo-v1.md section 7; research-director review
2026-12-11 item 2): one NOT_TRIAL registry row per `<ARM>GEO` row of the spec, whose config_hash is the row's
`learning.k_id` (`research.arms.learning_k_config` of the arm, its frozen hash and the card), so the loader resolves it.

    python scripts/research/record_geo_rows.py            # dry run (the default): what would be written
    python scripts/research/record_geo_rows.py --apply    # write them, under the registry lock

Each row is 0 K: K is the card's single geo-v1 trial row (config "spec": "geo-v1" and this checkout's spec_sha), which
the evaluator books first. Without it the script refuses and writes nothing, and the loader refuses a GEO row anyway
(`arms.learning_refusal`): a serving row written early can never resolve a row with no K. Every row links to the K row
(`results.k_parent`, its config_hash) and carries spec_sha and the booked loop_sha. Idempotent: a row already in the
registry is not written again. Nothing here reaches an order.
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldbot.research import arms as A  # noqa: E402
from goldbot.research import geo_loop  # noqa: E402
from goldbot.research import geo_train as GT  # noqa: E402
from goldbot.research import geo_v1 as G  # noqa: E402
from goldbot.research.registry import NOT_TRIAL, TrialRegistry, config_hash, is_trial  # noqa: E402

SPEC = ROOT / "config" / "exploration_arms.yaml"
PREREG = "docs/research/prereg-2026-12-11-geo-v1.md"
AGENT = "evaluator"
RATIONALE = "geo-v1 serving row, 0 K; K is the card's single row"


class Refused(RuntimeError):
    """A precondition does not hold; nothing was written."""


def k_row(rows: Sequence[dict[str, Any]], spec_sha: str, loop_sha: str | None = None) -> dict[str, Any]:
    """The latest geo-v1 K row: a numbered trial whose config is spec geo-v1 with `spec_sha`; Refused when none, and
    when its loop_sha is not `loop_sha` (this checkout's `geo_loop.loop_sha()`; quant S6 ruling Q2: serving rows are
    never written for a K booked on another loop)."""
    got = [r for r in rows if is_trial(r) and isinstance(r.get("trial"), int) and isinstance(r.get("config"), dict)
           and r["config"].get("spec") == G.SPEC_VERSION and r["config"].get("spec_sha") == spec_sha]
    if not got:
        raise Refused(f"no geo-v1 K row (a numbered trial with spec_sha {spec_sha[:12]}) in the registry: the "
                      "evaluator books K first; nothing written")
    k = got[-1]
    if loop_sha is not None and k["config"].get("loop_sha") != loop_sha:
        raise Refused(f"the geo-v1 K row's loop_sha {str(k['config'].get('loop_sha'))[:12]} is not this checkout's "
                      f"loop_sha {loop_sha[:12]}: K is booked on another loop; nothing written")
    return k


def serving_rows(spec: Path = SPEC) -> dict[str, dict[str, Any]]:
    """arm id -> its serving row's config, for every `geo_policy` row of `spec`; its config_hash must be the row's
    k_id (asserted: the loader resolves exactly that hash)."""
    out: dict[str, dict[str, Any]] = {}
    for a in A.load_arms(spec, registry=Path("/nonexistent")):       # rows only: no registry read here
        if not a.geo_policy:
            continue
        cfg = A.learning_k_config(a.id, A.arm_hash(a), PREREG)
        k_id = A.Learning.model_validate(a.learning).k_id
        if config_hash(cfg) != k_id:
            raise Refused(f"{a.id}: serving row hash {config_hash(cfg)} is not its k_id {k_id}")
        out[a.id] = cfg
    return out


def record(registry: Path, spec: Path = SPEC, *, apply: bool = False) -> list[str]:
    """The arm ids whose serving row is missing (written with `apply`, under the registry lock); Refused without K."""
    spec_sha = G.spec_sha(G.SPEC)
    loop_sha = geo_loop.loop_sha()
    want = serving_rows(spec)

    def missing_of(rows: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        have = {r.get("config_hash") for r in rows}
        return k_row(rows, spec_sha, loop_sha), {arm: cfg for arm, cfg in want.items() if config_hash(cfg) not in have}
    if not apply:                                   # a dry run reads, never creates or locks the registry
        return sorted(missing_of(GT.read_registry(registry))[1])
    reg = TrialRegistry(registry)
    with reg.locked():
        k, missing = missing_of(reg._rows())
        for arm, cfg in sorted(missing.items()):
            row = reg.record(agent_id=AGENT, family=G.FAMILY, config=cfg, feature_version="n/a", status=NOT_TRIAL,
                             rationale=RATIONALE,
                             results={"kind": "geo_row", "arm": arm, "k_parent": k["config_hash"],
                                      "spec_sha": spec_sha, "loop_sha": k["config"].get("loop_sha")})
            if row["config_hash"] != config_hash(cfg):
                raise RuntimeError(f"{arm}: written hash {row['config_hash']} is not {config_hash(cfg)}")
    return sorted(missing)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--registry", default=str(A.REGISTRY_PATH))
    ap.add_argument("--apply", action="store_true", help="write the missing rows (default: dry run)")
    args = ap.parse_args(argv)
    try:
        arms = record(Path(args.registry), apply=args.apply)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    verb = "wrote" if args.apply else "would write"
    print(f"{verb} {len(arms)} geo-v1 serving rows: {', '.join(arms) or '(none missing)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
