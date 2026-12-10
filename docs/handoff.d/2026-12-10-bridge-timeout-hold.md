- **A hung MT5 bridge now costs an engine pass one timeout, not one per call (SRE diagnosis 2026-12-10).** On 12-09
  the icm-probe bridge hung three times for about 4 min. A ReadTimeout armed no backoff, so every call in a pass
  waited its own 10 s, and reads waited twice. Passes took 189-211 s, and the exits sat 167-190 s behind per-book
  timeouts. The engine watchdog restarts at 300 s. Any `requests.Timeout` (read or connect) is now never retried. It
  also holds the client for `TIMEOUT_HOLD_S` (2 s, `goldbot/execution/bridge_backoff.py`), and every call inside the
  hold raises `BridgeBackingOff` without sending. When the hold ends, the next call goes out as a probe, and any
  answer clears the hold. The call that timed out stays a plain `BridgeUnavailable`. An order or close that timed out
  is therefore still ambiguous and settled by its client-order-id look-up, never re-sent. Refused connections keep
  their 50 ms to 0.5 s backoff. Measured with a stub: a 6-book pass went from 160 s to 10 s, and an exit lands within
  2 s + one in-flight timeout + one loop sleep after the bridge answers.
  Without an order lane, a read that timed out behind our own order now adds up to 2 s.
  `order_send.exit_delay_bound_s` therefore becomes hold + 2 s + one pass (35 s order: 38 s, was 36 s), and a sweep of
  release phases in a test pins it.
