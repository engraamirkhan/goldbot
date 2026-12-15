- **Focus W1, health and ops (owner directive 2026-12-15: box-learn-v1 only, no added spend).**
  - Health checks removed: `tv_ideas`, `cost_feed_stale`, `sr_v4_gate`, `sr_v4_gate_rates`, `sr_v4_harm`,
    `self_retrain`, `model_watch`. Learners `self_retrain` and `exploration_weights` are retired with a reason, and
    `model_watch` is no longer a watcher. A self-retrain model of a spec in `learning_contract.CLOSED_SPECS` is no
    longer a drift_watch subject and has no `parity:` line.
  - `entry_silence:<account>` reads OK "no armed strategy (focus 2026-12-15 ...)" when every arm is off by a
    recorded decision. It applies from 2026-12-15 only. An arm that may enter, or one refused for a fault, is judged
    as before. After `FOCUS.review_by` (2027-01-15) the state WARNs.
  - New `arm_load:<account>` (REGISTRY-MISSING-HEALTH, told on WARN): a running row demoted or refused at load for
    a registry or evidence reason, or an unreadable research registry.
  - New `reclaimed:<account>` (P9-RECLAIM-EXPECTED). An operator marker (`python -m goldbot.ops.reclaim mark`)
    plus a bridge that does not answer replaces the account's checks with one line. It is OK when the engine's last
    rows show every position with a broker stop and target, and WARNs (told) otherwise. On real money it FAILs,
    CRITICAL. The engine now publishes `tp` beside `sl` in `open_risk_positions` (reporting only). RUNBOOK 0.3f
    says to rebuild from the wine backup only once a strategy is proven.
  - **PRC note for trading-safety (entry halt on a reclaimed account).** The halt is the existing per-account
    mechanism: that account's engine unit is stopped and disabled (RUNBOOK 0.3f step 2). With no bridge it cannot
    send anyway. The RiskGate, limits, approvals and every other engine are untouched. The supervisor keeps the lost
    account's last exposure in the combined caps (the strict direction), and its stale file does not halt the book
    (`Supervisor.evaluate` halts on unreadable files, not stale ones). Health only reports; nothing in it gates an
    order. A marker on a bridge that answers WARNs and the account is judged as usual, so a marker cannot hide a
    live box. The one engine change, `tp` added to the published rows, is read by health only.
  - **Deploy note (brain only, no bridge-set file touched; owner-approved W1 window).** Run as the operator. No
    root file operation touches /opt/goldbot. systemctl acts on units only, and every file step runs as the service
    user.
    1. `sudo systemctl disable --now goldbot-tv-ideas`
    2. `systemctl is-enabled goldbot-tv-ideas; systemctl is-active goldbot-tv-ideas` (expect `disabled`, `inactive`)
    3. Deploy with `~/bin/goldbot-deploy-all` (plan order: icm-probe first). Never restart a unit by hand inside
       the deploy's 90 s watch. The deploy rolls back automatically when health is worse than its baseline.
    4. `sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.run health' | grep -E 'entry_silence|arm_load|reclaimed|learning:|watch:'`
       (expect focus OK lines and no tv_ideas, sr_v4, self_retrain or model_watch line)
    5. Only if a box is reclaimed: RUNBOOK 0.3f step 2 (`goldbot.ops.reclaim mark` as the service user, then
       `sudo systemctl disable --now goldbot-engine@<account> goldbot-bridge-tunnel@<account>`).
