- Order-path guard (finding ENG-ORDER-PATH-GUARD, closed): `tests/test_order_path_guard.py` walks goldbot/ with the AST
  and fails on any entry send (`place_order`, terminal `order_send`, `order_send.send`, an order Sender's `start`,
  `Engine._execute`, `_call("place_order")`, `order_send._send`) that is not in its allow-list with a reason, at its exact count; importing `send`/`_send` from order_send, a send attribute taken as a value (stored, partial) and the order Sender read outside order_send.py always fail, and every other `.send(...)` call is listed. The three
  gate sites (`Engine._decide`, `Engine._apply_decision`, `cost_probe._place`, which exploration sends through) must
  assign `books.check` and read `.allowed` before `_execute`; `books.check` is `RiskGate.check` on every return that
  can allow; the bridge smoke sends only behind `check_operational`. Exits stay ungated: no function that calls a
  broker's `close`/`modify` may call a gate check. `engine/exploration.py` is capped at 3,500 lines (measured 3,475;
  only falls). No ungated entry path was found. A new send site fails CI until it is listed: route it through
  `Engine._execute` behind `books.check` instead.
