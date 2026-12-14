---
number: 303
rank: 116
title: 'geo-v1 closed on its history read ABSTAIN: jobs unscheduled, GEO rows retired, Z5P/Z10D replay_only'
stage: 'learning stage (geo-v1 close)'
size: S
status: 'done on branch carrier/geo-v1-close-1214 (2026-12-14) · accountable: research-director'
---
- **303. geo-v1 closed on its history read ABSTAIN: jobs unscheduled, GEO rows retired, Z5P/Z10D replay_only.** Value: the history read 8ef570a0ee5e (K row 3472, 2026-12-12) returned ABSTAIN (keep share 0.0; G0 -0.341 R/event net, n 49,391); prereg-2026-12-11-geo-v1.md section 5 says ABSTAIN -> no serving and the spec closes with K booked. Left scheduled, `geo_refit` would WARN `history_not_passed:history read: verdict ABSTAIN` and FAIL from 12-27. Acceptance: `CLOSED_SPECS["geo-v1"]` names the prereg, the verdict, the read and the K row; no geo job in JOBS or the scheduler settings (`closed_but_scheduled(JOBS) == []`); the five GEO rows retired 2026-12-12 and registered on no account, `geo_policy` off everywhere; Z5P and Z10D replay_only with their config_hash unchanged; every other arm's hash unchanged (load_arms check_hash).
- Code, aux tables, labels and the booked history rows stay for audit; reopening needs a new card.
