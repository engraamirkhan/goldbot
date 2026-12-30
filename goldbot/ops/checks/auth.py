"""Auth and mail health checks: keyring secrets (presence only), the email sign-in link."""
from __future__ import annotations

from typing import TYPE_CHECKING

from goldbot.ops.checks._base import OPTIONAL_SECRETS, REQUIRED_SECRETS, Check, _epoch
from goldbot.ops.checks.registry import BLOCK_STATIC, BLOCK_TAIL, register_check

if TYPE_CHECKING:
    from goldbot.ops.health import HealthContext


def _reclaimed(ctx: HealthContext) -> frozenset[str]:
    """The demo accounts read as reclaimed. In a `--static` run (mid-update) the operator's record alone decides, read
    only: no bridge is asked and no outage record is dropped."""
    if ctx.memo.get("static_only"):
        from goldbot.ops import reclaim
        try:
            marks = reclaim.marked(ctx.state_dir)
        except Exception:                      # noqa: BLE001 - an unreadable record excuses no missing key
            return frozenset()
        return frozenset(a.account_id for a in ctx.accounts if a.account_id in marks and not a.live)
    from goldbot.ops.checks.reclaim import reclaimed_accounts
    return reclaimed_accounts(ctx)


@register_check("static", block=BLOCK_STATIC, pos=30)
def check_secrets(ctx: HealthContext) -> Check:
    """Presence only. Values are never returned, compared or logged. A missing required key FAILs; a missing
    optional key (OPTIONAL_SECRETS: its feature switches off) is named in an ok line. A demo account recorded as
    reclaimed whose bridge does not answer needs no broker key: its bridge token existed only on the lost box and on the
    brain, so a rebuilt brain has no valid value to store (rebuild drill 2026-12-30). It is named, never dropped."""
    def present(key: str) -> bool:
        try:
            return bool(ctx.get_secret(key))
        except Exception:
            return False
    required = list(REQUIRED_SECRETS)
    missing = [k for k in required if not present(k)]
    unneeded: list[str] = []
    for a in ctx.accounts:     # a terminal on this machine needs its password; a bridged one needs the bridge token
        pw, bridge = f"mt5-{a.account_id}", f"mt5-bridge-token-{a.account_id}"
        url = f"mt5-bridge-url-{a.account_id}"
        bridged = present(bridge) and present(url)      # exactly when the engine uses the bridge (bridge_endpoint)
        have_keys = present(pw) or bridged
        if not have_keys and a.account_id in _reclaimed(ctx):
            unneeded.append(a.account_id)
            continue
        required.append(pw)
        if not have_keys:
            missing.append(f"{pw} (or {url} + {bridge} when the terminal runs behind the bridge)")
    optional = [k for k in OPTIONAL_SECRETS if not present(k)]
    hint = " (python -m goldbot.ops.accounts set <key>)"
    if missing:
        extra = f"; optional missing: {', '.join(optional)}" if optional else ""
        return Check(name="secrets", status="fail", reason=f"missing in keyring: {', '.join(missing)}{extra}{hint}")
    gone = f"; no broker key while reclaimed: {', '.join(unneeded)} (RUNBOOK 0.3f)" if unneeded else ""
    have = len(required) + len(OPTIONAL_SECRETS) - len(optional)
    if optional:      # SRE plan item 8 (alert fatigue): a feature that switches off without its key is a choice, not a
        # fault; a WARN for it was permanent noise that hid real warnings, so it reads ok and names what is off
        return Check(name="secrets", status="ok",
                     reason=f"{have} keys present; optional missing: {', '.join(optional)} (its feature is off){hint}{gone}")
    return Check(name="secrets", status="ok", reason=f"{have} keys present{gone}")


@register_check("global", block=BLOCK_TAIL, pos=120)
def check_email_link(ctx: HealthContext) -> Check:
    """The owner's email sign-in link hitting its hourly limit again and again (goldbot/api/auth.py
    `email_link_health_note`): warn, never fail, since password sign-in still works. Never names the address."""
    from goldbot.api.auth import email_link_health_note
    owner = ctx.settings.auth.owner_email if ctx.settings is not None else None
    note = email_link_health_note(ctx.state_dir, owner, _epoch(ctx.now))
    if note:
        return Check(name="email_link", status="warn", reason=note)
    return Check(name="email_link", status="ok", reason="no repeated sign-in link rate limiting")
