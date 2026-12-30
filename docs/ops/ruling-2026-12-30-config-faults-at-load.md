# Trading-safety rulings on CONFIG-FAULT-STOPS-ENGINE, 2026-12-30

A config fault in one exploration row demotes that row (entries refused, exits run). These are the cases that do not
follow that rule, or that needed a ruling. No engine runs on this date; they apply to every later engine start.

**1. Bad row with no last good row, or unreadable spec with none remembered: CONFIRMED, fail loud.** The engine refuses
to start. No safe hold or exit is known for that arm, and dropping it would close its positions as orphans. Broker stops
and targets stand. "Start wound down" is not required for demo exploration accounts. Accepted cost: while the engine is
down, no position on that account gets its time exit, weekend flat or trail. Condition: the deploy preflight must refuse
any registered arm with a bad row, whatever the exception type (finding CONFIG-PREFLIGHT-BAD-ROW). This ruling must be
reopened before exploration is ever allowed on a real-money account.

Interim exception, 2026-12-30: if the discovered-arm file is unreadable, the engine starts and drops a registered
discovered arm that has no last good row, so any position of it closes as an orphan. Accepted only while no discovered
arm is registered (DISCOVERED-FILE-UNREADABLE-DROPS). After that fix, this case also refuses the start. Signed:
trading-safety-reviewer, 2026-12-30

**2. Two arms with one order key: CONFIRMED, raises.** The key is how a position with no order row finds its arm. With
two arms on one key, no demotion can say whose hold applies. The preflight raises on it too.

**3. aux.db that cannot be opened: CONFIRMED, raises.** It holds the exploration ledger, the candidate claims and the
loss reads. Running without it would fail open on loss caps and duplicate candidates. Broker stops and targets stand;
restore aux.db, then restart.

**4. Open GEO ticket on an account without `geo_policy`: ACCEPTED.** The broker stop, target, hold and weekend rule still
work, and initial risk does not grow. The fault is raised for every open GEO ticket, not only one whose template trails,
because no store is wired to read the template. While it stands, every entry on that engine is refused (`tick_error`) and
health fails after five minutes. That is the correct direction. It ends when the ticket closes, or when `geo_policy` is
restored and the engine restarted.

**5. Demoted policy row's `adds` become 0: CONFIRMED.** A policy row never pyramids, and no load has accepted one with
adds. Zero adds can only prevent orders. If an ordinary arm with an open pyramid group is edited into a policy row under
the same id, its group stop healing and group-end exit stop. Each unit keeps its broker stop and its own hold. Such an
edit needs a new arm id.

Signed: trading-safety-reviewer (Principal Trading Risk & Execution Engineer), 2026-12-30
