# 0119: Bounded, staggered, off-session deploys with a per-account rule-4 check

Status: proposed (sre, 2026-12-07; CTO red-team 2026-12-07 F4, F8, A3)

## Context
Seven days to 2026-12-07 on the brain: 13 stops per engine, all three engines in the same second every time, 9 of
13 inside the London (07:00-10:00 UTC) or New York (12:30-15:30 UTC) opens. MT5 bridges were restarted with `--now`
in market hours on 4 deploys, all three boxes in one run. On 2026-12-06 19:52 an `ssh ... sudo goldbot-deploy` to
an MT5 box never returned after the box had finished (0-byte log; the box showed the target commit), so the run
never reached the other hosts; a second run 24 minutes later had to skip that box. `~/bin/goldbot-deploy-all` had no
ConnectTimeout, no keepalive and no overall timeout, and it lived outside the repo (no tests, no review). No deploy
log carried the per-account post-deploy check (CTO rule 4); the logs proved heartbeats only. Engine restarts also
reset in-memory frames, which degrades train/serve parity (F7), so every avoidable restart has a learning cost.

## Decision
1. goldbot-deploy-all moves into the repo (`goldbot/ops/linux/goldbot-deploy-all.sh`, POSIX sh, shellcheck clean,
   tests with a stubbed ssh). Every ssh: `ConnectTimeout=15`, `ServerAliveInterval=15`, `ServerAliveCountMax=4`, and
   an overall bound (600 s per host; 60 s for reads) by a portable watchdog (the Mac has no `timeout`). A timed-out
   host is judged by its checkout AND its last `deploys.jsonl` record before the next host is touched. MT5 boxes go
   one at a time, the canary (icm-probe) first; the first box not on the target holds every later box and the brain.
2. goldbot-deploy on the brain refuses a forward deploy Mon-Fri 07:00-10:00 and 12:30-15:30 UTC, and Fri
   20:00-22:00 UTC before the weekend close (trading-safety TS1, 2026-12-07), while an engine is enabled, unless `--live-fault "<reason>"`; by hand exit 75 with nothing changed, a Telegram approval is kept and
   applied by the timer after the window (recorded once). A bare `--now` (MT5 bridges in market hours) is refused:
   it needs the same `--live-fault` reason. The reason (filtered to printable text, 120 characters) is recorded.
   Rollbacks are never held.
3. The canary engine (icm-probe) starts first, without blocking (`systemctl restart --no-block`), and must write a
   loop heartbeat started after its restart with at least 2 completed passes within 240 s of the restart being issued
   (amended 2026-12-07, trading-safety TS1/TS4: only the canary is gated; the first pass runs on the warm start). Then
   the other units and the other engines come back back to back. A miss rolls the whole deploy back before any other
   engine runs the new version. Rollbacks restart without the gate. Each engine's downtime is in the deploy record.
   goldbot-deploy-all bounds the brain's ssh at 600 s + 4 x 240 s (TS3).
4. 600 s after the brain's record, goldbot-deploy-all prints `python -m goldbot.ops.deploy_check` (bridge, pass,
   decisions, entry, positions per account; PASS / PENDING / FAIL) into the deploy log; PENDING is rechecked once.
   A FAIL is reported with the rollback command; the rollback itself stays an operator action.

Options weighed for the stagger: (a) start-stagger on the shared checkout (chosen); (b) keep old engines running
while the checkout moves and restart them one by one (rejected: lazy imports in a running engine would load the new
code into the old process, a mixed-version engine); (c) immutable release directories with a per-engine switch (the
right end state: true stop-stagger, zero shared-checkout window; a larger change to a root-run script, proposed as a
follow-up). With (a) the engines still stop in the same second; what changes is that a bad version reaches only the
canary, the opens see no planned restart, and every deploy is verified per account.

## Consequences
- The CTO pass check "no two engine stops within 60 s" is NOT met by this change (shared checkout); it needs (c).
  Met: 0 planned engine restarts in the opens without a recorded reason, no unbounded deploy-all run, the rule-4
  block in every deploy log, a canary that stops a bad version at one engine.
- The other engines are down for the canary's start and two passes longer, once, not per engine (corrected
  2026-12-07, trading-safety TS1: the first version gated every engine, so the last of N engines waited for N-1
  passes, up to (N-1) x 240 s). Bounded by 240 s; the record's "engine down per engine" gives the measured figure, and
  tests/test_goldbot_deploy_sh.py pins it for 3 engines with a slow canary.
- An owner's Telegram tap in an open waits up to 3 h; the refusal record tells him once. A live fault in an open is
  deployed by hand with its reason.
- `~/bin/goldbot-deploy-all` (and the ops VM's copy) must be re-installed from the repo; until then the old script
  runs and has none of this.
- Amended 2026-12-08 (rule-4 decisions item; SRE review of the evening-deploy false FAIL, finding
  DEPLOY-RULE4-DAILY-BREAK): the engines journal a decision only when they have something to record, and the
  measured per-close journal coverage in open market is 86-89 % on the gold-only accounts (12-01..12-08: icm-demo
  427/480, vantage-demo 412/480, healthy runs of 4 missed closes), with no part from about an hour before the daily
  break until 23:30-00:15 UTC after the reopen and none after the Friday cut. So `deploy_check` judges decisions only
  at expected closes (session table open 90 min before to 60 min after; Friday closed from the friday_cut) and FAILs
  after 5 of them without a part (`deploy_check.missed_closes`). Detection latency for an engine that is alive but
  whose decision path is broken moves from 1 to 5 expected closes, about 17 to about 77 min after the deploy (the
  bridge, pass, entry and positions items still FAIL at the first check). A recheck due later than 30 min is a
  one-shot timer on the brain (hardened as goldbot-run-job@) that alerts PENDING or FAIL by Telegram with the
  rollback for what the run changed; goldbot-deploy-all exits 3 for that case. What would change this:
  DECISIONS-FRESHNESS lands (an engine marker at every decision close, rows or not, with a health check on its
  freshness); then `missed_closes` goes back to 1-2.
- What would change this: a measured canary pass time over 120 s (shorten the gate or move the gate to a lighter
  signal), or release directories landing (then the stop is staggered too and the session windows can narrow).
