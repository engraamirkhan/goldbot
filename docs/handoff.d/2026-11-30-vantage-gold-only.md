- 2026-11-30 vantage-demo kept as the third learner, gold only; learning isolates a failing broker (ADR 0116,
  supersedes ADR 0115 decisions 1 and 3 on draft PR #573). `config/accounts.yaml` vantage-demo `instruments: []`: its
  10 non-gold books (no live arm since 11-14, ~90 % of its bars-phase time, 313 pass-budget overruns in 7.5 days) are
  gone; a position left open in one keeps a wind-down book (entries refused, exits run). `jobs.learning_brokers`
  (enabled accounts with exploration on, minus `research.self_retrain.retired_brokers`, shipped `[]`) feeds the
  weekly self-retrain and the nightly learner; a broker outside it is never read, its models are demoted, and it WARNs
  unless listed. F4: a failed broker read no longer holds every broker; its pre-named arms enter the run's Holm family
  at p = 1 (no K, its models demoted) and the others may activate (prereg-2026-11-24-self-retrain section 3
  amendments, 0 K). Backstop: < 30 vantage rewarded rows by 12-31 or rl-v1 unsigned by 12-18 reopens retirement.
