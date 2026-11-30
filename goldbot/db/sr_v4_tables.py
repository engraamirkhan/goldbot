"""The CREATE statements of the sr-v4 Phase B aux.db tables: the ONE source for the gate's reader
(goldbot/engine/sr_v4_inputs.py, which documents every table) and the cost-input writer
(goldbot/ops/sr_v4_cost_inputs.py, whose DDL is COST_DDL). A leaf module (no goldbot import), so the ops writer can
read it without importing the engine package. Append-only tables carry UPDATE/DELETE triggers."""
from __future__ import annotations

# the cost lane's tables (goldbot/ops/sr_v4_cost_inputs.py writes them; its DDL is this tuple)
COST_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS sr_v4_live_slip (broker TEXT NOT NULL, session_day TEXT NOT NULL, "
    "session_leg TEXT NOT NULL, charge_usd REAL NOT NULL, n_fills INTEGER NOT NULL, computed_utc INTEGER NOT NULL, "
    "input_sha TEXT NOT NULL, PRIMARY KEY (broker, session_day, session_leg))",
    "CREATE TABLE IF NOT EXISTS sr_v4_dtb3 (rate_pct REAL NOT NULL, value_date TEXT NOT NULL PRIMARY KEY, "
    "available_utc INTEGER NOT NULL, fetched_utc INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS sr_v4_serving_params (model_version TEXT NOT NULL PRIMARY KEY, "
    "night_share_v0 REAL NOT NULL, live_costs_sha TEXT NOT NULL, fit_record_sha256 TEXT NOT NULL, "
    "written_ns INTEGER NOT NULL)",
    *(f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
      f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END"
      for t in ("sr_v4_live_slip", "sr_v4_dtb3", "sr_v4_serving_params") for op in ("UPDATE", "DELETE")),
)
SCHEMA: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS sr_v4_gate_suspended (account TEXT NOT NULL, arm TEXT NOT NULL, "
    "model_version TEXT NOT NULL, reason TEXT NOT NULL, trigger TEXT NOT NULL, written_ns INTEGER NOT NULL, "
    "PRIMARY KEY (account, arm, model_version, reason))",
    *COST_DDL,
    "CREATE TABLE IF NOT EXISTS sr_v4_ceiling_baseline (model_version TEXT NOT NULL PRIMARY KEY, "
    "keep_share_2017_v0 REAL NOT NULL, fit_record_sha256 TEXT NOT NULL, written_ns INTEGER NOT NULL)",
    *(f"CREATE TRIGGER IF NOT EXISTS sr_v4_ceiling_baseline_no_{op.lower()} BEFORE {op} ON sr_v4_ceiling_baseline "
      "BEGIN SELECT RAISE(ABORT, 'sr_v4_ceiling_baseline is append-only'); END" for op in ("UPDATE", "DELETE")),
    "CREATE TABLE IF NOT EXISTS sr_v4_gate_decisions (candidate_id TEXT PRIMARY KEY, account TEXT NOT NULL, "
    "arm TEXT NOT NULL, model_version TEXT, decision_ns INTEGER NOT NULL, outcome TEXT NOT NULL, reason TEXT, "
    "spread_dec REAL, price_dec REAL, quote_age_s REAL, slip_row_ids TEXT, slip_per_leg REAL, dtb3_value_date TEXT, "
    "dtb3_pct REAL, night_share REAL, cost_x REAL, ghat REAL, keep INTEGER NOT NULL, propensity REAL NOT NULL, "
    "explore_u REAL, cap_refused TEXT, written_ns INTEGER NOT NULL)",
    "CREATE INDEX IF NOT EXISTS sr_v4_gate_decisions_arm ON sr_v4_gate_decisions (account, arm, model_version, "
    "decision_ns)",
)

__all__ = ["COST_DDL", "SCHEMA"]
