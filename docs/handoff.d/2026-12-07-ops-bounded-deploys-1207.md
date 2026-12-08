- Deploys bounded, staggered and off-session (ADR 0119, CTO red-team 2026-12-07 F4/F8): goldbot-deploy-all is now in
  the repo (`goldbot/ops/linux/goldbot-deploy-all.sh`; install with `install -m 755 ... ~/bin/goldbot-deploy-all`):
  every ssh has ConnectTimeout 15 s, keepalive 15 s x 4 and 600 s per host, a timed-out box is judged by its own
  record, MT5 boxes go canary first and one failure holds the rest. goldbot-deploy on the brain refuses engine
  restarts Mon-Fri 07:00-10:00 and 12:30-15:30 UTC without `--live-fault "<reason>"` (an approval waits for the
  window), a bare `--now` is refused, and engines start one at a time (icm-probe first) behind a first-pass gate.
  `python -m goldbot.ops.deploy_check` prints the per-account rule-4 block 10 min after each deploy. The root-owned
  goldbot-deploy must be re-installed on every host (RUNBOOK 0.5 "Installing a new goldbot-deploy").
- MT5 host reclaim fallback (P9): RUNBOOK 0.3f "Bridge host reclaimed"; `scripts/mt5_box_backup.sh` sends each box's
  Wine prefix and goldbot system files (no credentials) through the brain's append-only restic key
  (`goldbot.ops.box_backup`); `goldbot.ops.protection_check` (read-only) confirms every open demo position has a
  broker stop and target.
