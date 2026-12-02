- The engine's bridge client backs off a refusing bridge (2026-12-02, branch fix/bridge-backoff; SRE: a 4 s bridge
  restart drew 386 refused connections through the icm-probe tunnel, up to 128 a second, 11,217 such journal lines
  since 11-25). `RemoteBroker` (goldbot/execution/bridge.py) keeps a `BridgeBackoff`
  (goldbot/execution/bridge_backoff.py, a bridge file: deploy in the 21:00 UTC window, the bridge server itself is
  unchanged): every consecutive refused connection doubles the window from 50 ms to a 0.5 s cap, stretched by up to
  20% (jitter, never shorter); one cap for every call, closes and stop changes included (trading-safety L1: the
  engine's own close retry, a fresh tick and a positions read before each close, sets an exit's cadence), so an exit
  lands at most about 0.6 s plus one engine pass after the bridge is back, inside the 6.5 s exit SLO. A call inside
  the window raises `BridgeBackingOff` (a BridgeUnavailable) with nothing sent, never a sleep on the tick thread; a
  read timeout arms nothing; any answer resets it, and a refusal more than 1 s after the last starts a new streak at
  50 ms. A read's one retry after a streak's first refusal waits out that step (at most 60 ms). One WARNING per streak
  and one INFO when the bridge answers again replace the per-call noise. The backoff is per client.
- An entry the backoff blocked is a definite "not sent" (order_send `not_sent`: retcode RETCODE_NOT_SENT -3, in
  DEFINITE_REJECT_RETCODES; row `rejected`; refusal code not_sent:mt5_box), never an ambiguous order that holds
  entries `unconfirmed_order_pending`.
- `_reconcile`'s orphan-stop and stop-reinstate modifies no longer raise (`Engine._reconcile_modify`, as weekend_lane
  and unconfirmed already did): one position's raising modify never loses later positions' stops, the exploration
  sweep or the saved orders; a raise (`modify_raised`) is retried on the next reconcile pass, while a broker reject
  keeps its doubling backoff.
- The start log of a spec-retired arm that is a configured learning cohort member (ADR 0095) now says "the learning
  cohort decides next" instead of "no new entries" (goldbot/engine/exploration.py; log only).
