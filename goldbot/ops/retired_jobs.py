"""Scheduler slots whose job left goldbot.ops.jobs.JOBS under the owner's focus directive 2026-12-15 (box-learn-v1 only;
CTO removal plan W1). Their `scheduler.<slot>` settings stay in config/settings.yaml until W4, because that file is in
the MT5 bridge set (goldbot/ops/bridge_files.py) and changing it restarts every bridge.

Health (`job:<slot>`, goldbot/ops/checks/services.py) reads such a slot that the scheduler did not register as OK with
a short note up to REMOVE_BY, instead of "configured but not registered". After REMOVE_BY it WARNs again: W4 is late.
Any slot not listed here still WARNs. tests/test_retired_jobs.py pins this list to JOBS once both W1 lanes merged.
W4 deletes the slots and then this list.
"""
from __future__ import annotations

from datetime import date

RULING = "focus ruling 2026-12-15"
REMOVE_BY = date(2027, 1, 3)            # W4 removes the slots from config/settings.yaml by this day

RETIRED_JOBS: dict[str, str] = {
    "tournament": "old g0 population round",
    "research_director": "old g0 research plan",
    "weekly_review": "dead research line",
    "discovery_nightly": "autonomous discovery retired",
    "twin_report": "GD-1 twin read retired",
    "attribution": "old g0 agents",
    "recalibrate": "old g0 agents",
    "model_watch": "sr-v2 closed",
    "self_retrain": "sr-v2 closed",
    "sr_v4_cost_inputs": "sr-v4 closed",
    "sr_v4_cost_inputs_summer": "sr-v4 closed (summer slot)",
    "sr_v4_harm": "sr-v4 closed",
    "monthly_walkforward": "trained 0",
    "tva_scores": "TradingView ideas: no consumer",
}

__all__ = ["REMOVE_BY", "RETIRED_JOBS", "RULING"]
