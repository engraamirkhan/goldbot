---
number: 293
rank: 111
title: Entry quote stamp in the exploration ledger
stage: 'Data · engine (exploration ledger)'
size: S
status: proposed
---
- **293. Entry quote stamp in the exploration ledger.** Value: the cost of record quarantines an exit leg priced on a stale quote by its quote age (`cost_of_record.read_frames` option (b): close attempt minus the leg's quote stamp, threshold `risk.stale_tick_seconds`). Entries cannot be checked the same way, because neither the entry decision row (`order`: ok, retcode, price, lots, message) nor the ledger row records the tick stamp of the quote the order was sent on. During the QuoteFeed backlog (aa9a046f, fixed 2026-11-19) entry slippage was therefore reported only as a sensitivity line (docs/research/history-replay/cost-of-record-1202.md: 127 Vantage gold entries, mean slip +0.0065). Acceptance: `ExplorationRecord` (and the `order` decision row) carry `entry_quote_utc`, the `ts_utc` of the tick the requested price came from, written at send; older rows read None (tolerant read); `cost_of_record.read_frames` applies the same quote-age rule to entries (send wall time minus `entry_quote_utc` above the threshold: quarantined, counted in `source`; missing: kept, counted); tests seed a 30 s stale entry (dropped) and a 10 s one (kept). Engine change, so trading-safety reviews; reporting only, it never gates an order.
