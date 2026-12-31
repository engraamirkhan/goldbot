- The engine never reads a quarantined 1m version (ENGINE-QUARANTINE-WARMSTART). Its warm start, re-read and release reload leave out the
  copies `bars_quarantine` names, so a crash in the middle of `quarantine.move_rows` changes nothing it holds. A warning in the engine log
  ("quarantined minutes still in ...") means a move did not finish: run it again.
- Behaviour change: an unreadable `bars_quarantine` now refuses every entry (`history_read`, health FAIL names QuarantineReadError) until a
  re-read succeeds. The engine starts, keeps its bars and runs its exits. One broken file of any
  account does this to every engine on the store: restore it from a backup, never delete it (RUNBOOK). A store without the table is unaffected.
