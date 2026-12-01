# 0117: goldbot-deploy refuses an MT5 target whose start check could not run (amends ADR 0094)

Status: accepted (sre, trading-safety, 2026-12-01)

## Context
ADR 0094 lets a forward MT5 deploy that changes no bridge file move the checkout without restarting the bridges,
once the target's own start check (`goldbot.ops.bridge_files check`, as the service user) says ok. A problem (exit 3)
or a timeout (124, or 137 once `timeout -k` had to KILL it) restores the old checkout and refuses. Any other exit
("could not run": a crash of the target, no temporary directory, no enabled bridge) fell through to the full deploy,
which stops and restarts every bridge onto the target. So the one case where nothing had checked the target was the
one that reached a bridge restart (security review I3/L1 of PR #590). A bridge that does not come back costs the
engine its broker, and exits only run while it does.

## Decision
In `checkout_only` (goldbot/ops/linux/goldbot-deploy.sh):
- exit 0: checkout only, as before;
- exit 3 or a timeout (124/137): restore the old checkout and refuse, as before;
- any other exit, including 4 from the temporary directory and "no enabled bridge": restore the old checkout and
  refuse with `no bridge file changed, but the target's start check could not run (exit <rc>[: <detail>]); previous
  checkout kept, nothing restarted`.

Only three cases restore and then fall through to the full deploy (its own rollback; FULL_NOTE names the case):
1. `MODE=rollback` (recovery is never held back). Rollbacks never reach `checkout_only` today (main runs it for
   forward deploys only); the branch is a guard for any later caller, kept by
   `test_checkout_only_with_an_unrunnable_check_falls_through_for_a_rollback_and_refuses_a_deploy`;
2. the target changes dependencies: `git diff --quiet <cur> <target> -- pyproject.toml uv.lock` exits exactly 1
   (the running environment cannot judge it);
3. the target has no start check: `git cat-file -e <target>:goldbot/ops/bridge_files.py` fails while
   `git cat-file -e <target>^{commit}` succeeds.

Exit codes are read exactly: any other result of these git calls (a git error, 128) refuses, never falls through
(security L1 on the first version of this rule).

The market-hours hold of ADR 0094 applies to every fall-through.

A failed checkout of the target refuses; the full deploy's identical checkout repairs nothing and runs only after
every unit is stopped. Hardening on the same ruling: on the MT5 box, every full switch (a forward deploy whose
bridge files changed, and a manual `--rollback`) checks, before anything is stopped, that the target commit is in
the checkout's object store (`git cat-file -e <sha>^{commit}`) and that no tracked file is changed
(`git diff --quiet HEAD`, `git diff --cached --quiet`); otherwise it refuses with nothing stopped. This covers
rollbacks too (decision 2026-12-01): a dirty tree already made a rollback's checkout fail, only after every unit was
stopped; refused first, the operator cleans the tree and retries.

## Consequences
- An unchecked target never reaches a bridge restart, except for the three cases above, which keep the full deploy's
  rollback.
- A fault on the host (a full or read-only /tmp, no enabled bridge, a broken Wine Python) now blocks forward deploys
  until it is fixed; the refusal names the exit and the detail. Rollbacks and dependency changes still land.
- Tests: tests/test_goldbot_deploy_sh.py (`cannot_run_restores_the_checkout_and_refuses`, `ruled_exceptions`,
  `held_in_market_hours`, `rollback_exception`); exits 0, 3 and 124/137 keep their tests.
