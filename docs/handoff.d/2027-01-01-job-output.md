- A scheduled job that runs OK but produces nothing no longer reads OK (finding JOB-PRODUCES-NOTHING). Each run leaves a
  mark beside its result (`JobState.output`): produced, idle with the reason, or nothing. Health WARNs on `job:<name>` after
  the job's stated days without output (3 daily, 5 weekday, 14 weekly; `goldbot/ops/job_output.py` RULES). Idle is a
  reviewed list (switched off, reclaimed box, closed market, empty queue); any other skip reason counts as nothing. A new
  job without a rule fails the unit suite. Marks start at the first run after the deploy, so days count from there.
