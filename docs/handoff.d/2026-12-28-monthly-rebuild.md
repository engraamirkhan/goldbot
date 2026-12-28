- One stored monthly review can be rebuilt on request: `goldbot.ops.run rebuild-monthly-review --month YYYY-MM [--dry-run]` (RUNBOOK
  "Rebuilding a monthly review", finding NOV-REVIEW-REBUILD). The job still builds a month once. The replaced version stays in the row
  (`earlier`); the month's open issue gets one comment and is closed when no flag is left; no Telegram message.
- A rebuild reads only `state/`, never a broker.
- Behaviour change, scheduled review and rebuild alike: an account whose balance snapshots leave out trading days of the month no longer
  reads reconciled, and the review names the days (weekends and CME full closures are no gap). December's snapshots stop on 2026-12-20,
  so the review of 1 January is expected to be flagged for every account.
- Behaviour change: an unreadable line in the closed-trade record keeps every account of the month from reading reconciled (before, it only
  flagged the review).
