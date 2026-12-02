- Time exits no longer wait on a frozen quote (trading-safety R1 2026-12-02, branch fix/time-exit-frozen-quote;
  TRACEABILITY X30). A decision bar closed only when a quote was stamped in the next bar, so a feed serving one valid
  quote with a frozen stamp (thin Asia feed, stuck terminal tick) closed no bar and the bar-count time exit waited for
  a fresh tick; the dead-feed barrier needs 60 s of invalid quotes. Every valid pass now runs the same barrier
  (`downtime.time_barrier`, shared with `_host_clock_exits`): `bars_held` + `downtime.open_bars` from the last counted
  close to now less 1.5 s grace >= `max_bars` closes the trade `time_exit` (journal `clock: host` live, `tick` in a
  replay). Same session rule, so the daily break, weekends and holidays never count. Only earlier: `bars_held` is
  never written, no entry is affected, skipped while a close is held for its broker bar, and a trade with bars held
  but no counted close (cold start, adopted) is left to the bar closes so its held bars are never counted twice. Visible behaviour changes:
  an open bar no tick fell in now counts toward the time exit (live and replay), and a trade a downtime made overdue
  closes on the restart's first quote instead of at its first close (tests/test_engine_downtime_catch_up.py's
  restart time-exit case now sets max_bars due exactly at that close). Brain-only, no bridge file. Tests:
  tests/test_engine_frozen_quote_barrier.py (6). Also TRACEABILITY X29 for the already-fixed QuoteFeed backlog
  defect (aa9a046f, tests/test_quotefeed_since.py).
