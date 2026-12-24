- Exits (EXITS-PER-POSITION-TRY, widened): after about 1,054 refused tries in a row the close-retry wait overflowed, and
  the other closes and the kill switch of that tick could be skipped. The wait is now clamped
  (`close_retry.backoff_s`), every exit loop isolates each position (`goldbot/engine/exit_guard.py`), and
  `engine:<account>` FAILs when a decided close has been due for 5 minutes with its market open.
- A trading pass never parses the research registry: entries that rest on a changed file wait for a background read.
- Before any engine starts again: CLOSE-RETRY-AT-OPEN, BXL-WINDOW-HOLE and the checks in RUNBOOK 0.3f.
