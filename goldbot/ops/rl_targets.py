"""The rl-v1 replay-target writer (H-112; R201 slice A; slice B handoff risk 1: "Replay targets are never produced in
production"): the scheduler's `rl_targets` job, daily after `rl_update`, appends `policy_replay_targets` rows through
`rl_reward.score_replay` for every (broker, variant) of the enabled demo probe_only accounts.

Why this is the one goldbot module that imports `rl_reward` (tests/test_entry_refusals.py pins exactly this importer,
and only inside `run`), and why rewards still cannot steer serving (trading-safety sign-off asked for):

* It is a research job of the scheduler service, never imported by the engine or any order path; the import is lazy,
  inside `run`, so importing this module does not load `rl_reward` (the pin runs a fresh interpreter to prove it).
* It writes only `policy_replay_targets` (append-only, aux migration 47): the replay label z_f of every action on
  every candidate (card section 2, "The trainer reads only replay targets; `policy_rewards.reward` never enters a
  posterior"). It reads replay labels (`exploration_obs` r2) and the decision log (`rl_decisions`), never a fill, the
  ledger or `policy_rewards`.
* The engine never reads a target. What serves is a posterior (`rl_posteriors`), published only by `rl_update` at
  its 21:15 UTC run, only after the pre-serve check (finite, deterministic, account and sha bound, parity, p_TS take
  share <= 0.30), and read by the engine bound to its account and variant (`rl_posterior.read_served`). Every
  RiskGate check, cap, kill rule and breaker stands whatever a target says.
* Point in time (slice B handoff risk 2): it settles only days that ended before the last `rl_update` cutoff:
  `score_replay(now=cutoff)` with cutoff the latest 21:00 UTC at or before the run, so a target is never written for
  a day the 21:00 cutoff had not settled, and `rl_update` reads only targets written by its own cutoff
  (`written_ns <= cutoff`). It runs after `rl_update` because a target's drawdown path is the variant's own decisions,
  and `rl_update` writes the day's shadow decisions first. Consequence: a target enters the update one day after the
  first update that could have used it (erratum E1 says the first 21:15 update after the day settled), never earlier.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

import pandas as pd

from goldbot.db.connection import Database
from goldbot.research import rl_update as U

log = logging.getLogger("goldbot.rl_targets")


def run(db: Database, now: pd.Timestamp, *, accounts: Sequence[Any] | None = None) -> dict[str, Any]:
    """Append the replay targets settled by the last cutoff for every rl-v1 (broker, variant) of the eligible accounts
    (`rl_update.eligible`: enabled, demo, probe_only); returns the rows written per broker and variant."""
    from goldbot.research.rl_reward import score_replay  # the pinned, only importer (module docstring)
    if accounts is None:
        from goldbot.ops.accounts import load_accounts
        accounts = list(load_accounts(logins=False).values())
    cutoff = U.cutoff_of(now)
    out: dict[str, Any] = {"cutoff": cutoff.isoformat(), "written": {}}
    for broker in sorted({a.broker for a in accounts if U.eligible(a)}):
        if broker not in U.ARMS:
            continue
        for v in U.VARIANTS:
            n = score_replay(db, broker=broker, variant_id=v, now=cutoff, arms=U.ARMS[broker])
            out["written"][f"{broker}:{v}"] = n
    log.info("rl replay targets as of %s: %s", cutoff.isoformat(), out["written"])
    return out
