- MT5 LiveUpdate loop, incident 2026-12-06 (docs/incidents/2026-12-06-mt5-liveupdate-loop.md; branch
  ops/mt5-liveupdate-loop-1206). The broker pushed build 6380. The terminal started its updater and exited 0, and the
  terminal unit's cgroup stop killed the updater. Both ICM terminals restarted 42 times on the old build, and both
  bridges were down 404 min (market closed, demo only).
  - Terminal unit: `ExecStopPost=-/usr/local/libexec/goldbot/mt5-liveupdate.sh stop-post`, with `TimeoutStopSec=90s`.
    The hook runs as mt5 (no `+`), and only after an exit 0. It acts only on a LiveUpdate line the terminal itself
    wrote, pending after the last start, and checks three things before it runs anything:
    - the line is in the log's real layout (code, level, time, source, message; checked on a box log): source
      `LiveUpdate`, message `start "...`;
    - the updater is under `C:\users\mt5\...\Terminal\<id>\liveupdate\`, where `<id>` must equal MD5 of
      UTF-16LE(upper(`C:\MT5\<install>`)), the folder id MT5 uses;
    - `/path` names this install.
    It then replays the updater and waits at most 75 s before Restart= starts the new build.
  - A second install's drop-in (mt5-instance.sh) passes its own dir. Without a dir, on a box with more than one
    install, the hook refuses: drop-ins written before this change lack the line, so re-run mt5-instance.sh there.
    `apply` is the manual path; `status` feeds health, counting starts only since the build last changed.
    Installed root-owned by mt5_bootstrap.sh, mt5-box-upgrade.sh install and mt5-second-terminal.sh.
  - goldbot-bridge-watchdog starts an inactive or failed bridge when all three hold: the bridge is enabled, its
    terminal unit is active, and it went down no later than the terminal's current run began. That is a bridge
    stopped by the terminal's stop through `Requires=`. A stop time that does not parse starts nothing, and a bridge
    stopped while its terminal ran stays stopped.
  - Health `mt5_terminal:<account>` (goldbot/ops/checks/mt5_terminal.py, BLOCK_TAIL 54) FAILs on:
    - a LiveUpdate loop: one pending, and at least 3 starts on the same build;
    - a restart loop: at least 5 automatic restarts in the last 60 min, and the unit is restarting now or up under
      10 min.
    It WARNs on one pending update, at least 3 restarts in the window, or a stopped unit.
    The window is the brain's own: each report's NRestarts goes to state/health_outages.db `terminal_restarts`, and
    the check sums the rises; a manual start counts from 0. The first report is not judged, and lifetime NRestarts
    never fails.
    Source: a `terms` key in the box's drift report, read over the same forced-command ssh as
    `checkout_drift:mt5`. A unit deactivating (the hook's window) counts as restarting.
  - RUNBOOK "MT5 LiveUpdate loop", including the rollout step for second installs. Findings row
    MT5-LIVEUPDATE-LOOP (sre, high, due 2026-12-11). Tests: tests/test_mt5_liveupdate.py,
    tests/test_mt5_terminal_loop.py, tests/test_engine_watchdog.py, tests/test_checkout_drift_mt5.py,
    tests/test_mt5_box_upgrade_sh.py.
