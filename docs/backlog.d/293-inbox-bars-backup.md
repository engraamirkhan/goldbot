---
number: 293
rank: 111
title: Back up the brain's bar inbox (newest Dukascopy year exists only on the brain)
stage: 'ops (brain backup, restic)'
size: S
status: 'proposed 2026-12-02 · accountable: sre (data-engineer reviews)'
---
- **293. Back up the brain's bar inbox (newest Dukascopy year exists only on the brain).** Value: since the weekly pull moved to the brain (ADR 0118), the newest copy of the current Dukascopy year exists only in `/opt/goldbot/data/_inbox/bars` (and its `_raw/bars` mirror). The inbox is not in restic (ADR 0048 counted the Mac's `raw/` as the master copy, which now stops at 2026-11-07), so a lost brain disk costs every week since then and an hour per month of throttled refetching. Acceptance: either `_inbox/bars` (the yearly files, their `.sha256` sidecars and `MANIFEST.jsonl`) is in the brain's restic backup and the weekly restore drill restores it with matching sha256, or a scheduled sync copies changed files back to a second host with the sha256 checked; health or the drill shows the copy's age; no market data leaves private storage (ADR 0048).
