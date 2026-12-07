"""Every published cost of record, addressable by its version (finding COST-OF-RECORD-STALE, backlog 294; ADR 0064
point 1, ADR 0084 point 6).

A refresh is a new version in a new file, never a rewrite, so several tables sit side by side in `config/`:
`cost_of_record.yaml` (cor-2026-10-31.2) and `cost_of_record_v3.yaml` (cor-2026-11-15.5), the defaults
`arm_costs.yaml` names, and every later one as `cost_of_record_<version>.yaml`. This module finds them all by version:
- `published(dir)`: version -> `Published` (basis, path, end of its measurement window). Two files carrying one
  version, or a `cost_of_record_<version>.yaml` carrying another version, raise: a version names exactly one table.
- `newest(basis, dir)`: the table in force for NEW pre-registrations of that basis (latest measurement window, then the
  version string): what health `costs:of_record` ages and `cost_refresh_check` judges.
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


def newest(basis: Basis, config_dir: str | Path) -> Published:
    """The latest table of `basis` (latest measurement window, then version); LookupError when there is none."""
    got = [p for p in published(config_dir).values() if p.basis == basis]
    if not got:
        raise LookupError(f"no published cost of record of basis {basis} in {config_dir}")
    return max(got, key=lambda p: (p.measured_until, p.version))


__all__ = ["BASES", "Basis", "Published", "newest", "published"]
