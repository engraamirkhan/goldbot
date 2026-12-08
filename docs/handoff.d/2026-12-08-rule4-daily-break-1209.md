- **Rule 4 after an evening deploy, 2026-12-08 (finding DEPLOY-RULE4-DAILY-BREAK; sre).**
  - The 21:40 UTC box deploy FAILed rule 4 on icm-demo and vantage-demo ("decisions none journalled although the
    21:45:00 close passed") and advised rolling back the brain, which had not been restarted. Normal: on 2026-12-07
    (no deploy) the gold-only engines wrote no decision part 21:00-23:30 UTC around the 21:59-23:02 break.
  - `deploy_check` counts a 15m close as evidence only when the account's published session table has the market
    open from `deploy_check.reopen_quiet_min` (90) before it to `pre_close_quiet_min` (60) after it, Friday closed from
    the friday_cut; decisions FAIL only after `missed_closes` (5) expected closes with no part (healthy runs of 4
    measured on icm-demo; 3 would FAIL them). Otherwise PENDING with the close it is judged at and a `re-check after
    ... (recheck_at=...)` line. Known limit: vantage's ~20-close silence on 12-02 would still FAIL a deploy then
    (finding DECISIONS-FRESHNESS: an engine per-close marker).
  - goldbot-deploy-all rechecks at recheck_at within `GOLDBOT_RULE4_RECHECK_MAX_S` (1800 s); later, it schedules a
    one-shot `systemd-run --on-calendar=@<recheck_at>` timer on the brain as the goldbot user running
    `deploy_check --alert` (PENDING / FAIL to Telegram via the notice path), printing the command if that fails. FAIL
    advice: the brain's rollback only when the brain reported `deployed`; the changed boxes' (timed-out ones
    included) when it was held, absent or `already running`; both when unsure. The scheduled unit is hardened as
    goldbot-run-job@ and `--collect`ed; its alert carries `--hint brain|boxes|both` and the changed boxes; the run
    exits 3 for PENDING with the recheck scheduled (1 for every other fault); ADR 0119 amended (latency 1 -> 5
    expected closes until DECISIONS-FRESHNESS).
  - After merge: install on the ops VM AND the Mac (`install -m 755 goldbot/ops/linux/goldbot-deploy-all.sh
    ~/bin/goldbot-deploy-all`), compare sha256 with the merged file and record both in the deploy note (RUNBOOK).
    `--on-calendar=@<epoch>` was not run on the brain from here: confirm once with `systemd-analyze calendar @<epoch>`.
