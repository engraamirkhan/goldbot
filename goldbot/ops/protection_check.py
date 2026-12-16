"""Read-only: does every open demo position carry a broker-side stop AND target right now? (P9-grace-fallback, RUNBOOK
"Bridge host reclaimed"). A stop and a target that rest with the broker are the only exits that survive the loss of
an MT5 box, its bridge or the brain; before a box may be reclaimed, and after it went, this is the first question.

Per enabled account, demo and real (trading-safety TS2 2026-12-07: a real-money account's stops matter most), it asks
the account's bridge (`account_positions`, every symbol; the only call made, never an order or a modify) through the
brain's tunnel, with a positions-only client (`PositionsOnlyBroker`): every bridge method but `account_positions` is
refused by the client itself before the network, whatever the bridge serves. Not ADR 0063's observe-only client: that
allowlist deliberately leaves positions out (security review of PR 236), so the check could never pass (CFO
2026-12-11, ObserveOnlyRefused on every account); this one is narrower still, one read and nothing else. When the bridge does not answer (the box is gone) it falls back to the
engine's last published rows (state/engine_<account>.json `open_risk_positions`), which carry the stop and (since
2026-12-16) the target, and says how old they are: that answer is UNKNOWN, never "protected".

Exit 0: every position on every account has both; 1: a position lacks one (the RUNBOOK says what to do); 2: an
account could not be read live (no endpoint, no answer). Never changes anything.

CLI (as the service user on the brain, in /opt/goldbot):
  python -m goldbot.ops.protection_check [--account <id> ...] [--json]
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Literal

from goldbot.base import FrozenRecord
from goldbot.execution.bridge import OBSERVE_REFUSAL, ObserveOnlyRefused, RemoteBroker

Verdict = Literal["protected", "unprotected", "unknown"]


class AccountProtection(FrozenRecord):
    account: str
    verdict: Verdict
    open: int
    no_stop: tuple[str, ...] = ()
    no_target: tuple[str, ...] = ()
    detail: str = ""


def _set(v: Any) -> bool:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return False
    return math.isfinite(f) and f > 0


def _get(p: Any, key: str) -> Any:
    return p.get(key) if isinstance(p, dict) else getattr(p, key, None)


def assess(account: str, positions: Iterable[Any]) -> AccountProtection:
    """From the broker's own positions (objects or dicts with position_id, sl, tp)."""
    rows = list(positions)
    no_stop = tuple(str(_get(p, "position_id")) for p in rows if not _set(_get(p, "sl")))
    no_target = tuple(str(_get(p, "position_id")) for p in rows if not _set(_get(p, "tp")))
    verdict: Verdict = "unprotected" if no_stop or no_target else "protected"
    detail = f"{len(rows)} open: " + ("every one has a broker stop and target" if verdict == "protected" else
                                      f"{len(rows) - len(no_stop)} with a stop, {len(rows) - len(no_target)} with a target")
    return AccountProtection(account=account, verdict=verdict, open=len(rows), no_stop=no_stop, no_target=no_target,
                             detail=detail)


def from_engine_state(account: str, state_dir: Path, now: float, why: str) -> AccountProtection:
    """The fallback when the bridge cannot be read: the engine's last rows, stops only, always UNKNOWN."""
    try:
        e = json.loads((state_dir / f"engine_{account}.json").read_text())
        rows = e.get("open_risk_positions")
        age = now - float(e.get("ts", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return AccountProtection(account=account, verdict="unknown", open=0, detail=f"{why}; no engine state either")
    if not isinstance(rows, list):
        return AccountProtection(account=account, verdict="unknown", open=0, detail=f"{why}; engine state has no rows")
    no_stop = tuple(str(_get(r, "position_id")) for r in rows if not _set(_get(r, "sl")))
    return AccountProtection(account=account, verdict="unknown", open=len(rows), no_stop=no_stop,
                             detail=(f"{why}; engine state {age / 60:.0f} min old lists {len(rows)} open, "
                                     f"{len(rows) - len(no_stop)} with a stop; targets unknown: check MT5"))


def check(accounts: list[str], read: Callable[[str], list[Any] | None], state_dir: Path,
          now: float) -> list[AccountProtection]:
    """`read(account)`: the broker's positions, or None when there is no endpoint; raising = no answer."""
    out = []
    for a in accounts:
        try:
            rows = read(a)
        except Exception as exc:                          # noqa: BLE001 - any failure is "could not read live"
            out.append(from_engine_state(a, state_dir, now, f"bridge did not answer ({type(exc).__name__})"))
            continue
        if rows is None:
            out.append(from_engine_state(a, state_dir, now, "no bridge endpoint on this host"))
            continue
        out.append(assess(a, rows))
    return out


def exit_code(results: list[AccountProtection]) -> int:
    verdicts = {r.verdict for r in results}
    return 1 if "unprotected" in verdicts else 2 if "unknown" in verdicts else 0


def render(results: list[AccountProtection]) -> str:
    lines = []
    for r in results:
        lines.append(f"{r.account}: {r.verdict.upper()} - {r.detail}")
        if r.no_stop:
            lines.append(f"  NO STOP: {', '.join(r.no_stop)}")
        if r.no_target:
            lines.append(f"  NO TARGET: {', '.join(r.no_target)}")
    return "\n".join(lines) or "no account"


# The only bridge method this check may send: a retry-safe read of every open position on the account (a test pins it)
PROTECTION_METHODS = frozenset({"account_positions"})


class PositionsOnlyBroker(RemoteBroker):
    """A bridge client that can read positions and nothing else (trading-safety TS2: "can only read"). Every
    RemoteBroker method goes through `_call`, so an order, stop change, close, sizing or history call raises
    ObserveOnlyRefused before anything is sent; the trading bridge never sees it."""

    def _call(self, method: str, *args: Any) -> Any:
        if method not in PROTECTION_METHODS:
            raise ObserveOnlyRefused(f"{OBSERVE_REFUSAL}: {method} refused for {self.name}; positions-only client, "
                                     "nothing was sent")
        return super()._call(method, *args)


def protection_broker(url: str, token: str, account: str, *, observe_only: bool = False) -> PositionsOnlyBroker:
    """The bridge client this check reads through: positions-only (TS2), so only PROTECTION_METHODS can be sent.
    `observe_only` (an ADR 0063 account) stacks the observe-only guard on top: positions are not an observe method,
    so the read is refused before the network and the account reads UNKNOWN (security review 2026-12-11, LOW 1).
    ObserveOnlyRefused is reused on purpose (same "nothing was sent" meaning); keep the two allowlists separate."""
    return PositionsOnlyBroker(url, token, name=f"mt5-remote-{account}-protection", timeout_s=15.0,
                               observe_only=observe_only)


def default_accounts() -> list[str]:
    """Every enabled account, demo and real (TS2)."""
    from goldbot.ops import accounts as acc_mod
    return [x.account_id for x in acc_mod.enabled_accounts(logins=False)]


def main(argv: list[str]) -> int:  # pragma: no cover - thin CLI over check (tested)
    ap = argparse.ArgumentParser(prog="python -m goldbot.ops.protection_check")
    ap.add_argument("--account", action="append")
    ap.add_argument("--state-dir", default="state")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    from goldbot.ops import accounts as acc_mod
    ids = a.account or default_accounts()

    def read(account: str) -> list[Any] | None:
        endpoint = acc_mod.bridge_endpoint(account)
        if endpoint is None:
            return None
        acc = acc_mod.load_accounts(logins=False).get(account)
        observe = acc is None or acc.is_observe_only          # unknown account: the stricter client
        return list(protection_broker(endpoint[0], endpoint[1], account, observe_only=observe).account_positions())

    results = check(ids, read, Path(a.state_dir), time.time())
    print(json.dumps([r.model_dump() for r in results]) if a.json else render(results))
    return exit_code(results)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
