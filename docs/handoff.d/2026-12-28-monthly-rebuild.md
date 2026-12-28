- One stored monthly review can be rebuilt on request: `goldbot.ops.run rebuild-monthly-review --month YYYY-MM [--dry-run]` (RUNBOOK
  "Rebuilding a monthly review", finding NOV-REVIEW-REBUILD). The job still builds a month once. The replaced version stays in the row
  (`earlier`); the month's open issue gets one comment and is closed when no flag is left; no Telegram message.
- A rebuild reads only `state/`, never a broker, and does not tie out a month whose balance snapshots miss its start or last day.
- Known gap: the scheduled job does tie out such a month, over the days it has. December's snapshots stop on 2026-12-20, so the review
  of 1 January can read reconciled without saying that the last days were not covered.
