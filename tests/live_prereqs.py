"""A findings register for tests of `accounts.unlock_live`, which refuses while a `blocks_live` row is not closed."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def write_prereqs(root: Path, *checks: dict[str, Any] | None, blocks_live: bool = True) -> None:
    """`root`/config/findings.yaml with one row LIVE-1, LIVE-2, .. per check (None: a manual row closed with evidence);
    no check at all: one closed manual row."""
    done = {"fn": "manual", "params": {"done_on": "2026-12-01", "evidence": "merged with its test"}}
    rows = [{"id": f"LIVE-{i}", "title": "A prerequisite of live", "owner": "sre", "severity": "high",
             "due": "2026-12-31", "source": "test", "check": c or done, "blocks_live": blocks_live}
            for i, c in enumerate(checks or (None,), 1)]
    (root / "config").mkdir(exist_ok=True)
    (root / "config" / "findings.yaml").write_text(yaml.safe_dump({"version": 1, "findings": rows}), encoding="utf-8")
