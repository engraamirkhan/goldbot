- A live engine that starts without the owner's real-money limits (ADR 0106) now FAILs health by name
  (`real_money_mismatch:<account>`, alerted on Telegram). The engine already forced the limits on and wound down; it
  now also writes why in its state file (`wind_down`), which health reads. No live engine exists, so nothing shows today.
