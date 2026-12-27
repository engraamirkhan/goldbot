- Exits: a position whose exit step raises is now kept by name (`goldbot.engine.exit_guard`, saved with the open trades, one
  table per book). Entries stay blocked until that step succeeds for that position or it is gone, over restarts too; health
  `engine:<account>` FAILs after 5 minutes (RUNBOOK, "Exit step failing"). A new exit step goes into `exit_guard.STEPS`.
  A step that runs only at its own bar close holds the block until that close.
- The periodic reconcile is guarded, and a GEO ticket whose decision cannot be read, or is missing, blocks entries.
