"""`unit_drift`: are the systemd units root installed on the brain the ones in the repo (finding ROOT-UNIT-DRIFT)?

A deploy updates the checkout and installs no unit, so a changed unit (a memory limit, a sandbox) waits for a manual root
step. This compares every goldbot unit and drop-in with goldbot/ops/linux/systemd/ of the
running checkout, directive by directive (comments and blank lines do not count). `checkout_drift` covers the checkout
itself. It finds a forgotten step, not an attacker: whoever can write the checkout can change both sides' verdict.

  warn    by name: differs / not installed / not in the repo / outside the installed directory (a temporary unit, which
          a reboot removes and which hides an installed one) / can't read. What cannot be read is never ok
  ok      every one matches
  absent  not the brain (/etc/goldbot/role)
Drop-ins that are meant to be there are declared as files in systemd/dropins/<unit>.d/; one that is declared may be
missing (its values are in the unit too). Reads files only, needs no root, changes nothing. It cannot see a unit that is
installed but not loaded (`systemctl daemon-reload`) or a process older than its unit (RUNBOOK 0.9)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from goldbot.config import ROOT
from goldbot.ops.checks._base import Check
from goldbot.ops.checks.registry import BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext

NAME = "unit_drift"
HOW = "RUNBOOK 0.9"
REPO_UNITS = ROOT / "goldbot" / "ops" / "linux" / "systemd"
INSTALLED = "etc/systemd/system"
# the other places systemd loads a unit from; a goldbot unit in one of them was not put there by our install step
ELSEWHERE = ("etc/systemd/system.control", "run/systemd/system.control", "run/systemd/transient", "run/systemd/system",
             "usr/local/lib/systemd/system", "usr/lib/systemd/system")
# what brain_bootstrap.sh installs (tests/test_unit_drift.py compares the two)
EXPECTED = ("goldbot-supervisor.service", "goldbot-engine@.service", "goldbot-api.service", "goldbot-scheduler.service",
            "goldbot-telegram.service", "goldbot-news.service", "goldbot-bridge-tunnel.service",
            "goldbot-bridge-tunnel@.service", "goldbot-run-job@.service", "goldbot-dashboard-tunnel.service",
            "goldbot-dukascopy-pull.service", "goldbot-dukascopy-pull.timer", "goldbot-deploy.service",
            "goldbot-deploy.timer")
TRANSIENT = "run/systemd/transient"
# the deploy tools' own one-off units, in TRANSIENT only: the check after a deploy, its restart watch, a deploy by hand
TEMPORARY_OK = ("goldbot-rule4-", "goldbot-deploy-watch-", "goldbot-deploy-manual-")
# a drop-in made per account; declared once, under the template unit, with <port> for the one part that differs
PER_ACCOUNT = re.compile(r"goldbot-bridge-tunnel@[a-z0-9-]+\.service\.d/goldbot-instance\.conf")
PER_ACCOUNT_DECLARED = "goldbot-bridge-tunnel@.service.d/goldbot-instance.conf"
SUFFIXES = (".service", ".timer", ".socket", ".path", ".target", ".slice", ".mount")
FOR_ALL = ("service.d", "timer.d")           # drop-ins systemd applies to every unit, goldbot's too


def brain_root(root: Path = Path("/")) -> Path | None:
    """`root` on the brain, None elsewhere. A role file that exists but cannot be read counts as the brain."""
    try:
        return root if (root / "etc/goldbot/role").read_text(encoding="utf-8").strip() == "brain" else None
    except FileNotFoundError:
        return None
    except OSError:
        return root


def directives(text: str) -> list[str]:
    return [s for line in text.splitlines() if (s := line.strip()) and s[0] not in "#;"]


def _read(f: Path) -> list[str] | None:
    try:
        return directives(f.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None


def _scan(d: Path, prefix: str = "") -> dict[str, list[str] | None]:
    """{unit, or <unit>.d/<conf>: its directives; None when it cannot be read} of the goldbot files in `d`. A directory
    that cannot be read is one unreadable entry; one that does not exist is none."""
    out: dict[str, list[str] | None] = {}
    try:
        entries = sorted(d.iterdir())
    except FileNotFoundError:
        return out
    except OSError:
        return {prefix.rstrip("/") or str(d): None}
    for f in entries:
        if prefix:
            if f.name.endswith(".conf"):
                out[prefix + f.name] = _read(f)
        elif f.name.endswith(".d") and (f.name.startswith("goldbot") or f.name in FOR_ALL):
            out |= _scan(f, f"{f.name}/")
        elif f.name.startswith("goldbot") and f.name.endswith(SUFFIXES):
            out[f.name] = _read(f)
    return out


@register_check("global", block=BLOCK_TAIL, pos=192, when=lambda ctx: ctx.units_root is not None)
def check_unit_drift(ctx: HealthContext) -> Check | None:
    """See the module docstring."""
    if ctx.units_root is None:
        return None
    repo = _scan(REPO_UNITS) | _scan(REPO_UNITS / "dropins")
    if any(repo.get(n) is None for n in EXPECTED) or None in repo.values():
        return Check(name=NAME, status="warn", reason=f"can't check: the checkout's own unit files cannot be read; {HOW}")
    etc = ctx.units_root / INSTALLED
    found: dict[str, list[str]] = {}

    def add(kind: str, name: str) -> None:
        found.setdefault(kind, []).append(name)
    have = _scan(etc)
    if not etc.is_dir() or str(etc) in have:
        add("can't read", INSTALLED)
        have = {}
    else:
        for name in EXPECTED:
            if name not in have:
                add("not installed", name)
    for name, lines in have.items():
        if lines is None:
            add("can't read", name)
        elif PER_ACCOUNT.fullmatch(name):
            if [re.sub(r":\d{4,5} mt5@", ":<port> mt5@", x) for x in lines] != repo.get(PER_ACCOUNT_DECLARED):
                add("differs", name)
        elif name not in repo:
            add("not in the repo", name)
        elif lines != repo[name]:
            add("differs", name)
    for where in ELSEWHERE:
        for name, lines in _scan(ctx.units_root / where).items():
            if where == TRANSIENT and name.startswith(TEMPORARY_OK):
                continue
            if lines is None and name == str(ctx.units_root / where):
                add("can't read", where)
            else:
                add(f"in {where}", name)
    if not found:
        return Check(name=NAME, status="ok", reason=f"{len(have)} installed goldbot units and drop-ins match the repo")
    order = ("can't read", "differs", "not installed", "not in the repo")
    kinds = sorted(found, key=lambda k: (order.index(k) if k in order else len(order), k))
    return Check(name=NAME, status="warn", reason="; ".join(f"{k}: {', '.join(sorted(found[k]))}" for k in kinds)
                                                  + f". A deploy installs no units; {HOW}")
