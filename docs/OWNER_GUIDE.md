# goldbot owner guide

For Aamir. Each step links to its [RUNBOOK](RUNBOOK.md) section.

## 1. What goldbot does for you (focus of record, 2026-12-15)
Your decisions of 2026-12-15 ([ADR 0125](decisions/0125-focus-box-learn-no-spend.md)) set one aim: **find out
whether your box break+close method pays after costs when the system learns the entry, stop and exit levels from
indicators (MFI and others) on 15m, 1h and 4h, and which indicator combinations are profitable.** Dates:
[ROADMAP](ROADMAP.md).
- **One research line, box-learn-v1.** It takes every break+close in 20+ years of gold history with no stop set, so
  it can learn which stop to use, then reads the verdict under a rule fixed in advance.
- **Demo next.** From about 2026-12-21 (after a safety review), demo accounts take every break+close on 15m, 1h and 4h
  automatically, with only a wide safety stop and a time exit. If the history read passes, the learned model takes
  over on demo and retrains itself nightly and weekly from its own results.
- **Lot size: 0.01 per gold trade, per account.** Each account has one lot setting, default 0.01, and every trade
  on it uses that setting; the models never choose a size. The team may change it on demo within the safety limits;
  raising it on a real-money account is your decision. Daily loss limit and drawdown halt still apply.
- **Nothing to pay, nothing to do.** No added cost until a strategy is proven. Claude runs every deploy and read.
- **Everything else is being removed** (waves W1-W5, done by 2027-01-15): other strategies, instruments, research
  lines, feeds and pages. Screens and sections marked "removed in W<n>" disappear with their wave.
- **Real money later, only by you.** Only after a 3-month demo pass: you confirm each real-money entry with one tap
  (90 s); stops and exits are automatic and never wait for you.
- If anything breaks, **Telegram tells you** within about 6 minutes.

### Reading the box-learn reports
- **Verdict** (one word, on #34 and in the morning digest the day it is read): **PASS** (the learned levels beat
  every control after costs, then test_old and confirm are read once each), **NULL** (no proof either way),
  **ABSTAIN** (the model skips almost every break: "box breaks do not pay at these costs"), **HARMFUL** (its trades
  lose; never served), **NOT_READY** (too little data: a data fix, not a verdict). Only PASS leads to demo serving.
- **Per-timeframe table:** for 15m, 1h and 4h, how many breaks, the share the model would take, net R per trade
  after costs, and cost in R. It describes; it does not decide.
- **Combination table** ("which indicators work together"): each row is a rule of up to 3 indicator conditions, a
  timeframe and an entry/stop/exit choice, with trades, net R, the low end of its range, the gain over a random
  take, and how stable it was across folds and seeds. **"confirmed (confirm-seen)"** means it passed two separate
  out-of-sample windows; **"descriptive, not an edge"** means it is a pattern only. Never trade a descriptive row.
- **Demo week** (from 2027-01): net £ and R per timeframe, the model against its controls, the gap between demo
  fills and history labels, and the combination table recomputed from demo trades.

## 2. Setup checklist (about 2-3 hours, in order; the first deploy: [deploy/first-deploy.md](deploy/first-deploy.md))
"Terminal (vm)": Mac Terminal after `ssh ubuntu@<vm public ip>`. Keep `<values>` private.

| Step | Time | Where | Do | Detail |
|---|---|---|---|---|
| [ ] Oracle account | 30 min | browser, Terminal | Sign up, Pay As You Go, $1 budget alert; `ssh-keygen -t ed25519` | [0.1](RUNBOOK.md#01-oracle-account-browser) |
| [ ] Two VMs: brain, mt5 | 15 min | browser | Compute -> Instances -> Create | [0.2](RUNBOOK.md#02-create-the-two-vms-browser) |
| [ ] MT5 box bootstrap | 20 min | Terminal (mt5) | `sudo bash mt5_bootstrap.sh <SHA>` (hash-checked copy, see 0.3) | [0.3](RUNBOOK.md#03-the-mt5-box) |
| [ ] One-time MT5 login | 15 min | Terminal, Screen Sharing | `sudo systemctl start goldbot-vnc`; Finder -> Connect to Server -> `vnc://localhost:5900`; tick **Save password** | [0.3](RUNBOOK.md#03-the-mt5-box) |
| [ ] Bridge token | 5 min | Terminal (mt5) | `goldbot-mt5 accounts bridge-serve icm-demo`; `sudo systemctl start goldbot-bridge@icm-demo`. Shown **once** | [0.3](RUNBOOK.md#03-the-mt5-box) |
| [ ] Brain bootstrap | 25 min | Terminal (brain, mt5) | `sudo bash brain_bootstrap.sh <SHA>` (hash-checked copy, see 0.4); mt5: `sudo goldbot-mt5-authorize '<key line>'`; brain: `sudo goldbot-tunnel <mt5 private ip>` | [0.4](RUNBOOK.md#04-the-brain) |
| [ ] Guided setup | 15 min | Telegram, Terminal (brain) | `goldbot run setup`: asks for each value in turn, says where to get it, hides secrets. Have ready: MT5 demo login + password, the bridge token, a bot token from @BotFather, your id from @userinfobot, your email. Safe to run again | [0.4](RUNBOOK.md#04-the-brain) |
| [ ] Dashboard address | 2 min | Terminal (brain) | After the first run below: `sudo systemctl enable --now goldbot-dashboard-tunnel`. Telegram sends you the address, and a new one whenever it changes (every reboot) | [2.7](RUNBOOK.md#27-cloudflare-tunnel-dashboard-from-your-phone-no-vpn) |
| [ ] Preflight | 2 min | Terminal (brain) | `goldbot run preflight`: every ❌ line prints its fix; repeat until it says **READY** | [0.4](RUNBOOK.md#04-the-brain) |
| [ ] Start, health check | 10 min | Terminal (brain) | `sudo systemctl start goldbot-supervisor goldbot-api goldbot-telegram goldbot-news goldbot-scheduler`; `sudo systemctl start goldbot-engine@icm-demo`; `goldbot run health` | [0.4](RUNBOOK.md#04-the-brain) |
| [ ] Dashboard first run | 10 min | Terminal, phone | `journalctl -u goldbot-api \| grep "setup code"` (newest line); enter it, add the authenticator, **save the 10 recovery codes** in your password manager | [2.10](RUNBOOK.md#210-dashboard-first-run-create-the-owner-account) |
| [ ] Backups | 30 min | browser, Terminal (brain) | Oracle console steps in 0.6, then `goldbot run setup` again (step 8) and `goldbot run backup --init` | [0.6](RUNBOOK.md#06-backups-and-restore-brain) |

If the wizard cannot be used, the manual commands are in [RUNBOOK 0.4](RUNBOOK.md#04-the-brain) under "By hand".

**Optional: email sign-in link (owner only).** Lets you sign in from an emailed link plus your authenticator code,
without typing the password. Free with Gmail:
1. Google Account -> Security: turn on 2-Step Verification, then **App passwords** -> name it `goldbot` -> copy the
   16 letters (shown once).
2. Terminal (brain): `goldbot accounts set smtp-password` and paste them at the hidden prompt. They go to the
   server's keyring only, never a file.
3. Add the `auth: mail:` block to the server's `config/settings.local.yaml` with your Gmail address and dashboard
   hostname ([RUNBOOK 2.10](RUNBOOK.md#210-dashboard-first-run-create-the-owner-account), "Email sign-in link").
   Use `you@example.com`-style placeholders anywhere you write it down outside the server.
4. `goldbot run mail-test` -> a test email arrives; `sudo systemctl restart goldbot-api`. The login page now shows
   **Email me a sign-in link**.

## 3. Daily use
- **Signing in:** email, password and the authenticator code. **Forgot password?** resets it with your
  authenticator code and one recovery code. **Email me a sign-in link** (once set up) mails you a link that works
  once for 15 minutes; it still asks for the authenticator code. Anyone typing another address sees the same message
  and nothing is sent. [More](RUNBOOK.md#210-dashboard-first-run-create-the-owner-account)
  No link? Sign in with your password. If it keeps happening, check for `email_link_rate_limited` in the audit
  trail (the Health tab warns too). Every link sign-in sends you a Telegram message and an email. If one was not
  you, follow its instructions straight away.
- **Sign in with an emailed code (owner, once mail is set up):** type your email and password, leave **Email me a
  code** chosen under "Second step" and press it. A 6-digit code arrives by email (never in the subject); it works
  once, for 10 minutes. Type or paste it and you are in. **Resend code** appears after a minute (3 emails an hour,
  shared with the sign-in link). Three wrong codes spend that code: press Resend. The screen never says whether the
  password was right; if no email comes, check spam and the password, or choose **Authenticator app**. Every such
  sign-in sends you a Telegram message and an email. After signing in this way, the Users tab asks for your
  authenticator code (or a recovery code) to invite, change a role, disable, enable, make a reset link or sign
  someone out; re-arm, auto mode, password change and new recovery codes always ask for it. The Account tab shows
  **Email codes: on** or **off**. Your choice of method is remembered on this device; the code never is.
  [More](RUNBOOK.md#210-dashboard-first-run-create-the-owner-account) ("Email sign-in code")
- **Morning digest:** at 06:45 UTC Telegram sends one message: all good or what needs attention, yesterday's trades, risk, and decisions waiting for you. [More](RUNBOOK.md#05-daily-use)
- **Approve:** Telegram shows direction, lots, entry, stop, target, probability, spread. Tap **Approve**, or a **Reject** reason. Or the dashboard **Approvals** tab. After 90 s it expires. [More](RUNBOOK.md#approving-or-rejecting-an-entry)
- **`/halt`** stops new entries; open trades keep their stops. Resume on the dashboard: **Overview**, authenticator code, **Re-arm**. [More](RUNBOOK.md#halt-and-re-arm)
- **12% kill switch:** if it trips, every open position on the account is closed at market, including trades you opened by hand on other symbols. [More](RUNBOOK.md#halt-and-re-arm)
- **Deploy:** Telegram *New version ready* -> **[Deploy]**. Never while an entry waits; rolls back by itself if a service fails. [More](RUNBOOK.md#05-daily-use)
- **Entry status (top of Overview):** one block per account answers "can it take new trades right now?".
  **OPEN** (green): yes. **PARTLY OPEN** (amber): yes, except the strategies named (e.g. "trend-g0 paused after 3
  losses in a row, until 14:30 your time"). **PAUSED** (amber): no, and it clears by itself (market closed, news
  blackout, today's loss limit reached); it says when. **BLOCKED** (red): no, and something needs you; the reason
  is tagged **Needs you**, says what to do, and links the Runbook section (e.g. "Broker clock differs from the
  expected time zone", Runbook: Server clock). Times are in your phone's time zone; hold or hover for UTC. Exits
  always keep running; if the engine itself has gone silent while the market is open, the block says since when and
  that your open trades still have their stop and target at the broker (a silent engine while the market is closed is
  normal and shows as "Market closed"). If the dashboard can't reach the server, a banner says since when and every
  badge turns grey **UNKNOWN**: what you see is the last report. The Approvals tab's safety strip uses the same reasons.
  [Spec](ux/entry-status.md)
- **Health tab:** each check reads ok, warn or fail with a reason, plus drift and drawdown per strategy.
- **Progress tab:** one page that answers three questions; Overview's line under the entry status opens it. Nothing
  on it is red, records a gate, turns on live or halts.
  - **Stop rule** ("should the project stop?"): NOT BREACHED, NOT STARTED, BREACHED or CAN'T CHECK. It has two
    conditions: the long-run edge, which can trigger from month 18, and a single trade losing more than the weekly
    limit. A breach is amber and halts nothing. Press **Go to Halt** if you agree, then ask Claude for options.
  - **Road to live:** the four gates in order: RECORDED, MET, NOT MET (k of n) or WAITS. The next gate is open, and
    each item says "have X of Y". The gates' 95% range is a *per-trade interval, not day-clustered*, so it is
    narrower than the Results rows. A gate can be MET, but only you record it, with the command shown to the owner
    (Runbook: Going live); live also needs `unlock-live`.
  - **Proposed thresholds:** a threshold tagged **Proposed** waits for your sign-off. A gate met on one reads **MET
    ON A PROPOSED THRESHOLD**, never plain MET. To sign one off, add its name to `gates.signed_off` in
    `config/settings.local.yaml` on the server, for example `gates: { signed_off: [paper_min_days, live_min_days] }`,
    The tab picks it up within a minute. This records your decision and changes no value. A misspelt name stops the
    settings from loading, and the tab then reads CAN'T CHECK, so check the tab after the edit.
  - **Results** (simulated shadow trades, not your money): net R per trade after costs, with the verdict in words.
    AHEAD or BEHIND means unlikely to be luck; below 100 trades it only reads CAN'T TELL FROM LUCK or TOO FEW
    TRADES. Breakdown rows face a stricter bar because many are compared. Target and stop exit rows read **BY
    CONSTRUCTION**, because their sign is set by the exit itself. A row can suggest an idea but cannot prove it: that
    needs a new registered trial. If the daily job is late, an amber note says when it runs next.
  - **Your account's trades:** the last 30 calendar days (about 22 trading days), with the days at £50 or more
    counted, never aimed at. [Spec](ux/progress-screens.md)
- **Your account (Overview):** once the engine is connected to the broker, each account card shows the **balance** and
  **equity** in the account's currency (equity includes open trades), today's change since 00:00 UTC, the margin level,
  the **loss budget** (how much more can be lost before new entries stop, and which limit decides it: today's or
  this week's, this account's or all accounts together) and the
  **next milestone** (the timeframes your balance can trade now and the balance the next one needs, with a progress
  bar). The Approvals tab shows the loss budget too. "Pending broker terms" means the engine has not read the
  broker's currency conversion yet, so no amount is guessed. A milestone allows a timeframe; a strategy still has to
  pass its tests before it trades there.
- **Monthly report:** `goldbot run monthly-report` (or `--month 2026-10`) prints the month's time-weighted return
  (deposits are not counted as profit), R, largest drawdown, average per trading day, best days and milestone
  progress. The morning digest carries a one-line month so far. It never sets a daily amount to reach.

| Alert | Means | Do |
|---|---|---|
| `heartbeat:<service>`, `supervisor` | Service silent; entries blocked | `sudo systemctl restart goldbot-<service>` |
| `bridge:icm-demo` | Brain cannot reach MT5 | Check the mt5 VM; redo the MT5 login if logged out |
| `daily_cap`, `weekly_cap` | 2% / 5% loss limit hit | Review losses ([why](RUNBOOK.md#engines-are-running-but-block-every-entry)) |
| `order_failed` | Broker refused after retries | Nothing, unless repeated |
| `drift` | Model drifted; entries halted | After review: `goldbot run drift-review --clear "<note>"` |
| `stop_rule` | Edge appears gone | Consider `/halt`; ask Claude for options |
| `model_watch` (removed in W1, focus 2026-12-15) | A new model's first trades: either a tripwire alarm (badly broken model, the previous one is restored) or `cannot_alarm` (too few trades to judge yet) | Nothing; slow decay is caught by the quarterly `drift` check |

## 4. Decisions waiting for you
**None.** The only owner decision ahead is the real-money unlock, not before the demo forward pass (earliest
2027-05-03; [queue](ROADMAP.md#5-owner-decision-queue)). The earlier batches (event floor, trial budget, paid
calendar, other instruments, discovery) are closed by the focus of 2026-12-15.

The safety windows below are built and off. On demo the team decides them; for real money they stay yours.

| Setting | Recommendation |
|---|---|
| Per-agent throttle thresholds (BACKLOG 21, built, off) | Turn on at 3 full losses / 4 bars cooldown / 3 entries a day. The caps are **per decision, per account** (each account counts its own; checked at every entry). After the cooldown the count stays: one more full loss blocks again, until a real shadow win (target or >= 0.25R) of the live model |
| Open-risk heat cap (BACKLOG 19, built, off) | Turn on at 2% of equity and 2 positions per side. Inert at £1,000 (the combined-notional cap already allows only one 0.01 lot); it matters once two positions fit |
| Open risk in the daily projection (BACKLOG 35, built, off) | **Yes**, with the £50 limit: two open trades can then never carry the day past it |
| Same-side cap: per account or across accounts (BACKLOG 19) | **Per account for now** (built). The playbook counts same-side positions of different agents as one bet across the whole book; with one account running the two readings are the same. Decide before a second account runs: a combined count needs the supervisor to publish each account's open risk and side counts |
| Tier-2 news blackout (BACKLOG 18, built, off) | No new entries from 5 min before to 15 min after a tier-2 US release (PPI, retail sales, ISM, GDP, JOLTS, jobless claims, FOMC minutes, Fed chair, any other high-impact USD item in the Forex Factory calendar). If the calendar is missing, entries stop (`calendar_unavailable`). Recommend: on before tiny-live, after the alert path and the holiday review (BACKLOG 45, 46) |
| Reopen window (BACKLOG 17, built, off) | No new entries for 10 min after each daily reopen and for 30 min after the Monday open (the playbook proposed 15 min daily). Read from the broker's session hours. Recommend: on before tiny-live, after the alert path and the holiday review (BACKLOG 45, 46) |
| Holiday days (BACKLOG 17, built, off) | No new entries on the days in `config/holidays_cme_metals.yaml` (US federal holidays as a proxy, not measured: CME metals closed or short days, not Columbus or Veterans Day; Good Friday, Easter Monday, the day after Thanksgiving, 24/26/31 Dec, 1/2 Jan; 2026-2028). If the list runs out, entries stop until it is extended; health warns 90 days ahead. Recommend: on before tiny-live, after the alert path and the holiday review (BACKLOG 45, 46) |

How to turn these on: on the server, add them to `config/settings.local.yaml`, for example
`risk: { blackout: { tier2: { enabled: true } }, reopen: { enabled: true }, holidays: { enabled: true } }`, then
restart the engines. They only stop **new entries**; exits and stops always run. Refusals show in the decisions journal
as `tier2_blackout`, `reopen_window`, `holiday_thin` or `calendar_unavailable`.
Before adopting any of them, ask for the replay (BACKLOG 46): how many entries each window would have removed from
the shadow book and the backtest candidates, and whether the removed trades did worse than the kept ones, by family
and timeframe. A window that removes good trades costs money. Health tells you on Telegram if a window has stopped
all entries for more than 30 minutes while the market is open (`entry_windows:` checks), if the calendar has not been
fetched for 36 hours, and 90 days before the holiday list runs out.

**How to turn these on.** On the server, add to `config/settings.local.yaml` (not in the repo) and restart the
engine:

```yaml
risk:
  heat: { enabled: true, max_open_risk: 0.02, max_same_direction: 2 }
  project_open_risk: true
```

What changes: a new entry is refused when what your open trades can still lose down to their stops, plus the new
trade's stop risk, is above 2% of equity (`heat_cap`), or when two trades on the same side are already open
(`same_direction_cap`). With `project_open_risk`, the £50 daily check also counts what the open trades can still
lose. A trade without a stop (for example one you opened by hand) blocks new entries while either is on
(`open_risk_unknown`): put a stop on it. Closing trades is never blocked. `engine_<account>.json` shows `open_risk`
per position whether or not these are on.

## 4a. Share your own trading record (private)
*Removed in W4 (focus 2026-12-15): box-learn-v1 does not use it, and the team no longer asks for your trades.*

The research team turns how you trade by hand into hypotheses it can test. Your MT5 report holds your account
number and name, so it **never goes into the repo or GitHub**: it stays in a private folder on your Mac.

1. In the MT5 desktop terminal open the **History** tab (Toolbox, `Ctrl+T`), right-click and pick **All History**.
   Export everything, including losing months and any blown or reset account: a curated record cannot be corrected
   later.
2. Right-click again -> **Report** -> **HTML** (or **Open XML (MS Office Excel 2007)** for `.xlsx`). A CSV of
   positions or deals with MT5's column names also works.
3. Save it in `~/Personal project/trade-history/` (create the folder; it is outside the repo). The tool refuses a
   report saved anywhere inside a git folder.
4. Run `python -m goldbot.ops.run owner-history` from the repo (add `--server-tz <zone>` if your broker is not on
   Athens time, `--start-balance 50` if the report has no deposit row). It reads the newest report in that folder and
   writes four files next to it, readable only by you: `owner_history_*.md` (the full private report, with amounts),
   `.json`, `.trades.csv` and `.share.md`.
5. The console shows the same text as `.share.md`: win rate, mean R (or USD per ounce when you used no stop),
   holding times, session / hour / weekday / long-short tables, streaks, drawdown %, risk per trade as % of equity,
   and K, the number of slices examined. It holds no account number, name, ticket or amount in your currency. **Share
   only that file** with the research director (via the program director).

Only the account currency is read from the report header. The "hypothesis seeds" at the end of the private report are
patterns in your own past trades, not proof of an edge: the research director pre-registers any that are worth a
trial. The tool refuses to read from or write into any git folder, and a commit check rejects the report and the
tool's own outputs. **Do not paste amounts into the repo** (or GitHub issues).

## 5. What is honest to expect
**No strategy is profitable yet.** Demo is about -£1,185 since the start, and your method was slightly positive
before costs but lost after them on 15m. The research team's own estimate of a pass is about 8 % for the history
read and about 3 % through both confirmation windows. A "no" is a real answer and you get it the day it is read.

| Milestone | When |
|---|---|
| History labels done (every break+close, 15m/1h/4h) | 2026-12-21 |
| History verdict and combination table | 2026-12-23 |
| Demo take-all trades on 15m, 1h, 4h | from about 2026-12-21 (after the safety review) |
| Removal finished, system light and focused | 2027-01-15 |
| Learned model serving on demo (only after a pass) | earliest 2027-02-01; closed if not by 2027-03-31 |
| Demo forward pass (3 months) | earliest 2027-05-03 |
| First real money, tiny size | only after that pass, a real-money card and your unlock; **may not happen** |

*Section below is the October 2026 view; ADR 0106 and ADR 0125 replace its goal, and the lot setting (default 0.01) replaces its balance-based sizing and timeframe milestones. The limits stand.* **Account, loss limit and goal ([ADR 0004](decisions/0004-starting-account-and-daily-target.md)):** your IC Markets demo is £1,000 GBP, and goldbot reads the balance from the broker. You never lose more than £50 in a day. The tighter design caps apply first (about £15–£20 at £1,000: two losing trades stop new entries for the day), and exits are never blocked. The goal is £50 or more on good days and less on poor ones. As a monthly *average* it is realistic at about £21k–£53k. At £1,000 only 15-minute strategies can trade, at the smallest size (about £8 of risk). That needs two fixes first: a currency bug in sizing and the small-account rule. 1h opens at about £1,650, 4h at £3,300 and daily at £7,900. Progress is reported monthly: average £/day, % return, best days and drawdown.

## 6. Never do
- Paste passwords, tokens, MT5 logins, IPs or recovery codes into chat, GitHub or a repo file. **The repo is public.**
- Widen risk settings without asking.
- Disable or bypass halts.
