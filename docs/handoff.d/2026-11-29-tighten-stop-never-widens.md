- Stop moves never widen, enforced in `goldbot/execution/stop_moves.tighten_stop` instead of trusted to the caller
  (trading-safety review of PR #540): the level is judged per side against the floor, the tightest of the engine's
  stop, the broker's stop and the initial stop. The engine's copy first follows a tighter broker stop; a level looser
  only than that broker stop (a caller ratcheting on a lagging copy) moves nothing and writes no row. A level looser
  than the engine's own or the initial stop, or None / non-finite, is refused with a `widen_refused` journal row and
  never sent; when the floor is tighter than the broker's stop, or the broker has lost it, the floor is sent instead
  (or the trade closed at market when the price is through it). An accepted level is now sent whenever the broker's
  stop is missing or looser, even when it equals the engine's copy.
- Callers today (policy trail, BXR runner trail, pyramid heal) all ratchet against `tr.sl` first, so none passes a
  looser level. `tests/test_stop_moves.py` also checks that every modify carries the target, and allowlists today's
  direct `.modify(` sites by file and function (tighten_stop, reconcile x2, weekend rule, pyramid confirm, unconfirmed
  recovery, the GuardedBroker wrapper): a new site fails until it goes through `tighten_stop` or a trading-safety
  review lists it.
