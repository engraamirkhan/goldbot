- The dashboard's public tunnel has a unit in the repo (`goldbot-dashboard-tunnel.service`): unprivileged, sandboxed, starts at boot.
  Each start gets a new random address; the Telegram service sends it to the owner, and health `dashboard_tunnel` fails while
  no address works. RUNBOOK 2.7 has the install, the checks and the undo. No account, no fixed name.
- The API serves no docs pages and no schema. `scripts/export_openapi.py` still writes `web/openapi.json`.
- Health `unit_drift` names the root-installed units and drop-ins on the brain that differ from the repo
  (RUNBOOK 0.9 installs the repo's copy, no restart).
- RUNBOOK 0.10 has the steps to close an unused listener and set the sshd options, with an undo that runs by itself.
