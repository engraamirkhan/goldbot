- The phase gate no longer passes on the trades that survived (finding GATE-LOST-RECORD). While the closed-trade
  record lost trades, has an unreadable line, lacks a close the broker ledger saw, or no broker-ledger report ever
  counted the account (also an `aux.db` lost and made again), every paper and live item read from it is not met and
  `stop_rule` FAILs "cannot be judged" (it was a WARN, or ok without `aux.db`). A fresh install and accounts that only
  explored are unchanged. `record-gate` now refuses a gate that `gates` shows not met, and `unlock-live` evaluates the
  paper gate again. Exits, engines and the RiskGate are untouched. Note: `gates` passes no reference daily volume to
  `as_if_real_money`, so the paper gate cannot be met, or recorded, until that is wired.
