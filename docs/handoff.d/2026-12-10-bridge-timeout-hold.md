- **A hung MT5 bridge now costs an engine pass one timeout, not one per call (SRE diagnosis 2026-12-10).** On 12-09
  the icm-probe bridge hung three times for about 4 min. A ReadTimeout armed no backoff, so every call in a pass
  waited its own 10 s, and reads waited twice. Passes took 189-211 s, and the exits sat 167-190 s behind per-book
  timeouts. The engine watchdog restarts at 300 s.
  - Any timeout (read, connect, or while the body is read) is now never retried. It holds the client for
    `TIMEOUT_HOLD_S` (2 s, `goldbot/execution/bridge_backoff.py`); every call inside the hold raises
    `BridgeBackingOff` without sending. After the hold, one call goes out as the probe, and any answer clears the hold.
  - A read that times out on its own is also held separately: 4 s, doubling to 30 s, until that read answers. This
    fixes trading-safety H1: a live bridge whose `ticks_many` alone timed out made the batch the probe every pass, so
    no close went out. Exit reads (`EXIT_READS`: last_tick, positions, account_positions, deals_since) and order calls
    never get that escalating hold.
  - The call that timed out stays a plain `BridgeUnavailable`. An order or close that timed out is therefore still
    ambiguous and settled by its client-order-id look-up, never re-sent.
  - Refused connections keep their 50 ms to 0.5 s backoff.
  - A held tick read after our own late order is excused for 2 s longer. A held unconfirmed-order look-up is logged
    at DEBUG.
  - Only a call that is actually sent claims the post-hold probe, and the slot is freed when its post returns
    (trading-safety delta M1: a refusal-window call used to claim it unsent and hold every call, closes included,
    10-15 s). A scale-out held back by the bridge client is not counted toward `scale_out_retries`.
  - Without an order lane, `order_send.exit_delay_bound_s` becomes hold + 2 s + one pass (35 s order: 38 s, was
    36 s).
  - Stub measurements: a 6-book pass went from 160 s to 10 s. An exit lands within 2 s + one in-flight timeout + one
    loop sleep after the bridge answers. With only `ticks_many` timing out, a due close reaches the bridge within the
    hold + two passes.
