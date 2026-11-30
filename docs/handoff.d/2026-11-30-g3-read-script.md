- 2026-11-30 G3 read kit (card prereg-2026-11-26-g3-read.md, due 2026-12-06; red-team 11-30 action 1; 0 K; card
  signed by quant and evaluator 2026-11-30): `scripts/research/g3_read.py` on a backup-API copy of aux.db (the
  source opened `mode=ro` only). `--counts` (the 12-13 dry run, the 01-10 eligibility snapshot, pre-flights):
  per-arm counts against the route-A floors (100 arm candidates, 30 paired days) and the sr-v2 floors
  (200/100/10/50), demo rows before 2026-10-01 per broker (must be 0), `--project` linear projections, and the
  freeze fingerprint; prints only integers, flags and allowlisted strings (`assert_counts_only`). `--verdict`:
  refused before 2027-01-15 12:00 UTC and when `state/g3_verdict.json` exists (created exclusively: the read is
  once); after that any failure prints MAINTENANCE (exit 3 iff MAINTENANCE, 4 = adjudicate an active sr-v3 model,
  2 = refused). Route A per the card from the closed set `config/research/g3_route_a.yaml` (empty: K 0); retired
  after the close = in the Holm family at p = 1; insufficient decided from the snapshot before any row is read.
  Route B re-derives the 01-10 sr-v2 run with the job's inputs, the ACTIVE set as it stood BEFORE the run and
  `decide(serve=True)`; a stored ACTIVE row counts only if it reproduces, every recorded or configured broker's
  latest run is ok with K rows written. sr-v3 counts only with a `--sr-v3` record meeting 12-06 / 12-18 / 12-20.
- **G3 freeze step (evaluator, right after the 2027-01-10 run, before 2027-01-10 23:59 UTC):** (1) copy aux.db with
  the SQLite backup API from a `mode=ro` connection (`g3_read.copy_ro`, which leaves the copy in rollback-journal
  mode; `--preflight` refuses a WAL-mode freeze; the brain has no sqlite3 binary) to `/opt/goldbot/g3/aux-20270110.db`,
  and the store the job read (`data_root`: the decisions journals and broker minutes) to `/opt/goldbot/g3/store/`;
  `chmod -R a-w /opt/goldbot/g3`; (2) `sha256sum` the aux.db copy and a sorted `sha256sum` of every store file, and
  record both on #34; (3) from a clean checkout (`--counts --db` refuses an unknown git head or uncommitted change in
  goldbot/, config/, the script, uv.lock or pyproject.toml) run `uv run python scripts/research/g3_read.py --counts
  --db /opt/goldbot/g3/aux-20270110.db --data-root /opt/goldbot/g3/store --json
  docs/research/g3-snapshot-20270110.json` (cutoff defaults to the read's 2027-01-08 21:00), and commit that JSON
  by 23:59 UTC in a commit whose parent is the snapshot's `git_head` and which changes nothing in goldbot/, config/,
  the script, uv.lock or pyproject.toml; never edit it after; (4) last freeze step: `git worktree add <path> <that
  commit>` and run `uv run python scripts/research/g3_read.py --preflight --db /opt/goldbot/g3/aux-20270110.db
  --data-root /opt/goldbot/g3/store --snapshot docs/research/g3-snapshot-20270110.json` there (any time, no outcome,
  exit 0 or 2); fix any refusal before 01-10 ends. The 12-13 dry run does steps 1-4 on a dry-run copy too.
- **G3 read (2027-01-15 12:00 UTC):** in that same worktree, `uv run python scripts/research/g3_read.py --verdict
  --state-dir /opt/goldbot/state --db /opt/goldbot/g3/aux-20270110.db --data-root /opt/goldbot/g3/store
  --snapshot docs/research/g3-snapshot-20270110.json [--sr-v3 FILE]`. Refused (exit 2, nothing burnt) when the
  state dir is missing, the fingerprint (script, self_retrain module, arm specs, named-controls source, aux.db copy)
  differs, the copy is not a rollback-journal file at this schema, or goldbot/, config/, the script, uv.lock or
  pyproject.toml differ from the snapshot's git head; a snapshot edited after the deadline fails route A. It writes
  `{"in_progress": <utc>}` to `state/g3_verdict.json` first (a second run refuses while it is there), then the
  verdict; an empty or invalid file reads MAINTENANCE. **A refusal on 01-15 is resolved the same day, or the
  evaluator posts MAINTENANCE on #34 (G3-D: never postponed); the script sets no time limit.** The store has no hash
  in the fingerprint: its #34 hash is the record.
