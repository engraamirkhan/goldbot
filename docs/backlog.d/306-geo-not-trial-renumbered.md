---
number: 306
rank: 119
title: registry_sync renumbered the NOT_TRIAL GEO serving rows to trial 3473 (display only)
stage: 'research registry (display)'
size: XS
status: 'proposed 2026-12-14 (evaluator, geo-v1 close) · accountable: data-engineer'
---
- **306. registry_sync renumbered the NOT_TRIAL GEO serving rows to trial 3473 (display only).** Value: the five 0-K NOT_TRIAL serving rows of the GEO arms (scripts/research/record_geo_rows.py) show trial 3473 after registry_sync; `is_trial` is status-based, so K and every gate are unaffected, but a reader counting trial numbers sees one K too many. Acceptance: registry_sync leaves a NOT_TRIAL row's trial empty (or the display ignores it), with a test; the existing rows are corrected by a sync, never by hand.
