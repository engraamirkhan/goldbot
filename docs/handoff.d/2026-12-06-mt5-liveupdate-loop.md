- MT5 LiveUpdate loop, incident 2026-12-06 (docs/incidents/2026-12-06-mt5-liveupdate-loop.md; branch
  ops/mt5-liveupdate-loop-1206). The broker pushed build 6380. The terminal started its updater and exited 0, and the
  terminal unit's cgroup stop killed the updater. Both ICM terminals restarted 42 times on the old build, and both
  bridges were down 404 min (market closed, demo only).
  - Terminal unit: `ExecStopPost=-/usr/local/libexec/goldbot/mt5-liveupdate.sh stop-post`, with `TimeoutStopSec=90s`.
    It runs as mt5 (no `+`), only after an exit 0, and only when the terminal's log ends in a LiveUpdate line for this
    install. It replays the logged updater command, after checking the command's exact form and that `/path` names
    this install. It waits at most 75 s, then lets Restart= start the new build. A second install's drop-in
    (mt5-instance.sh) passes its own dir. The same script's `apply` mode is the manual path; `status` feeds health.
    Installed root-owned by mt5_bootstrap.sh, mt5-box-upgrade.sh install and mt5-second-terminal.sh.
  - goldbot-bridge-watchdog starts an inactive or failed bridge when all three hold: the bridge is enabled, its
    terminal unit is active, and it went down no later than the terminal's current run began. That is a bridge
    stopped by the terminal's stop through `Requires=`. A bridge stopped while its terminal ran stays stopped.
  - Health `mt5_terminal:<account>` (goldbot/ops/checks/mt5_terminal.py, BLOCK_TAIL 54) FAILs on a LiveUpdate loop
    (a LiveUpdate pending and at least 2 in the recent log) or a restart loop (at least 10 NRestarts and restarting
    now or up under 10 min). It WARNs on one pending update, at least 3 recent restarts, or a stopped unit. Source:
    a new `terms` key in the box's drift report, read over the same forced-command ssh as `checkout_drift:mt5`. The
    bridge is down in this failure, so its /health cannot carry the cause. Older brains ignore the key and older boxes
    send none.
  - RUNBOOK "MT5 LiveUpdate loop"; findings row MT5-LIVEUPDATE-LOOP (sre, high, due 2026-12-11): install on every MT5
    box by an attended install (0.5) and record the result in the deploy note. Tests: tests/test_mt5_liveupdate.py,
    tests/test_mt5_terminal_loop.py, tests/test_engine_watchdog.py (watchdog start), tests/test_checkout_drift_mt5.py,
    tests/test_mt5_box_upgrade_sh.py.
