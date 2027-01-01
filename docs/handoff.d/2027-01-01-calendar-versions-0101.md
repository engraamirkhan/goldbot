- The economic calendar keeps the forecast it held before each release (CALENDAR-LAST-COPY-WINS). `calendar_events` and its readers, the
  tier-1 blackout included, are unchanged: one current row per event. `calendar_archive` then adds each changed version to the new
  append-only table `calendar_event_versions`, dated by when it was received (`available_utc`, not the job's slot). Research reads it with
  `goldbot.data.calendar_versions.held_before_release` or `held_at`, never `calendar_events`, for anything a model could have known.
- Behaviour change: a failed versions write leaves the job ok but shows as a health FAIL on the feedback-loop line until the next good run.
- To do on the brain, once, before the first backup prune: `scripts/recover_calendar_versions.py` (dry run, then `--apply`; RUNBOOK 0.6).
