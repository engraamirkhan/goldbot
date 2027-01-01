"""The health checks, one module per area; `goldbot.ops.health` runs them and re-exports every name it always had.

  engine.py      engine and loop: engine state, loop heartbeat, tick errors, failed orders
  entries.py     demo exploration entry supply and silence (entry_silence)
  bridge.py      MT5 bridge: /health, compatibility, broker server clock
  host.py        host: CPU steal (sampled by the service heartbeats), the needrestart drop-in
  host_idle.py   host: the 7-day use against the provider's limits for an idle free instance (registered through
                 goldbot/ops/health.py's import, as findings.py is)
  tunnel.py      the SSH tunnel to each MT5 box: down or restart-looping (registered as host_idle.py is)
  unit_drift.py  the root-installed systemd units against the repo's copies (registered as host_idle.py is)
  dashboard_tunnel.py  the dashboard's public address: connected, and sent to the owner (registered as host_idle.py is)
  deploy_slot.py a deploy planned for a time that did not run (registered as host_idle.py is)
  feeds.py       feeds and data: costs, P&L basis, data quality, drift, feature versions, news, reconciliation
  risk.py        risk and limits: supervisor, owner halt, risk state, phase and gates, loss caps, throttle, open
                 risk, entry windows
  services.py    services and heartbeats: scheduler and jobs, heartbeats, schema skew, approvals, alerts, dead man
  auth.py        auth and mail: keyring secrets (presence only), the email sign-in link
  cpcv.py        CPCV/PBO evidence of gate-passing trials (M16, the promotion gate's input)
  learning.py    learning liveness judged by output (S5): every learner writes, every watcher watches, model
                 influence % of the decisions
  loop.py        the feedback loop (R140): learner weights, daily/weekly reviews, proposals read, registry sync, jobs
  findings.py    the findings register (R175): a critical/high finding past due and not closed (registered through
                 goldbot/ops/health.py's import, as discovery.py and compaction.py are)
  operations.py  ops and backups: settings, accounts, disk, deploys, backups, retention, restore drill, agent spend
  reclaim.py     a provider-reclaimed MT5 box: reclaimed:<account> instead of its per-account checks (P9-RECLAIM-EXPECTED)

Adding a check: write it in its area module with `@register_check(scope, block=..., pos=...)` (registry.py explains
the order) and put a threshold it alone uses next to it; the shared table in _base.py is for thresholds several checks
quote. run_checks picks the check up from the registry. Also re-export it from goldbot/ops/health.py (import and
`__all__`; tests/test_health_registry.py enforces it), and import any new area module here or its checks never register.
"""
from goldbot.ops.checks import (  # noqa: F401 - registers the checks
    auth,
    bridge,
    cpcv,
    engine,
    entries,
    feeds,
    host,
    learning,
    loop,
    operations,
    reclaim,
    risk,
    services,
)
