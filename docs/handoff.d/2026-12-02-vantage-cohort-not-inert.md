- The vantage learning cohort is not inert (diagnosis 2026-12-02, branch fix/vantage-cohort-retired; test only, no
  engine or config change). The `exploration arm <ARM> retired in the spec ...: no new entries` WARNING is written by
  `Exploration.__init__` before `exploration_cohort.start` takes the members out of `retired`; icm-probe logs the same
  lines for its members at every start. On vantage-demo all seven were admitted (`exploration_arm_cohort`, 07:17:48 and
  07:54:23 UTC). No exploration_obs row 07:17-08:00 was right: the seven rules run on vantage's own stored minutes
  (bars_1m_live vantage-demo XAUUSD+) gave no candidate after 07:05, and icm-probe's one (Z3D 07:25) did not fire on
  vantage's bars. New guard: tests/test_vantage_learning_host.py builds both gold books from the shipped
  accounts.yaml and exploration_arms.yaml, starts them on the cohort's `since` day and checks that the seven are recorded
  at one close on both hosts (vantage: RBR15/S1A/S1B taken, the four learning members `learning_icm_only`) and that
  RBR15RL stays refused. Before this, every cohort engine test built its own cohort with made-up arms and dates.
