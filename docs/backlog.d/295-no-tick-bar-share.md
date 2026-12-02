---
number: 295
rank: 113
title: Share of in-session decision bars with no tick, per traded instrument, before the next non-gold read
stage: 'research data · quant F-3'
size: S
status: proposed
---
- **295. Share of in-session decision bars with no tick, per traded instrument, before the next non-gold read.** Value: since R1 the live time exit counts an open bar with no tick, as the label does; a research bar series that drops tickless bars counts a hold by index and so runs longer than live (quant F-3, 2026-12-02). Acceptance: per traded instrument, the share of in-session decision bars with no tick in the research bars is measured (a script plus its output in docs/research/); where it exceeds 1 %, a parity note in the read or labels counted by bar index on the session table, before the next non-gold read.
