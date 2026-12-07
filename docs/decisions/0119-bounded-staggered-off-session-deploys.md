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
2. goldbot-deploy on the brain refuses a forward deploy Mon-Fri 07:00-10:00 and 12:30-15:30 UTC while an engine is
   enabled, unless `--live-fault "<reason>"`; by hand exit 75 with nothing changed, a Telegram approval is kept and
   applied by the timer after the window (recorded once). A bare `--now` (MT5 bridges in market hours) is refused:
   it needs the same `--live-fault` reason. The reason (filtered to printable text, 120 characters) is recorded.
   Rollbacks are never held.
3. Engines start one at a time, the canary first; each must write a loop heartbeat started after its restart with a
   completed pass within 240 s before the next engine starts; the other units come back after the canary. A miss
   rolls the whole deploy back before any later engine runs the new version. Rollbacks restart without the gate.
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
- Later engines are down one pass longer (about 20 to 60 s each on the ARM brain; to be measured on the first deploy
  and written in its deploy note). Deploys outside the opens absorb this.
- An owner's Telegram tap in an open waits up to 3 h; the refusal record tells him once. A live fault in an open is
  deployed by hand with its reason.
- `~/bin/goldbot-deploy-all` (and the ops VM's copy) must be re-installed from the repo; until then the old script
  runs and has none of this.
- What would change this: a measured canary pass time over 120 s (shorten the gate or move the gate to a lighter
  signal), or release directories landing (then the stop is staggered too and the session windows can narrow).
