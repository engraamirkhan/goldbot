---
number: 294
rank: 112
title: Shadow tracker time barrier counts open bars like the engine (or logs frozen-feed episodes)
stage: 'shadow (research fidelity) · quant F-2'
size: S
status: proposed
---
- **294. Shadow tracker time barrier counts open bars like the engine (or logs frozen-feed episodes).** Value: the shadow tracker's time barrier (goldbot/engine/shadow.py, the bar-close counts near lines 250, 292, 309 and 324) still waits for bar closes, so on a frozen or thin feed a shadow trade holds past its label while the live trade (trading-safety R1, `downtime.time_barrier`) does not; shadow-vs-live comparisons then differ by execution, not by strategy (quant F-2, 2026-12-02). Acceptance: either the shadow time barrier counts open bars with `downtime.open_bars` (same session rule as the engine), with a test that a frozen quote closes a shadow trade at its bar count, or frozen-feed episodes are logged per shadow trade and excluded from shadow-vs-live reads, with a test of the flag.
