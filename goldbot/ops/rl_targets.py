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
* Point in time and order (slice B risk 2; quant HIGH 3, M5 on slice A): the daily chain is rl_shadow 21:05 ->
  rl_targets 21:10 -> rl_update 21:15, chained by `rl_job_marks`. This job writes nothing for a broker until
  rl_shadow marked the cutoff (a target's drawdown path is the variant's own decisions, so they must be written
  first), settles only days that ended before the cutoff (`score_replay(now=cutoff)`), writes only events decided at
  or after the variant's activation (its first published posterior on the broker), and marks `targets` last;
  rl_update fits a broker only after that mark and reads exactly the targets written by it with label exits by the
  cutoff. So a target enters the first 21:15 update after its day settled (erratum E1).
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
    (`rl_update.eligible`: enabled, demo, probe_only), in the daily chain (quant HIGH 3, M5): a broker waits until
    rl_shadow marked this cutoff (`pending`); a variant with no published posterior on the broker is not activated and
    gets none, and an activated one only events decided at or after its activation (a target is permanent). The
    broker's `targets` mark is written last, and rl_update fits only after it. Returns rows written per (broker,
    variant), and per broker the cells whose geometry_unlogged share is above 5 % (`rl_reward.warn_geometry_unlogged`,
    read by health rl_chain)."""
    from goldbot.research.rl_reward import (  # the pinned, only importer (module docstring)
        score_replay,
        warn_geometry_unlogged,
    )
    if accounts is None:
        from goldbot.ops.accounts import load_accounts
        accounts = list(load_accounts(logins=False).values())
    cutoff = U.cutoff_of(now)
    out: dict[str, Any] = {"cutoff": cutoff.isoformat(), "written": {}, "pending": [], "not_activated": [],
                           "geometry_unlogged": {}}
    for broker in sorted({a.broker for a in accounts if U.eligible(a)}):
        if broker not in U.ARMS:
            continue
        if U.marked(db, "shadow", broker, cutoff) is None:
            out["pending"].append(f"{broker}:shadow")
            continue
        for v in U.VARIANTS:
            act = U.activation(db, broker, v)
            if act is None:
                out["not_activated"].append(f"{broker}:{v}")
                continue
            out["written"][f"{broker}:{v}"] = score_replay(db, broker=broker, variant_id=v, now=cutoff,
                                                           arms=U.ARMS[broker],
                                                           decided_from=pd.Timestamp(act, unit="ns", tz="UTC"))
        if over := warn_geometry_unlogged(db, broker=broker):
            out["geometry_unlogged"][broker] = over
        U.mark(db, "targets", broker, cutoff)
    log.info("rl replay targets as of %s: %s (pending %s)", cutoff.isoformat(), out["written"], out["pending"])
    return out
