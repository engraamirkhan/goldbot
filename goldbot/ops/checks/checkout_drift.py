"""Checkout drift (prevention of incident 2026-12-01, docs/incidents/2026-12-01-foreign-scratchpad-script-on-brain.md):
an edit to the deployed checkout between deploys, by hand or by a stray script, waits silently until a restart
loads it. Nothing else compares the tree with what goldbot-deploy put there.

  checkout_drift  absent unless this is a deployed checkout: goldbot-deploy's record `state/deploys.jsonl` exists in
                  the state dir of the checkout the running code comes from (/opt/goldbot on the brain, and on an MT5
                  box wherever health runs there); never on a dev tree or a test state dir
                  warn  a tracked file is modified, staged or deleted (`git status --porcelain --untracked-files=no`;
                        untracked files are not drift: logs, raw/, a stray output file)
                  warn  HEAD is not the sha goldbot-deploy last recorded as running (`running_sha`, the same rule as
                        the script's ran_here(): deployed / deployed_degraded / rolled_back_manual run `to`,
                        rolled_back / rollback_reverted restored `from`, refused changes nothing). Not judged after a
                        `failed` record (what runs is unknown; `deploy` FAILs on it) or inside goldbot-deploy's own
                        window (state/deploy_window.json, source goldbot-deploy: HEAD is already the target before
                        the record is written, so health_after would read worse on every deploy). A manual alert
                        window does not hide drift.
                  warn  can't check (no git, not a repository, a timeout): never silent
                  ok    HEAD = the last deployed sha, no tracked change

Never FAIL: drift is not an outage, and a FAIL would page as one. In NOTIFY_ON_WARN: a tracked change in production
code is told the first time it is seen. Read-only: git runs with --no-optional-locks (no index refresh, no
.git/index write) and safe.directory set to the checkout, with a timeout; the record and window are read with a size
cap. Recovery: RUNBOOK "Checkout drift". No order path.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

from goldbot.config import ROOT
from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "checkout_drift"
GIT = "git"
GIT_TIMEOUT_S = 10.0
MAX_RECORD_BYTES = 4 << 20
SHOW_PATHS = 5
_SHA = re.compile(r"^[0-9a-f]{40}$")
RUNS_TO = ("deployed", "deployed_degraded", "rolled_back_manual")
RUNS_FROM = ("rolled_back", "rollback_reverted")


class CantCheck(Exception):
    """git could not answer."""


def _git(repo: Path, *args: str) -> str:
    try:
        r = subprocess.run([GIT, "--no-optional-locks", "-c", f"safe.directory={repo}", "-C", str(repo), *args],
                           capture_output=True, text=True, timeout=GIT_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise CantCheck(type(exc).__name__) from exc
    if r.returncode != 0:
        raise CantCheck((r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[0][:120])
    return r.stdout


def running_sha(state_dir: Path) -> tuple[str | None, str]:
    """(the sha goldbot-deploy last recorded as running, or None, and why): module docstring."""
    f = state_dir / "deploys.jsonl"
    try:
        with f.open(encoding="utf-8") as fh:
            text = fh.read(MAX_RECORD_BYTES)
    except OSError:
        return None, "no readable deploy record"
    sha: str | None = None
    why = "no readable deploy record"
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        result = str(r.get("result"))
        if result in RUNS_TO or result in RUNS_FROM:
            cand = str(r.get("to" if result in RUNS_TO else "from") or "")
            sha, why = (cand, f"{result} at {r.get('ts')}") if _SHA.match(cand) else (None, f"{result} names no sha")
        elif result == "failed":
            sha, why = None, f"last deploy failed at {r.get('ts')}: what runs is unknown (see `deploy`)"
    return sha, why


def _deploy_in_progress(state_dir: Path, now: pd.Timestamp) -> bool:
    """goldbot-deploy's own window (not a manual alert window) is open at `now`."""
    from goldbot.ops import deploy_window as D
    w = D._read(state_dir / "deploy_window.json")
    t = int(pd.Timestamp(now).timestamp())
    return w is not None and w.source == "goldbot-deploy" and w.start <= t <= w.until


def judge(repo: Path, state_dir: Path, now: pd.Timestamp) -> Check:
    """The rules of the module docstring for the checkout `repo` and its state dir."""
    try:
        head = _git(repo, "rev-parse", "HEAD").strip()
        changed = [ln[3:] for ln in _git(repo, "status", "--porcelain", "--untracked-files=no").splitlines() if ln]
    except CantCheck as exc:
        return Check(name=NAME, status="warn", reason=f"can't check the checkout {repo}: {exc}")
    warns: list[str] = []
    parts: list[str] = []
    if changed:
        more = f" and {len(changed) - SHOW_PATHS} more" if len(changed) > SHOW_PATHS else ""
        warns.append(f"{len(changed)} tracked change(s) in the deployed checkout: "
                     f"{', '.join(changed[:SHOW_PATHS])}{more}")
    expected, why = running_sha(state_dir)
    if expected is None:
        parts.append(f"HEAD {head[:8]} not compared ({why})")
    elif head == expected:
        parts.append(f"HEAD {head[:8]} = last deployed ({why})")
    elif _deploy_in_progress(state_dir, now):
        parts.append(f"HEAD {head[:8]}, last recorded {expected[:8]}: deploy in progress, not judged")
    else:
        warns.append(f"HEAD {head[:8]} is not the last deployed {expected[:8]} ({why}): the checkout was moved "
                     "outside goldbot-deploy")
    if warns:
        return Check(name=NAME, status="warn",
                     reason=("; ".join(warns + parts) + "; see RUNBOOK 'Checkout drift'")[:500])
    return Check(name=NAME, status="ok", reason=("no tracked change; " + "; ".join(parts))[:500])


def deployed_checkout(ctx: HealthContext) -> bool:
    """goldbot-deploy's record is in the state dir of the checkout this code runs from."""
    state = Path(ctx.state_dir)
    try:
        return (state / "deploys.jsonl").is_file() and state.resolve().parent == Path(ROOT).resolve()
    except OSError:
        return False


@register_check("global", block=BLOCK_TAIL, pos=52, when=deployed_checkout)
def check_checkout_drift(ctx: HealthContext) -> Check | None:
    """Tracked changes or a HEAD that is not the last deployed sha (module docstring)."""
    if not deployed_checkout(ctx):
        return None
    return judge(Path(ROOT), Path(ctx.state_dir), pd.Timestamp(ctx.now))
