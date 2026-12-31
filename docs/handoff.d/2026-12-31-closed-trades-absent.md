- An absent closed-trade record is told apart from a new account (finding CLOSED-TRADES-ABSENT).
  `ops/closed_evidence.record_gap` reads aux.db: `no_close_yet` (nothing shows a close: silent), `elsewhere` (closes
  only in the exploration or probe ledger, or a broker close by id that no record holds), `lost` (fewer trades up to a
  broker-ledger report than its new `records` count: later closes never hide it, and a second run the same day keeps
  the count) and `unknown` (aux.db absent, without its ledger tables or unreadable). On the last three the limits job
  holds every limit at its floor with one `closed_trades_absent` dq_event per decision; the trades left still cut and
  latch the A1 stop, and nothing rises (`LimitBounds.no_rise`). An unreadable line is held the same way, so it no
  longer switches off the cut of a losing strategy. The replay names it on every day, so its snapshot must include
  aux.db. An engine start stores one event for `lost`, shows one warning for `unknown` (none without an aux.db), waits
  about a second at most on a locked aux.db and blocks nothing. `stop_rule` and the broker ledger WARN, and the gate,
  monthly, performance, digest and fill-count reports name a lost record or a ledger report that cannot be read, beside
  any unreadable line. The dashboard's trade screens are unchanged.
