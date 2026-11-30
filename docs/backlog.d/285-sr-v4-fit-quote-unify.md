---
number: 285
rank: 104
title: sr-v4 fit-path quotes onto quote_minutes at next refit
stage: Learning and retraining · BUILD
size: S
status: proposed
---
- **285. sr-v4 fit-path quotes onto quote_minutes at next refit.** Value: the live gate and the harm watch's offline
  scorer read the decision quote through `sr_v4_inputs.quote_minutes` (latest minute, feed precedence, age from
  close); the fit paths (`research/sr_v4.decision_quotes`, `research/history_rows.decision_quotes`, and the fit-time
  `--live-costs` median) still take the last minute to become visible. They agree on single-feed history bars whose
  availability is the close, so v0's cost(x) parity holds (quant r2 ruling); unify at the next refit (v1 / H-child),
  not during Phase B. Acceptance: on a single-feed history frame with availability = close,
  `sr_v4.decision_quotes` equals `decision_quote` (spread, mid) for every decision and is NaN exactly where
  `decision_quote` raises `stale_quote`/`no_quote`/`quote_time`; any refit adopting it re-records the rows' hash.
