"""Forward-only schema migrations for core.db, aux.db, tv.db, tv_auth.db, program.db and tv_ideas.db (docs/proposals/2026-10-state-store.md, section 3).

"Each migration runs in one BEGIN IMMEDIATE transaction that also records its version; forward-only, never edited
after merge." Applied versions are rows of `schema_version` (version, name, applied_ns), mirrored in
`PRAGMA user_version` so a backup's version can be read without knowing the table. A file whose version is newer
than this code refuses to open (fail closed): old code never writes a schema it does not understand.

Concurrent migrators are safe: each step re-reads the version after taking the write lock, so two processes opening
the same file apply every migration exactly once.

To change the schema, append a Migration with the next version. Never edit or reorder a merged one.
"""
from __future__ import annotations

import sqlite3

from goldbot.base import FrozenRecord
from goldbot.db.connection import DbKind, SchemaVersionError, now_ns, write


class Migration(FrozenRecord):
    version: int
    name: str
    statements: tuple[str, ...]
    # only adds tables or indexes that older code never touches: a release that knows the previous version can still
    # open the file (rollback). Recorded per file as schema_version.compat_back_to, so older code can read it.
    additive: bool = False
    # (table, column, declaration) added with ALTER TABLE only when the column is missing: SQLite has no ADD COLUMN
    # IF NOT EXISTS, and the RUNBOOK downgrade (delete the newer schema_version rows) re-applies a migration
    add_columns: tuple[tuple[str, str, str], ...] = ()


_BODY = "body TEXT NOT NULL CHECK (json_valid(body))"

# one row per imported state file: what was read, so `import-state` is idempotent and auditable. Each file keeps
# its own, so recording an import commits in the same transaction as the rows it wrote.
_IMPORTS = Migration(version=1, name="imports", statements=(
    """CREATE TABLE imports (
           source TEXT PRIMARY KEY,
           sha256 TEXT NOT NULL,
           rows INTEGER NOT NULL,
           imported_ns INTEGER NOT NULL
       ) STRICT""",
))

AUX: tuple[Migration, ...] = (
    _IMPORTS,
    Migration(version=2, name="auth", statements=(
        f"""CREATE TABLE users (
               email TEXT PRIMARY KEY,
               role TEXT NOT NULL CHECK (role IN ('owner', 'approver', 'viewer')),
               enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
               {_BODY}
           ) STRICT""",
        f"""CREATE TABLE invites (
               token_sha256 TEXT PRIMARY KEY,
               email TEXT NOT NULL,
               expires_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
        # token hashes only: a copy of the file (or a backup) cannot be replayed as a login
        """CREATE TABLE sessions (
               token_sha256 TEXT PRIMARY KEY,
               email TEXT NOT NULL REFERENCES users(email) ON DELETE CASCADE,
               expires_ns INTEGER NOT NULL
           ) STRICT""",
        "CREATE INDEX sessions_email ON sessions(email)",
        "CREATE INDEX sessions_expires ON sessions(expires_ns)",
        f"""CREATE TABLE audit (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               ts_ns INTEGER NOT NULL,
               event TEXT NOT NULL,
               actor TEXT,
               {_BODY}
           ) STRICT""",
        "CREATE INDEX audit_ts ON audit(ts_ns)",
        # append-only: the audit trail cannot be rewritten through SQL
        """CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit
           BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END""",
        """CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit
           BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END""",
    )),
    Migration(version=3, name="auth_recovery", statements=(
        # owner-issued one-time links that set a new password and a new authenticator (token hashes only)
        f"""CREATE TABLE password_resets (
               token_sha256 TEXT PRIMARY KEY,
               email TEXT NOT NULL REFERENCES users(email) ON DELETE CASCADE,
               expires_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
        "CREATE INDEX password_resets_email ON password_resets(email)",
        # the owner's one-time recovery codes (hashes only); used_ns is set when a code is spent
        """CREATE TABLE recovery_codes (
               code_sha256 TEXT PRIMARY KEY,
               email TEXT NOT NULL REFERENCES users(email) ON DELETE CASCADE,
               created_ns INTEGER NOT NULL,
               used_ns INTEGER
           ) STRICT""",
        "CREATE INDEX recovery_codes_email ON recovery_codes(email)",
    )),
    Migration(version=4, name="auth_hardening", statements=(
        # the newest TOTP time step each user has spent: a code is accepted once (RFC 6238 section 5.2)
        """CREATE TABLE totp_steps (
               email TEXT PRIMARY KEY REFERENCES users(email) ON DELETE CASCADE,
               last_step INTEGER NOT NULL
           ) STRICT""",
        # failed sign-in attempts for the lockout, keyed 'email:<address>' or 'ip:<address>'; rows older than the
        # lockout window are pruned on every insert, so the table stays bounded and survives a restart
        """CREATE TABLE auth_failures (
               key TEXT NOT NULL,
               ts_ns INTEGER NOT NULL
           ) STRICT""",
        "CREATE INDEX auth_failures_key ON auth_failures(key, ts_ns)",
        "CREATE INDEX auth_failures_ts ON auth_failures(ts_ns)",
    )),
    # additive: a rollback to an older release still opens this file (code from step 3 on reads compat_back_to; the
    # release before needs the one-time downgrade in docs/RUNBOOK.md). IF NOT EXISTS: re-applying after that
    # downgrade keeps the rows.
    Migration(version=5, name="bookkeeping", additive=True, statements=(
        # staff-agent run log (was state/agent_runs.jsonl). jsonl_line is the 0-based line of the row in the mirror
        # agent_runs.jsonl (approximate for runner rows: lines the API appends concurrently can shift it), so the
        # outbox can convert between its id cursor and the old line offset
        f"""CREATE TABLE IF NOT EXISTS agent_runs (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               role TEXT NOT NULL,
               status TEXT NOT NULL,
               cost_usd REAL NOT NULL,
               jsonl_line INTEGER,
               {_BODY}
           ) STRICT""",
        # USD spent (or reserved by a running agent) per calendar month by all agents (was state/agent_spend.json)
        """CREATE TABLE IF NOT EXISTS agent_spend (
               month TEXT PRIMARY KEY,
               usd REAL NOT NULL
           ) STRICT""",
        # one row per scheduler job: its JobState (was state/scheduler.json), plus the scheduler's heartbeat with
        # the whole status document (the shape of scheduler.json, read by health and the VPS updater)
        f"""CREATE TABLE IF NOT EXISTS scheduler_jobs (
               name TEXT PRIMARY KEY,
               {_BODY}
           ) STRICT""",
        f"""CREATE TABLE IF NOT EXISTS scheduler_heartbeat (
               id INTEGER PRIMARY KEY CHECK (id = 1),
               ts_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
        # Telegram outbox (was state/telegram_outbox.json): proposals sent and their messages, and how far the
        # staff-agent reports (agent_runs id) and owner notices (agent_runs.jsonl line) have been relayed
        """CREATE TABLE IF NOT EXISTS outbox_sent (
               proposal_id TEXT PRIMARY KEY,
               messages TEXT NOT NULL CHECK (json_valid(messages))
           ) STRICT""",
        """CREATE TABLE IF NOT EXISTS outbox_cursor (
               id INTEGER PRIMARY KEY CHECK (id = 1),
               reports_id INTEGER NOT NULL,
               notices_line INTEGER NOT NULL
           ) STRICT""",
        # compatibility exports: seq orders concurrent exporters; hashes are the SHA-256 of the last few documents
        # this code wrote (recorded before each write), so a file with any other hash was written by someone else
        # (an older release after a rollback) and is merged back
        """CREATE TABLE IF NOT EXISTS exports (
               source TEXT PRIMARY KEY,
               seq INTEGER NOT NULL,
               hashes TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(hashes))
           ) STRICT""",
        # dual-read fallbacks: how often a file had to be read because the DB was missing or behind it
        """CREATE TABLE IF NOT EXISTS state_fallback (
               source TEXT PRIMARY KEY,
               hits INTEGER NOT NULL,
               last_ns INTEGER NOT NULL
           ) STRICT""",
    )),
    # additive, like step 5: only new tables, so a rollback to the release before still opens the file
    Migration(version=6, name="email_links", additive=True, statements=(
        # the owner's one-time email sign-in links (token hashes only; 15 min; the authenticator is still required)
        f"""CREATE TABLE IF NOT EXISTS email_links (
               token_sha256 TEXT PRIMARY KEY,
               email TEXT NOT NULL REFERENCES users(email) ON DELETE CASCADE,
               expires_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS email_links_email ON email_links(email)",
        # link requests for the hourly limit, keyed 'email:<address>' or 'ip:<address>'; pruned to the hour on insert
        """CREATE TABLE IF NOT EXISTS email_link_requests (
               key TEXT NOT NULL,
               ts_ns INTEGER NOT NULL
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS email_link_requests_key ON email_link_requests(key, ts_ns)",
    )),
    # additive: the broker ledger (goldbot/ops/ledger.py; finance audit GAP-07, GAP-08). Amounts only: never a login,
    # server or deal comment (snapshots keep a truncated identity hash in the body to detect a login change). key = '<account>|<UTC date>' (one snapshot and one report per account and day; a re-run
    # replaces it) or '<account>|<deal ticket>' (a balance deal is booked once)
    Migration(version=7, name="broker_ledger", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS balance_snapshots (
               key TEXT PRIMARY KEY,
               account_id TEXT NOT NULL,
               ts_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS balance_snapshots_account ON balance_snapshots(account_id, ts_ns)",
        # deposits, withdrawals, credit and broker adjustments from the deal history (MT5 non-trade deals)
        f"""CREATE TABLE IF NOT EXISTS balance_deals (
               key TEXT PRIMARY KEY,
               account_id TEXT NOT NULL,
               ts_ns INTEGER NOT NULL,
               kind TEXT NOT NULL,
               {_BODY}
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS balance_deals_account ON balance_deals(account_id, ts_ns)",
        f"""CREATE TABLE IF NOT EXISTS ledger_reports (
               key TEXT PRIMARY KEY,
               account_id TEXT NOT NULL,
               ts_ns INTEGER NOT NULL,
               status TEXT NOT NULL,
               {_BODY}
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS ledger_reports_account ON ledger_reports(account_id, ts_ns)",
    )),
    # additive (BACKLOG 77, ADR 0028): the owner's emailed sign-in codes. Hashes only: the challenge id as SHA-256 and
    # the code as HMAC-SHA-256(key, challenge|code) with the key in the OS keyring, never here or in a backup.
    # `consumed` = 1 once three wrong codes burned it (the row stays so Resend can find its challenge for an hour).
    # sessions.method records how each session signed in (password_totp, email_link, email_code, recovery): the
    # step-up rule reads it, and every new session names its method; the column DEFAULT exists only for a rollback: an
    # older release never names the column, so its INSERTs get the default and still work.
    # auth_suspensions: email codes paused for an address until its next password + authenticator sign-in
    Migration(version=8, name="email_codes", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS email_codes (
               challenge_sha256 TEXT PRIMARY KEY,
               email TEXT NOT NULL REFERENCES users(email) ON DELETE CASCADE,
               code_hmac TEXT NOT NULL,
               expires_ns INTEGER NOT NULL,
               tries INTEGER NOT NULL DEFAULT 0,
               consumed INTEGER NOT NULL DEFAULT 0 CHECK (consumed IN (0, 1)),
               created_ns INTEGER NOT NULL
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS email_codes_email ON email_codes(email)",
        """CREATE TABLE IF NOT EXISTS auth_suspensions (
               email TEXT PRIMARY KEY,
               since_ns INTEGER NOT NULL
           ) STRICT""",
    ), add_columns=(("sessions", "method", "TEXT NOT NULL DEFAULT 'password_totp'"),)),
    # additive (BACKLOG 87): the Telegram replies that read "⚠️ NOT CONFIRMED", kept until the order's outcome is
    # settled so the outbox edits them once per outcome (`shown`: the not_confirmed outcome they show now; `tries`:
    # failed attempts at the next edit, retried from `retry_ns`). Not in the telegram_outbox.json export: a release
    # without it never edits a card at resolution, as before
    Migration(version=9, name="outbox_watch", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS outbox_watch (
               proposal_id TEXT PRIMARY KEY,
               messages TEXT NOT NULL CHECK (json_valid(messages)),
               shown TEXT NOT NULL,
               since_ns INTEGER NOT NULL,
               tries INTEGER NOT NULL DEFAULT 0,
               retry_ns INTEGER NOT NULL DEFAULT 0
           ) STRICT""",
    )),
    # additive (BACKLOG 77 Telegram amendment, ADR 0028): the Telegram message id of a sign-in code (NEVER the code), so
    # the API can delete the message on use, burn, resend and expiry. A release without it never names the column
    Migration(version=10, name="code_message_id", additive=True, statements=(),
              add_columns=(("email_codes", "message_id", "TEXT"),)),
    # additive: the owner's saved TradingView chart layouts (up to 3, named). The URL identifies the owner's TradingView
    # layout, so it lives only here (never in the repo or config); a release without the table never reads it
    Migration(version=11, name="chart_layouts", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS chart_layouts (
               slot INTEGER PRIMARY KEY CHECK (slot BETWEEN 1 AND 3),
               name TEXT NOT NULL,
               url TEXT NOT NULL
           ) STRICT""",
    )),
    # additive (quant review 2026-10-18): the structure replica's carried state per feed and bar
    # (goldbot/features/smc_live.py), written on every bar; the last few bars' states are kept (a rule that reads the
    # bars before the decision bar resumes from an earlier snapshot). Derived data, rebuilt from the series start on any doubt, so aux (NORMAL) is enough; a
    # release without the table never reads it. `state` is the ReplicaState JSON (NaN written as a constant, so it is
    # not checked with json_valid)
    Migration(version=12, name="replica_state", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS replica_state (
               feed TEXT NOT NULL,
               code_version TEXT NOT NULL,
               params_hash TEXT NOT NULL,
               bar_index INTEGER NOT NULL,
               bar_time TEXT NOT NULL,
               context_digest TEXT NOT NULL,
               state TEXT NOT NULL,
               updated_ns INTEGER NOT NULL,
               PRIMARY KEY (feed, bar_index)
           ) STRICT""",
    )),
    # additive: how far the Telegram service has announced core.db's limit logs (goldbot/telegram/limits_notices.py:
    # the last limits_changes and adaptive_changes ids it relayed). A release without it never reads it; one with it
    # starts at the end of both logs on first start (no replay)
    Migration(version=13, name="limits_notice_cursor", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS limits_notice_cursor (
               id INTEGER PRIMARY KEY CHECK (id = 1),
               limits_id INTEGER NOT NULL,
               adaptive_id INTEGER NOT NULL
           ) STRICT""",
    )),
    # additive (ADR 0037): the demo cost probe's ledger (goldbot/engine/cost_probe.py), one row per probe order keyed by
    # its client order id: signal, requested and fill price, spread, send latency, and at the close the exit, swap,
    # commission and P&L. Read by the costs pipeline only, never by the tournament, promotion or shadow scoring. A
    # release without it never reads it (its probes, if any, are recorded at their close by a release that has it)
    Migration(version=14, name="cost_probes", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS cost_probes (
               client_order_id TEXT PRIMARY KEY,
               account_id TEXT NOT NULL,
               agent_id TEXT NOT NULL,
               position_id INTEGER,
               ts_ns INTEGER NOT NULL,
               closed INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS cost_probes_account ON cost_probes(account_id, ts_ns)",
    )),
    # additive (architect trace and quant review 2026-10-25): mirror probes skipped because the strategy's own stop
    # loses more than the probe ceiling at the minimum lot (goldbot/engine/cost_probe.py `SkipRecord`), one row per
    # attempt keyed by its would-be client order id. No order, so never in cost_probes (which every fill reader
    # reads); read by the dynamic probe count and the skip counts only. A release without it never reads it
    Migration(version=15, name="cost_probe_skips", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS cost_probe_skips (
               client_order_id TEXT PRIMARY KEY,
               account_id TEXT NOT NULL,
               agent_id TEXT NOT NULL,
               ts_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS cost_probe_skips_account ON cost_probe_skips(account_id, ts_ns)",
    )),
    # additive (exploration arms, architect plan 2026-10-25; H-61/H-62, docs/research/h62-meta-labeller-spec-2026-10-25.md
    # section 7; goldbot/research/exploration_data.py). `exploration_obs`: one row per exploration CANDIDATE, taken or
    # not, written at the decision with its propensity (taken, branch, u, mu, tau_arm, pi_rand_arm), the served meta_p
    # and versions and the decision-time feature snapshot; the bar-replayed label (label_sim_r, label_mid_r) and, for a
    # taken one, the fill-based R (diagnostic only) are each written once, later; nothing is ever overwritten. A row
    # failing validation keeps its `quarantine` reason and is never trained on. `exploration_weights`: the nightly
    # bandit's share per arm within its style, one row per (run, arm), history kept. `exploration_priors`: H-60 per-arm
    # history priors (2019-01..2025-09 only). `exploration_models`: the H-62 meta-labeller versions (file + SHA-256,
    # cutoff and activation). Read by the exploration learner and the arms' allocation only, never by the shadow book,
    # the tournament, promotion, closed trades, fills or the phase gate. A release without it never reads it
    Migration(version=16, name="exploration", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS exploration_obs (
               candidate_id TEXT PRIMARY KEY,
               account_id TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               arm_config_hash TEXT,
               family TEXT NOT NULL,
               style TEXT NOT NULL,
               tf TEXT NOT NULL,
               side INTEGER NOT NULL,
               is_control INTEGER NOT NULL CHECK (is_control IN (0, 1)),
               decision_ns INTEGER NOT NULL,
               session_day TEXT NOT NULL,
               stop_dist REAL,
               target_dist REAL,
               max_hold_s INTEGER,
               taken INTEGER NOT NULL CHECK (taken IN (0, 1)),
               blocked_reason TEXT,
               branch TEXT,
               u REAL,
               mu REAL,
               tau_arm REAL,
               pi_rand_arm REAL,
               arm_share REAL,
               meta_p REAL,
               model_version TEXT,
               bandit_version TEXT,
               feature_version TEXT,
               feature_list_id TEXT,
               features TEXT CHECK (features IS NULL OR json_valid(features)),
               available_utc_max_ns INTEGER,
               snapshot_ref TEXT,
               entry_ns INTEGER,
               exit_ns INTEGER,
               entry_price REAL,
               exit_price REAL,
               fill_cost_per_oz REAL,
               label_fill_r REAL,
               censored INTEGER CHECK (censored IS NULL OR censored IN (0, 1)),
               fill_recorded_ns INTEGER,
               label_exit_ns INTEGER,
               label_sim_r REAL,
               label_mid_r REAL,
               label_barrier TEXT,
               cost_model_version TEXT,
               cost_effective_ns INTEGER,
               labelled_ns INTEGER,
               quarantine TEXT,
               recorded_ns INTEGER NOT NULL
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS exploration_obs_style ON exploration_obs(style, decision_ns)",
        "CREATE INDEX IF NOT EXISTS exploration_obs_arm ON exploration_obs(arm_id, decision_ns)",
        # the engine's exploration ledger (goldbot/engine/exploration.py `ExplorationRecord`): one row per arm order
        # keyed by its client order id (= the candidate id above), the fill and, once closed, the exit, the broker's
        # P&L and `censored`. Never cost_probes (the mirror budget and the costs reader never see it)
        f"""CREATE TABLE IF NOT EXISTS exploration_trades (
               client_order_id TEXT PRIMARY KEY,
               account_id TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               position_id INTEGER,
               ts_ns INTEGER NOT NULL,
               closed INTEGER NOT NULL,
               exit_ns INTEGER,
               {_BODY}
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS exploration_trades_account ON exploration_trades(account_id, exit_ns)",
        """CREATE TABLE IF NOT EXISTS exploration_weights (
               run_ns INTEGER NOT NULL,
               arm_id TEXT NOT NULL,
               style TEXT NOT NULL,
               weight REAL NOT NULL CHECK (weight >= 0 AND weight <= 1),
               detail TEXT NOT NULL CHECK (json_valid(detail)),
               PRIMARY KEY (run_ns, arm_id)
           ) STRICT""",
        """CREATE TABLE IF NOT EXISTS exploration_priors (
               arm_id TEXT NOT NULL,
               prior_version TEXT NOT NULL,
               mean_r REAL NOT NULL,
               sd_r REAL NOT NULL CHECK (sd_r > 0),
               n_eff REAL NOT NULL CHECK (n_eff >= 0),
               n_hist INTEGER NOT NULL,
               hist_start_ns INTEGER NOT NULL,
               hist_end_ns INTEGER NOT NULL,
               recorded_ns INTEGER NOT NULL,
               PRIMARY KEY (arm_id, prior_version)
           ) STRICT""",
        """CREATE TABLE IF NOT EXISTS exploration_models (
               model_version TEXT PRIMARY KEY,
               style TEXT NOT NULL,
               feature_list_id TEXT NOT NULL,
               feature_version TEXT NOT NULL,
               cutoff_ns INTEGER NOT NULL,
               activation_ns INTEGER NOT NULL CHECK (activation_ns > cutoff_ns),
               path TEXT NOT NULL,
               sha256 TEXT NOT NULL,
               n_rows INTEGER NOT NULL,
               detail TEXT NOT NULL CHECK (json_valid(detail)),
               status TEXT NOT NULL DEFAULT 'shadow' CHECK (status IN ('shadow', 'champion', 'retired')),
               recorded_ns INTEGER NOT NULL
           ) STRICT""",
    )),
    # additive (ADR 0043 amendment, quant 2026-10-26: exploration evidence and costs are keyed by BROKER and never
    # pooled across brokers; goldbot/research/exploration_data.py). `exploration_obs.broker` and
    # `exploration_models.broker`: the broker of the account that recorded the candidate / whose evidence fitted the
    # model (rows from before this migration are stamped from accounts.yaml by the nightly learner;
    # `exploration_data.stamp_brokers`). `exploration_broker_weights`: the bandit's shares per (run, broker, arm), so
    # two brokers running the same arm ids in one nightly run never overwrite each other. It starts with the last
    # `exploration_weights` rows as the ICM run: every exploration host before this migration was on IC Markets
    # (vantage-demo had never been enabled). A release without it keeps reading `exploration_weights`, which then
    # ages past MAX_WEIGHTS_AGE and reads as equal shares (the safe side)
    Migration(version=17, name="exploration_broker", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS exploration_broker_weights (
               run_ns INTEGER NOT NULL,
               broker TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               style TEXT NOT NULL,
               weight REAL NOT NULL CHECK (weight >= 0 AND weight <= 1),
               detail TEXT NOT NULL CHECK (json_valid(detail)),
               PRIMARY KEY (run_ns, broker, arm_id)
           ) STRICT""",
        "INSERT OR IGNORE INTO exploration_broker_weights (run_ns, broker, arm_id, style, weight, detail) "
        "SELECT run_ns, 'icm', arm_id, style, weight, detail FROM exploration_weights",
    ), add_columns=(("exploration_obs", "broker", "TEXT"), ("exploration_models", "broker", "TEXT"))),
    # additive (daily learning-ops review, research-director spec 2026-10-26; goldbot/research/daily_review.py).
    # `exploration_arm_status`: an arm retired at its pre-registered H-61 stop, per broker, permanent ("re-entry only
    # by a new pre-registration"); the engine reads it once a minute and sends no new candidate of a retired arm
    # (its open positions keep every exit). `exploration_cost_cells`: a (broker, session) slippage cell refit after
    # 200 fills since its last fit, one row per fit day (history kept, never lowered within a day); the label replay
    # charges it only when dearer than the nightly table. A release without it never reads either table
    Migration(version=18, name="daily_review", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS exploration_arm_status (
               broker TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               status TEXT NOT NULL CHECK (status IN ('retired')),
               day TEXT NOT NULL,
               rule TEXT NOT NULL,
               recorded_ns INTEGER NOT NULL,
               PRIMARY KEY (broker, arm_id)
           ) STRICT""",
        """CREATE TABLE IF NOT EXISTS exploration_cost_cells (
               broker TEXT NOT NULL,
               session TEXT NOT NULL,
               day TEXT NOT NULL,
               slippage_usd REAL NOT NULL CHECK (slippage_usd >= 0),
               fills INTEGER NOT NULL CHECK (fills > 0),
               through_ns INTEGER NOT NULL,
               fitted_ns INTEGER NOT NULL,
               PRIMARY KEY (broker, session, day)
           ) STRICT""",
    )),
    # additive (quant ruling 2026-10-26, prereg-2026-10-25-high-volume.md Amendment 4; goldbot/research/
    # evidence_exclusions.py): one row per order id void as evidence (an exploration candidate/trade, a scheduled cost
    # probe), its scopes (n, posterior, cost_cells, graduation), reason, the dq quarantine span it rests on, criterion
    # version and decision time, decided blind; and `evidence_reloads`, the (C, R) per account and span the criterion
    # needs. Both append-only like `audit`: never updated or deleted. A release without them never reads them (and so
    # counts every row as evidence again)
    Migration(version=19, name="evidence_exclusions", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS evidence_exclusions (
               client_order_id TEXT PRIMARY KEY,
               kind TEXT NOT NULL CHECK (kind IN ('exploration', 'cost_probe')),
               account_id TEXT NOT NULL,
               scope TEXT NOT NULL CHECK (json_valid(scope)),
               reason TEXT NOT NULL,
               span_ref TEXT NOT NULL,
               criterion_version TEXT NOT NULL,
               decided_ns INTEGER NOT NULL,
               blind INTEGER NOT NULL CHECK (blind = 1)
           ) STRICT""",
        """CREATE TRIGGER IF NOT EXISTS evidence_exclusions_no_update BEFORE UPDATE ON evidence_exclusions
           BEGIN SELECT RAISE(ABORT, 'evidence_exclusions is append-only'); END""",
        """CREATE TRIGGER IF NOT EXISTS evidence_exclusions_no_delete BEFORE DELETE ON evidence_exclusions
           BEGIN SELECT RAISE(ABORT, 'evidence_exclusions is append-only'); END""",
        # per (account, span): C (the corrected bars visible) and R (the account's first engine warm start at or
        # after C); recorded once, before any exclusion of that span is written
        """CREATE TABLE IF NOT EXISTS evidence_reloads (
               account_id TEXT NOT NULL,
               span_ref TEXT NOT NULL,
               corrected_ns INTEGER NOT NULL,
               reloaded_ns INTEGER NOT NULL CHECK (reloaded_ns >= corrected_ns),
               recorded_ns INTEGER NOT NULL,
               PRIMARY KEY (account_id, span_ref)
           ) STRICT""",
        """CREATE TRIGGER IF NOT EXISTS evidence_reloads_no_update BEFORE UPDATE ON evidence_reloads
           BEGIN SELECT RAISE(ABORT, 'evidence_reloads is append-only'); END""",
        """CREATE TRIGGER IF NOT EXISTS evidence_reloads_no_delete BEFORE DELETE ON evidence_reloads
           BEGIN SELECT RAISE(ABORT, 'evidence_reloads is append-only'); END""",
    )),
    # additive (H-80, docs/research/exits-adaptive-targets-2026-10-26.md section 5; goldbot/engine/exploration.py
    # `TwinRecord`): BXR's virtual twins BXT/BXF, two rows per BXR fill from its fill price, scored on the engine's 1m
    # bars to their own barrier. Never orders: kept out of `exploration_trades`, so no budget, cap or evidence reader
    # of the real ledger ever counts them. A release without it never reads the table.
    Migration(version=20, name="exploration_twins", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS exploration_twins (
               twin_id TEXT PRIMARY KEY,
               account_id TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               client_order_id TEXT NOT NULL,
               closed INTEGER NOT NULL,
               ts_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS exploration_twins_open ON exploration_twins(account_id, closed)",
    )),
    # additive (#327 trading-safety review L2; goldbot/engine/history.py `save_cutover`): the cut-over a history
    # rebase moved back to, per account and live feed (source, symbol), so a restart starts from it instead of
    # rebasing again. Only ever moves back. A release without it never reads the table (its restart derives the
    # cut-over from the stored broker minutes, as before)
    Migration(version=21, name="history_cutover", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS history_cutover (
               account_id TEXT NOT NULL,
               source TEXT NOT NULL,
               symbol TEXT NOT NULL,
               cutover_ns INTEGER NOT NULL,
               updated_ns INTEGER NOT NULL,
               PRIMARY KEY (account_id, source, symbol)
           ) STRICT""",
    )),
    # additive (owner complaint 2026-11-04, health alerts "up and down"; goldbot/ops/alert_log.py): one row per health
    # message the owner was sent (channel telegram) and per state change the outside dead man's switch accepted
    # (channel deadman, each one an email from the monitor), so the alert volume can be measured. A release without
    # it never reads the table
    Migration(version=22, name="health_alerts", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS health_alerts (
               id INTEGER PRIMARY KEY,
               ts_ns INTEGER NOT NULL,
               channel TEXT NOT NULL CHECK (channel IN ('telegram', 'deadman')),
               kinds TEXT NOT NULL,
               checks TEXT NOT NULL
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS health_alerts_ts ON health_alerts(ts_ns)",
    )),
    # additive (daily entry budget, PD 2026-11-06; code review LOW-1, trading-safety LOW-1): `signal_ns`, each
    # exploration order's signal close (the engine's clock, so a replay counts its own day, never the host's wall clock
    # at send), backfilled from the row's JSON body, and an index on (account, signal time, arm) for the budget's
    # per-pass reads. A release without it never reads the column (its rows leave it NULL)
    Migration(version=23, name="exploration_signal_time", additive=True, statements=(),
              add_columns=(("exploration_trades", "signal_ns", "INTEGER"),)),
    # additive, with 23 (the column exists before its backfill and index): idempotent on a re-apply
    Migration(version=24, name="exploration_signal_index", additive=True, statements=(
        "UPDATE exploration_trades SET signal_ns = CAST(strftime('%s', json_extract(body, '$.signal_utc')) AS INTEGER) "
        "* 1000000000 WHERE signal_ns IS NULL AND json_valid(body) AND json_extract(body, '$.signal_utc') IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS exploration_trades_signal ON exploration_trades(account_id, signal_ns, arm_id)",
    )),
    # additive (prereg-2026-10-28-tv-author-ideas.md section 6, amendment T-1; goldbot/research/tv_ideas.py): the
    # nightly shadow score of every followed author's idea, one row per idea, from its first-seen snapshot. A row whose
    # status is final is never rescored (only `edited` can still go 0 -> 1, and an unlabelled row takes the label of a
    # later-admitted frozen extractor). Holds no idea text and no author level. A release without it never reads it
    Migration(version=25, name="tva_scores", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS tva_scores (
               idea_id INTEGER PRIMARY KEY,
               author TEXT NOT NULL,
               bucket TEXT NOT NULL CHECK (bucket IN ('I', 'D', 'W')),
               symbol_class TEXT NOT NULL CHECK (symbol_class IN ('spot', 'futures', 'other')),
               published_utc TEXT NOT NULL,
               available_utc TEXT NOT NULL,
               status TEXT NOT NULL CHECK (status IN ('scored', 'pending', 'no_bars', 'no_bars_final',
                                                      'backfilled', 'not_gold', 'holdout')),
               edited INTEGER NOT NULL,
               label TEXT NOT NULL CHECK (label IN ('long', 'short', 'abstain', 'unlabelled')),
               extractor TEXT,
               extractor_sha TEXT,
               decision_eligible INTEGER NOT NULL,
               entry_utc TEXT,
               atr_usd REAL,
               r_long REAL, r_short REAL, r_long_stress REAL, r_short_stress REAL,
               exit_long TEXT, exit_short TEXT,
               r_long_pub REAL, r_short_pub REAL,
               r_side REAL, r_side_stress REAL,
               levels_status TEXT, levels_r REAL, levels_r_stress REAL,
               cost_source TEXT NOT NULL,
               scorer_sha TEXT NOT NULL,
               scored_utc TEXT NOT NULL
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS tva_scores_author ON tva_scores(author, published_utc)",
    )),
    # additive (N-3, prereg-2026-11-07-n3-har.md; goldbot/research/har_abstention.py): the nightly HAR forecast of each
    # trading opportunity day (`ok`) or the job's `off` mark, one row per (day, status), the first one kept (point in
    # time: `available_ns` is when the engine may read it). The engine's `refusals_novel` reads it; a release without
    # it never reads the table
    Migration(version=26, name="har_days", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS har_days (
               for_day TEXT NOT NULL,
               status TEXT NOT NULL CHECK (status IN ('ok', 'off')),
               available_ns INTEGER NOT NULL,
               body TEXT NOT NULL,
               PRIMARY KEY (for_day, status)
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS har_days_available ON har_days(available_ns)",
    )),
    # additive (trading-safety review L3, 2026-11-09; goldbot/engine/exploration_budget.py `session_budgets`): the
    # daily session split reads an account's edge candidates of the trailing 10 trading days; this index serves that
    # range read. A release without it reads the same rows by a scan
    Migration(version=27, name="exploration_obs_account_kind", additive=True, statements=(
        "CREATE INDEX IF NOT EXISTS exploration_obs_account_kind ON exploration_obs(account_id, is_control, "
        "decision_ns)",
    )),
    # additive (EVAL-2 Lane 5A, prereg-2026-11-09-eval2.md section 5: "`replay_version = "r2"` in a side table keyed
    # (candidate_id, replay_version); `label_sim_r` is never overwritten"; goldbot/research/exploration_data.py).
    # `exploration_replay`: one versioned bar replay per candidate (r2: measured per-leg slippage, no credit, stop
    # overshoot), with the prices and leg charges it used. `exploration_label_void`: a candidate's label of one version
    # declared void (r1: the non-gold candidates replayed on gold bars before the 2026-11-04 guard); every reader
    # drops it. Both append-only: a fix is a new version, never a rewrite. A release without them never reads them
    Migration(version=28, name="exploration_replay_v2", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS exploration_replay (
               candidate_id TEXT NOT NULL,
               replay_version TEXT NOT NULL,
               label_exit_ns INTEGER NOT NULL,
               sim_r REAL NOT NULL,
               mid_r REAL NOT NULL,
               barrier TEXT NOT NULL CHECK (barrier IN ('stop', 'target', 'time')),
               entry_price REAL NOT NULL,
               exit_price REAL NOT NULL,
               entry_charge_usd REAL NOT NULL,
               exit_charge_usd REAL NOT NULL,
               cost_model_version TEXT NOT NULL,
               cost_effective_ns INTEGER NOT NULL,
               labelled_ns INTEGER NOT NULL,
               PRIMARY KEY (candidate_id, replay_version)
           ) STRICT""",
        """CREATE TABLE IF NOT EXISTS exploration_label_void (
               candidate_id TEXT NOT NULL,
               replay_version TEXT NOT NULL,
               reason TEXT NOT NULL,
               decided_ns INTEGER NOT NULL,
               PRIMARY KEY (candidate_id, replay_version)
           ) STRICT""",
        *(f"""CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t}
              BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END"""
          for t in ("exploration_replay", "exploration_label_void") for op in ("UPDATE", "DELETE")),
    )),
    # additive (BACKLOG 117, trading-safety review 2026-11-13; goldbot/engine/arm_snapshot.py): the last good row of
    # every exploration arm the engine loaded cleanly (ARM-SPEC and discovered arms), upserted by arm id, never
    # deleted. A bad or missing row later keeps its arm from here with entries refused, so its open positions keep
    # every exit. Shared by every account's engine on the host (one transaction per save). A release without it never
    # reads it (a bad row then stops its start, as before)
    Migration(version=29, name="arm_spec_last_good", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS arm_spec_last_good (
               arm_id TEXT PRIMARY KEY,
               updated_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
    )),
    # additive (weekly review, architect plan 2026-11-13 item 2; goldbot/research/weekly_review.py and
    # review_actions.py): `review_weeks` marks a week's review as written (the first run stands, so a restart keeps one
    # action set); `review_actions` is its ranked action list, keyed by a stable id so a Monday roll-up proposal joins
    # once. `consumed_by` is the research director slot that took the action as queue input (set once). A stop
    # action only mirrors exploration_arm_status, which stays the engine's only source. A release without it never
    # reads either table
    Migration(version=30, name="review_actions", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS review_weeks (
               week TEXT PRIMARY KEY,
               recorded_ns INTEGER NOT NULL,
               n_actions INTEGER NOT NULL
           ) STRICT""",
        f"""CREATE TABLE IF NOT EXISTS review_actions (
               action_id TEXT PRIMARY KEY,
               week TEXT NOT NULL,
               rank INTEGER NOT NULL,
               kind TEXT NOT NULL,
               automatic INTEGER NOT NULL CHECK (automatic IN (0, 1)),
               recorded_ns INTEGER NOT NULL,
               consumed_by TEXT,
               consumed_ns INTEGER,
               {_BODY}
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS review_actions_week ON review_actions(week, rank)",
        "CREATE INDEX IF NOT EXISTS review_actions_consumed ON review_actions(consumed_by, week, rank)",
    )),
    # additive (R142, goldbot/ops/monthly_review.py): one row per reviewed calendar month (UTC), the whole review in
    # the body; a catch-up re-run replaces it and keeps what was already posted. Amounts stay here (the public issue
    # carries none). A release without it never reads the table. After the weekly review's 30 (review_actions)
    Migration(version=31, name="monthly_reviews", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS monthly_reviews (
               month TEXT PRIMARY KEY,
               created_ns INTEGER NOT NULL,
               status TEXT NOT NULL CHECK (status IN ('ok', 'flagged')),
               {_BODY}
           ) STRICT""",
    )),
    # additive (ML review 2026-11-13 improvement B, BACKLOG 230; goldbot/research/feature_snapshots.py): the default
    # feature vector of every gold exploration candidate at its decision, point in time. `exploration_feature_vectors`:
    # each distinct vector once, content-addressed (SHA-256 of its feature version and values), so the arms deciding on
    # one bar share a row. `exploration_feature_snapshots`: one row per candidate (its vector, or none with the status
    # saying why, and `pit`: `written` when every minute it read carries its write time, else `nominal`). Both
    # append-only. `exploration_snapshot_attempts` (a candidate's bounded retries while its history is too short) and
    # `exploration_snapshot_accounts` (an account with no bars or not in accounts.yaml, and when to try it again) are
    # the job's own bookkeeping, updated in place. Written by the nightly job, read by research only; the engine never
    # reads any of them. A release without them never reads them. After the weekly review's 30 and the monthly
    # review's 31 (numbers run 1..n without gaps, `_check_sequence`).
    # Since quant F4 (2026-12-01) the engine's shadow scorer also writes its scored vectors to
    # exploration_feature_vectors (`feature_snapshots.store_vector`; it still reads none of these tables).
    # exploration_feature_vectors.recorded_ns is whichever build wrote the vector first (nightly job or engine) and is
    # never a point-in-time stamp: availability lives on the snapshot row (exploration_feature_snapshots
    # available_utc_max_ns, pit), and every research reader joins vectors through it (quant F4.3; comment only)
    Migration(version=32, name="exploration_feature_snapshots", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS exploration_feature_vectors (
               sha256 TEXT PRIMARY KEY,
               feature_version TEXT NOT NULL,
               n_columns INTEGER NOT NULL,
               features TEXT NOT NULL CHECK (json_valid(features)),
               recorded_ns INTEGER NOT NULL
           ) STRICT""",
        """CREATE TABLE IF NOT EXISTS exploration_feature_snapshots (
               candidate_id TEXT PRIMARY KEY,
               status TEXT NOT NULL CHECK (status IN ('ok', 'insufficient_bars', 'error')),
               vector_sha256 TEXT REFERENCES exploration_feature_vectors(sha256),
               decision_ns INTEGER NOT NULL,
               available_utc_max_ns INTEGER,
               bars_as_of_ns INTEGER NOT NULL,
               pit TEXT CHECK (pit IS NULL OR pit IN ('written', 'nominal')),
               nominal_minutes INTEGER,
               detail TEXT,
               recorded_ns INTEGER NOT NULL,
               CHECK ((status = 'ok') = (vector_sha256 IS NOT NULL)),
               CHECK ((status = 'ok') = (pit IS NOT NULL)),
               CHECK (available_utc_max_ns IS NULL OR available_utc_max_ns <= decision_ns)
           ) STRICT""",
        *(f"""CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t}
              BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END"""
          for t in ("exploration_feature_vectors", "exploration_feature_snapshots") for op in ("UPDATE", "DELETE")),
        """CREATE TABLE IF NOT EXISTS exploration_snapshot_attempts (
               candidate_id TEXT PRIMARY KEY,
               attempts INTEGER NOT NULL CHECK (attempts >= 1),
               last_ns INTEGER NOT NULL
           ) STRICT""",
        """CREATE TABLE IF NOT EXISTS exploration_snapshot_accounts (
               account_id TEXT PRIMARY KEY,
               reason TEXT NOT NULL CHECK (reason IN ('no_bars', 'unknown_account')),
               retry_after_ns INTEGER NOT NULL,
               recorded_ns INTEGER NOT NULL
           ) STRICT""",
    )),
    # additive (BACKLOG 144, goldbot/engine/long_bars.py `Decided`): per account and 1d/1w arm, the last decision close
    # it was decided (or given up) for, written before its signal is queued, so a restart neither sends a day or week
    # twice nor misses the week it was down over (the catch-up). A release without it never reads the table. After the
    # feature snapshots' 32
    Migration(version=33, name="long_tf_decisions", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS long_tf_decisions (
               account_id TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               decision_ns INTEGER NOT NULL,
               updated_ns INTEGER NOT NULL,
               PRIMARY KEY (account_id, arm_id)
           ) STRICT""",
    )),
    # additive (outage 2026-11-12..14, ~205 entry-blocked minutes nobody could attribute afterwards; goldbot/ops/
    # alert_log.py): `reasons`, a JSON object {check: short scrubbed reason} of each health message sent. NULL for a
    # row without reasons (the dead man's switch, every row written before it). A release without it never reads it
    Migration(version=34, name="health_alert_reasons", additive=True, statements=(),
              add_columns=(("health_alerts", "reasons", "TEXT"),)),
    # additive (BACKLOG 187, BACKLOG 175): the first time the engine de-registered a spec-retired arm it found flat
    # (goldbot/engine/exploration_deregister.py; INSERT OR IGNORE, so it is journalled once), and one row per weekend
    # hold of a seven-night book whose broker swap was reconciled against the projection (goldbot/ops/swap_reconcile.py,
    # read-only on the broker; health `swap_reconcile`). A release without them never reads either table
    Migration(version=35, name="deregistered_arms_swap_reconcile", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS exploration_arm_deregistered (
               account_id TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               deregistered_ns INTEGER NOT NULL,
               PRIMARY KEY (account_id, arm_id)
           ) STRICT""",
        f"""CREATE TABLE IF NOT EXISTS swap_reconciliations (
               account_id TEXT NOT NULL,
               client_order_id TEXT NOT NULL,
               exit_ns INTEGER NOT NULL,
               ok INTEGER NOT NULL,
               {_BODY},
               PRIMARY KEY (account_id, client_order_id)
           ) STRICT""",
    )),
    # additive (BACKLOG 105, goldbot/research/arm_rule_versions.py): the rule-code version in force at each candidate's
    # decision. `arm_hash` covers the arm's id, rule, timeframe, params and max_open, not its rule code; a code change
    # to a frozen rule bumps this. NULL on rows recorded before it (and by a release without it, which never reads it)
    Migration(version=36, name="exploration_obs_rule_version", additive=True, statements=(),
              add_columns=(("exploration_obs", "arm_rule_version", "INTEGER"),)),
    # additive (owner directive 2026-11-18, builds 2 and 3; docs/research/arm-lifecycle-2026-11-18.md).
    # `arm_registry`: the machine-registered discovered arms (`spec_rule`, demo only) the engine hot-loads at a pass
    # boundary (goldbot/engine/arm_registry.py), written only by `autodisc-register --to-db`; append-only and
    # hash-chained (prev_digest -> digest over every other column), so a truncated or altered row breaks the chain and
    # refuses every hot-loaded entry. `arm_lifecycle_reads`: the nightly kill-only read and decision per (broker, arm)
    # (goldbot/research/arm_lifecycle.py), one row a day, the journal of every decision (HOLD included). A release
    # without them never reads either table
    Migration(version=37, name="arm_registry_lifecycle", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS arm_registry (
               seq INTEGER PRIMARY KEY,
               account_id TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               row TEXT NOT NULL,
               style TEXT NOT NULL,
               max_loss REAL NOT NULL,
               source TEXT NOT NULL,
               recorded_ns INTEGER NOT NULL,
               prev_digest TEXT NOT NULL,
               digest TEXT NOT NULL,
               UNIQUE (account_id, arm_id)
           ) STRICT""",
        f"""CREATE TABLE IF NOT EXISTS arm_lifecycle_reads (
               day TEXT NOT NULL,
               broker TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               decision TEXT NOT NULL CHECK (decision IN ('HOLD', 'RETIRE')),
               recorded_ns INTEGER NOT NULL,
               {_BODY},
               PRIMARY KEY (day, broker, arm_id)
           ) STRICT""",
        # B4/B5 (quant review 2026-11-18): each (broker, arm, session day) excess term frozen once its labels have
        # settled (the day's end + the arm's hold, weekend included, + 1 day), never updated, so the e-process path the
        # decisions read can only grow by new days. `void` 1 (term NULL): more than 5 % of the day's candidates were
        # still unlabelled when it settled
        """CREATE TABLE IF NOT EXISTS arm_lifecycle_terms (
               broker TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               day TEXT NOT NULL,
               term REAL,
               n INTEGER NOT NULL,
               n_unlabelled INTEGER NOT NULL,
               void INTEGER NOT NULL CHECK (void IN (0, 1)),
               recorded_ns INTEGER NOT NULL,
               PRIMARY KEY (broker, arm_id, day)
           ) STRICT""",
        """CREATE TRIGGER IF NOT EXISTS arm_lifecycle_terms_no_update BEFORE UPDATE ON arm_lifecycle_terms
           BEGIN SELECT RAISE(ABORT, 'arm_lifecycle_terms is append-only'); END""",
    )),
    # additive (ADR 0090, goldbot/research/autodisc/discovery.py): one row per discovery_nightly run (a rerun of the
    # night adds a row, never rewrites one; a dry run writes none): counts, K spent, survivors, power verdicts. Research
    # bookkeeping only: nothing that trades reads it, and a release without it never opens the table
    Migration(version=38, name="discovery_runs", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS discovery_runs (
               night TEXT NOT NULL,
               run_ns INTEGER NOT NULL,
               status TEXT NOT NULL,
               k_spent INTEGER NOT NULL CHECK (k_spent >= 0),
               survivors INTEGER NOT NULL CHECK (survivors >= 0),
               {_BODY},
               PRIMARY KEY (night, run_ns)
           ) STRICT""",
    )),
    # additive (reviews of 611d5adb, 2026-11-18, P4; goldbot/research/arm_integrity.py): each discovered learning arm
    # candidate's final bracket verdict at night (ok, or refused with its cause), with the engine's (stored) and the
    # night's bracket, written once and never changed, so later nights read it instead of recomputing. A release
    # without it never reads the table (it recomputes every candidate)
    Migration(version=39, name="arm_lifecycle_verdicts", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS arm_lifecycle_verdicts (
               broker TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               account_id TEXT NOT NULL,
               decision_ns INTEGER NOT NULL,
               verdict TEXT NOT NULL CHECK (verdict IN ('ok', 'refused')),
               cause TEXT,
               engine TEXT NOT NULL CHECK (json_valid(engine)),
               night TEXT CHECK (night IS NULL OR json_valid(night)),
               recorded_ns INTEGER NOT NULL,
               PRIMARY KEY (broker, arm_id, account_id, decision_ns)
           ) STRICT""",
        """CREATE TRIGGER IF NOT EXISTS arm_lifecycle_verdicts_no_update BEFORE UPDATE ON arm_lifecycle_verdicts
           BEGIN SELECT RAISE(ABORT, 'arm_lifecycle_verdicts is append-only'); END""",
        """CREATE TRIGGER IF NOT EXISTS arm_lifecycle_verdicts_no_delete BEFORE DELETE ON arm_lifecycle_verdicts
           BEGIN SELECT RAISE(ABORT, 'arm_lifecycle_verdicts is append-only'); END""",
    )),
    # additive (ADR 0091, quant condition 1): the deciding engine start's id (EngineConfig.boot_id)
    # on each exploration candidate, so the nightly arm read proves what that very start held. NULL on rows recorded
    # before it (and by a release without it, which never reads it)
    Migration(version=40, name="exploration_obs_boot_id", additive=True, statements=(),
              add_columns=(("exploration_obs", "boot_id", "TEXT"),)),
    # additive (owner 2026-11-20, "feedback must close itself"; goldbot/ops/findings.py): the findings register's status
    # history, one row per finding per daily `findings_check` run (its verdict, status and the event it raised against
    # the row before; `posted` 1 once the event went out on the status issue), and one row per day an announcement went
    # out (the once-a-day rate limit). Reporting only: nothing that trades reads either table, and a release without
    # them never opens them. After the boot id's 40
    Migration(version=41, name="findings_register", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS findings_history (
               finding_id TEXT NOT NULL,
               run_ns INTEGER NOT NULL,
               status TEXT NOT NULL CHECK (status IN ('closed', 'open', 'overdue', 'unknown')),
               event TEXT CHECK (event IS NULL OR event IN ('new', 'regressed', 'past_due', 'reminder', 'closed')),
               posted INTEGER NOT NULL DEFAULT 0 CHECK (posted IN (0, 1)),
               {_BODY},
               PRIMARY KEY (finding_id, run_ns)
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS findings_history_pending ON findings_history(posted, event)",
        f"""CREATE TABLE IF NOT EXISTS findings_posts (
               day TEXT PRIMARY KEY,
               posted_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
    )),
    # additive (prereg-2026-11-23-kog-weekly-redbox.md section 7.1; goldbot/research/kog_weekly_shadow.py): the KoG
    # weekly red-box forward shadow, one row per (post, side, timeframe), or one per post refused whole (side, tf '-').
    # Every row is final when written and never rewritten. Holds no idea text and no price level: times, R multiples,
    # the control (a) replicates and P4 twins' R (JSON arrays) and counts. Descriptive only: nothing that trades reads
    # it, and a release without it never opens it. After the findings register's 41
    Migration(version=42, name="kog_weekly_shadow", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS kog_weekly_shadow (
               idea_id INTEGER NOT NULL,
               side TEXT NOT NULL CHECK (side IN ('long', 'short', '-')),
               tf TEXT NOT NULL CHECK (tf IN ('1h', '15m', '-')),
               published_utc TEXT NOT NULL,
               available_utc TEXT NOT NULL,
               window_end_utc TEXT,
               status TEXT NOT NULL CHECK (status IN ('scored', 'refused')),
               reason TEXT CHECK (reason IS NULL OR reason IN ('one_side_only', 'extractor_abstain', 'no_signal',
                                                               'r_below_3', 'no_targets_left', 'entry_after_window',
                                                               'no_bars')),
               extractor TEXT NOT NULL,
               extractor_abstain TEXT,
               signal_utc TEXT, fill_utc TEXT, exit_utc TEXT,
               n_targets INTEGER, frac_stopped REAL,
               r_net REAL, r_gross REAL, r_stress REAL, spread_usd REAL, risk_usd REAL,
               control_a_mean REAL, control_a_n INTEGER,
               control_a_r TEXT NOT NULL CHECK (json_valid(control_a_r)),
               control_c_r REAL, control_c_flipped INTEGER,
               twin_mean_r REAL, twin_n INTEGER,
               twin_r TEXT NOT NULL CHECK (json_valid(twin_r)),
               cost_source TEXT NOT NULL,
               scorer_sha TEXT NOT NULL,
               scored_utc TEXT NOT NULL,
               PRIMARY KEY (idea_id, side, tf)
           ) STRICT""",
    )),
    # additive (owner 2026-11-24, docs/research/prereg-2026-11-24-self-retrain.md; goldbot/research/self_retrain.py):
    # the weekly self-retrain of the per-arm meta-label filter. `self_retrain_runs`: one row per (weekly run, broker)
    # with its label, feature and weight counts and every arm's OOS read and decision (health reads the newest).
    # `self_retrain_models`: each fitted filter (its coefficients as JSON, never a pickle) and its status (active,
    # shadow, demoted, superseded). Written by the weekly job only; nothing in goldbot/engine reads them yet. A release
    # without them never opens them. After the KoG weekly shadow's 42
    Migration(version=43, name="self_retrain", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS self_retrain_runs (
               run_id TEXT PRIMARY KEY,
               broker TEXT NOT NULL,
               spec_version TEXT NOT NULL,
               slot_ns INTEGER NOT NULL,
               cutoff_ns INTEGER NOT NULL,
               run_ns INTEGER NOT NULL,
               status TEXT NOT NULL CHECK (status IN ('ok', 'error', 'disabled')),
               n_labels INTEGER NOT NULL,
               n_with_features INTEGER NOT NULL,
               n_features INTEGER NOT NULL CHECK (n_features <= 40),
               n_weights INTEGER NOT NULL,
               n_arms INTEGER NOT NULL,
               n_active INTEGER NOT NULL,
               n_shadow INTEGER NOT NULL,
               n_demoted INTEGER NOT NULL,
               detail TEXT NOT NULL CHECK (json_valid(detail))
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS self_retrain_runs_slot ON self_retrain_runs(slot_ns)",
        """CREATE TABLE IF NOT EXISTS self_retrain_models (
               model_version TEXT PRIMARY KEY,
               run_id TEXT NOT NULL,
               broker TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               spec_version TEXT NOT NULL,
               status TEXT NOT NULL CHECK (status IN ('active', 'shadow', 'demoted', 'superseded')),
               status_reason TEXT NOT NULL,
               gate_pass INTEGER NOT NULL CHECK (gate_pass IN (0, 1)),
               cutoff_ns INTEGER NOT NULL,
               activation_ns INTEGER NOT NULL CHECK (activation_ns > cutoff_ns),
               n_train INTEGER NOT NULL,
               n_features INTEGER NOT NULL CHECK (n_features <= 40),
               n_weights INTEGER NOT NULL,
               model TEXT NOT NULL CHECK (json_valid(model)),
               oos TEXT NOT NULL CHECK (json_valid(oos)),
               recorded_ns INTEGER NOT NULL,
               status_ns INTEGER NOT NULL
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS self_retrain_models_arm ON self_retrain_models(broker, arm_id, status)",
    )),
    # additive (SRE review of PR #456 M1; goldbot/ops/checks/learning.py `influence`): the model_influence health
    # check and learning_kpis read every candidate of a time window across arms and styles; the existing indexes lead
    # with style, arm or account, so that read scanned the table. A release without it reads the same rows by a scan
    Migration(version=44, name="exploration_obs_decision", additive=True, statements=(
        "CREATE INDEX IF NOT EXISTS exploration_obs_decision ON exploration_obs(decision_ns)",
    )),
    # additive (lifecycle plan W1, owner 2026-11-25; goldbot/engine/shadow_scoring.py, ADR 0101):
    # `exploration_model_scores`: every frozen self-retrain model's score of every candidate of its arm, with the
    # model's sha256, the feature version and the vector's sha256 (the nightly snapshot's, so an engine-vs-snapshot
    # parity read is a join), append-only; read by research and health only, never by a decision.
    # `self_retrain_models.model_sha256` / `feature_versions`: the provenance the scorer verifies before it serves a
    # model (a row without them is refused). A release without them never reads them
    Migration(version=45, name="model_shadow_scores", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS exploration_model_scores (
               candidate_id TEXT NOT NULL,
               model_version TEXT NOT NULL,
               model_sha256 TEXT NOT NULL,
               spec_version TEXT NOT NULL,
               feature_version TEXT NOT NULL,
               vector_sha256 TEXT NOT NULL,
               score REAL NOT NULL CHECK (score >= 0 AND score <= 1),
               is_primary INTEGER NOT NULL CHECK (is_primary IN (0, 1)),
               decision_ns INTEGER NOT NULL,
               scored_ns INTEGER NOT NULL,
               PRIMARY KEY (candidate_id, model_version)
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS exploration_model_scores_model ON exploration_model_scores(model_version, "
        "decision_ns)",
        *(f"""CREATE TRIGGER IF NOT EXISTS exploration_model_scores_no_{op.lower()} BEFORE {op}
              ON exploration_model_scores BEGIN SELECT RAISE(ABORT, 'exploration_model_scores is append-only'); END"""
          for op in ("UPDATE", "DELETE")),
    ), add_columns=(("self_retrain_models", "model_sha256", "TEXT"),
                    ("self_retrain_models", "feature_versions",
                     "TEXT CHECK (feature_versions IS NULL OR json_valid(feature_versions))"))),
    # additive (vantage-demo 2026-10-26..11-27: a 61-minute DST-gap-week break refused every 1h/4h close for weeks;
    # goldbot/engine/history.py `save_closures`): the spans a clean broker-bar pull found without a minute (a broker
    # closure, `History.covered`), per account and live feed, so a restart keeps them instead of judging the hole open
    # again once it is older than the fill can reach. A release without it never reads the table
    Migration(version=46, name="history_closures", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS history_closures (
               account_id TEXT NOT NULL,
               source TEXT NOT NULL,
               symbol TEXT NOT NULL,
               start_ns INTEGER NOT NULL,
               end_ns INTEGER NOT NULL CHECK (end_ns > start_ns),
               updated_ns INTEGER NOT NULL,
               PRIMARY KEY (account_id, source, symbol, start_ns, end_ns)
           ) STRICT""",
    )),
    # additive (RL plan item B1; goldbot/research/rl_reward.py): one reward per exploration candidate and reward
    # version (`rl-v1`), taken, refused or skipped, scored with its own broker's costs: the reward (NULL when it cannot
    # be scored honestly, e.g. a missing swap with no broker rate), its components and the lambdas it used, the r2
    # counterfactual and the flags (`swap_missing` a column: a missing swap is never read as 0). Append-only like
    # `exploration_replay`: a new reward rule is a new version, never a rewrite. `variant_id` is NULL until policy
    # variants exist. `policy_replay_targets` (H3(c)): the trainer's replay targets per candidate and size f, append-only
    # the same way. A release without them never reads either table
    Migration(version=47, name="policy_rewards", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS policy_rewards (
               candidate_id TEXT NOT NULL,
               reward_version TEXT NOT NULL,
               account_id TEXT NOT NULL,
               broker TEXT NOT NULL,
               variant_id TEXT,
               action TEXT NOT NULL CHECK (action IN ('taken', 'refused', 'skipped', 'masked', 'unclassified')),
               reward REAL,
               components TEXT NOT NULL CHECK (json_valid(components)),
               counterfactual REAL,
               counterfactual_version TEXT,
               swap_missing INTEGER NOT NULL CHECK (swap_missing IN (0, 1)),
               size_f REAL NOT NULL CHECK (size_f > 0 AND size_f <= 1),
               flags TEXT NOT NULL CHECK (json_valid(flags)),
               decision_ns INTEGER NOT NULL,
               written_ns INTEGER NOT NULL,
               PRIMARY KEY (candidate_id, reward_version)
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS policy_rewards_broker ON policy_rewards(broker, reward_version, decision_ns)",
        # quant H3(c): the trainer's replay targets, one per candidate, version, variant and size f
        """CREATE TABLE IF NOT EXISTS policy_replay_targets (
               candidate_id TEXT NOT NULL,
               event_key TEXT NOT NULL,
               reward_version TEXT NOT NULL,
               variant_id TEXT NOT NULL,
               account_id TEXT NOT NULL,
               broker TEXT NOT NULL,
               size_f REAL NOT NULL CHECK (size_f > 0 AND size_f <= 1),
               target REAL NOT NULL,
               net_r REAL NOT NULL,
               overshoot_r REAL NOT NULL CHECK (overshoot_r >= 0),
               drawdown_r REAL NOT NULL CHECK (drawdown_r >= 0),
               components TEXT NOT NULL CHECK (json_valid(components)),
               risk_day TEXT NOT NULL,
               label_exit_ns INTEGER NOT NULL,
               decision_ns INTEGER NOT NULL,
               written_ns INTEGER NOT NULL
           ) STRICT""",
        # quant F1: one target per (event, variant, f): the event is the broker's signal, whatever account recorded it
        "CREATE UNIQUE INDEX IF NOT EXISTS policy_replay_targets_key ON policy_replay_targets(event_key, "
        "reward_version, variant_id, size_f)",
        # quant R1: the rl-v1 decision log, one row per (candidate, variant): the variant's served action where it
        # serves, otherwise its shadow-sampled one (explore draws included); a skip is f 0. Written by the rl-v1
        # decision code before any send, read by the replay targets' drawdown path
        """CREATE TABLE IF NOT EXISTS rl_decisions (
               candidate_id TEXT NOT NULL,
               variant_id TEXT NOT NULL,
               event_key TEXT NOT NULL,
               account_id TEXT NOT NULL,
               broker TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               base_arm_id TEXT NOT NULL,
               side INTEGER NOT NULL CHECK (side IN (-1, 1)),
               decision_close_ns INTEGER NOT NULL,
               action TEXT NOT NULL CHECK (action IN ('skip', 'take')),
               f_a REAL NOT NULL CHECK (f_a IN (0, 0.25, 0.5, 1) AND (action = 'skip') = (f_a = 0)),
               served INTEGER NOT NULL CHECK (served IN (0, 1)),
               explore INTEGER NOT NULL CHECK (explore IN (0, 1)),
               mu REAL NOT NULL CHECK (mu >= 0 AND mu <= 1),
               d_cap REAL CHECK (d_cap IS NULL OR d_cap >= 0),
               min_lot REAL CHECK (min_lot IS NULL OR min_lot > 0),
               lot_cap REAL CHECK (lot_cap IS NULL OR lot_cap > 0),
               -- quant F2 (card section 3): p_TS over (skip, 0.25, 0.5, 1), the floor, the explore draw, the posterior
               p_ts_skip REAL NOT NULL CHECK (p_ts_skip BETWEEN 0 AND 1),
               p_ts_f025 REAL NOT NULL CHECK (p_ts_f025 BETWEEN 0 AND 1),
               p_ts_f050 REAL NOT NULL CHECK (p_ts_f050 BETWEEN 0 AND 1),
               p_ts_f100 REAL NOT NULL CHECK (p_ts_f100 BETWEEN 0 AND 1),
               epsilon REAL NOT NULL CHECK (epsilon BETWEEN 0 AND 1),
               explore_u REAL NOT NULL CHECK (explore_u >= 0 AND explore_u < 1),
               posterior_sha TEXT NOT NULL CHECK (length(posterior_sha) > 0),
               gate TEXT CHECK (gate IS NULL OR gate LIKE 'rl_gate:%'),
               decided_ns INTEGER NOT NULL,
               written_ns INTEGER NOT NULL,
               PRIMARY KEY (candidate_id, variant_id),
               CHECK (abs(p_ts_skip + p_ts_f025 + p_ts_f050 + p_ts_f100 - 1) <= 1e-9),
               -- mu is the logged action's (1 - eps) p_TS(a) + [take] eps / 3; a gated decision is a skip at mu 1 (a
               -- gated take at mu 0) and keeps the variant's p_TS, except stale / nonfinite (no p_TS: p_ts_skip 1)
               CHECK ((gate IS NULL AND abs(mu - ((1 - epsilon) * (CASE f_a WHEN 0 THEN p_ts_skip WHEN 0.25 THEN
                          p_ts_f025 WHEN 0.5 THEN p_ts_f050 ELSE p_ts_f100 END)
                          + (CASE WHEN action = 'take' THEN epsilon / 3.0 ELSE 0 END))) <= 1e-9)
                      OR (gate IS NOT NULL AND ((action = 'take' AND mu = 0) OR (action = 'skip' AND mu = 1))
                          AND (gate NOT IN ('rl_gate:stale', 'rl_gate:nonfinite') OR p_ts_skip = 1)))
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS rl_decisions_variant ON rl_decisions(broker, variant_id, decided_ns)",
        "CREATE INDEX IF NOT EXISTS rl_decisions_event ON rl_decisions(broker, variant_id, event_key)",
        "CREATE INDEX IF NOT EXISTS policy_replay_targets_broker ON policy_replay_targets(broker, reward_version, "
        "decision_ns)",
        *(f"""CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t}
              BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END"""
          for t in ("policy_rewards", "policy_replay_targets", "rl_decisions") for op in ("UPDATE", "DELETE")),
    )),
    # additive (rl-v1 card section 7, trading-safety HIGH-1 on #554/#577; goldbot/engine/exit_policy.py `claim`): one
    # order per candidate (account, base_arm, decision close, side) across the base row, <ARM>DP and <ARM>RL. The
    # sending sender inserts its claim before the send; a second insert on the key fails, and every later sender is
    # refused `candidate_claimed:<arm>`. Append-only: a claim with no order (a crash before the send) still stands
    # after a restart. A release without it never reads the table
    Migration(version=48, name="candidate_claims", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS candidate_claims (
               account_id TEXT NOT NULL,
               base_arm TEXT NOT NULL,
               decision_ns INTEGER NOT NULL,
               side INTEGER NOT NULL CHECK (side IN (-1, 1)),
               arm_id TEXT NOT NULL,
               client_order_id TEXT NOT NULL,
               claimed_ns INTEGER NOT NULL,
               PRIMARY KEY (account_id, base_arm, decision_ns, side)
           ) STRICT""",
        *(f"""CREATE TRIGGER IF NOT EXISTS candidate_claims_no_{op.lower()} BEFORE {op} ON candidate_claims
              BEGIN SELECT RAISE(ABORT, 'candidate_claims is append-only'); END""" for op in ("UPDATE", "DELETE")),
    )),
    # additive (rl-v1 serving, R201; prereg-2026-11-30-rl-v1.md sections 3, 7, 7a R1, 9; goldbot/research/rl_posterior.py
    # and rl_update.py). `rl_posteriors`: one row per daily publish and (account, variant), the posterior's canonical
    # JSON body and its sha256 (the engine recomputes it and refuses a mismatch), its parent (the posterior served when
    # it was published) and whether it passed the pre-serve check (`preserve_ok` 0 keeps the parent served).
    # `rl_kill_latch`: a tripped KR1-KR3 kill per (account, variant), cleared only by a new card or a signed amendment
    # (never by a row change). `rl_breaker_trips`: each breaker trip, failing closed until a posterior newer than it
    # passes the pre-serve check. All three append-only; a release without them never reads the tables
    Migration(version=49, name="rl_serving", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS rl_posteriors (
               account_id TEXT NOT NULL,
               broker TEXT NOT NULL,
               variant_id TEXT NOT NULL CHECK (variant_id IN ('A', 'B', 'C')),
               sha TEXT NOT NULL CHECK (length(sha) = 64),
               parent_sha TEXT CHECK (parent_sha IS NULL OR length(parent_sha) = 64),
               body TEXT NOT NULL,
               published_ns INTEGER NOT NULL,
               preserve_ok INTEGER NOT NULL CHECK (preserve_ok IN (0, 1)),
               PRIMARY KEY (account_id, variant_id, sha)
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS rl_posteriors_served ON rl_posteriors(account_id, variant_id, preserve_ok, "
        "published_ns)",
        """CREATE TABLE IF NOT EXISTS rl_kill_latch (
               account_id TEXT NOT NULL,
               variant_id TEXT NOT NULL CHECK (variant_id IN ('A', 'B', 'C')),
               rule TEXT NOT NULL CHECK (rule IN ('KR1', 'KR2', 'KR3')),
               latched_ns INTEGER NOT NULL,
               detail TEXT NOT NULL,
               PRIMARY KEY (account_id, variant_id, rule)
           ) STRICT""",
        """CREATE TABLE IF NOT EXISTS rl_breaker_trips (
               account_id TEXT NOT NULL,
               variant_id TEXT NOT NULL CHECK (variant_id IN ('A', 'B', 'C')),
               tripped_ns INTEGER NOT NULL,
               posterior_sha TEXT NOT NULL,
               PRIMARY KEY (account_id, variant_id, tripped_ns)
           ) STRICT""",
        *(f"""CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t}
              BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END"""
          for t in ("rl_posteriors", "rl_kill_latch", "rl_breaker_trips") for op in ("UPDATE", "DELETE")),
    )),
    # additive (rl-v1 serving R201 slice A review, quant HIGH 1-3 and MEDIUM 4-5; goldbot/engine/rl_serve.py,
    # goldbot/research/rl_update.py, goldbot/ops/rl_targets.py). `rl_decisions.cost_r`: the decision-time cost(x) in R
    # the engine's decision read (sr_v4.live_cost_x), which the update's contexts reuse for decided events; NULL on a
    # shadow row; `cost_model_version` / `cost_broker` the sr-v4 v0 it was read with (on vantage, the arm's icm v0:
    # ruling (b)). One row per (event, variant): a unique index (card section 4, quant M4). `rl_feasibility`: the
    # deterministic feasibility of an rl-v1 arm's candidate (d_cap, the minimum lot, the section 7c lot) logged by the
    # engine on the base candidate, so the update's shadow rows and the replay targets' mask read the same d_cap (quant
    # HIGH 2). `rl_job_marks`: the daily chain rl_shadow -> rl_targets -> rl_update, one row per (job, broker, cutoff)
    # when that step finished (quant HIGH 3, M5). All append-only; a release without them never reads them
    Migration(version=50, name="rl_serving_review", additive=True,
              add_columns=(("rl_decisions", "cost_r", "REAL"), ("rl_decisions", "cost_model_version", "TEXT"),
                           ("rl_decisions", "cost_broker", "TEXT")), statements=(
        "CREATE UNIQUE INDEX IF NOT EXISTS rl_decisions_one_per_event ON rl_decisions(event_key, variant_id)",
        """CREATE TABLE IF NOT EXISTS rl_feasibility (
               candidate_id TEXT NOT NULL PRIMARY KEY,
               event_key TEXT NOT NULL,
               account_id TEXT NOT NULL,
               broker TEXT NOT NULL,
               d_cap REAL CHECK (d_cap IS NULL OR d_cap >= 0),
               min_lot REAL CHECK (min_lot IS NULL OR min_lot > 0),
               lot_cap REAL CHECK (lot_cap IS NULL OR lot_cap > 0),
               written_ns INTEGER NOT NULL
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS rl_feasibility_event ON rl_feasibility(broker, event_key)",
        """CREATE TABLE IF NOT EXISTS rl_job_marks (
               job TEXT NOT NULL CHECK (job IN ('shadow', 'targets')),
               broker TEXT NOT NULL,
               cutoff_ns INTEGER NOT NULL,
               written_ns INTEGER NOT NULL,
               PRIMARY KEY (job, broker, cutoff_ns)
           ) STRICT""",
        *(f"""CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t}
              BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END"""
          for t in ("rl_feasibility", "rl_job_marks") for op in ("UPDATE", "DELETE")),
    )),
    # additive (rl-v1 R201 Phase B entry gate; prereg-2026-11-30-rl-v1.md section 3 "Fill-gap term";
    # goldbot/research/rl_gap.py, goldbot/engine/rl_serve.py). `rl_decisions.gap_r`: the broker's fill gap per unit
    # risk the decision's Q_a used (Hajek IPW over RL fills, 30 pseudo-rows, as of the served posterior's cutoff), so
    # the OPE reads the gap "as of the posterior that scored i". NULL when no gap was read (gated before scoring, stale,
    # nonfinite). `rl_decisions.p_none`: P(no higher sender of the family sent | x) at the decision (quant G2), so an RL
    # fill's propensity is mu x p_none; NULL when unread or on a shadow row. A release without them never reads them
    Migration(version=51, name="rl_decision_gap", additive=True, statements=(),
              add_columns=(("rl_decisions", "gap_r", "REAL"), ("rl_decisions", "p_none", "REAL"))),
    # additive (rl-v1 R201, trading-safety Low on the gap cache; goldbot/research/rl_gap.py `fingerprint_sql`): the
    # engine fingerprints an RL arm's closed fills (count, latest exit, body size) before every RL decision to keep its
    # cached gap exact; this index makes that a range read instead of a scan of the ledger. A release without it never
    # needs it (an index only)
    Migration(version=52, name="exploration_trades_arm_closed", additive=True, statements=(
        "CREATE INDEX IF NOT EXISTS exploration_trades_arm_closed ON exploration_trades(arm_id, closed, exit_ns)",
    )),
    # additive (autonomous cycle 2026-12-05; goldbot/research/twin_report.py): the nightly arm-vs-random-twin table per
    # (broker, demo learning cohort arm), REPORT ONLY (K 0, every body evidence false): the cohort arms are spec-retired,
    # so the lifecycle never reads them. One row per day, broker and arm; a re-run of the day replaces the day. Nothing
    # that trades or decides reads it, and a release without it never opens the table
    Migration(version=53, name="twin_report", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS twin_report (
               day TEXT NOT NULL,
               broker TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               recorded_ns INTEGER NOT NULL,
               {_BODY},
               PRIMARY KEY (day, broker, arm_id)
           ) STRICT""",
    )),
    # additive (ADR 0120, quant condition (a) 2026-12-07; goldbot/research/feature_snapshots.py READ_RULE): which minute
    # read rule built a snapshot row, so a fit filters on a fact rather than a deploy date. NULL on every row written
    # before the engine read rule (the old rule, write-once); "engine_read-1" from it on. The append-only triggers stay;
    # a release without the column never names it in its INSERT, so a rollback still writes (NULL)
    Migration(version=54, name="exploration_feature_snapshots_read_rule", additive=True, statements=(),
              add_columns=(("exploration_feature_snapshots", "read_rule", "TEXT"),)),
    # additive (learning lane 1, 2026-12-11; geo-v1 auxiliary targets): the maximum favourable and adverse excursion
    # of each replay-labelled candidate (taken or skipped), in R of its stop distance and in price, along its r2
    # label's own path (research/exploration_data.py `label_excursions`, labels/excursion.py's convention), with the
    # path version and when it was written. Nullable ADD COLUMN only, written once (UPDATE ... WHERE label_mfe_r IS
    # NULL), like the label columns beside them: safe on the live WAL file, and a release without them never names them
    # in an INSERT, so a rollback still writes candidates (NULL). `exploration_replay` stays append-only and untouched
    Migration(version=55, name="exploration_obs_excursion", additive=True, statements=(),
              add_columns=(("exploration_obs", "label_mfe_r", "REAL"), ("exploration_obs", "label_mae_r", "REAL"),
                           ("exploration_obs", "label_mfe_price", "REAL"),
                           ("exploration_obs", "label_mae_price", "REAL"),
                           ("exploration_obs", "label_excursion_version", "TEXT"),
                           ("exploration_obs", "label_excursion_ns", "INTEGER"))),
    # additive (geo-v1 architecture 2026-12-11 section 2, slice S2; goldbot/research/geo_store.py, geo_loop.py). Self-
    # contained: it names no table or column of any other migration. `geo_models`: one row per geo-v1 artifact; `body`
    # is JSON holding LightGBM model strings, never a pickle (ADR 0010), and model_sha = sha256(body), which load
    # re-checks; one artifact per slot (kind, parent, data cutoff), so a re-run of a night's job writes no second one.
    # `geo_serving`: the serving pointer as a log (promote, revert, freeze, close); a revert re-points to the served
    # model's parent_sha. `geo_decisions`: the engine's write-once decision per candidate (engine/geo_serve.py, S3), so a
    # restart replays it. `geo_suspended`: the kill rule's latch (card: e-process > 20 or -0.05 R after 500). All
    # append-only; a release without them never opens them
    Migration(version=56, name="geo_v1_store", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS geo_models (
               model_sha TEXT NOT NULL PRIMARY KEY,
               parent_sha TEXT,
               kind TEXT NOT NULL CHECK (kind IN ('refit', 'finetune')),
               spec_version TEXT NOT NULL,
               feature_version TEXT NOT NULL,
               columns_json TEXT NOT NULL CHECK (json_valid(columns_json)),
               data_cutoff_ns INTEGER NOT NULL,
               rows_sha TEXT NOT NULL,
               seed INTEGER NOT NULL,
               code_sha TEXT NOT NULL,
               body TEXT NOT NULL CHECK (json_valid(body)),
               report_json TEXT NOT NULL CHECK (json_valid(report_json)),
               written_ns INTEGER NOT NULL
           ) STRICT""",
        "CREATE UNIQUE INDEX IF NOT EXISTS geo_models_slot ON geo_models(kind, COALESCE(parent_sha, ''), data_cutoff_ns)",
        """CREATE TABLE IF NOT EXISTS geo_serving (
               seq INTEGER PRIMARY KEY AUTOINCREMENT,
               model_sha TEXT,
               action TEXT NOT NULL CHECK (action IN ('promote', 'revert', 'freeze', 'close')),
               reason TEXT NOT NULL,
               written_ns INTEGER NOT NULL
           ) STRICT""",
        """CREATE TABLE IF NOT EXISTS geo_decisions (
               candidate_id TEXT NOT NULL PRIMARY KEY,
               account_id TEXT NOT NULL,
               arm_id TEXT NOT NULL,
               model_sha TEXT,
               role TEXT NOT NULL CHECK (role IN ('model', 'control', 'random', 'pass_through', 'shadow', 'off')),
               template INTEGER CHECK (template IS NULL OR template BETWEEN 0 AND 7),
               size_scale REAL CHECK (size_scale IS NULL OR (size_scale >= 0.25 AND size_scale <= 1)),
               propensity REAL CHECK (propensity IS NULL OR (propensity >= 0 AND propensity <= 1)),
               written_ns INTEGER NOT NULL,
               body TEXT NOT NULL CHECK (json_valid(body))
           ) STRICT""",
        """CREATE TABLE IF NOT EXISTS geo_suspended (
               model_sha TEXT NOT NULL,
               rule TEXT NOT NULL,
               detail TEXT NOT NULL,
               written_ns INTEGER NOT NULL,
               PRIMARY KEY (model_sha, rule)
           ) STRICT""",
        *(f"""CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t}
              BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END"""
          for t in ("geo_models", "geo_serving", "geo_decisions", "geo_suspended") for op in ("UPDATE", "DELETE")),
    )),
    # additive (learning lane 1 re-snapshot, quant ruling 2026-12-11; goldbot/research/resnapshot.py): a candidate
    # decided on/after 2026-11-15 whose feature snapshot was written under an older minute read rule (read_rule NULL or
    # engine_read-1) and fails the nominal audit gets ONE new row here under the current rule (read_rule, computed_at).
    # Append-only and write-once (PRIMARY KEY, no UPDATE, no DELETE); `exploration_feature_snapshots` is never touched.
    # Readers prefer this row by a fixed rule (feature_snapshots.CURRENT_SNAPSHOTS). A release without it never reads it
    Migration(version=57, name="exploration_feature_resnapshots", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS exploration_feature_resnapshots (
               candidate_id TEXT PRIMARY KEY REFERENCES exploration_feature_snapshots(candidate_id),
               status TEXT NOT NULL CHECK (status IN ('ok', 'insufficient_bars', 'error')),
               vector_sha256 TEXT REFERENCES exploration_feature_vectors(sha256),
               decision_ns INTEGER NOT NULL,
               available_utc_max_ns INTEGER,
               bars_as_of_ns INTEGER NOT NULL,
               pit TEXT CHECK (pit IS NULL OR pit IN ('written', 'nominal')),
               nominal_minutes INTEGER,
               detail TEXT,
               read_rule TEXT NOT NULL,
               replaced_read_rule TEXT,
               computed_at_ns INTEGER NOT NULL,
               CHECK ((status = 'ok') = (vector_sha256 IS NOT NULL)),
               CHECK ((status = 'ok') = (pit IS NOT NULL)),
               CHECK (available_utc_max_ns IS NULL OR available_utc_max_ns <= decision_ns),
               CHECK (replaced_read_rule IS NULL OR replaced_read_rule != read_rule),
               CHECK (computed_at_ns > decision_ns)
           ) STRICT""",
        *(f"""CREATE TRIGGER IF NOT EXISTS exploration_feature_resnapshots_no_{op.lower()} BEFORE {op}
              ON exploration_feature_resnapshots
              BEGIN SELECT RAISE(ABORT, 'exploration_feature_resnapshots is append-only'); END"""
          for op in ("UPDATE", "DELETE")),
    )),
    # additive (geo-v1 slice S4, 2026-12-11; goldbot/research/geo_demo.py `label_day`): every r2-labelled demo
    # candidate's net R under each of geo-v1's eight exit templates (G0 the arm's own bracket), replayed once on its
    # account's own 1m minutes from the r2 entry with the W2 bps costs the history labels carry (one cost rule inside a
    # row, so templates compare on one scale). NULL where a template cannot be built (no decision-time ATR). A label is
    # outcome information about a closed path: never a feature. Append-only and write-once (PRIMARY KEY, no UPDATE, no
    # DELETE); a new replay rule is a new label_version, written beside the old rows (the key is (candidate_id,
    # label_version), SRE re-verify S7 N1: keyed on candidate_id alone, a version bump left every candidate with an
    # old row unlabellable for good); every reader filters on the version. A release without it never reads it
    Migration(version=58, name="geo_template_labels", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS geo_template_labels (
               candidate_id TEXT NOT NULL,
               account_id TEXT NOT NULL,
               label_version TEXT NOT NULL,
               net_g0 REAL NOT NULL,
               net_g1 REAL, net_g2 REAL, net_g3 REAL, net_g4 REAL, net_g5 REAL, net_g6 REAL, net_g7 REAL,
               written_ns INTEGER NOT NULL,
               PRIMARY KEY (candidate_id, label_version)
           ) STRICT""",
        *(f"""CREATE TRIGGER IF NOT EXISTS geo_template_labels_no_{op.lower()} BEFORE {op} ON geo_template_labels
              BEGIN SELECT RAISE(ABORT, 'geo_template_labels is append-only'); END"""
          for op in ("UPDATE", "DELETE")),
    )),
    # additive (geo-v1 shadow bootstrap, quant ruling 2026-12-11; goldbot/research/geo_store.py `shadow`): the SHADOW
    # pointer's log, apart from `geo_serving` (whose CHECK names promote, revert, freeze and close only; widening it
    # would rebuild the table and break a rollback). `shadow` points a model that scores every GEO candidate and sends
    # nothing; `shadow_failed` closes it at its one fixed look; `k_id` is the K row the attempt counts under (at most
    # two per K). A release without it never reads it, so a rolled-back engine serves nothing from a shadow row.
    # Append-only
    Migration(version=59, name="geo_shadow", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS geo_shadow (
               seq INTEGER PRIMARY KEY AUTOINCREMENT,
               model_sha TEXT NOT NULL,
               action TEXT NOT NULL CHECK (action IN ('shadow', 'shadow_failed')),
               k_id TEXT NOT NULL,
               reason TEXT NOT NULL,
               written_ns INTEGER NOT NULL
           ) STRICT""",
        "CREATE UNIQUE INDEX IF NOT EXISTS geo_shadow_once ON geo_shadow(model_sha, action)",
        *(f"""CREATE TRIGGER IF NOT EXISTS geo_shadow_no_{op.lower()} BEFORE {op} ON geo_shadow
              BEGIN SELECT RAISE(ABORT, 'geo_shadow is append-only'); END"""
          for op in ("UPDATE", "DELETE")),
    )),
    # additive (geo-v1 rate tripwire, quant S6 ruling Q1; goldbot/research/geo_store.py `hold`): over the first 20
    # session days of GEO decisions a mean above 22 candidates a day holds GEO to G0 (no sends) until the kill sim is
    # rerun at the measured rate and every cell passes; `release` records that rerun (its log sha in `detail`).
    # A release without this table never reads it, and it never sends on a GEO row before K anyway. Append-only.
    # Quant S7 ruling: the tripwire is retired as a hold and nothing writes this table; serving still reads it
    # (`geo_store.held`, fail closed), so it stays
    Migration(version=60, name="geo_holds", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS geo_holds (
               seq INTEGER PRIMARY KEY AUTOINCREMENT,
               action TEXT NOT NULL CHECK (action IN ('hold', 'release')),
               rule TEXT NOT NULL,
               detail TEXT NOT NULL,
               written_ns INTEGER NOT NULL
           ) STRICT""",
        *(f"""CREATE TRIGGER IF NOT EXISTS geo_holds_no_{op.lower()} BEFORE {op} ON geo_holds
              BEGIN SELECT RAISE(ABORT, 'geo_holds is append-only'); END"""
          for op in ("UPDATE", "DELETE")),
    )),
    # additive (box-learn-v1, quant F1 2026-12-17; goldbot/engine/level_touch.py, research/exploration_data.py): a
    # level-touch candidate is decided at its break's close and entered at its touch, so its replay needs its own start.
    # `exploration_obs.entry_ref_ns`: the close of the 1m bar that touched the level (a break never retested: the end of
    # its entry TTL); `target_price`: the next box's edge as a price (NULL: hold only). `label_rule` (both tables): the
    # rule a level-touch label was written under. `exploration_replay.no_entry`: why a row is 0 R with no trade
    # (no_retest, target_passed); its `barrier` then reads 'time', because that column's CHECK cannot be widened without a
    # rebuild. All nullable ADD COLUMN: every older row and every other arm's row stays NULL and replays from its decision
    # as before, and a release without them never names them in an INSERT, so a rollback still writes candidates
    Migration(version=61, name="exploration_level_anchor", additive=True, statements=(),
              add_columns=(("exploration_obs", "entry_ref_ns", "INTEGER"), ("exploration_obs", "target_price", "REAL"),
                           ("exploration_obs", "label_rule", "TEXT"), ("exploration_replay", "no_entry", "TEXT"),
                           ("exploration_replay", "label_rule", "TEXT"))),
)

CORE: tuple[Migration, ...] = (
    _IMPORTS,
    # additive (BACKLOG 54, ADR 0018): one row per account, the high-water mark's rise confirmation (the candidate
    # rise and the mark's deal-history anchor; goldbot/risk/hwm.py). A release without it never reads the table, so a
    # rollback opens the file and raises the mark on one read again (the old rule). Steps 5-7 (halts, approvals,
    # orders) append after it
    Migration(version=2, name="hwm_confirmation", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS hwm_confirmation (
               account_id TEXT PRIMARY KEY,
               ts_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
    )),
    # additive (ADR 0032): the demo limits' revert (one row per account: set at the 8% size-down stage, cleared only by
    # the owner's re-arm) and the append-only log of every change of an account's current limits
    # (goldbot/risk/limits_profile.py). A release without them never reads them; its loader also never reads
    # accounts.yaml's risk_overrides, so a rollback trades the default limits (the strict side)
    Migration(version=3, name="limits_profile", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS limits_state (
               account_id TEXT PRIMARY KEY,
               ts_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
        f"""CREATE TABLE IF NOT EXISTS limits_changes (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               account_id TEXT NOT NULL,
               ts_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
    )),
    # additive (ADR 0031): the adaptive risk limits (goldbot/risk/adaptive.py), applied after ADR 0032's limits_profile.
    # adaptive_state: one row per account, its current limits and the counters the frozen rules need. adaptive_changes:
    # every change of a limit (field, old, new, reason codes, the ids of the trades it used), append-only like aux.db's
    # audit. A release without them never reads them and uses the configured caps
    Migration(version=4, name="adaptive_limits", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS adaptive_state (
               account_id TEXT PRIMARY KEY,
               day TEXT NOT NULL,
               {_BODY}
           ) STRICT""",
        """CREATE TABLE IF NOT EXISTS adaptive_changes (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               account_id TEXT NOT NULL,
               day TEXT NOT NULL,
               field TEXT NOT NULL,
               old REAL,
               new REAL,
               reasons TEXT NOT NULL CHECK (json_valid(reasons)),
               evidence_ids TEXT NOT NULL CHECK (json_valid(evidence_ids)),
               ts_ns INTEGER NOT NULL
           ) STRICT""",
        "CREATE INDEX IF NOT EXISTS adaptive_changes_account ON adaptive_changes(account_id, ts_ns)",
        """CREATE TRIGGER IF NOT EXISTS adaptive_changes_no_update BEFORE UPDATE ON adaptive_changes
           BEGIN SELECT RAISE(ABORT, 'adaptive_changes is append-only'); END""",
        """CREATE TRIGGER IF NOT EXISTS adaptive_changes_no_delete BEFORE DELETE ON adaptive_changes
           BEGIN SELECT RAISE(ABORT, 'adaptive_changes is append-only'); END""",
    )),
    # additive (ADR 0055): the live pilot's record, one row per account (realised loss and filled entries from the
    # broker's deals, the sticky stop; goldbot/engine/pilot.py). A release without it never reads the table and has
    # no pilot rails at all: icm-live stays disabled until the release that has them is deployed
    Migration(version=5, name="pilot_state", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS pilot_state (
               account_id TEXT PRIMARY KEY,
               ts_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
    )),
    # additive (build 3, trading-safety and code review 2026-11-18, R1/R6; goldbot/engine/arm_registry.py): per account,
    # the highest aux.db arm_registry tip the engine verified (seq, digest) and the hot-loaded arms it ran (style, cap,
    # frozen row). Kept OUTSIDE aux.db so a removed tail, an emptied table or an older aux.db copy reads as a chain
    # break, and a restart can keep its own arms (entries held) before the first verified load. Only ever advances
    Migration(version=6, name="arm_registry_seen", additive=True, statements=(
        f"""CREATE TABLE IF NOT EXISTS arm_registry_seen (
               account_id TEXT PRIMARY KEY,
               tip_seq INTEGER NOT NULL,
               tip_digest TEXT NOT NULL,
               updated_ns INTEGER NOT NULL,
               {_BODY}
           ) STRICT""",
    )),
)

# tv.db: the TradingView webhook's durable alert inbox and the direct pull's log, one file shared by both (both writers
# retired 2026-11-02 with the TradingView chart path; the file stays on the server and `goldbot.db migrate` still
# upgrades it). Steps 1 and 2 are the schemas those modules created ad hoc before
# this file knew tv.db, verbatim and IF NOT EXISTS: a file the ad-hoc code built (either half, or both) upgrades in
# place with every row kept, and that code still opens a migrated file (a rollback). A step that is not additive would
# make an older release refuse the file and the webhook fail closed: keep every tv step additive.
TV: tuple[Migration, ...] = (
    Migration(version=1, name="tv_inbox", statements=(
        """CREATE TABLE IF NOT EXISTS tv_alerts (
    id INTEGER PRIMARY KEY,
    indicator TEXT NOT NULL, version TEXT NOT NULL, symbol TEXT NOT NULL, tf TEXT NOT NULL,
    bar_time TEXT NOT NULL, fired_at TEXT NOT NULL, received_utc TEXT NOT NULL, available_utc TEXT NOT NULL,
    signal TEXT NOT NULL, strength REAL NOT NULL, price REAL, plots TEXT NOT NULL, payload TEXT NOT NULL,
    intrabar INTEGER NOT NULL, signal_hash TEXT NOT NULL,
    UNIQUE (indicator, version, symbol, tf, bar_time)
) STRICT""",
        "CREATE TABLE IF NOT EXISTS tv_sync (id INTEGER PRIMARY KEY CHECK (id = 1), last_id INTEGER NOT NULL) STRICT",
    )),
    Migration(version=2, name="tv_pull_log", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS tv_pull_runs (
    id INTEGER PRIMARY KEY, started_utc TEXT NOT NULL, finished_utc TEXT NOT NULL, ok INTEGER NOT NULL,
    auth_expired INTEGER NOT NULL, requests INTEGER NOT NULL, reason TEXT NOT NULL, report TEXT NOT NULL
) STRICT""",
        "CREATE TABLE IF NOT EXISTS tv_pull_state (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_utc TEXT NOT NULL)"
        " STRICT",
        """CREATE TABLE IF NOT EXISTS tv_study_meta (
    meta_hash8 TEXT PRIMARY KEY, study_id TEXT NOT NULL, name TEXT NOT NULL, version TEXT NOT NULL,
    meta TEXT NOT NULL, first_seen_utc TEXT NOT NULL, last_seen_utc TEXT NOT NULL
) STRICT""",
    )),
    # the graphics (boxes, lines, labels) a study held at each closed bar, as the follow pass saw them: append-only,
    # first receipt wins; TradingView serves only the final set in history, so this is the only record of the sets
    # the study had AT each bar (the retired direct pull's `PullLog.save_graphics`)
    Migration(version=3, name="tv_graphics", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS tv_graphics (
    meta_hash8 TEXT NOT NULL, symbol TEXT NOT NULL, tf TEXT NOT NULL, bar_time TEXT NOT NULL,
    received_utc TEXT NOT NULL, objects TEXT NOT NULL, n_objects INTEGER NOT NULL, truncated INTEGER NOT NULL,
    obj_hash TEXT NOT NULL,
    PRIMARY KEY (meta_hash8, symbol, tf, bar_time)
) STRICT""",
    )),
)

# tv_auth.db: the TradingView sign-in state (the retired direct pull's), its own file so a corrupt one can be moved
# aside without touching the alert inbox. Step 1 is the ad-hoc schema, verbatim (same rules as TV). An earlier release
# (5a819f4) kept this table in tv.db; that copy is left where it is and never read.
TV_AUTH: tuple[Migration, ...] = (
    Migration(version=1, name="tv_auth", statements=(
        """CREATE TABLE IF NOT EXISTS tv_auth (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    status TEXT NOT NULL,
    last_ok_utc TEXT,
    notified INTEGER NOT NULL DEFAULT 0
) STRICT""",
    )),
)

# tv_ideas.db: the published chart ideas of the TradingView authors the owner follows (goldbot/data/tv_ideas.py). Its own
# file: third-party text never shares a file with the alert inbox, and the Mac research copy is this file alone.
# Point in time: every row carries first_seen_utc (our clock) and available_utc (live: first_seen; back catalogue:
# TradingView's server time + backfill_latency_s, flagged backfilled). First release is immutable: a later content is
# a new tv_idea_versions row, an author's update a new tv_idea_updates row; nothing is overwritten.
TV_IDEAS: tuple[Migration, ...] = (
    Migration(version=1, name="tv_ideas", statements=(
        """CREATE TABLE IF NOT EXISTS tv_ideas (
    idea_id INTEGER PRIMARY KEY, uuid TEXT NOT NULL, author TEXT NOT NULL,
    symbol TEXT NOT NULL, exchange TEXT NOT NULL, interval TEXT NOT NULL, tf TEXT,
    direction TEXT NOT NULL CHECK (direction IN ('long', 'short', 'neutral', 'unknown')),
    title TEXT NOT NULL, description TEXT NOT NULL, description_complete INTEGER NOT NULL,
    is_education INTEGER NOT NULL, is_video INTEGER NOT NULL,
    published_utc TEXT NOT NULL, updated_utc TEXT, chart_url TEXT NOT NULL, snapshot_url TEXT,
    levels TEXT NOT NULL CHECK (json_valid(levels)),
    has_entry INTEGER NOT NULL, has_stop INTEGER NOT NULL, has_target INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    first_seen_utc TEXT NOT NULL, available_utc TEXT NOT NULL, backfilled INTEGER NOT NULL,
    edited INTEGER NOT NULL, last_seen_utc TEXT NOT NULL, source TEXT NOT NULL
) STRICT""",
        "CREATE INDEX IF NOT EXISTS tv_ideas_author_avail ON tv_ideas (author, available_utc)",
        """CREATE TABLE IF NOT EXISTS tv_idea_versions (
    idea_id INTEGER NOT NULL, content_hash TEXT NOT NULL, seen_utc TEXT NOT NULL,
    title TEXT NOT NULL, description TEXT NOT NULL, direction TEXT NOT NULL, interval TEXT NOT NULL,
    levels TEXT NOT NULL CHECK (json_valid(levels)),
    PRIMARY KEY (idea_id, content_hash)
) STRICT""",
        """CREATE TABLE IF NOT EXISTS tv_idea_updates (
    update_id INTEGER PRIMARY KEY, idea_id INTEGER NOT NULL, type TEXT NOT NULL, value TEXT, label TEXT,
    description TEXT NOT NULL, levels TEXT NOT NULL CHECK (json_valid(levels)),
    created_utc TEXT NOT NULL, first_seen_utc TEXT NOT NULL, available_utc TEXT NOT NULL, backfilled INTEGER NOT NULL
) STRICT""",
        "CREATE INDEX IF NOT EXISTS tv_idea_updates_idea ON tv_idea_updates (idea_id, created_utc)",
        # the back catalogue's listing items (truncated text), read before each idea's detail: the backfill resumes here
        """CREATE TABLE IF NOT EXISTS tv_idea_listing (
    idea_id INTEGER PRIMARY KEY, uuid TEXT NOT NULL, author TEXT NOT NULL, updated_ts REAL,
    item TEXT NOT NULL CHECK (json_valid(item)), seen_utc TEXT NOT NULL
) STRICT""",
        """CREATE TABLE IF NOT EXISTS tv_ideas_runs (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, started_utc TEXT NOT NULL, finished_utc TEXT NOT NULL,
    ok INTEGER NOT NULL, requests INTEGER NOT NULL, new_ideas INTEGER NOT NULL, new_updates INTEGER NOT NULL,
    new_versions INTEGER NOT NULL, reason TEXT NOT NULL
) STRICT""",
        "CREATE TABLE IF NOT EXISTS tv_ideas_state (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_utc TEXT NOT NULL)"
        " STRICT",
    )),
)

# program.db: the program ledger (goldbot/ledger). Every table has the same common columns and is append-only: a row
# is never updated or deleted; the only permitted UPDATE sets `superseded_by_id` once, from NULL, when a newer version
# of the same key is appended. `owner_notes` can only hold private rows (docs/ledger exports public rows only).
_LEDGER_COMMON = ("id", "key", "version", "body", "sha256", "created_ns", "source", "supersedes_id",
                  "superseded_by_id", "privacy")
# table -> (extra column declarations, CHECK/extra table constraints)
_LEDGER_TABLES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "knowledge_entries": (("topic TEXT NOT NULL", "evidence_grade TEXT NOT NULL"), ()),
    "owner_notes": ((), ("CHECK (privacy = 'private')",)),
    "decisions": (("kind TEXT NOT NULL CHECK (kind IN ('adr', 'owner_directive'))", "ref TEXT NOT NULL",
                   "title TEXT NOT NULL", "verbatim_quote TEXT NOT NULL", "dated TEXT NOT NULL"), ()),
    # the trial registry's mirror: key = run_id, sha256 = the registry line's sha256 (re-importing a line is a no-op)
    "research_runs": (("run_id TEXT NOT NULL",), ()),
    "research_verdicts": (("run_id TEXT NOT NULL",), ()),
    "work_log": (("lane TEXT NOT NULL", "branch TEXT NOT NULL", "commit_sha TEXT NOT NULL",
                  "hand_back TEXT NOT NULL", "deploy TEXT NOT NULL"), ()),
    "resume_snapshots": ((), ()),
    # blob only when the file is at most 256 KB; always the sha256 of the content and its size
    "artifacts": (("path TEXT NOT NULL", "size INTEGER NOT NULL", "blob BLOB"), ()),
}


def _ledger_statements() -> tuple[str, ...]:
    out: list[str] = []
    for table, (extra, checks) in _LEDGER_TABLES.items():
        cols = [*_LEDGER_COMMON, *(d.split()[0] for d in extra)]
        lines = ["id INTEGER PRIMARY KEY AUTOINCREMENT", "key TEXT NOT NULL",
                 "version INTEGER NOT NULL CHECK (version >= 1)", "body TEXT NOT NULL", "sha256 TEXT NOT NULL",
                 "created_ns INTEGER NOT NULL", "source TEXT NOT NULL",
                 f"supersedes_id INTEGER REFERENCES {table}(id)", f"superseded_by_id INTEGER REFERENCES {table}(id)",
                 "privacy TEXT NOT NULL CHECK (privacy IN ('public', 'private'))", *extra, "UNIQUE (key, version)",
                 *checks]
        out.append(f"CREATE TABLE {table} ({', '.join(lines)}) STRICT")
        out.append(f"CREATE INDEX {table}_key ON {table}(key)")
        # an UPDATE passes only when it sets superseded_by_id from NULL to a row of the same table and key, and
        # changes no other column
        unchanged = " AND ".join(f"OLD.{c} IS NEW.{c}" for c in cols if c != "superseded_by_id")
        out.append(f"""CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table}
           WHEN NOT (OLD.superseded_by_id IS NULL AND NEW.superseded_by_id IS NOT NULL AND {unchanged}
                     AND EXISTS (SELECT 1 FROM {table} WHERE id = NEW.superseded_by_id AND key = OLD.key))
           BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END""")
        # INSERT OR REPLACE would delete the conflicting row without firing the delete trigger: refuse any insert
        # that collides on id or (key, version), whatever the conflict clause
        out.append(f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
           WHEN EXISTS (SELECT 1 FROM {table} WHERE id = NEW.id OR (key = NEW.key AND version = NEW.version))
           BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END""")
        out.append(f"""CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table}
           BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END""")
    return tuple(out)


def ledger_trigger_names() -> tuple[str, ...]:
    """Every trigger the ledger's append-only rule rests on (checked every time the ledger opens)."""
    return tuple(f"{t}_{k}" for t in _LEDGER_TABLES for k in ("no_update", "no_delete", "no_replace"))


PROGRAM: tuple[Migration, ...] = (
    Migration(version=1, name="program_ledger", statements=_ledger_statements()),
)

# instruments.db (multi-instrument demo, plan 2026-11-02, lane L3: "costs/swap/lot terms per (account, symbol) in
# state/instruments.db (SQLite WAL)"): one row per account and broker symbol, the terminal's lot terms and its swap as
# money in the symbol's profit currency per lot per night (NULL: a swap mode the engine does not convert, so entries on
# that symbol are refused). Written by the engine from symbol_info (goldbot/engine/instruments_db.py); never gold's
# terms, which keep their own files (costs_<account>.json, broker_terms_<account>.json)
INSTRUMENTS: tuple[Migration, ...] = (
    Migration(version=1, name="instrument_terms", statements=(
        """CREATE TABLE IF NOT EXISTS instrument_terms (
    account_id TEXT NOT NULL, symbol TEXT NOT NULL, store_symbol TEXT NOT NULL,
    contract_size REAL NOT NULL CHECK (contract_size > 0), digits INTEGER NOT NULL CHECK (digits >= 0),
    point REAL NOT NULL CHECK (point > 0), volume_min REAL NOT NULL CHECK (volume_min > 0),
    volume_step REAL NOT NULL CHECK (volume_step > 0), volume_max REAL NOT NULL CHECK (volume_max > 0),
    currency_profit TEXT, swap_long_per_lot REAL, swap_short_per_lot REAL,
    swap_triple_weekday INTEGER CHECK (swap_triple_weekday BETWEEN 0 AND 6),
    swap_note TEXT NOT NULL, updated_utc TEXT NOT NULL,
    PRIMARY KEY (account_id, symbol)
) STRICT""",
    )),
    # incident 2026-11-02: each non-gold book's broker session table, cached for 24 h so an engine (re)start makes no
    # session read and the reads after it are staggered (goldbot/engine/session_cache.py). A cache only: losing it
    # costs one read per book. Additive: a release that knows version 1 opens the file and never reads this table
    Migration(version=2, name="instrument_sessions", additive=True, statements=(
        """CREATE TABLE IF NOT EXISTS instrument_sessions (
    account_id TEXT NOT NULL, symbol TEXT NOT NULL, read_utc TEXT NOT NULL,
    body TEXT NOT NULL CHECK (json_valid(body)),
    PRIMARY KEY (account_id, symbol)
) STRICT""",
    )),
)

MIGRATIONS: dict[DbKind, tuple[Migration, ...]] = {"core": CORE, "aux": AUX, "tv": TV, "tv_auth": TV_AUTH,
                                                   "program": PROGRAM, "tv_ideas": TV_IDEAS,
                                                   "instruments": INSTRUMENTS}


def _check_sequence(kind: DbKind, migs: tuple[Migration, ...]) -> None:
    if [m.version for m in migs] != list(range(1, len(migs) + 1)):
        raise AssertionError(f"{kind} migrations must be numbered 1..n without gaps")


for _k, _m in MIGRATIONS.items():
    _check_sequence(_k, _m)


def latest_version(kind: DbKind) -> int:
    return len(MIGRATIONS[kind])


_SCHEMA_VERSION = """CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_ns INTEGER NOT NULL
) STRICT"""


def _ensure_compat_column(conn: sqlite3.Connection) -> None:
    """schema_version.compat_back_to (nullable; NULL means 'only this version'). Added outside the numbered
    migrations so code from before it keeps working on the table (its INSERT names its columns)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(schema_version)")}
    if "compat_back_to" not in cols:
        conn.execute("ALTER TABLE schema_version ADD COLUMN compat_back_to INTEGER")


def compat_back_to(migs: tuple[Migration, ...], version: int) -> int:
    """The oldest schema version whose code can open a file at `version`: additive migrations chain back."""
    v = version
    while v > 1 and migs[v - 1].additive:
        v -= 1
    return v


def file_compat(conn: sqlite3.Connection) -> int:
    """compat_back_to recorded with the file's newest migration (its version when not recorded)."""
    have = current_version(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(schema_version)")} if have else set()
    if "compat_back_to" not in cols:
        return have
    r = conn.execute("SELECT compat_back_to FROM schema_version WHERE version = ?", (have,)).fetchone()
    return int(r[0]) if r and r[0] is not None else have


def current_version(conn: sqlite3.Connection) -> int:
    has = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'").fetchone()
    if not has:
        return 0
    v = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    return int(v or 0)


def check_version(conn: sqlite3.Connection, kind: DbKind) -> None:
    """For services that do not migrate: refuse any version other than this code's (fails closed)."""
    have, want = current_version(conn), latest_version(kind)
    if have > want and file_compat(conn) <= want:
        return                                      # newer, but only by additive migrations (a rollback)
    if have != want:
        raise SchemaVersionError(f"{kind}.db schema version {have}, this code needs {want}; run the migration")


def migrate(conn: sqlite3.Connection, kind: DbKind, *, migrations: tuple[Migration, ...] | None = None) -> list[int]:
    """Apply pending migrations, one transaction each. Returns the versions applied by this call."""
    migs = MIGRATIONS[kind] if migrations is None else migrations
    _check_sequence(kind, migs)
    applied: list[int] = []
    while True:
        with write(conn):
            conn.execute(_SCHEMA_VERSION)
            _ensure_compat_column(conn)
            have = current_version(conn)
            if have > len(migs) and file_compat(conn) <= len(migs):
                return applied                      # newer by additive migrations only: this code can use it
            if have > len(migs):
                raise SchemaVersionError(f"{kind}.db schema version {have} is newer than this code ({len(migs)})")
            if have == len(migs):
                return applied
            m = migs[have]
            for stmt in m.statements:
                conn.execute(stmt)
            for table, column, decl in m.add_columns:
                if column not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            conn.execute("INSERT INTO schema_version (version, name, applied_ns, compat_back_to) "
                         "VALUES (?, ?, ?, ?)", (m.version, m.name, now_ns(), compat_back_to(migs, m.version)))
            conn.execute(f"PRAGMA user_version={int(m.version)}")
            applied.append(m.version)


__all__ = ["Migration", "MIGRATIONS", "compat_back_to", "file_compat", "latest_version", "current_version", "check_version", "migrate"]
