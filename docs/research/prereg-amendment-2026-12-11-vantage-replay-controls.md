# Amendment (0 K): vantage-demo records the cohort arms' replay-only learning controls

Date: 2026-12-11. Written before any vantage twin row built on these controls is read: label-blind. No vantage label,
fill or twin figure informed this amendment. Its basis is configuration facts only. aux.db holds no LCZ* row on
vantage-demo, and `twin_report` has flagged six vantage rows "control not recorded on broker" every night since
2026-12-06.

Supersedes one clause of `prereg-amendment-2026-12-01-vantage-learning-cohort.md`: "Their LC* controls are not
registered here (no read)" (accounts.yaml comment; tests/test_demo_learning_cohort.py "no LC* control on vantage").
Every other rule of that amendment, and of `prereg-amendment-2026-12-07-rbr15-control-erratum.md`, stands.

Signatures (filled in only from the reviewers' own outputs):
- research-director, 2026-12-11: APPROVED. The ruling line, verbatim:

2026-12-11 (research-director): overrides the 2026-12-01 cohort amendment's "no LC* control on vantage" for LCZ3D/LCZ5P/LCZ9D/LCZ10D only — replay_only controls, frozen in ops.accounts.SHARED_REPLAY_CONTROLS on the icm-probe/vantage-demo pair, engine-start refusal otherwise; not trials (K unchanged); vantage twin rows read arm labels vs replay control, flagged control=replay; S0 replay-only variant for S1A/S1B not funded (no card; reopen only if S1B survives its kill rule with >= 30 vantage fills).

- quant-reviewer, 2026-12-11: APPROVED with these conditions:
  1. K 0. These controls are not trials; no K row is booked and no count changes.
  2. LCZ3D's vantage rows are learning labels only. Z3D was stopped on 2026-12-08, so an LCZ3D twin row is
     never read as evidence for Z3D, never decides a send or a retirement, and is never cited in a card.
  3. This file was written before any vantage twin built on these controls was read.
  4. The decisive twin delta is the arm's replay (r2) label against the control's replay (r2) label. A fill-based
     delta is reported alongside it and never decides.
  5. Control rows are keyed by account. An event seen on both brokers counts once, by event key
     (`exploration_data.one_per_event`).

## What changes (branch feat/learn-coverage-1211)
- `config/accounts.yaml` vantage-demo registers LCZ3D, LCZ5P, LCZ9D and LCZ10D. Each is a spec row with role control
  and control_mode replay_only. It is recorded refused, never queued and never sent, so it uses no budget, slot,
  RiskGate check or order.
- `goldbot/ops/accounts.py`: `SHARED_REPLAY_CONTROLS` (frozen pair, two brokers, demo and probe_only) and
  `shared_control_problems`. `engine.exploration.config_for` refuses to start when a listed id's row is not a
  replay_only control.
- `goldbot/research/twin_report.py`: a vantage row whose control is one of these ids carries the flag
  `control=replay`.

## Not changed
- Nothing is sent and no K row is written.
- No arm returns to sending.
- S1A and S1B keep no vantage control. Their control is S0, which sends on icm-probe.
- The seven vantage pairs stay count-only in sr-v2 (C3 of the 12-07 erratum).
