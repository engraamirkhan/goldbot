- Stop moves never widen, enforced in `goldbot/execution/stop_moves.tighten_stop` instead of trusted to the caller
  (trading-safety review of PR #540): the level is judged per side against the tightest of the engine's stop, the
  broker's stop and the initial stop. A looser, None or non-finite level is refused with a `widen_refused` journal row
  (level, floor and the three stops) and moves no stop; when the broker has lost its stop the tightest known stop is
  sent again (or the trade closed at market when the price is through it), never the caller's level. A level equal to
  the engine's stop is now re-sent when the broker's stop is missing. Callers today (policy trail, BXR runner trail,
  pyramid heal) all ratchet against `tr.sl` first, so none passes a looser level; tests in `tests/test_stop_moves.py`.
