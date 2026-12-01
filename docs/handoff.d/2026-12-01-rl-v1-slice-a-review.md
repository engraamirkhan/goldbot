- **rl-v1 slice A review fixes** (R201, still partial). This covers trading-safety M1-M3 and L1-L7, and quant HIGH
  1-3, MEDIUM 4-6 and LOW 8-12. Nothing trades: `rl_policy` is null on every account, and no RL row can enter until
  its K row is booked. Slice A ships as its own PR once both reviewers sign.
  - Engine (`goldbot/engine/rl_serve.py`):
    - cost(x) is `sr_v4.live_cost_x`, computed on the sr-v4 gate's inputs. Any missing input is `rl_gate:stale`. The
      value is logged as `rl_decisions.cost_r`, and the update reuses it for decided events.
    - Feasibility (d_cap, min lot, the 0.01 lot) is computed before the draw. It masks every take (`rl_gate:infeasible`)
      and is logged on the decision row and on rl-v1 base candidates (`rl_feasibility`).
    - KR reads every RL arm the account ever served, uses the engine's swap spec, and counts unrecorded closes.
    - A kill latched for any variant refuses the account.
    - The breaker restarts counting at the clearing posterior.
    - On vantage the ledger read gates every draw.
    - An existing RL fill with no gap estimator wired is stale.
    - Growth sizing, or any lot above 0.01, is refused.
  - Load:
    - `RL_VARIANT_ACCOUNT` is frozen at A icm-probe, B icm-demo, C vantage-demo.
    - `assert_single_mover` now runs in `ExplorationConfig`.
    - M3 amended (prereg-amendment-2026-12-01-rl-row-without-base.md): an RL row may be its family's sole sender. That
      registers RBR15RL on icm-demo and vantage-demo.
  - Daily chain, chained by `rl_job_marks` (aux migration 50):
    - Order: rl_shadow 21:05, then rl_targets 21:10, then rl_update 21:15.
    - Targets are written only after that cutoff's shadow step, and only from each variant's activation (its first
      published posterior).
    - The fit reads only post-activation targets.
    - Each (event, variant) has exactly one row, enforced by a unique index. That includes the serving variant
      (`rl_gate:not_reached`).
    - A target now enters the first update after its day settles.
  - Card erratum E3 (OPE excludes stale and nonfinite rows) is in the prereg header. The RBR* `end_utc` renewal is
    still on HOLD.
  - Sign-off round (quant C1-C3, ruling (b); trading-safety N1, N2, N5):
    - KR1 is centred on max(-1, min(0, mean)) again; that centring is what keeps the test's proof valid.
    - A candidate with no feasibility row is masked.
    - Activation is the first posterior that passed the pre-serve check.
    - cost(x) comes from the arm's sr-v4 v0 on the decision's broker; on vantage it falls back to icm's v0 with
      vantage's own inputs. The source is logged.
    - The breaker window counts from the first passing posterior after the latest trip.
    - An RL row's feasibility is keyed by its base event.
    - The M3 amendment is countersigned by quant.
