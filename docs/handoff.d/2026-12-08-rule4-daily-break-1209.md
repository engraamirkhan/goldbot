- **Rule 4 after an evening deploy, 2026-12-08 (finding DEPLOY-RULE4-DAILY-BREAK; sre).**
  - The 21:40 UTC box deploy FAILed rule 4 on icm-demo and vantage-demo ("decisions none journalled although the
    21:45:00 close passed") and advised rolling back the brain, which had not been restarted. Normal: on 2026-12-07
    (no deploy) the gold-only engines wrote no decision part 21:00-23:30 UTC around the 21:59-23:02 break.
  - `deploy_check` now counts a 15m close as evidence only when the account's published session table has the market
    open from `deploy_check.reopen_quiet_min` before it to `pre_close_quiet_min` after it (settings, both 60). A gap
    there is PENDING with the next expected close and a `re-check after ... (recheck_at=...)` line; a silent engine
    at an open-market close still FAILs.
  - goldbot-deploy-all rechecks at that time when it is within `GOLDBOT_RULE4_RECHECK_MAX_S` (1800 s), else prints
    `rule 4: PENDING until <time> UTC` with the exact command. A FAIL after a deploy where the brain was `already
    running` names the boxes' rollback, not the brain's. Re-install `~/bin/goldbot-deploy-all` from the repo.
