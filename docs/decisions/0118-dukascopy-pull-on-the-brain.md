# 0118: Weekly Dukascopy pull runs on the brain until goldbot-ops exists

Status: proposed (data-engineer, 2026-12-02)

## Context
On 2026-12-02 the brain's Dukascopy XAUUSD 1m research bars ended at 2026-11-06 21:56 UTC, 26 days behind. That
blocked cost of record v3, `refresh_due`, history replay and the research screens. The research bars folder
(`research.discovery.bars_path` = `/opt/goldbot/data/_raw/bars`) was older still: it ended 2026-10-18.

Root cause, with evidence:
- ADR 0048 made `scripts/local_bars.sh weekly` on the owner's Mac the only way bars reach the brain. It called a launchd
  job for it "the next step", and that job was never built: `~/Library/LaunchAgents` only ever held the cycle and
  registry-publish jobs. Claude sessions ran the pull by hand. The last 2026 build was 2026-11-07 17:48 UTC
  (`raw/coverage-2026.md`: November had 6,824 bars up to 11-06). The 2026-11-14 push was a targeted 2024/2025 hole
  refill (BACKLOG 247) and left 2026 alone.
- On 2026-11-23 the owner ruled that nothing runs on the laptop. No host took the pull over. `goldbot-ops` was never
  created (ADR 0113, `~/tmp/create_ops_vm.sh` not run), so there is no ssh alias for it.
- `data-dukascopy.yml` is green, but for gold it does nothing while the repo is public (ADR 0048 decision 2).
- `_raw/bars` was where `sync_release_bars` downloaded data-v1. It froze at the last download (2026-10-24, data to
  10-18) once the inbox took over. Discovery and the cost-of-record refresh still read it.
- No health line watched how fresh the research bars were, so the 26 days passed without anyone being told.

A probe from the brain on 2026-12-02 got HTTP 200 from datafeed.dukascopy.com. The Mac got HTTP 429. Under load the
datafeed slows the brain down rather than refusing it: answers took 32 s, one request hung 134 s, and bursts of HTTP 503
came back. November took 32 minutes to fetch the first time and 92 minutes on the repair.

The backfill also turned up a second, older loss. `missing_weekdays` retried only Monday to Friday, so a throttled
Sunday open (the Asian session, 58 to 118 bars) was dropped for good. 2026 has 9 of 48 Sundays missing. 2010-2025 has
0 to 2 a year, which are the holiday closures.

## Decision
1. The weekly pull runs on the brain as `goldbot-dukascopy-pull.service`, started by `goldbot-dukascopy-pull.timer`
   (Saturday 04:20 UTC, Persistent). It runs `scripts/dukascopy_pull.py`, which reuses the existing builder
   (`scripts/dukascopy_year.py`: complete months kept, never shrinking a day, archive only, a 1 s pause before each
   request, a new HTTP 429/503 backoff that honours Retry-After, a 90 s per-request timeout, and retries of a missing
   Sunday). The pull writes into `_inbox/bars` and
   `_raw/bars` with `.part`, a sha256 check and an atomic rename, plus a `.sha256` sidecar and a `MANIFEST.jsonl`
   line. It refuses a file that would shrink either copy. It touches no service and no store table.
2. The Saturday 06:00 `saturday_retrain` stays the only loader. `load_into_store` now runs `check_bars` on the new
   minutes, with the last stored minute in front so a hole at the boundary shows. It moves error rows to
   `bars_quarantine`, writes events plus one `ingest` info row to `dq_events`, and never writes a quarantined minute
   back on a re-load.
3. The health line `bars:dukascopy` WARNs when the newest store bar or the newest `bars_path` bar is more than 8 days
   old. A healthy week peaks at about 7 d 8 h, so one missed week trips it.
4. When `goldbot-ops` exists, the timer moves there and delivers over ssh like `local_bars.sh push`. The script takes
   `--data-root`, so only the delivery step changes.

Options weighed: the Mac (ruled out by the owner on 11-23, and throttled); GitHub Actions (cannot publish market data
from a public repo, ADR 0048); waiting for goldbot-ops (no date, and it is an owner step). The brain is always on,
reaches the datafeed, and the pull costs a few minutes of one core a week.

## Consequences
- Brain load: one pull a week of about 60 archive requests a side for the open month, a 13 MB Parquet rebuild, under
  `CPUQuota=50%`, `MemoryMax=1500M`, `Nice=15` and idle IO. It runs after the discovery window and before the
  retrain. Disk: one extra copy of the current year (about 13 MB) in `_raw/bars`.
- GitHub Actions minutes: none. Nothing is published, and no data or credentials enter the repo.
- The brain's egress IP now makes the requests. If Dukascopy throttles it, the backoff slows the pull, the inbox
  keeps last week's file, and `bars:dukascopy` WARNs after 8 days. The fallback is still the requester-pays bucket
  (an owner spend decision, ADR 0048).
- Two copies of the current year exist on the brain (`_inbox/bars`, `_raw/bars`). Repointing
  `research.discovery.bars_path` to `_inbox/bars` in `settings.local.yaml` would leave one copy. That needs a
  scheduler restart, so it waits for the next deploy (RUNBOOK "Weekly Dukascopy pull").
- The brain's inbox now holds the newest copy of the current year, and the inbox is not in restic (ADR 0048: the Mac's
  `raw/` was the master copy). Until the SRE adds `_inbox/bars` to the backup, a lost brain disk costs the weeks
  since the Mac's last copy. The fix is to refetch: idempotent, about an hour a month under throttling.
- Follow-up repair: the 2026 Sundays lost before this change (04-19, 07-12, 10-11, 10-25; 04-05 is Easter and
  07-05 may be a holiday) need `dukascopy_year.py 2026 --months 2026-04,2026-07,2026-10` once this is deployed.
- Open risk: `load_into_store` appends with `keep="last"`. A day that `merge_never_shrink` replaces with a fuller
  download overwrites the stored values for that day. First-release values for such days survive only in the
  previous inbox file (recorded in the manifest by sha256). Tracked for a follow-up decision. It is not changed here
  because it would also block repairs of imputed days.
- The 2026 build may re-download holdout months (2025-10..2026-09) when the inbox copy is absent or a month is short (dukascopy_year.py: gold has no era cut). This is storage, not a read: the yearly file holds holdout rows by construction, as data-v1 always did, and every research reader cuts or refuses them (read_bar_files, load_research_bars, load_explore_bars, cut_at_holdout). The pull never passes --refetch-all or --retry-flagged.
