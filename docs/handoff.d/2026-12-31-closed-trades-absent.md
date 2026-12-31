- An absent closed-trade record is told apart from a new account (finding CLOSED-TRADES-ABSENT).
  `ops/closed_evidence.record_gap` reads aux.db: `no_close_yet` (nothing shows a close: silent), `elsewhere` (closes
  only in the exploration, probe or broker ledger), `lost` (a broker-ledger report counted more records than there are
  now; the report has a new `records` count) and `unknown` (aux.db unreadable). The limits job holds every limit at
  its floor on the last three with one `closed_trades_absent` dq_event per decision, and what is left of the record
  may only tighten; the replay names it on every day. An engine start stores one event for `lost` only and blocks
  nothing: exploration closes stay out of the record by design. `stop_rule` WARNs, the broker ledger WARNs, and the
  gate, monthly, performance, digest and fill-count reports name a lost record. The dashboard's trade screens are
  unchanged. A record lost before a report counted it still reads as `no_close_yet`.
