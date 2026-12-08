"""Every published cost of record, addressable by its version (finding COST-OF-RECORD-STALE, backlog 294; ADR 0064
point 1, ADR 0084 point 6).

A refresh is a new version in a new file, never a rewrite, so several tables sit side by side in `config/`:
`cost_of_record.yaml` (cor-2026-10-31.2) and `cost_of_record_v3.yaml` (cor-2026-11-15.5), the defaults
`arm_costs.yaml` names, and every later one as `cost_of_record_<version>.yaml`. This module finds them all by version:
- `published(dir)`: version -> `Published` (basis, path, end of its measurement window). Two files carrying one
  version, or a `cost_of_record_<version>.yaml` carrying another version, raise: a version names exactly one table.
- `newest(basis, dir)`: the table in force for NEW pre-registrations of that basis (latest measurement window, then the
  version's numeric `.N` suffix, `version_key`; quant F2 2026-12-07: ".10" is newer than ".9").
- `consumers(dir, discovery=...)`: every default consumer of a table -> the file it reads (quant NO-GO F1 2026-12-07,
  option (a)): health `costs:of_record` and `cost_refresh_check` judge the union of the newest per basis and these.
- `arms.load_costs(path, version=...)` swaps the pinned table in, so a line pinned to an older version keeps it.

Bases: "v1" (spread + floored slippage + commission, `cost_of_record.build_table`; `arms.CostOfRecord`) and "v3"
(`basis: fill_to_research_bar`, `cost_of_record.build_fill_to_bar`; `arms.FillToBarTable`). Read-only.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pandas as pd
import yaml

Basis = Literal["v1", "v3"]
BASES: tuple[Basis, ...] = ("v1", "v3")
PATTERN = "cost_of_record*.yaml"
PREFIX = "cost_of_record_"
DEFAULT_FILES = frozenset({"cost_of_record.yaml", "cost_of_record_v3.yaml"})   # named by basis, not by version
V3_BASIS = "fill_to_research_bar"


@dataclass(frozen=True)
class Published:
    version: str
    basis: Basis
    path: Path
    measured_until: pd.Timestamp       # window_utc[1]: the end of its measurement window (UTC)
    brokers: tuple[str, ...] = ()      # the brokers with gold cells (cell keys without an instrument suffix)


def _read(path: Path) -> Published:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        version = str(raw["version"])
        end = pd.Timestamp(raw["window_utc"][1])
        brokers = tuple(sorted(str(k) for k in (raw.get("cells") or {}) if ":" not in str(k)))
    except (OSError, yaml.YAMLError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise ValueError(f"cost of record {path.name} unreadable: {type(exc).__name__}") from exc
    end = end.tz_localize("UTC") if end.tzinfo is None else end.tz_convert("UTC")
    basis: Basis = "v3" if raw.get("basis") == V3_BASIS else "v1"
    if path.name not in DEFAULT_FILES and path.stem != PREFIX + version:
        raise ValueError(f"{path.name} carries version {version!r}: a versioned file carries its own version")
    return Published(version=version, basis=basis, path=path, measured_until=end, brokers=brokers)


def published(config_dir: str | Path) -> dict[str, Published]:
    """version -> Published for every cost of record in `config_dir` (module docstring)."""
    out: dict[str, Published] = {}
    for path in sorted(Path(config_dir).glob(PATTERN)):
        p = _read(path)
        if p.version in out:
            raise ValueError(f"cost of record version {p.version!r} is published twice ({out[p.version].path.name}, "
                             f"{path.name}): a version names one table")
        out[p.version] = p
    return out


def version_key(version: str) -> tuple[str, int]:
    """Sort key of a version "cor-<date>.N": the stem, then N as an integer (quant F2: ".10" after ".9"); a version
    without a numeric suffix sorts as N = -1 under its own text."""
    stem, _, n = version.rpartition(".")
    return (stem, int(n)) if stem and n.isdigit() else (version, -1)


def newest(basis: Basis, config_dir: str | Path) -> Published:
    """The latest table of `basis` (latest measurement window, then `version_key`); LookupError when there is none."""
    got = [p for p in published(config_dir).values() if p.basis == basis]
    if not got:
        raise LookupError(f"no published cost of record of basis {basis} in {config_dir}")
    return max(got, key=lambda p: (p.measured_until, version_key(p.version)))


DISCOVERY = "research.discovery.cost_of_record"


def consumers(config_dir: str | Path, *, discovery: str | None) -> dict[str, Path]:
    """Every default consumer of a cost of record -> the table file it reads (quant NO-GO F1 2026-12-07): the cost
    model `arm_costs.yaml` (its v1 `cost_of_record` and its v3 `fill_to_bar_cost` or the sibling v3 default,
    `arms.load_costs`), the setting `research.discovery.cost_of_record` (`discovery`; None leaves it out), and the
    module defaults `research.position.costs.COST_OF_RECORD` and `research.weekly_review.COST_OF_RECORD`. Every table
    lives in config/, so each is resolved by file name inside `config_dir` (a test folder stands in for config/). A
    missing arm_costs.yaml has no consumer entry."""
    from goldbot.research.arms import FILL_TO_BAR_FILE
    from goldbot.research.position.costs import COST_OF_RECORD as POSITION
    from goldbot.research.weekly_review import COST_OF_RECORD as WEEKLY
    folder = Path(config_dir)
    out: dict[str, Path] = {}
    model = folder / "arm_costs.yaml"
    if model.exists():
        raw = yaml.safe_load(model.read_text(encoding="utf-8")) or {}
        if raw.get("cost_of_record"):
            out["arm_costs.yaml cost_of_record"] = folder / str(raw["cost_of_record"])
        ftb = raw.get("fill_to_bar_cost") or (FILL_TO_BAR_FILE if raw.get("cost_of_record") else None)
        if ftb:
            out["arm_costs.yaml fill_to_bar_cost"] = folder / str(ftb)
    if discovery:
        out[DISCOVERY] = folder / Path(discovery).name
    out["research.position COST_OF_RECORD"] = folder / POSITION.name
    out["weekly_review COST_OF_RECORD"] = folder / WEEKLY.name
    return out


def charges(path: Path) -> dict[str, tuple[float, bool]]:
    """cell -> (what a screen charges, sparse) of the table at `path`: v1 "<broker>/<session>" round_trip_ci90[1]
    (`ArmCosts.charged_round_trip_usd` before the frozen floor), v3 "<broker>/<session>/<exit>" charged_usd. Cells
    without a charge are left out."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    v3 = raw.get("basis") == V3_BASIS
    out: dict[str, tuple[float, bool]] = {}
    for broker, sessions in (raw.get("cells") or {}).items():
        for session, cell in (sessions or {}).items():
            leaves = (cell or {}).items() if v3 else [("", cell or {})]
            for ex, leaf in leaves:
                if not isinstance(leaf, dict):
                    continue
                charge = leaf.get("charged_usd") if v3 else (leaf.get("round_trip_ci90") or [None, None])[1]
                if charge is not None:
                    out[f"{broker}/{session}" + (f"/{ex}" if v3 else "")] = (float(charge), bool(leaf.get("sparse")))
    return out


def cheaper_cells(consumer: Path, newest_path: Path) -> int:
    """How many non-sparse cells of the `consumer` table charge less than the same cell of the newest table."""
    new = charges(newest_path)
    return sum(1 for k, (c, sparse) in charges(consumer).items() if not sparse and k in new and c < new[k][0])


__all__ = ["BASES", "DISCOVERY", "Basis", "Published", "charges", "cheaper_cells", "consumers", "newest", "published",
           "version_key"]
