- Measured 2026-12-28: the brain is under all three of the provider's limits for an idle free host. 7-day 95th percentile: CPU 5.8%,
  network under 0.01%, memory 14.7% (about 17% on the provider's likely formula), limit 20%. Before the engines stopped on
  2026-12-21 only the memory (about 30%) was over it. The provider may reclaim the host from now on; whether and when is unknown.
- New health line `host_idle` (the brain only) says this from the host's own sysstat history. It warns now and will keep warning
  until real work returns. No Telegram alert; the daily digest lists it. RUNBOOK "Idle host" says what to keep ready and how to rebuild.
- Not checked: the provider's own metrics, and a rebuild on a new free host (never rehearsed end to end).
