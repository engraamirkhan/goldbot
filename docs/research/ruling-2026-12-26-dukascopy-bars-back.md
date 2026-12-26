# Quant ruling 2026-12-26: Dukascopy bars are back (DUKASCOPY-S3-SOURCE) and the cost refresh (COST-OF-RECORD-STALE)

Status: **signed by the quant-reviewer, 2026-12-26.** Read-only, main 6de725ad and the brain. Amends Ruling A of
`ruling-2026-12-18-bars-and-twin-parity.md`. Books no K; changes no pin, gate, arm or limit. No holdout row and no
trade outcome was read; the cost checks compare fill cost with its charge.

**Facts (brain).** The free feed recovered on 2026-12-19, not 12-26. Manifest: 12-19 04:44 UTC, bars to 12-18 21:56;
12-26 05:16 UTC, bars to 12-24 18:43. December holds 24,527 minutes: 1,377 on every full day, 1,317 on Fridays, 1,124 on
12-24 (early close). No duplicates, 0 gap days, 0 quarantined. Inbox and research copy have one sha256; the store
holds the same minutes. The 12-26 12:11 hand pull was stopped by a deploy at 12:43 and changed nothing.
"Bars end 2026-12-01" was therefore false from 12-19 (`limits_job.py`, `limits_replay.py`, ADR 0031, ADR 0084,
`RUNBOOK.md`): correct the text.

**1. DUKASCOPY-S3-SOURCE: close.** Its title asks that every kept consumer is removed, re-pointed or shown not to need
the bars. It never asked for the bars, so their return neither blocks nor causes the close. Pass items:
(1) no v3 table judged: `refresh_bars_path` is null (`settings.yaml:206`), `cost_refresh.py:198` returns not applicable;
a read-only run of the deployed code confirms it. The stored health line still shows the pre-deploy v3 result until
the 12-29 00:05 run. (2) `limits_job` reads no bar and holds the floors (`limits_job.py:410-415`). (3) `bars:dukascopy`
is OK, the probe of 12-26 12:11 reads served, no line warns on bar age. (4) No broker-bar cost version exists.
"After W3" stood for these code changes, which are deployed; W3 only removes further readers.
No consumer is restored. The cost ratio serves a parked controller, and a weekly feed that failed on 12-09 and 12-12
must not drive a nightly limit. Un-parking ADR 0031 may use these bars again, under its own conditions.

**2. Readers of post-2026-12-01 bars left on main.** None needs them now.

| Reader | State | Does a flaky feed matter? |
|---|---|---|
| engine warm start and heal, `engine/history.py:629,1045`; level context, `exploration_context.py:131`, `replica_context.py:67` | no engine runs | On a rebuild: release minutes serve only before the broker cut-over; a hole refuses entries (fail closed) |
| buy-and-hold gate, `gates_phase.py:691` | no paper window | Yes, later: no bars gives not met (fail closed); a partial window is not detected |
| `har_days`, `har_abstention.py:132,354` | scheduled, status off | Only if switched on |
| `long_history_refresh`, `ops/long_history.py:80` | scheduled, no file | Only for a live 1d/1w arm |
| reference minutes, `account_bars.py:271` (rank 3); chart fallback, `trade_chart.py:93` | on demand | Parity: see 3b. Chart: no |
| `limits_replay.py:70`, `perf_report.py:663`, D-1 monthly grade | by hand | Re-run once bars are complete |
| v3 cost build and refresh, `cost_of_record.py:866` | nightly half off | Yes: needs whole days; see 4 |

**3. Recovered December bars: admissible as they are, for market-price use, to 2026-12-24 18:43.**

a. Outcome-blind check, done here. Against ICM's own M1 for 12-01..12-18: 19,214 of 19,214 minutes match, one-minute
return correlation 0.999 at lag 0 and about 0 at lags +/-1 and +/-2, the median gap in line with November. Bid/ask
order and OHLC are clean. From 12-21 08:48 there is no broker minute to compare: single-source, so not for a broker
comparison or a grade. Repeat this check on the final December file before a new card or cost version reads it.

b. Point in time. `visible_at` is the bar's close, and the store keeps no write time for this feed (`release.py:185-201`).
A replay of what the system knew must use the manifest delivery times (12-19 04:44, 12-26 05:16, then the 06:00 load).
Otherwise it sees minutes up to about 17 days early, an optimistic bias.

c. Holdout 2025-10..2026-09 untouched: month counts are unchanged ("kept") and only December was downloaded.

d. December stays open until the pull of 2027-01-02; no whole-month statistic before then.

**4. COST-OF-RECORD-STALE moves now: Ruling A1's "blocked by fills" was wrong.** ICM has 335 closed gold fills over 10
session days from 12-02 to 12-16. ADR 0084 point 6 has fired:

- v1 `cor-2026-12-02.1`, 12-03..12-16 (282 ICM fills, 10 days): stop overshoot is above its charge, pooled and in New
  York (about 2.2 and 2.8 times). Round trips are within charge.
- v3 `cor-2026-11-15.6`: cells due over 12-03..12-16 (2) and 12-07..12-18 (6, including ICM all exits).
- The stored v1 `icm/all` verdict (12-11..12-24) is not admissible: 32 fills on 3 session days, and `v1_check`
  (`cost_refresh.py:170,178`) omits the 5-day floor of ADR 0084:101-103.

Bias: stop cost is understated, so tight-stop lines look too good (about 0.04 R per stopped trade at a 4-dollar stop,
under 0.01 R at BXL widths). No live line charges these tables, and closed lines are not re-read.

Orders: (i) `not applicable` stops the nightly v3 read, not the fired trigger. (ii) Build the next v1 version from
2026-11-27 22:00 to 2026-12-16 22:00, and v3 `.7` on its pre-registered window (ADR 0084:112-118; ICM's 20th fill day
is 2026-12-07). No MT5 host is needed. (iii) Quant signs both before COST-DEFAULT-REPIN, so the repin does not pin a
table known to undercharge; until then no new card charges `.1` or `.6`. (iv) Due moves from 2027-02-05 to 2027-01-15.
(v) Its health check cannot be the pass. With no new fills, `costs:refresh_due` reads OK from the 12-29 run (19 fills,
thin) and "can't check" from 2027-01-01, and any table ending 12-16 is stale again on 2027-01-15. New pass: both
versions published and quant-signed, the repin on main, and the fired trigger named in the row.

**Not checked.** The 12-19 December file no longer exists, so its minutes were not compared value by value with the
12-26 copy (the count to 12-18 is the same, and the broker match covers that span). Whether the G3 read of 2027-01-15
uses any cost table was not traced.
