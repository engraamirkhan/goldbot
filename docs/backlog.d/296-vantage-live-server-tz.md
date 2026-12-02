---
number: 296
rank: 111
title: vantage-live server_tz re-measured with server_clock before its unlock
stage: 'live unlock (config) · quant F-1'
size: S
status: proposed
---
- **296. vantage-live server_tz re-measured with server_clock before its unlock.** Value: config/accounts.yaml gives vantage-live `server_tz: Europe/Athens` while vantage-demo runs on NY+7 (quant F-1 on the R1 time-exit review, 2026-12-02). The session table, the daily break and every time exit's bar count (`downtime.open_bars`) read the server clock, so a wrong zone shifts the break by an hour twice a year and the time barrier counts a break bar as open (or an open bar as closed). Acceptance: the zone is re-measured on the vantage-live terminal with `server_clock` and corrected in config/accounts.yaml (a bridge file: deploy window) before vantage-live is unlocked; closing check, a test: `open_bars` across 2024-03-12 20:45..22:30 UTC on that account's table counts no bar in the 21:00 hour.
