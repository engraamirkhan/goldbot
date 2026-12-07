# 0120: Training snapshots read what the engine holds

Status: proposed (data-engineer, 2026-12-07; quant-reviewer sign-off required)

## Context
The self-retrain models train on the nightly point-in-time snapshots (`research/feature_snapshots.py`) and are served
the engine's decision-time vector (`engine/shadow_scoring.py`). Over 7 days, 0 of 374 joined candidates had equal
vectors (G7 red-team 2026-12-07; docs/data/feature-parity-2026-12-07.md).

The snapshot was point-in-time correct, with no leak. It resolved each minute from the best feed known at the
decision. That includes the broker-M1 reconcile, which the engine never reads: it is used before the live cut-over,
in live holes and in the hour vantage's bar table closes. The snapshot also cut the legacy live key at the first
locked boot, while the engine reads that key with no bound. The model therefore learned one distribution and was
served another.

Options considered:

- **(A)** The engine reads the broker-M1 feed too. That changes the inputs of every live agent and the warm start:
  a trading-safety change, for data that is about 1e-3 relative better.
- **(B)** The snapshot reads only what the engine can hold.
- **(C)** Train on engine-logged vectors ("log and wait"). The engine builds vectors only for arms with a served
  model, so a new arm's first model would have nothing to train on.

## Decision
(B). A snapshot reads:

- the release minutes before the account's first live minute;
- the live minutes, from the own key and the legacy key with no bound, as `engine/history.py` reads them;
- a broker-feed copy only of a minute the live feed holds. This covers a live minute revised after the decision,
  where the version the engine read is gone.

The write-time rule, quarantine and certification are unchanged.

Parity is measured every day per served model: health `parity:<model_version>`, on the model's own inputs, WARN
below 99 % at 1e-6 relative. The rule is reviewed if (C) becomes feasible, meaning engine vectors exist for every
gold candidate.

## Consequences
- **Old rows stay as they were.** Snapshots are write-once and keep the old rule. New rows differ from old ones only
  in the minutes listed above: context columns at about 1e-3 relative, plus vantage's DST-gap hour. A fit spanning
  the change mixes the two, so the quant-reviewer decides whether a refit window starts at the deploy.
- **The legacy key is read with no bound, for snapshots only.** The arm read's writer proof (ADR 0091 Q4) keeps its
  bound.
- **One known residual (RC3).** Quarantine by timestamp drops an honest corrected copy that the engine holds. It
  affects icm context columns until about 2026-01-26 and is open with the data-engineer.
