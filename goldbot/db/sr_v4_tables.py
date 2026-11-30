"""The sr-v4 Phase B leaf contract: the CREATE statements of its aux.db tables, the gated (account, arm) set and the
slip-row spec id. The ONE source for the gate's reader (goldbot/engine/sr_v4_inputs.py, which documents every table),
the cost-input writer (goldbot/ops/sr_v4_cost_inputs.py, whose DDL is COST_DDL), the engine (shadow_scoring re-exports
SR_V4_GATED) and the settings validator (config.SelfRetrainV4Settings.gated_accounts must name SR_V4_GATED's accounts,
code review L3). A leaf module (no goldbot import), so config and the ops writer read it without importing the engine
package. Append-only tables carry UPDATE/DELETE triggers."""
from __future__ import annotations

# Phase B (prereg rev 7 (1): "sr-v4 gates only (icm-probe, RBR15) via SR_V4_GATED"; option A: RBR15 itself, K stays 8,
# no RBR15V4 row). Static: rollback is removing the pair and restarting the engine (manual, recorded)
SR_V4_GATED: frozenset[tuple[str, str]] = frozenset({("icm-probe", "RBR15")})
# the cost spec of a slip row: the writer stores input_sha as "<SLIP_SPEC>:<sha256>" and the gate refuses any other
# prefix (trading-safety L2: a row of another cost spec is never read as this one). = research/sr_v4_live.SLIP_SPEC
SLIP_SPEC = "sr-v4-live-slip-1"


def _append_only(*tables: str) -> tuple[str, ...]:
    return tuple(f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                 f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END" for t in tables for op in ("UPDATE", "DELETE"))


# the cost lane's tables (goldbot/ops/sr_v4_cost_inputs.py writes them; its DDL is this tuple). cost_priors_sha: the
# sha256 of the fit's DecisionCost priors (research/sr_v4.cost_priors_sha256, quant N1): the gate refuses
# `stale:cost_model` unless the priors it prices with are bit-equal to them
COST_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS sr_v4_live_slip (broker TEXT NOT NULL, session_day TEXT NOT NULL, "
    "session_leg TEXT NOT NULL, charge_usd REAL NOT NULL, n_fills INTEGER NOT NULL, computed_utc INTEGER NOT NULL, "
    "input_sha TEXT NOT NULL, PRIMARY KEY (broker, session_day, session_leg))",
    "CREATE TABLE IF NOT EXISTS sr_v4_dtb3 (rate_pct REAL NOT NULL, value_date TEXT NOT NULL PRIMARY KEY, "
    "available_utc INTEGER NOT NULL, fetched_utc INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS sr_v4_serving_params (model_version TEXT NOT NULL PRIMARY KEY, "
    "night_share_v0 REAL NOT NULL, live_costs_sha TEXT NOT NULL, fit_record_sha256 TEXT NOT NULL, "
    "cost_priors_sha TEXT NOT NULL, written_ns INTEGER NOT NULL)",
    *_append_only("sr_v4_live_slip", "sr_v4_dtb3", "sr_v4_serving_params"),
)
SCHEMA: tuple[str, ...] = (
    # a suspension is never changed or removed (trading-safety L3): clearing it is a config change (the pair out of
    # SR_V4_GATED) and a restart, or a new card (K2: re-entry only through a new card)
    "CREATE TABLE IF NOT EXISTS sr_v4_gate_suspended (account TEXT NOT NULL, arm TEXT NOT NULL, "
    "model_version TEXT NOT NULL, reason TEXT NOT NULL, trigger TEXT NOT NULL, written_ns INTEGER NOT NULL, "
    "PRIMARY KEY (account, arm, model_version, reason))",
    *_append_only("sr_v4_gate_suspended"),
    *COST_DDL,
    "CREATE TABLE IF NOT EXISTS sr_v4_ceiling_baseline (model_version TEXT NOT NULL PRIMARY KEY, "
    "keep_share_2017_v0 REAL NOT NULL, fit_record_sha256 TEXT NOT NULL, written_ns INTEGER NOT NULL)",
    *_append_only("sr_v4_ceiling_baseline"),
    # side, stop_dist (USD), max_hold_s: the candidate's own cost(x) inputs (quant N4), so the record alone reprices it
    "CREATE TABLE IF NOT EXISTS sr_v4_gate_decisions (candidate_id TEXT PRIMARY KEY, account TEXT NOT NULL, "
    "arm TEXT NOT NULL, model_version TEXT, decision_ns INTEGER NOT NULL, outcome TEXT NOT NULL, reason TEXT, "
    "side INTEGER, stop_dist REAL, max_hold_s REAL, "
    "spread_dec REAL, price_dec REAL, quote_age_s REAL, slip_row_ids TEXT, slip_per_leg REAL, dtb3_value_date TEXT, "
    "dtb3_pct REAL, night_share REAL, cost_x REAL, ghat REAL, keep INTEGER NOT NULL, propensity REAL NOT NULL, "
    "explore_u REAL, cap_refused TEXT, written_ns INTEGER NOT NULL)",
    "CREATE INDEX IF NOT EXISTS sr_v4_gate_decisions_arm ON sr_v4_gate_decisions (account, arm, model_version, "
    "decision_ns)",
)

__all__ = ["COST_DDL", "SCHEMA", "SLIP_SPEC", "SR_V4_GATED"]
